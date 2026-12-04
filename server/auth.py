"""API 认证与多用户身份（v0.15.0，设计见 AUTH_DESIGN.md）。

模型：每人一把 API Key（pak- 前缀 + 32 位 hex），HTTP Bearer 认证；
服务端中间件把凭据解析为身份（username + role）并注入请求上下文，
成为 usage.current_user 等 contextvars 的唯一可信来源。

凭据双轨（v0.15.0）：
- API Key（pak-）：CLI 签发，适合脚本/服务调用，可限期、可轮换、可吊销
- 登录令牌（pat-）：账号密码登录（POST /api/auth/login）签发的短期令牌，
  默认 12 小时过期，适合浏览器端人工使用；密码只存 PBKDF2 加盐散列

角色：user（聊天/创建审批，v0.17.9 起不可决议任何审批，堵自审自批）→
approver（决议任何审批）→ admin（用户管理）。

存储：SQLite（STATE_DB 同库），只存凭据的散列，吊销不删除（留审计）。
AUTH_ENABLED=false（默认）= 开放模式，行为与认证引入前完全一致。
"""
import hashlib
import hmac
import ipaddress
import logging
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from . import audit, config, db

logger = logging.getLogger(__name__)

ROLES = ("user", "approver", "admin")
_lock = threading.Lock()

# 受信反向代理来源 IP 白名单（v0.17.4 安全审计 F2）：身份头来源校验。
# 留空 = 不信任任何身份头（fail-closed）；命中白名单才允许 SSO 身份头生效。
_allowed_proxy_nets: list = []
if config.AUTH_PROXY_ALLOWED_IPS:
    try:
        _allowed_proxy_nets = [
            ipaddress.ip_network(tok.strip(), strict=False)
            for tok in config.AUTH_PROXY_ALLOWED_IPS.split(",") if tok.strip()]
    except ValueError:
        _allowed_proxy_nets = []  # 非法白名单配置 → 按未配置处理（fail-closed）

# 密码散列参数（PBKDF2-HMAC-SHA256；格式 pbkdf2$<迭代数>$<盐hex>$<散列hex>）
_PBKDF2_ITERATIONS = 200_000
MIN_PASSWORD_LEN = 8

# 登录失败限流（v0.17.2，v0.17.6 迁库）：按用户名计数，连续失败达阈值锁定一段时间。
# 防的是在线爆破账号密码；PBKDF2 已大幅拉高单次尝试成本，此限流再兜一层。
# 返回仍与成功同路径的模糊响应（None），不泄露「锁定中」以外的信息（防枚举）。
# 存储迁到 STATE_DB（架构评审 P3）：此前进程内存级，多副本轮转即可绕过锁定；
# 同库 WAL + busy_timeout 保证同机多进程跨进程生效（跨机多副本仍应由
# 前置网关统一限流，与 SQLite 共享存储边界一致）。
LOGIN_MAX_FAILS = 5         # 连续失败达到该次数 → 锁定
LOGIN_LOCK_SECONDS = 30     # 锁定时长（秒），到期自动解锁（计数清零）
_LOGIN_FAILS_MAX = 10_000   # 限流表容量上限（v0.17.3）：防随机用户名灌爆内存


def enabled() -> bool:
    return config.AUTH_ENABLED


def _db_path() -> Path:
    p = Path(config.STATE_DB)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _connect() -> sqlite3.Connection:
    conn = db.connect("state")
    if db.is_postgres(conn):
        return conn
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=3000")
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    if db.is_postgres(conn):
        return
    conn.execute("""
        CREATE TABLE IF NOT EXISTS api_users (
            username TEXT PRIMARY KEY,
            key_hash TEXT NOT NULL,
            role TEXT NOT NULL,
            created REAL NOT NULL,
            revoked INTEGER NOT NULL DEFAULT 0
        )""")
    # v0.14.2 Key 过期迁移：expires_at 为 NULL 表示永不过期
    cols = {r[1] for r in conn.execute("PRAGMA table_info(api_users)")}
    if "expires_at" not in cols:
        conn.execute("ALTER TABLE api_users ADD COLUMN expires_at REAL")
    # v0.15.0 账号密码登录迁移：password_hash 为 NULL 表示该用户禁用密码登录
    if "password_hash" not in cols:
        conn.execute("ALTER TABLE api_users ADD COLUMN password_hash TEXT")
    # v0.17.11（PLAN 6.1）部门维度迁移：部门成本报表（6.2）、知识库分库权限（2.3）
    # 的聚合/过滤维度。空串 = 未设置。
    if "department" not in cols:
        conn.execute(
            "ALTER TABLE api_users ADD COLUMN department TEXT NOT NULL DEFAULT ''")
    # 登录令牌（pat-）：只存 sha256；过期即失效
    conn.execute("""
        CREATE TABLE IF NOT EXISTS auth_tokens (
            token_hash TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            created REAL NOT NULL,
            expires_at REAL NOT NULL
        )""")
    # 登录失败限流表（v0.17.6，架构评审 P3：内存级 → 跨进程）
    conn.execute("""
        CREATE TABLE IF NOT EXISTS login_fails (
            username TEXT PRIMARY KEY,
            fails INTEGER NOT NULL,
            lock_until REAL NOT NULL
        )""")


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def generate_key() -> str:
    """pak- = private-agent-key，前缀便于日志识别与防误提交。"""
    return "pak-" + secrets.token_hex(16)


def add_user(username: str, role: str = "user", days: int = 0,
             department: str = "") -> str | None:
    """创建用户并返回一次性明文 Key（只在此时可见）；用户名已存在、清洗后落入
    保留域 shared 或角色非法返回 None。
    days>0 时 Key 在指定天数后过期（expires_at）；0 = 永不过期。
    department（v0.17.11）：所属部门（成本报表聚合 / 知识库分库权限维度，≤64 字）。"""
    username = username.strip()
    department = (department or "").strip()[:64]
    if not username or len(username) > 64 or role not in ROLES:
        return None
    # 4.3 安全复审 L1：anonymous 是开放模式/未登录的保留身份；允许注册会让
    # _write_scope 把它当作无身份（None→global 域），草稿归属与可见域错位。
    if username.lower() == "anonymous":
        return None
    # 全项目评审问题7：拦截清洗后落入保留域 shared 的用户名——shared/ 承载开放
    # 模式遗留文件（全局可见），同名用户会与之合并、越权读取遗留内容；
    # scope_clean 的回退值就是 shared（含全非法字符用户名），一并拦截
    if config.scope_clean(username) == "shared":
        return None
    key = generate_key()
    expires = time.time() + days * 86400 if days > 0 else None
    with _lock:
        conn = _connect()
        try:
            _ensure_schema(conn)
            if conn.execute("SELECT 1 FROM api_users WHERE username = ?",
                            (username,)).fetchone():
                return None
            conn.execute(
                "INSERT INTO api_users (username, key_hash, role, created,"
                " expires_at, department) VALUES (?,?,?,?,?,?)",
                (username, _hash(key), role, time.time(), expires, department))
            conn.commit()
            return key
        finally:
            conn.close()


def rotate_user(username: str, days: int = 0) -> str | None:
    """轮换 Key：为已存在的用户签发新 Key，旧 Key 立即失效（key_hash 被覆盖）。
    同时清除吊销状态、按 days 重设有效期。用户不存在返回 None。"""
    username = username.strip()
    key = generate_key()
    expires = time.time() + days * 86400 if days > 0 else None
    with _lock:
        conn = _connect()
        try:
            _ensure_schema(conn)
            cur = conn.execute(
                "UPDATE api_users SET key_hash = ?, revoked = 0, expires_at = ?"
                " WHERE username = ?",
                (_hash(key), expires, username))
            conn.commit()
            return key if cur.rowcount > 0 else None
        finally:
            conn.close()


def _hash_password(password: str, salt: bytes | None = None,
                   iterations: int = _PBKDF2_ITERATIONS) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return f"pbkdf2${iterations}${salt.hex()}${dk.hex()}"


def _verify_password(password: str, stored: str) -> bool:
    try:
        scheme, iters, salt_hex, hash_hex = stored.split("$", 3)
        if scheme != "pbkdf2":
            return False
        expect = _hash_password(password, bytes.fromhex(salt_hex), int(iters))
        return hmac.compare_digest(expect, stored)
    except (ValueError, TypeError):
        return False


def set_password(username: str, password: str) -> bool:
    """设置/重置用户密码（只存 PBKDF2 加盐散列）。
    用户不存在或密码短于 MIN_PASSWORD_LEN 返回 False。
    v0.17.42（PLAN #4 Cookie 生产化，用户裁决采纳）：改密即全端登出——
    清空该用户全部 pat- 登录令牌（与 revoke_user 同口径），防改密/重置后
    旧浏览器会话续存至过期；其他用户会话不受影响。"""
    if len(password or "") < MIN_PASSWORD_LEN:
        return False
    with _lock:
        conn = _connect()
        try:
            _ensure_schema(conn)
            username = username.strip()
            cur = conn.execute(
                "UPDATE api_users SET password_hash = ? WHERE username = ?",
                (_hash_password(password), username))
            if cur.rowcount > 0:
                conn.execute("DELETE FROM auth_tokens WHERE username = ?",
                             (username,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def set_department(username: str, department: str) -> bool:
    """设置/清空用户部门（v0.17.11，PLAN 6.1）。用户不存在或已吊销返回 False。"""
    with _lock:
        conn = _connect()
        try:
            _ensure_schema(conn)
            cur = conn.execute(
                "UPDATE api_users SET department = ?"
                " WHERE username = ? AND revoked = 0",
                ((department or "").strip()[:64], username.strip()))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def set_role(username: str, role: str) -> bool:
    """设置用户角色（v0.17.29，PLAN 3.1 控制台补齐——CLI 无此能力）。
    角色非法或用户不存在/已吊销返回 False；「admin 不把自己改为非 admin」的
    自保护在端点层判定（需要操作者上下文，CLI 保持原行为）。"""
    if role not in ROLES:
        return False
    with _lock:
        conn = _connect()
        try:
            _ensure_schema(conn)
            cur = conn.execute(
                "UPDATE api_users SET role = ? WHERE username = ? AND revoked = 0",
                (role, username.strip()))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def department_map() -> dict:
    """{username: department} 当前映射（v0.17.21，PLAN 6.2 部门报表用）。
    查询时聚合口径：调岗即时反映；部门为空串的用户由报表侧计入「未分配」。"""
    with _lock:
        conn = _connect()
        conn.row_factory = sqlite3.Row
        try:
            _ensure_schema(conn)
            rows = conn.execute(
                "SELECT username, department FROM api_users").fetchall()
            return {r["username"]: r["department"] for r in rows}
        finally:
            conn.close()


def _issue_token(conn, username: str) -> dict:
    """为已校验身份的账号签发 pat- 令牌（调用方持有 _lock 与连接）。"""
    token = "pat-" + secrets.token_hex(16)
    now = time.time()
    expires = now + config.AUTH_TOKEN_TTL_HOURS * 3600
    conn.execute("DELETE FROM auth_tokens WHERE expires_at <= ?", (now,))
    conn.execute(
        "INSERT INTO auth_tokens (token_hash, username, created, expires_at)"
        " VALUES (?,?,?,?)", (_hash(token), username, now, expires))
    conn.commit()
    return {"token": token, "expires_at": expires}


def sync_directory_user(username: str, department: str = "") -> str | None:
    """目录认证成功后的用户建档/部门同步（v0.27.0，PLAN 7.2）。

    返回 "ok"（可用）或 "revoked"/"no_user"/"local_only"，由调用方决定是否签令牌。
    - 已存在且已吊销 → "revoked"（目录登录不能复活被平台吊销的账号）
    - 已存在且本地设了密码 → "local_only"（本地账号只走本地通道：否则同名 AD
      账号的口令就能登录本地 admin，构成提权面）
    - 不存在且 LDAP_AUTO_PROVISION=false → "no_user"
    - 不存在 → 建档：LDAP_DEFAULT_ROLE + 随机不可用 Key（该账号只能用目录密码登录）
    - 已存在 → 仅当目录部门非空且与本地不同才更新（不改 role、不解除吊销）
    """
    username = (username or "").strip()
    if not username or len(username) > 64:
        return "no_user"
    department = (department or "").strip()[:64]
    role = config.LDAP_DEFAULT_ROLE if config.LDAP_DEFAULT_ROLE in ROLES else "user"
    created = False
    with _lock:
        conn = _connect()
        conn.row_factory = sqlite3.Row
        try:
            _ensure_schema(conn)
            row = conn.execute(
                "SELECT username, role, department, revoked, password_hash"
                " FROM api_users"
                " WHERE username = ?", (username,)).fetchone()
            if row is None:
                # 目录规范拼写可能与本地建档拼写大小写不同（AD 登录名不区分
                # 大小写）：兜底按不区分大小写匹配，否则 Alice/alice 会各建
                # 一份账号，且本地那份的权限/吊销状态被绕过
                row = conn.execute(
                    "SELECT username, role, department, revoked, password_hash"
                    " FROM api_users WHERE lower(username) = lower(?)",
                    (username,)).fetchone()
                if row is not None:
                    username = row["username"]
            if row is not None:
                if row["revoked"]:
                    return "revoked"
                if row["password_hash"]:
                    return "local_only"
                if department and department != (row["department"] or ""):
                    conn.execute(
                        "UPDATE api_users SET department = ? WHERE username = ?",
                        (department, username))
                    conn.commit()
                return "ok"
            if not config.LDAP_AUTO_PROVISION:
                return "no_user"
            # key_hash 用随机值而非可推导的散列：目录账号拿不到任何可用 API Key，
            # 只能走目录口令登录，直到管理员显式轮换
            conn.execute(
                "INSERT INTO api_users (username, key_hash, role, created,"
                " expires_at, department) VALUES (?,?,?,?,NULL,?)",
                (username, _hash(generate_key()), role, time.time(), department))
            conn.commit()
            # 审计在锁外执行（audit.log 自带异常兜底，绝不反噬登录）
            created = True
        finally:
            conn.close()
    if created:
        audit.log(username, role, "目录账号建档", target=department)
    return "ok"


def login(username: str, password: str) -> dict | None:
    """账号密码登录：验证通过则签发 pat- 令牌（有效期 AUTH_TOKEN_TTL_HOURS）。
    返回 {token, expires_at, identity:{username, role, department}}；失败（用户不存在/
    已吊销/未设密码/密码错误/限流锁定中）一律返回 None，不区分原因（防用户名枚举）。
    v0.17.2：连续失败 LOGIN_MAX_FAILS 次锁定 LOGIN_LOCK_SECONDS。
    v0.17.6（架构评审 P3）：限流计数迁 STATE_DB login_fails 表——进程内存级
    时多副本轮转即可绕过锁定，迁库后同机多进程共享计数（跨机多副本仍应由
    前置网关承担统一限流）。
    v0.27.0（PLAN 7.2）：仅当账号在本地**没有**密码（不存在 / password_hash 为空）
    且 LDAP 启用时回落目录认证；本地已设密码的账号密码错误不回退目录——否则
    同名 AD 账号的口令可登录本地 admin 账号，构成提权面。目录网络调用在
    _lock 之外执行（PBKDF2 与 LDAP 都可能耗时数百毫秒，不能占着库锁）。
    两条通道共用 login_fails 限流与同一模糊失败响应。"""
    username = (username or "").strip()
    if not username or not password:
        return None

    def _record_failure(conn, key: str, fails: int, lock_until: float) -> None:
        now_ts = time.time()
        if fails >= LOGIN_MAX_FAILS:
            conn.execute(
                "INSERT OR REPLACE INTO login_fails(username, fails, lock_until)"
                " VALUES (?,0,?)", (key, now_ts + LOGIN_LOCK_SECONDS))
            logger.warning(f"[auth] 登录连续失败 {LOGIN_MAX_FAILS} 次，"
                           f"锁定 {key} {LOGIN_LOCK_SECONDS}s"
                           "（锁定期内该账号登录一律拒绝）")
        else:
            conn.execute(
                "INSERT OR REPLACE INTO login_fails(username, fails, lock_until)"
                " VALUES (?,?,?)", (key, fails, lock_until))
        conn.commit()

    # ---- 第一段：本地密码校验（持锁，避免并发读写交错）----
    local_fails, local_lock_until = 0, 0.0
    may_try_directory = False
    limit_key = username
    with _lock:
        now = time.time()
        conn = _connect()
        conn.row_factory = sqlite3.Row
        try:
            _ensure_schema(conn)
            if db.is_postgres(conn):
                conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s))",
                    (f"login:{username}",))
            # 限流表容量控制（v0.17.3 语义不变，改在库上执行）：攻击者可用
            # 海量随机用户名刷失败记录，若无上限表会无限增长。先清已解锁的
            # 旧条目；极端情况（超上限且均为活跃条目）整体清空保底——限流
            # 临时降级，PBKDF2 仍兜底暴力破解。
            n_fails = conn.execute("SELECT COUNT(*) FROM login_fails").fetchone()[0]
            if n_fails >= _LOGIN_FAILS_MAX:
                conn.execute("DELETE FROM login_fails WHERE lock_until <= ?", (now,))
                if conn.execute("SELECT COUNT(*) FROM login_fails").fetchone()[0] \
                        >= _LOGIN_FAILS_MAX:
                    conn.execute("DELETE FROM login_fails")
                conn.commit()
            row = conn.execute(
                "SELECT username, role, password_hash, department FROM api_users"
                " WHERE username = ? AND revoked = 0", (username,)).fetchone()
            # 目录登录名大小写不敏感：本地无此账号时把限流键归一化，否则攻击者
            # 换大小写即可重置失败计数、绕过 5 次锁定（本地账号仍按原样精确匹配）
            if row is None and config.LDAP_ENABLED:
                limit_key = username.casefold()
            row_fail = conn.execute(
                "SELECT fails, lock_until FROM login_fails WHERE username = ?",
                (limit_key,)).fetchone()
            fails, lock_until = (row_fail["fails"], row_fail["lock_until"]) \
                if row_fail else (0, 0.0)
            if lock_until > now:
                # 锁定中：仍返回模糊 None（与密码错误不可区分），仅记日志供排障
                logger.warning(f"[auth] 登录限流锁定中，拒绝: {limit_key}"
                               f"（{int(lock_until - now)}s 后解锁）")
                return None
            if row is not None and row["password_hash"] \
                    and _verify_password(password, row["password_hash"]):
                conn.execute("DELETE FROM login_fails WHERE username IN (?, ?)",
                             (username, limit_key))  # 登录成功：清除失败计数
                result = _issue_token(conn, row["username"])
                result["identity"] = {
                    "username": row["username"], "role": row["role"],
                    "department": row["department"]}
                return result
            local_fails, local_lock_until = fails, lock_until
            # 本地已有密码 → 该账号只走本地通道（防同名目录账号提权）；
            # 无密码（目录建档账号）或本地无此账号 → 允许回落目录
            may_try_directory = row is None or not row["password_hash"]
        finally:
            conn.close()

    # ---- 第二段：目录认证（不持库锁，网络调用可能耗时）----
    directory_ok = False
    resolved = username
    skip_failure = False
    if may_try_directory and config.LDAP_ENABLED:
        from . import ldap_auth
        ident = ldap_auth.authenticate(username, password)
        if ident is not None:
            # 以目录返回的规范拼写建档（AD 登录名大小写不敏感，避免 Alice/alice
            # 在本地变成两个账号）
            resolved = ident["username"]
            status = sync_directory_user(resolved, ident["department"])
            directory_ok = status == "ok"
            if status == "revoked":
                logger.warning(f"[auth] 目录账号已在本平台吊销，拒绝登录: {resolved}")
            elif status == "local_only":
                # 目录口令校验通过，但同名本地账号设了本地密码：只走本地通道。
                # 不记失败（口令本身是对的），也不能签发令牌（防提权）
                skip_failure = True
                logger.warning(f"[auth] 同名本地账号存在且设了本地密码，"
                               f"拒绝目录登录: {resolved}")
            elif status == "no_user":
                logger.warning(f"[auth] 目录账号未建档且 LDAP_AUTO_PROVISION=false:"
                               f" {resolved}")

    # ---- 第三段：成功签令牌 / 失败记一次（两条通道同一口径）----
    with _lock:
        conn = _connect()
        conn.row_factory = sqlite3.Row
        try:
            _ensure_schema(conn)
            if directory_ok:
                # 目录规范拼写可能与本地建档拼写仅大小写不同：按不区分大小写
                # 复查，否则会把已建档账号误判为「并发吊销」
                row = conn.execute(
                    "SELECT username, role, department FROM api_users"
                    " WHERE lower(username) = lower(?) AND revoked = 0",
                    (resolved,)).fetchone()
                if row is None:  # 极端竞态：同步后被并发吊销
                    _record_failure(conn, limit_key, local_fails + 1,
                                    local_lock_until)
                    return None
                conn.execute("DELETE FROM login_fails WHERE username IN (?, ?)",
                             (username, row["username"]))
                result = _issue_token(conn, row["username"])
                result["identity"] = {
                    "username": row["username"], "role": row["role"],
                    "department": row["department"]}
                return result
            if not skip_failure:
                _record_failure(conn, limit_key, local_fails + 1,
                                local_lock_until)
            return None
        finally:
            conn.close()


def sync_directory_users(dry_run: bool = True) -> dict:
    """批量同步目录用户（v0.27.0，PLAN 7.2）：只增不删。

    返回 {found, created, updated, skipped, users:[{username, department, action}]}。
    dry_run=True 只报告不落库。目录协议由 ldap_auth 负责，写库仍在本模块
    （单一写入点）。
    """
    from . import ldap_auth

    users = ldap_auth.list_directory_users()
    result = {"found": len(users), "created": 0, "updated": 0,
              "skipped": 0, "dry_run": dry_run, "users": []}
    if not users:
        return result
    with _lock:
        conn = _connect()
        conn.row_factory = sqlite3.Row
        try:
            _ensure_schema(conn)
            rows = {
                r["username"]: dict(r) for r in conn.execute(
                    "SELECT username, role, department, revoked, password_hash"
                    " FROM api_users")
            }
            # 目录拼写大小写可能与本地不同：另建不区分大小写的索引，避免把
            # 已建档账号当成新账号重复建档
            folded = {name.casefold(): row for name, row in rows.items()}
            for item in users:
                name, department = item["username"], item["department"]
                current = rows.get(name) or folded.get(name.casefold())
                if current is not None:
                    name = current["username"]
                    if current["revoked"]:
                        action = "skipped"  # 已吊销不复活
                    elif current["password_hash"]:
                        action = "skipped"  # 本地账号只走本地通道，目录不改它
                    elif department and department != (current["department"] or ""):
                        action = "updated"
                        if not dry_run:
                            conn.execute(
                                "UPDATE api_users SET department = ?"
                                " WHERE username = ?", (department, name))
                    else:
                        action = "skipped"
                elif not config.LDAP_AUTO_PROVISION:
                    action = "skipped"
                else:
                    action = "created"
                    if not dry_run:
                        role = (config.LDAP_DEFAULT_ROLE
                                if config.LDAP_DEFAULT_ROLE in ROLES else "user")
                        conn.execute(
                            "INSERT INTO api_users (username, key_hash, role,"
                            " created, expires_at, department)"
                            " VALUES (?,?,?,?,NULL,?)",
                            (name, _hash(generate_key()), role, time.time(),
                             department))
                result[action] += 1
                result["users"].append(
                    {"username": name, "department": department, "action": action})
            if not dry_run:
                conn.commit()
            return result
        finally:
            conn.close()


def resolve_token(token: str) -> dict | None:
    """pat- 登录令牌 → 身份；无效/过期/用户已吊销返回 None。"""
    if not token or not token.startswith("pat-"):
        return None
    with _lock:
        conn = _connect()
        conn.row_factory = sqlite3.Row
        try:
            _ensure_schema(conn)
            now = time.time()
            row = conn.execute(
                "SELECT u.username, u.role, u.department FROM auth_tokens t"
                " JOIN api_users u ON u.username = t.username"
                " WHERE t.token_hash = ? AND t.expires_at > ? AND u.revoked = 0",
                (_hash(token), now)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def resolve_credential(token: str) -> dict | None:
    """按前缀分发：pak- 走 API Key，pat- 走登录令牌。"""
    if token.startswith("pat-"):
        return resolve_token(token)
    return resolve_key(token)


def user_by_name(username: str) -> dict | None:
    """按用户名取身份（未吊销）；不存在返回 None。"""
    username = (username or "").strip()
    if not username:
        return None
    with _lock:
        conn = _connect()
        conn.row_factory = sqlite3.Row
        try:
            _ensure_schema(conn)
            row = conn.execute(
                "SELECT username, role, department, expires_at FROM api_users"
                " WHERE username = ? AND revoked = 0", (username,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def current_role() -> str:
    """当前对话上下文的角色（工具侧权限判断用，v0.17.9）。
    v0.17.39（spec 3.4）：对话请求内只读 usage.current_identity 请求级快照
    （中间件解析一次，含 SSO 头/Bearer/Cookie 来源与 IdP 部门），禁止按
    用户名重查用户表重建——HTTP 层与执行层口径同源（调岗即时生效）。
    非对话路径（快照为 None：测试/回放/后台）维持旧契约：开放模式/匿名 →
    "admin"；按 current_user 查表，用户不存在或已吊销 → "user"（fail-closed）。"""
    from . import usage   # 函数内导入：避免模块级循环依赖
    identity = usage.current_identity.get()
    if identity is not None:
        return identity.role
    u = usage.current_user.get() or ""
    if not enabled() or not u or u == "anonymous":
        return "admin"
    return (user_by_name(u) or {}).get("role") or "user"


def current_department() -> str:
    """当前对话上下文的部门（工具执行层/提示层的部门判定用，v0.17.26，PLAN 2.3）。
    v0.17.39（spec 3.4）：对话请求内只读 usage.current_identity 请求级快照
    （SSO 部门头优先于本地表，IdP 为部门权威源；空部门 fail-closed 不命中
    任何部门白名单），禁止按用户名重查用户表重建。
    非对话路径（快照为 None）维持旧契约：开放模式/匿名 → ""；按 current_user
    查表，用户不存在或已吊销 → ""（fail-closed）。
    口径说明：HTTP 端点与执行层同源同一份请求身份，与 6.2 部门报表口径一致。"""
    from . import usage   # 函数内导入：避免模块级循环依赖
    identity = usage.current_identity.get()
    if identity is not None:
        return identity.department
    u = usage.current_user.get() or ""
    if not enabled() or not u or u == "anonymous":
        return ""
    return (user_by_name(u) or {}).get("department") or ""


def proxy_ip_allowed(remote_host: str | None) -> bool:
    """身份头来源校验（v0.17.4 安全审计 F2）：仅当请求来源 IP 命中
    AUTH_PROXY_ALLOWED_IPS 受信代理白名单时，中间件才允许身份头生效。
    未配置白名单 / 来源不命中 → False（fail-closed：任何人直连 Agent
    端口都无法伪造身份头冒充他人）。"""
    if not _allowed_proxy_nets or not remote_host:
        return False
    try:
        ip = ipaddress.ip_address(remote_host)
    except ValueError:
        return False
    return any(ip in net for net in _allowed_proxy_nets)


def resolve_identity(bearer_token: str, header_user: str = "",
                     header_department: str = "") -> dict | None:
    """SSO 钩子（v0.16.0）：身份解析的唯一入口，企业接入时替换/扩展此函数。

    优先级：
    1. 反向代理身份头（配置了 AUTH_IDENTITY_HEADER 且请求带该头）：
       认证由上游企业网关/IdP（oauth2-proxy、Keycloak 等）完成，
       本层只信任头中的用户名，角色仍查本地用户表（认证在外、授权在内）。
       用户不存在或已吊销 → None（fail-closed）。
       ⚠️ v0.17.4（安全审计 F2）：身份头是否被信任由 main.auth_middleware
       依据 proxy_ip_allowed() 判定（来源须命中 AUTH_PROXY_ALLOWED_IPS 白名单），
       本函数只负责把已获信任的头映射到本地用户——直连端口伪造头不会到达此处。
       v0.17.11（PLAN 6.1）：配置 AUTH_IDENTITY_DEPARTMENT_HEADER 后，受信代理
       可经部门头透传部门，头值优先于本地表（IdP 是部门信息的权威源，本地可能滞后）。
    2. Bearer 凭据（pak- API Key / pat- 登录令牌）。

    扩展其他身份源（OIDC JWT 等）时在此加分支即可，下游角色判断、
    资源级 ACL、审批审计、token 计量全部不受影响。
    """
    if header_user:
        ident = user_by_name(header_user)
        # v0.17.39（spec 3.5）：头值非空恒覆盖本地表（IdP 权威源）；配置了
        # 部门头时空头值同样以空生效（不回退本地表，fail-closed：空部门不
        # 命中任何部门白名单），避免「IdP 已清空部门、本地旧值续命」的授权滞后
        if ident is not None and (header_department
                                  or config.AUTH_IDENTITY_DEPARTMENT_HEADER):
            ident["department"] = header_department.strip()[:64]
        return ident
    if bearer_token:
        return resolve_credential(bearer_token)
    return None


def logout(token: str) -> bool:
    """注销：删除登录令牌（对 pak- Key 无效，Key 请用吊销/轮换）。"""
    if not token or not token.startswith("pat-"):
        return False
    with _lock:
        conn = _connect()
        try:
            _ensure_schema(conn)
            cur = conn.execute("DELETE FROM auth_tokens WHERE token_hash = ?",
                               (_hash(token),))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def revoke_user(username: str) -> bool:
    """吊销用户（保留记录，中间件立即拒绝其 Key；同时清除其登录令牌）。"""
    with _lock:
        conn = _connect()
        try:
            _ensure_schema(conn)
            cur = conn.execute(
                "UPDATE api_users SET revoked = 1 WHERE username = ? AND revoked = 0",
                (username,))
            conn.execute("DELETE FROM auth_tokens WHERE username = ?", (username,))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()


def list_users() -> list[dict]:
    with _lock:
        conn = _connect()
        conn.row_factory = sqlite3.Row
        try:
            _ensure_schema(conn)
            rows = conn.execute(
                "SELECT username, role, department, created, revoked, expires_at,"
                " (password_hash IS NOT NULL) AS has_password"
                " FROM api_users ORDER BY created").fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def resolve_key(key: str) -> dict | None:
    """Bearer Key → 身份 {username, role}；无效/已吊销/已过期返回 None。"""
    if not key or not key.startswith("pak-"):
        return None
    with _lock:
        conn = _connect()
        conn.row_factory = sqlite3.Row
        try:
            _ensure_schema(conn)
            row = conn.execute(
                "SELECT username, role, department FROM api_users"
                " WHERE key_hash = ? AND revoked = 0"
                " AND (expires_at IS NULL OR expires_at > ?)",
                (_hash(key), time.time())).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def bootstrap_admin() -> None:
    """认证模式下用户表为空时，按 AUTH_BOOTSTRAP_ADMIN 创建首个 admin 并打印一次性 Key。"""
    if not enabled() or not config.AUTH_BOOTSTRAP_ADMIN:
        return
    with _lock:
        conn = _connect()
        try:
            _ensure_schema(conn)
            n = conn.execute("SELECT COUNT(*) FROM api_users").fetchone()[0]
        finally:
            conn.close()
    if n > 0:
        return
    key = add_user(config.AUTH_BOOTSTRAP_ADMIN, role="admin")
    if key:
        # 方案 B（2026-11-03 裁决）：一次性引导凭据直写 stdout（部署终端可见），
        # 禁止进入 logging/日志采集通道——规范 §1.4/§2.6 的明文例外，仅限此处。
        print(f"[auth] 已创建引导管理员「{config.AUTH_BOOTSTRAP_ADMIN}」，"
              f"一次性 API Key（请立即保存，不再显示）: {key}", flush=True)
