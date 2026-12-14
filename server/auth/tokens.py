"""auth.tokens: pat- 登录令牌与 pak- API Key 的签发/解析/注销（v0.69）。"""
import secrets
import sqlite3
import time

from .. import config
from . import schema


def _issue_token(conn, username: str) -> dict:
    """为已校验身份的账号签发 pat- 令牌。"""
    token = "pat-" + secrets.token_hex(16)
    now = time.time()
    expires = now + config.AUTH_TOKEN_TTL_HOURS * 3600
    conn.execute("DELETE FROM auth_tokens WHERE expires_at <= ?", (now,))
    conn.execute(
        "INSERT INTO auth_tokens (token_hash, username, created, expires_at)"
        " VALUES (?,?,?,?)", (schema._hash(token), username, now, expires))
    conn.commit()
    return {"token": token, "expires_at": expires}


def resolve_token(token: str) -> dict | None:
    if not token or not token.startswith("pat-"):
        return None
    conn = schema._connect()
    conn.row_factory = sqlite3.Row
    try:
        schema._ensure_schema(conn)
        now = time.time()
        row = conn.execute(
            "SELECT u.username, u.role, u.department FROM auth_tokens t"
            " JOIN api_users u ON u.username = t.username"
            " WHERE t.token_hash = ? AND t.expires_at > ? AND u.revoked = 0",
            (schema._hash(token), now)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def resolve_credential(token: str) -> dict | None:
    if token.startswith("pat-"):
        return resolve_token(token)
    return resolve_key(token)


def resolve_key(key: str) -> dict | None:
    if not key or not key.startswith("pak-"):
        return None
    conn = schema._connect()
    conn.row_factory = sqlite3.Row
    try:
        schema._ensure_schema(conn)
        row = conn.execute(
            "SELECT username, role, department FROM api_users"
            " WHERE key_hash = ? AND revoked = 0"
            " AND (expires_at IS NULL OR expires_at > ?)",
            (schema._hash(key), time.time())).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def logout(token: str) -> bool:
    if not token or not token.startswith("pat-"):
        return False
    conn = schema._connect()
    try:
        schema._ensure_schema(conn)
        cur = conn.execute("DELETE FROM auth_tokens WHERE token_hash = ?",
                           (schema._hash(token),))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
