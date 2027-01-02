"""v0.69 auth 拆包边界、facade 兼容与登录锁收窄验收。"""
import ast
import importlib
import threading
import time
from pathlib import Path

import pytest
from server.auth import schema as auth_schema
from server.auth import users as auth_users


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"

EXPECTED_FILES = {
    "__init__.py", "schema.py", "users.py", "tokens.py",
    "directory.py", "identity.py", "login.py",
}
RANK = {
    "schema": 0, "users": 1, "tokens": 1, "directory": 1,
    "identity": 2, "login": 3,
}


def _module_imports(path, package):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            target = node.module or ""
            if node.level:
                parts = package.split(".")
                if node.level > 1:
                    parts = parts[:-(node.level - 1)]
                if node.module:
                    parts.extend(node.module.split("."))
                target = ".".join(parts)
            if node.module or node.level != 1:
                found.add(target)
            for alias in node.names:
                if alias.name != "*" and target:
                    found.add(f"{target}.{alias.name}")
    return found


def test_ac1_auth_package_layout():
    pkg = SERVER / "auth"
    assert pkg.is_dir(), "缺失包目录 server/auth/"
    names = {p.name for p in pkg.glob("*.py")}
    assert names >= EXPECTED_FILES, sorted(EXPECTED_FILES - names)
    assert not (SERVER / "auth.py").exists(), "旧 server/auth.py 应已移除"


def test_ac2_auth_package_imports_downward_acyclic():
    pkg = SERVER / "auth"
    files = {p.stem: p for p in pkg.glob("*.py") if p.name != "__init__.py"}
    for name, path in files.items():
        imports = _module_imports(path, "server.auth")
        assert "server.auth" not in imports, f"{path.name} 不得反向导入 facade"
        for target in imports:
            if target.startswith("server.auth."):
                sibling = target[len("server.auth."):].split(".")[0]
                if sibling in files:
                    assert RANK.get(sibling, -1) <= RANK[name], (
                        f"auth.{name} 不得导入更高层 auth.{sibling}")


def test_ac3_facade_exports_and_monkeypatch_propagates(monkeypatch):
    from server import auth

    legacy = (
        "ROLES", "_lock", "_allowed_proxy_nets", "_PBKDF2_ITERATIONS",
        "MIN_PASSWORD_LEN", "LOGIN_MAX_FAILS", "LOGIN_LOCK_SECONDS",
        "_LOGIN_FAILS_MAX", "enabled", "_db_path", "_connect",
        "_ensure_schema", "_hash", "generate_key", "add_user", "rotate_user",
        "_hash_password", "_verify_password", "set_password", "set_department",
        "set_role", "department_map", "_issue_token", "sync_directory_user",
        "login", "sync_directory_users", "resolve_token", "resolve_credential",
        "user_by_name", "current_role", "current_department",
        "proxy_ip_allowed", "resolve_identity", "logout", "revoke_user",
        "list_users", "resolve_key", "bootstrap_admin",
    )
    for name in legacy:
        assert hasattr(auth, name), name

    directory = importlib.import_module("server.auth.directory")
    identity = importlib.import_module("server.auth.identity")
    login = importlib.import_module("server.auth.login")
    schema = importlib.import_module("server.auth.schema")
    tokens = importlib.import_module("server.auth.tokens")
    users = importlib.import_module("server.auth.users")

    seams = {
        "_connect": schema, "_ensure_schema": schema,
        "_verify_password": users, "_hash_password": users,
        "_LOGIN_FAILS_MAX": login, "_login_lock": login,
        "_users_lock": schema, "_allowed_proxy_nets": identity,
        "sync_directory_user": directory, "_issue_token": tokens,
    }
    for name, owner in seams.items():
        marker = object()
        monkeypatch.setattr(owner, name, marker)
        assert getattr(owner, name) is marker, name
        assert getattr(auth, name) is marker, name


def test_ac4_reload_refreshes_proxy_allowlist(monkeypatch):
    from server import auth, config
    from server.auth import identity

    original = list(auth._allowed_proxy_nets)
    try:
        monkeypatch.setattr(config, "AUTH_PROXY_ALLOWED_IPS", "10.0.0.0/8")
        importlib.reload(auth)
        assert len(auth._allowed_proxy_nets) == 1
        assert auth.proxy_ip_allowed("10.1.2.3") is True
    finally:
        identity._allowed_proxy_nets = original


def test_ac5_connect_and_pbkdf2_run_outside_locks(make_user, monkeypatch):
    from server import auth

    make_user("alice")
    assert auth.set_password("alice", "password123")
    observed = []
    real_connect = auth._connect
    real_verify = auth._verify_password

    def checking_connect():
        observed.append((
            "connect", auth._lock.locked(), auth._login_lock.locked(),
            auth._users_lock.locked(),
        ))
        return real_connect()

    def checking_verify(password, stored):
        observed.append((
            "verify", auth._lock.locked(), auth._login_lock.locked(),
            auth._users_lock.locked(),
        ))
        return real_verify(password, stored)

    monkeypatch.setattr(auth_schema, "_connect", checking_connect)
    monkeypatch.setattr(auth_users, "_verify_password", checking_verify)
    assert auth.login("alice", "password123") is not None

    assert any(kind == "connect" for kind, *_ in observed)
    assert any(kind == "verify" for kind, *_ in observed)
    for kind, schema_locked, login_locked, users_locked in observed:
        assert not schema_locked and not login_locked and not users_locked, kind


def _run_threads(workers):
    results = {}

    def wrap(name, fn):
        try:
            results[name] = fn()
        except Exception as exc:  # pragma: no cover - 失败时给出明确断言
            results[name] = exc

    threads = [threading.Thread(target=wrap, args=(name, fn))
               for name, fn in workers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert all(not thread.is_alive() for thread in threads)
    return results


def test_ac6_concurrent_logins_do_not_serialize_pbkdf2(make_user, monkeypatch):
    from server import auth

    for name in ("alice", "bob"):
        make_user(name)
        assert auth.set_password(name, "password123")
    barrier = threading.Barrier(2, timeout=3)
    real_verify = auth._verify_password

    def synced_verify(password, stored):
        barrier.wait()
        return real_verify(password, stored)

    monkeypatch.setattr(auth_users, "_verify_password", synced_verify)
    results = _run_threads([
        ("alice", lambda: auth.login("alice", "password123")),
        ("bob", lambda: auth.login("bob", "password123")),
    ])
    for name in ("alice", "bob"):
        assert isinstance(results[name], dict), (name, results[name])
        assert results[name]["token"].startswith("pat-")


def test_ac7_concurrent_failures_keep_lockout(make_user, monkeypatch):
    from server import auth

    make_user("alice")
    assert auth.set_password("alice", "password123")
    count = auth.LOGIN_MAX_FAILS
    barrier = threading.Barrier(count, timeout=5)
    real_verify = auth._verify_password

    def synced_verify(password, stored):
        barrier.wait()
        return real_verify(password, stored)

    monkeypatch.setattr(auth_users, "_verify_password", synced_verify)
    results = _run_threads([
        (f"t{i}", lambda: auth.login("alice", "wrong-password"))
        for i in range(count)
    ])
    assert all(result is None for result in results.values())

    monkeypatch.setattr(auth_users, "_verify_password", real_verify)
    assert auth.login("alice", "password123") is None
    import sqlite3
    from server import config
    conn = sqlite3.connect(config.STATE_DB)
    row = conn.execute(
        "SELECT fails, lock_until FROM login_fails WHERE username='alice'"
    ).fetchone()
    conn.close()
    assert row is not None and row[1] > time.time()
