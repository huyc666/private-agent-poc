"""auth.login: 登录失败限流与本地/目录登录编排（v0.69）。"""
import logging
import sqlite3
import threading
import time

from .. import config, db
from . import directory, schema, tokens, users

logger = logging.getLogger(__name__)

LOGIN_MAX_FAILS = 5
LOGIN_LOCK_SECONDS = 30
_LOGIN_FAILS_MAX = 10_000

_login_lock = threading.Lock()


def _prune_login_fails(conn, now: float) -> None:
    n_fails = conn.execute("SELECT COUNT(*) FROM login_fails").fetchone()[0]
    if n_fails >= _LOGIN_FAILS_MAX:
        conn.execute("DELETE FROM login_fails WHERE lock_until <= ?", (now,))
        if conn.execute("SELECT COUNT(*) FROM login_fails").fetchone()[0] \
                >= _LOGIN_FAILS_MAX:
            conn.execute("DELETE FROM login_fails")
        conn.commit()


def _record_failure(conn, key: str) -> None:
    now_ts = time.time()
    row = conn.execute(
        "SELECT fails, lock_until FROM login_fails WHERE username = ?",
        (key,)).fetchone()
    fails = (row[0] if row is not None else 0) + 1
    lock_until = row[1] if row is not None else 0.0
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


def _finish_success(conn, lookup_username: str, lookup_resolved: bool,
                    username: str, limit_key: str) -> dict | None:
    if lookup_resolved:
        row = conn.execute(
            "SELECT username, role, department FROM api_users"
            " WHERE lower(username) = lower(?) AND revoked = 0",
            (lookup_username,)).fetchone()
    else:
        row = conn.execute(
            "SELECT username, role, department FROM api_users"
            " WHERE username = ? AND revoked = 0",
            (lookup_username,)).fetchone()
    if row is None:
        _record_failure(conn, limit_key)
        return None
    conn.execute("DELETE FROM login_fails WHERE username IN (?, ?)",
                 (username, row["username"]))
    result = tokens._issue_token(conn, row["username"])
    result["identity"] = {
        "username": row["username"], "role": row["role"],
        "department": row["department"]}
    return result


def login(username: str, password: str) -> dict | None:
    """账号密码登录：验证通过签发 pat- 令牌，失败统一返回 None。"""
    username = (username or "").strip()
    if not username or not password:
        return None
    limit_key = username
    local_hash = None
    local_username = None
    may_try_directory = False

    conn = schema._connect()
    conn.row_factory = sqlite3.Row
    try:
        schema._ensure_schema(conn)
        with _login_lock:
            now = time.time()
            if db.is_postgres(conn):
                conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtext(%s))",
                    (f"login:{username}",))
            _prune_login_fails(conn, now)
            row = conn.execute(
                "SELECT username, role, password_hash, department FROM api_users"
                " WHERE username = ? AND revoked = 0", (username,)).fetchone()
            if row is None and config.LDAP_ENABLED:
                limit_key = username.casefold()
            row_fail = conn.execute(
                "SELECT fails, lock_until FROM login_fails WHERE username = ?",
                (limit_key,)).fetchone()
            lock_until = row_fail["lock_until"] if row_fail else 0.0
            if lock_until > now:
                logger.warning(f"[auth] 登录限流锁定中，拒绝: {limit_key}"
                               f"（{int(lock_until - now)}s 后解锁）")
                return None
            if row is not None and row["password_hash"]:
                local_hash = row["password_hash"]
                local_username = row["username"]
            may_try_directory = row is None or not row["password_hash"]
    finally:
        conn.close()

    if local_hash is not None and users._verify_password(password, local_hash):
        conn = schema._connect()
        conn.row_factory = sqlite3.Row
        try:
            schema._ensure_schema(conn)
            with _login_lock:
                return _finish_success(conn, local_username, False,
                                       username, limit_key)
        finally:
            conn.close()

    directory_ok = False
    resolved = username
    skip_failure = False
    if may_try_directory and config.LDAP_ENABLED:
        from .. import ldap_auth
        ident = ldap_auth.authenticate(username, password)
        if ident is not None:
            resolved = ident["username"]
            status = directory.sync_directory_user(
                resolved, ident["department"])
            directory_ok = status == "ok"
            if status == "revoked":
                logger.warning(f"[auth] 目录账号已在本平台吊销，拒绝登录: {resolved}")
            elif status == "local_only":
                skip_failure = True
                logger.warning(f"[auth] 同名本地账号存在且设了本地密码，"
                               f"拒绝目录登录: {resolved}")
            elif status == "no_user":
                logger.warning(f"[auth] 目录账号未建档且 LDAP_AUTO_PROVISION=false:"
                               f" {resolved}")

    conn = schema._connect()
    conn.row_factory = sqlite3.Row
    try:
        schema._ensure_schema(conn)
        with _login_lock:
            if directory_ok:
                return _finish_success(conn, resolved, True,
                                       username, limit_key)
            if not skip_failure:
                _record_failure(conn, limit_key)
            return None
    finally:
        conn.close()
