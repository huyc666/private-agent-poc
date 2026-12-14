"""auth.users: 用户生命周期、角色/部门与密码管理（v0.69）。"""
import hashlib
import hmac
import secrets
import sqlite3
import time

from .. import config
from . import schema


def _hash_password(password: str, salt: bytes | None = None,
                   iterations: int = schema._PBKDF2_ITERATIONS) -> str:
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


def add_user(username: str, role: str = "user", days: int = 0,
             department: str = "") -> str | None:
    """创建用户并返回一次性明文 Key；用户名已存在或非法返回 None。"""
    username = username.strip()
    department = (department or "").strip()[:64]
    if not username or len(username) > 64 or role not in schema.ROLES:
        return None
    if username.lower() == "anonymous":
        return None
    if config.scope_clean(username) == "shared":
        return None
    key = schema.generate_key()
    expires = time.time() + days * 86400 if days > 0 else None
    conn = schema._connect()
    try:
        schema._ensure_schema(conn)
        with schema._users_lock:
            cur = conn.execute(
                "INSERT OR IGNORE INTO api_users (username, key_hash, role, created,"
                " expires_at, department) VALUES (?,?,?,?,?,?)",
                (username, schema._hash(key), role, time.time(), expires, department))
            conn.commit()
            return key if cur.rowcount > 0 else None
    finally:
        conn.close()


def rotate_user(username: str, days: int = 0) -> str | None:
    """轮换 Key：旧 Key 立即失效，并清除吊销状态、重设有效期。"""
    username = username.strip()
    key = schema.generate_key()
    expires = time.time() + days * 86400 if days > 0 else None
    conn = schema._connect()
    try:
        schema._ensure_schema(conn)
        with schema._users_lock:
            cur = conn.execute(
                "UPDATE api_users SET key_hash = ?, revoked = 0, expires_at = ?"
                " WHERE username = ?",
                (schema._hash(key), expires, username))
            conn.commit()
            return key if cur.rowcount > 0 else None
    finally:
        conn.close()


def set_password(username: str, password: str) -> bool:
    """设置/重置密码（只存 PBKDF2 散列）；改密即清空全部 pat- 令牌。"""
    if len(password or "") < schema.MIN_PASSWORD_LEN:
        return False
    password_hash = _hash_password(password)
    conn = schema._connect()
    try:
        schema._ensure_schema(conn)
        with schema._users_lock:
            username = username.strip()
            cur = conn.execute(
                "UPDATE api_users SET password_hash = ? WHERE username = ?",
                (password_hash, username))
            if cur.rowcount > 0:
                conn.execute("DELETE FROM auth_tokens WHERE username = ?",
                             (username,))
            conn.commit()
            return cur.rowcount > 0
    finally:
        conn.close()


def set_department(username: str, department: str) -> bool:
    conn = schema._connect()
    try:
        schema._ensure_schema(conn)
        with schema._users_lock:
            cur = conn.execute(
                "UPDATE api_users SET department = ?"
                " WHERE username = ? AND revoked = 0",
                ((department or "").strip()[:64], username.strip()))
            conn.commit()
            return cur.rowcount > 0
    finally:
        conn.close()


def set_role(username: str, role: str) -> bool:
    if role not in schema.ROLES:
        return False
    conn = schema._connect()
    try:
        schema._ensure_schema(conn)
        with schema._users_lock:
            cur = conn.execute(
                "UPDATE api_users SET role = ? WHERE username = ? AND revoked = 0",
                (role, username.strip()))
            conn.commit()
            return cur.rowcount > 0
    finally:
        conn.close()


def department_map() -> dict:
    conn = schema._connect()
    conn.row_factory = sqlite3.Row
    try:
        schema._ensure_schema(conn)
        rows = conn.execute(
            "SELECT username, department FROM api_users").fetchall()
        return {r["username"]: r["department"] for r in rows}
    finally:
        conn.close()


def user_by_name(username: str) -> dict | None:
    username = (username or "").strip()
    if not username:
        return None
    conn = schema._connect()
    conn.row_factory = sqlite3.Row
    try:
        schema._ensure_schema(conn)
        row = conn.execute(
            "SELECT username, role, department, expires_at FROM api_users"
            " WHERE username = ? AND revoked = 0", (username,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def revoke_user(username: str) -> bool:
    conn = schema._connect()
    try:
        schema._ensure_schema(conn)
        with schema._users_lock:
            cur = conn.execute(
                "UPDATE api_users SET revoked = 1 WHERE username = ? AND revoked = 0",
                (username,))
            conn.execute("DELETE FROM auth_tokens WHERE username = ?", (username,))
            conn.commit()
            return cur.rowcount > 0
    finally:
        conn.close()


def list_users() -> list[dict]:
    conn = schema._connect()
    conn.row_factory = sqlite3.Row
    try:
        schema._ensure_schema(conn)
        rows = conn.execute(
            "SELECT username, role, department, created, revoked, expires_at,"
            " (password_hash IS NOT NULL) AS has_password"
            " FROM api_users ORDER BY created").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def bootstrap_admin() -> None:
    """认证模式下用户表为空时创建首个 admin 并打印一次性 Key。"""
    if not config.AUTH_ENABLED or not config.AUTH_BOOTSTRAP_ADMIN:
        return
    conn = schema._connect()
    try:
        schema._ensure_schema(conn)
        n = conn.execute("SELECT COUNT(*) FROM api_users").fetchone()[0]
    finally:
        conn.close()
    if n > 0:
        return
    key = add_user(config.AUTH_BOOTSTRAP_ADMIN, role="admin")
    if key:
        print(f"[auth] 已创建引导管理员「{config.AUTH_BOOTSTRAP_ADMIN}」，"
              f"一次性 API Key（请立即保存，不再显示）: {key}", flush=True)
