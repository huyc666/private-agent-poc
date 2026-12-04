"""AD/LDAP 直连认证（v0.27.0，PLAN 7.2）。

职责边界（spec 7.2 §2.2）：本模块只做「目录协议 + 身份解析」，
**不写数据库、不签发令牌**。持久化与 pat- 令牌仍由 server/auth.py 统一
承担——认证协议可以多源（本地/目录/网关头），但用户表只有一个写入点。

认证流程（simple bind 两步）：
1. 以服务账号（LDAP_BIND_DN）绑定，按用户名在 LDAP_BASE_DN 下搜索；
2. 命中必须恰好 1 条，再以该用户 DN + 明文密码重新 bind 验证口令。

安全要点：
- 空密码直接拒绝：simple bind 的空密码在多数目录上等价于匿名绑定；
- 用户名进 filter 前按 RFC 4515 转义，防通配/注入；
- 自定义 filter 缺 {username} 占位符 → 视为未启用（fail-closed）；
- 任何异常都收敛为 None，不把目录细节抛给登录端点（防信息泄露）。
"""
import logging
import ssl
from urllib.parse import urlsplit

from . import config

logger = logging.getLogger(__name__)

# RFC 4515 需要转义的字符：反斜杠、通配符、左右括号、NUL
_FILTER_ESCAPES = {
    "\\": "\\5c",
    "*": "\\2a",
    "(": "\\28",
    ")": "\\29",
    "\x00": "\\00",
}

_ALLOWED_SCHEMES = ("ldap", "ldaps")


def enabled() -> bool:
    """总开关 + 最小配置齐备性。配置不全时按未启用处理（fail-closed）。"""
    if not config.LDAP_ENABLED:
        return False
    if not _server_url_valid(config.LDAP_SERVER_URL) or not config.LDAP_BASE_DN:
        return False
    # 自定义 filter 必须带占位符，否则会退化成「匹配所有人」
    if config.LDAP_USER_FILTER and "{username}" not in config.LDAP_USER_FILTER:
        return False
    return True


def _server_url_valid(url: str) -> bool:
    if not url:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme in _ALLOWED_SCHEMES and bool(parts.netloc)


def escape_filter(value: str) -> str:
    """RFC 4515 转义：用户输入永远只能作为字面值出现在 filter 里。"""
    return "".join(_FILTER_ESCAPES.get(ch, ch) for ch in value)


def user_filter(username: str) -> str:
    """按配置生成登录搜索 filter（用户名已转义）。"""
    escaped = escape_filter(username)
    template = config.LDAP_USER_FILTER or f"({config.LDAP_USERNAME_ATTR}={{username}})"
    return template.replace("{username}", escaped)


def sync_filter() -> str:
    """批量同步的搜索 filter（不含用户输入，管理员配置）。"""
    return config.LDAP_SYNC_FILTER or (
        f"(&(objectClass=person)({config.LDAP_USERNAME_ATTR}=*))")


def _server():
    """构造 ldap3 Server：按 URL scheme 决定 SSL 与端口。"""
    from ldap3 import Server, Tls

    parts = urlsplit(config.LDAP_SERVER_URL)
    use_ssl = parts.scheme == "ldaps"
    port = parts.port or (636 if use_ssl else 389)
    tls = None
    if use_ssl:
        validate = ssl.CERT_REQUIRED if config.LDAP_TLS_VALIDATE else ssl.CERT_NONE
        tls = Tls(validate=validate)
    return Server(parts.hostname, port=port, use_ssl=use_ssl, tls=tls,
                  connect_timeout=config.LDAP_TIMEOUT, get_info=None)


def _open(user: str = "", password: str = ""):
    """建立并绑定连接；失败返回 None（调用方只关心「能不能用」）。

    独立成函数便于测试用 MOCK_SYNC 策略替换（monkeypatch ldap_auth._open）。
    """
    from ldap3 import Connection

    conn = Connection(
        _server(), user=user or None, password=password or None,
        auto_bind=False, receive_timeout=config.LDAP_TIMEOUT,
        raise_exceptions=False)
    if not conn.bind():
        _safe_unbind(conn)
        return None
    return conn


def _safe_unbind(conn) -> None:
    try:
        conn.unbind()
    except Exception:  # noqa: BLE001 - 关闭连接失败不应影响登录结果
        pass


def _first(entry: dict, attr: str) -> str:
    """取条目属性的第一个值（ldap3 返回值恒为 list）。"""
    values = entry.get(attr) or []
    if isinstance(values, (str, bytes)):
        values = [values]
    if not values:
        return ""
    value = values[0]
    return value.decode("utf-8", "ignore") if isinstance(value, bytes) else str(value)


def _search_user(conn, username: str) -> tuple[str, str, str] | None:
    """搜索用户 → (dn, 目录中的规范用户名, department)；命中数不为 1 返回 None。

    目录返回的 sAMAccountName 才是权威拼写（AD 登录名大小写不敏感），
    调用方须用它建档，否则 `Alice` 与 `alice` 会在本地变成两个账号。
    """
    attrs = [config.LDAP_USERNAME_ATTR, config.LDAP_DEPARTMENT_ATTR]
    ok = conn.search(config.LDAP_BASE_DN, user_filter(username),
                     attributes=attrs, size_limit=2)
    if not ok or conn.result.get("result") != 0:
        logger.warning(f"[ldap] 用户搜索失败（result={conn.result.get('result')}）")
        return None
    entries = list(conn.entries)
    if len(entries) != 1:
        # 0 条 = 不存在；>1 条 = 重名/歧义，都不猜
        logger.warning(f"[ldap] 用户搜索命中 {len(entries)} 条，拒绝登录")
        return None
    entry = entries[0]
    attrs_dict = entry.entry_attributes_as_dict
    canonical = _first(attrs_dict, config.LDAP_USERNAME_ATTR).strip()[:64]
    department = _first(attrs_dict, config.LDAP_DEPARTMENT_ATTR).strip()[:64]
    return entry.entry_dn, canonical or username, department


def authenticate(username: str, password: str) -> dict | None:
    """目录认证：成功返回 {username, department}；任何失败返回 None。

    调用方（auth.login）负责限流计数、建档与令牌签发。
    """
    username = (username or "").strip()
    # 空密码 = 匿名绑定，必须在任何网络调用之前拒绝
    if not enabled() or not username or not password:
        return None
    conn = None
    try:
        conn = _open(config.LDAP_BIND_DN, config.LDAP_BIND_PASSWORD)
        if conn is None:
            logger.warning("[ldap] 服务账号绑定失败（检查 LDAP_BIND_DN/口令）")
            return None
        found = _search_user(conn, username)
        if found is None:
            return None
        user_dn, canonical, department = found
        # 二次绑定：用用户自己的 DN + 明文口令验证，服务账号权限不外溢
        if not conn.rebind(user=user_dn, password=password):
            return None
        return {"username": canonical, "department": department}
    except Exception as e:  # noqa: BLE001 - 目录异常一律视为认证失败
        logger.warning(f"[ldap] 目录认证异常（{type(e).__name__}）")
        return None
    finally:
        if conn is not None:
            _safe_unbind(conn)


def list_directory_users() -> list[dict]:
    """按 LDAP_SYNC_FILTER 拉取目录用户（批量同步用，只读）。

    返回 [{username, department}]，最多 LDAP_SYNC_LIMIT 条；失败返回空列表。
    """
    if not enabled():
        return []
    conn = None
    try:
        conn = _open(config.LDAP_BIND_DN, config.LDAP_BIND_PASSWORD)
        if conn is None:
            logger.warning("[ldap] 同步失败：服务账号绑定失败")
            return []
        attrs = [config.LDAP_USERNAME_ATTR, config.LDAP_DEPARTMENT_ATTR]
        ok = conn.search(config.LDAP_BASE_DN, sync_filter(), attributes=attrs,
                         size_limit=config.LDAP_SYNC_LIMIT)
        if not ok or conn.result.get("result") != 0:
            logger.warning(f"[ldap] 同步搜索失败（result={conn.result.get('result')}）")
            return []
        users = []
        for entry in conn.entries:
            attrs_dict = entry.entry_attributes_as_dict
            name = _first(attrs_dict, config.LDAP_USERNAME_ATTR).strip()
            if not name:
                continue
            users.append({
                "username": name,
                "department": _first(
                    attrs_dict, config.LDAP_DEPARTMENT_ATTR).strip()[:64],
            })
        return users
    except Exception as e:  # noqa: BLE001
        logger.warning(f"[ldap] 同步异常（{type(e).__name__}）")
        return []
    finally:
        if conn is not None:
            _safe_unbind(conn)
