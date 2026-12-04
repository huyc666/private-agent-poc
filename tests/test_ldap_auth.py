"""PLAN 7.2 AD/LDAP 直连（spec：docs/specs/7.2-ldap-direct.md）。

全部用例用 ldap3 的 MOCK_SYNC 内存目录，不连真实 AD：
- 认证：正确口令 / 错误口令 / 空口令 / 不存在 / 重名 / 目录异常
- 注入：用户名中的通配符与括号被 RFC 4515 转义
- 登录整合：首次建档、二次同步部门、吊销不复活、限流同源
- 本地密码优先：本地已有密码的账号密码错误不得回落目录（防同名提权）
- 批量同步：dry-run 不落库、实跑建档、端点权限
"""
import sqlite3

import pytest
from ldap3 import NONE, Connection, MOCK_SYNC, Server

from server import auth, config, ldap_auth

BASE_DN = "DC=corp,DC=example,DC=com"
SVC_DN = f"CN=svc,{BASE_DN}"


def _user_dn(name: str) -> str:
    return f"CN={name},{BASE_DN}"


class _Directory:
    """MOCK_SYNC 目录：同一个 Server 实例共享 DIT，_open 每次新建连接。"""

    def __init__(self):
        self.server = Server("mock", get_info=NONE)
        # 用 add_entry 播种：它会把 str 编码成 bytes；直接写 server.dit 会让
        # ldap3 的 raw 解码抛 TypeError（string argument without an encoding）
        self.seed = Connection(self.server, client_strategy=MOCK_SYNC)
        self.seed.strategy.add_entry(SVC_DN, {"userPassword": ["svc-pass"],
                                              "objectClass": ["person"]})

    def add(self, name: str, password: str = "pw-123456", department: str = ""):
        attrs = {
            "sAMAccountName": [name],
            "userPassword": [password],
            "objectClass": ["person"],
        }
        if department:
            attrs["department"] = [department]
        self.seed.strategy.add_entry(_user_dn(name), attrs)

    def add_raw(self, dn: str, attrs: dict):
        self.seed.strategy.add_entry(dn, attrs)

    def set_department(self, name: str, department: str,
                       password: str = "pw-123456"):
        """改部门：先删条目再按新属性重建（直接改 dit 会破坏 bytes 编码）。"""
        dn = _user_dn(name)
        self.seed.strategy.remove_entry(dn)
        self.add(name, password, department)


@pytest.fixture
def directory(monkeypatch):
    """开启 LDAP 并把 ldap_auth._server 指向共享 DIT 的 mock Server。"""
    d = _Directory()
    monkeypatch.setattr(config, "LDAP_ENABLED", True)
    monkeypatch.setattr(config, "LDAP_SERVER_URL", "ldap://mock.local:389")
    monkeypatch.setattr(config, "LDAP_BASE_DN", BASE_DN)
    monkeypatch.setattr(config, "LDAP_BIND_DN", SVC_DN)
    monkeypatch.setattr(config, "LDAP_BIND_PASSWORD", "svc-pass")
    monkeypatch.setattr(config, "LDAP_USERNAME_ATTR", "sAMAccountName")
    monkeypatch.setattr(config, "LDAP_DEPARTMENT_ATTR", "department")
    monkeypatch.setattr(config, "LDAP_USER_FILTER", "")
    monkeypatch.setattr(config, "LDAP_SYNC_FILTER", "")
    monkeypatch.setattr(config, "LDAP_AUTO_PROVISION", True)
    monkeypatch.setattr(config, "LDAP_DEFAULT_ROLE", "user")
    monkeypatch.setattr(ldap_auth, "_server", lambda: d.server)

    def _open(user: str = "", password: str = ""):
        """与生产 _open 同语义，但走 MOCK_SYNC（同一 Server 共享 DIT）。"""
        conn = Connection(d.server, user=user or None,
                          password=password or None, client_strategy=MOCK_SYNC,
                          auto_bind=False)
        if not conn.bind():
            conn.unbind()
            return None
        return conn

    monkeypatch.setattr(ldap_auth, "_open", _open)
    return d


# ---------------------------------------------------------------- 配置闸门

def test_enabled_requires_url_and_base_dn(monkeypatch):
    monkeypatch.setattr(config, "LDAP_ENABLED", True)
    monkeypatch.setattr(config, "LDAP_SERVER_URL", "")
    monkeypatch.setattr(config, "LDAP_BASE_DN", BASE_DN)
    assert ldap_auth.enabled() is False
    monkeypatch.setattr(config, "LDAP_SERVER_URL", "ldap://host:389")
    monkeypatch.setattr(config, "LDAP_BASE_DN", "")
    assert ldap_auth.enabled() is False
    monkeypatch.setattr(config, "LDAP_BASE_DN", BASE_DN)
    assert ldap_auth.enabled() is True


def test_enabled_rejects_non_ldap_scheme(monkeypatch):
    monkeypatch.setattr(config, "LDAP_ENABLED", True)
    monkeypatch.setattr(config, "LDAP_BASE_DN", BASE_DN)
    for url in ("http://host", "file:///etc/passwd", "ldap://", "ldap:/host"):
        monkeypatch.setattr(config, "LDAP_SERVER_URL", url)
        assert ldap_auth.enabled() is False, url


def test_enabled_rejects_custom_filter_without_placeholder(monkeypatch):
    """自定义 filter 缺 {username} 会退化成匹配所有人 → 视为未启用（fail-closed）。"""
    monkeypatch.setattr(config, "LDAP_ENABLED", True)
    monkeypatch.setattr(config, "LDAP_SERVER_URL", "ldap://host:389")
    monkeypatch.setattr(config, "LDAP_BASE_DN", BASE_DN)
    monkeypatch.setattr(config, "LDAP_USER_FILTER", "(sAMAccountName=*)")
    assert ldap_auth.enabled() is False
    monkeypatch.setattr(config, "LDAP_USER_FILTER",
                        "(&(objectClass=person)(sAMAccountName={username}))")
    assert ldap_auth.enabled() is True


def test_filter_escaping_rfc4515(monkeypatch):
    monkeypatch.setattr(config, "LDAP_USERNAME_ATTR", "sAMAccountName")
    monkeypatch.setattr(config, "LDAP_USER_FILTER", "")
    assert ldap_auth.user_filter("a*b(c)\\d") == \
        "(sAMAccountName=a\\2ab\\28c\\29\\5cd)"
    monkeypatch.setattr(config, "LDAP_USER_FILTER",
                        "(&(objectClass=person)(uid={username}))")
    assert ldap_auth.user_filter("x(y)") == \
        "(&(objectClass=person)(uid=x\\28y\\29))"


def test_sync_filter_defaults_to_person(monkeypatch):
    monkeypatch.setattr(config, "LDAP_USERNAME_ATTR", "sAMAccountName")
    monkeypatch.setattr(config, "LDAP_SYNC_FILTER", "")
    assert ldap_auth.sync_filter() == \
        "(&(objectClass=person)(sAMAccountName=*))"
    monkeypatch.setattr(config, "LDAP_SYNC_FILTER", "(objectClass=user)")
    assert ldap_auth.sync_filter() == "(objectClass=user)"


# ---------------------------------------------------------------- 认证

def test_authenticate_success_returns_department(directory):
    directory.add("alice", "pw-alice", "财务部")
    ident = ldap_auth.authenticate("alice", "pw-alice")
    assert ident == {"username": "alice", "department": "财务部"}


def test_authenticate_wrong_and_empty_password(directory):
    directory.add("alice", "pw-alice", "财务部")
    assert ldap_auth.authenticate("alice", "wrong") is None
    # 空口令在 simple bind 中等价匿名 → 必须在连目录前拒绝
    assert ldap_auth.authenticate("alice", "") is None


def test_authenticate_unknown_user(directory):
    assert ldap_auth.authenticate("ghost", "whatever") is None


def test_authenticate_duplicate_entries_rejected(directory):
    directory.add("alice", "pw-alice", "财务部")
    directory.add_raw(f"CN=alice2,OU=other,{BASE_DN}", {
        "sAMAccountName": ["alice"], "userPassword": ["pw-alice"],
        "objectClass": ["person"]})
    # 重名 → 命中 2 条 → 拒绝，不猜测
    assert ldap_auth.authenticate("alice", "pw-alice") is None


def test_authenticate_wildcard_username_does_not_match(directory):
    directory.add("alice", "pw-alice")
    # 未转义时 * 会匹配所有条目；转义后是字面量，不存在该用户
    assert ldap_auth.authenticate("*", "pw-alice") is None


def test_authenticate_disabled_makes_no_connection(monkeypatch):
    monkeypatch.setattr(config, "LDAP_ENABLED", False)
    calls = []
    monkeypatch.setattr(ldap_auth, "_open",
                        lambda *a, **k: calls.append(1) or None)
    assert ldap_auth.authenticate("alice", "pw") is None
    assert calls == []


def test_authenticate_directory_exception_returns_none(directory, monkeypatch):
    def _boom(*_a, **_k):
        raise RuntimeError("directory down")

    monkeypatch.setattr(ldap_auth, "_open", _boom)
    assert ldap_auth.authenticate("alice", "pw") is None


def test_authenticate_service_bind_failure_returns_none(directory, monkeypatch):
    monkeypatch.setattr(config, "LDAP_BIND_PASSWORD", "wrong-service-pass")
    directory.add("alice", "pw-alice")
    assert ldap_auth.authenticate("alice", "pw-alice") is None


# ---------------------------------------------------------------- 登录整合

def test_login_directory_first_time_provisions(directory):
    directory.add("alice", "pw-alice", "财务部")
    result = auth.login("alice", "pw-alice")
    assert result and result["token"].startswith("pat-")
    assert result["identity"] == {"username": "alice", "role": "user",
                                  "department": "财务部"}
    assert auth.resolve_token(result["token"])["username"] == "alice"
    row = auth.user_by_name("alice")
    assert row["role"] == "user" and row["department"] == "财务部"
    # 自动建档的账号不持有任何可用 API Key
    conn = sqlite3.connect(config.STATE_DB)
    key_hash = conn.execute(
        "SELECT key_hash FROM api_users WHERE username='alice'").fetchone()[0]
    conn.close()
    assert auth.resolve_key("pak-00000000000000000000000000000000") is None
    assert key_hash and len(key_hash) == 64


def test_login_directory_second_time_syncs_department(directory):
    directory.add("alice", "pw-alice", "财务部")
    assert auth.login("alice", "pw-alice") is not None
    directory.set_department("alice", "行政部", "pw-alice")
    assert auth.login("alice", "pw-alice") is not None
    assert auth.user_by_name("alice")["department"] == "行政部"


def test_login_directory_does_not_change_local_role(directory):
    auth.add_user("alice", role="approver", department="采购部")
    directory.add("alice", "pw-alice", "采购部")
    result = auth.login("alice", "pw-alice")
    assert result is not None
    assert result["identity"]["role"] == "approver"


def test_login_local_password_does_not_fall_back_to_directory(directory):
    """本地已有密码 → 密码错误只算本地失败，不得用同名 AD 口令登录（防提权）。"""
    auth.add_user("admin", role="admin")
    auth.set_password("admin", "local-pass-1")
    directory.add("admin", "ad-pass-1")
    assert auth.login("admin", "ad-pass-1") is None
    assert auth.login("admin", "local-pass-1") is not None


def test_login_local_password_case_variant_does_not_escalate(directory):
    """大小写变体也不能绕开本地通道：Alice 不应拿到 alice（admin）的令牌。"""
    auth.add_user("alice", role="admin")
    auth.set_password("alice", "local-pass-1")
    directory.add("Alice", "ad-pass-1")
    assert auth.login("Alice", "ad-pass-1") is None
    assert auth.login("alice", "ad-pass-1") is None
    # 本地口令仍可正常登录，且账号没有被目录拼写复制成第二份
    assert auth.login("alice", "local-pass-1") is not None
    conn = sqlite3.connect(config.STATE_DB)
    names = [r[0] for r in conn.execute("SELECT username FROM api_users")]
    conn.close()
    assert names == ["alice"]


def test_login_case_variant_failures_share_lockout(directory):
    """未建档目录账号换大小写不能重置失败计数。"""
    directory.add("alice", "pw-alice")
    for i in range(auth.LOGIN_MAX_FAILS):
        name = "alice" if i % 2 == 0 else "Alice"
        assert auth.login(name, "wrong") is None
    assert auth.login("ALICE", "pw-alice") is None


def test_login_case_variants_share_one_provisioned_account(directory):
    """目录账号大小写不敏感：换大小写登录不应建出第二份本地账号。"""
    directory.add("Alice", "pw-alice", "财务部")
    first = auth.login("alice", "pw-alice")
    second = auth.login("ALICE", "pw-alice")
    assert first and second
    assert first["identity"]["username"] == "Alice"
    assert second["identity"]["username"] == "Alice"
    conn = sqlite3.connect(config.STATE_DB)
    names = [r[0] for r in conn.execute("SELECT username FROM api_users")]
    conn.close()
    assert names == ["Alice"]


def test_login_revoked_directory_user_not_resurrected(directory):
    directory.add("alice", "pw-alice", "财务部")
    auth.add_user("alice")
    auth.revoke_user("alice")
    assert auth.login("alice", "pw-alice") is None
    assert auth.user_by_name("alice") is None


def test_login_directory_failures_share_lockout(directory):
    directory.add("alice", "pw-alice", "财务部")
    for _ in range(auth.LOGIN_MAX_FAILS):
        assert auth.login("alice", "wrong") is None
    # 锁定后正确目录口令同样被拒
    assert auth.login("alice", "pw-alice") is None
    conn = sqlite3.connect(config.STATE_DB)
    row = conn.execute(
        "SELECT fails, lock_until FROM login_fails WHERE username='alice'"
    ).fetchone()
    conn.close()
    assert row is not None and row[1] > 0


def test_login_directory_auto_provision_off(directory, monkeypatch):
    monkeypatch.setattr(config, "LDAP_AUTO_PROVISION", False)
    directory.add("alice", "pw-alice", "财务部")
    assert auth.login("alice", "pw-alice") is None
    assert auth.user_by_name("alice") is None


def test_login_directory_default_role_configurable(directory, monkeypatch):
    monkeypatch.setattr(config, "LDAP_DEFAULT_ROLE", "approver")
    directory.add("alice", "pw-alice")
    result = auth.login("alice", "pw-alice")
    assert result["identity"]["role"] == "approver"


def test_login_directory_empty_department_keeps_local(directory):
    auth.add_user("alice", department="采购部")
    directory.add("alice", "pw-alice")  # 目录无 department 属性
    assert auth.login("alice", "pw-alice") is not None
    assert auth.user_by_name("alice")["department"] == "采购部"


# ---------------------------------------------------------------- 批量同步

def test_sync_users_dry_run_does_not_write(directory):
    directory.add("alice", department="财务部")
    directory.add("bob", department="行政部")
    result = auth.sync_directory_users(dry_run=True)
    assert result["found"] == 2 and result["created"] == 2
    assert {u["action"] for u in result["users"]} == {"created"}
    assert auth.user_by_name("alice") is None


def test_sync_users_apply_creates_and_updates(directory):
    auth.add_user("bob", department="旧部门")
    directory.add("alice", department="财务部")
    directory.add("bob", department="行政部")
    result = auth.sync_directory_users(dry_run=False)
    assert result["created"] == 1 and result["updated"] == 1
    assert auth.user_by_name("alice")["department"] == "财务部"
    assert auth.user_by_name("bob")["department"] == "行政部"


def test_sync_users_skips_revoked(directory):
    auth.add_user("bob")
    auth.revoke_user("bob")
    directory.add("bob", department="行政部")
    result = auth.sync_directory_users(dry_run=False)
    assert result["skipped"] == 1
    assert auth.user_by_name("bob") is None


def test_sync_users_matches_case_insensitive_existing(directory):
    """批量同步按大小写不敏感匹配已有账号，不重复建档。"""
    auth.add_user("alice", department="采购部")
    directory.add("Alice", department="财务部")
    result = auth.sync_directory_users(dry_run=False)
    assert result["created"] == 0
    conn = sqlite3.connect(config.STATE_DB)
    names = [r[0] for r in conn.execute("SELECT username FROM api_users")]
    conn.close()
    assert names == ["alice"]
    assert auth.user_by_name("alice")["department"] == "财务部"


def test_sync_users_requires_enabled(monkeypatch):
    monkeypatch.setattr(config, "LDAP_ENABLED", False)
    assert auth.sync_directory_users(dry_run=True)["found"] == 0


def test_sync_users_skips_local_password_account(directory):
    """本地设了密码的账号批量同步不改部门（与登录口径一致）。"""
    auth.add_user("alice", role="admin", department="采购部")
    auth.set_password("alice", "local-pass-1")
    directory.add("alice", department="财务部")
    result = auth.sync_directory_users(dry_run=False)
    assert result["skipped"] == 1 and result["updated"] == 0
    assert auth.user_by_name("alice")["department"] == "采购部"


# ---------------------------------------------------------------- 端点

def test_admin_ldap_sync_requires_admin(client_factory):
    key = auth.add_user("alice", role="user")
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {key}"})
    assert c.post("/api/admin/ldap/sync", json={"dry_run": True}).status_code == 403
    assert c.post("/api/admin/ldap/sync", json={}).status_code == 403


def test_admin_ldap_sync_400_when_disabled(client_factory):
    key = auth.add_user("root", role="admin")
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {key}"})
    resp = c.post("/api/admin/ldap/sync", json={"dry_run": True})
    assert resp.status_code == 400
    assert "LDAP" in resp.json()["error"]


def test_admin_ldap_sync_dry_run_and_apply(client_factory, directory):
    directory.add("alice", department="财务部")
    key = auth.add_user("root", role="admin")
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {key}"})
    resp = c.post("/api/admin/ldap/sync", json={"dry_run": True})
    assert resp.status_code == 200 and resp.json()["created"] == 1
    assert auth.user_by_name("alice") is None
    resp = c.post("/api/admin/ldap/sync", json={"dry_run": False})
    assert resp.status_code == 200 and resp.json()["created"] == 1
    assert auth.user_by_name("alice")["department"] == "财务部"


def test_health_exposes_ldap_enabled(client_factory, monkeypatch):
    key = auth.add_user("root", role="admin")
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {key}"})
    monkeypatch.setattr(config, "LDAP_ENABLED", True)
    assert c.get("/api/health").json()["ldap_enabled"] is True
    monkeypatch.setattr(config, "LDAP_ENABLED", False)
    assert c.get("/api/health").json()["ldap_enabled"] is False
