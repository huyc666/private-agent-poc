"""auth.schema: 连接、建表与密码散列基础（v0.69 自 server/auth.py 拆出）。"""
import hashlib
import secrets
import sqlite3
import threading
from pathlib import Path

from .. import config, db

ROLES = ("user", "approver", "admin")

_lock = threading.Lock()
_users_lock = threading.Lock()

_PBKDF2_ITERATIONS = 200_000
MIN_PASSWORD_LEN = 8


def _db_path() -> Path:
    path = Path(config.STATE_DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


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
    with _lock:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS api_users (
                username TEXT PRIMARY KEY,
                key_hash TEXT NOT NULL,
                role TEXT NOT NULL,
                created REAL NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0
            )""")
        cols = {r[1] for r in conn.execute("PRAGMA table_info(api_users)")}
        if "expires_at" not in cols:
            conn.execute("ALTER TABLE api_users ADD COLUMN expires_at REAL")
        if "password_hash" not in cols:
            conn.execute("ALTER TABLE api_users ADD COLUMN password_hash TEXT")
        if "department" not in cols:
            conn.execute(
                "ALTER TABLE api_users ADD COLUMN department TEXT NOT NULL DEFAULT ''")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS auth_tokens (
                token_hash TEXT PRIMARY KEY,
                username TEXT NOT NULL,
                created REAL NOT NULL,
                expires_at REAL NOT NULL
            )""")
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
