"""共享知识库成员表访问层（v0.86 / PLAN 18.2）。

STATE_DB 新表 `kb_members`：主键 `(kb, username)`，行只增不删；
移除 = `status='removed'`（显式否决，覆盖包 RBAC），重新加入 = 同事务改回 active。
本模块是唯一成员表访问层：事务内原语（`activate`/`deactivate`/
`transfer_ownership`/`close_pending_for`）由调用方传入已开事务的连接，
本模块不取 `approval._lock`；只读查询自开短连接。
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time

from . import db

logger = logging.getLogger("server.kb_members")

KB_MEMBER_ROLES = ("owner", "editor", "viewer")
GRANTABLE_ROLES = ("viewer", "editor")
STATUS_ACTIVE = "active"
STATUS_REMOVED = "removed"
STATUSES = (STATUS_ACTIVE, STATUS_REMOVED)

_DDL = (
    "CREATE TABLE IF NOT EXISTS kb_members ("
    " kb TEXT NOT NULL,"
    " username TEXT NOT NULL,"
    " role TEXT NOT NULL DEFAULT 'viewer',"
    " status TEXT NOT NULL DEFAULT 'active',"
    " invited_by TEXT NOT NULL DEFAULT '',"
    " created DOUBLE PRECISION NOT NULL,"
    " updated DOUBLE PRECISION NOT NULL,"
    " PRIMARY KEY (kb, username))"
)

_schema_lock = threading.Lock()


def _ensure_schema(conn) -> None:
    """幂等建表；PG 走 db.PG_DDL，连接上直接返回。"""
    if db.is_postgres(conn):
        return
    conn.execute(_DDL)


def _connect():
    return db.connect("state")


def _row_to_dict(row):
    if row is None:
        return None
    return dict(row)


def _fetch_one(conn, sql: str, params: tuple = ()):
    conn.row_factory = sqlite3.Row
    return _row_to_dict(db.execute(conn, sql, params).fetchone())


def _fetch_all(conn, sql: str, params: tuple = ()) -> list[dict]:
    conn.row_factory = sqlite3.Row
    return [dict(r) for r in db.execute(conn, sql, params).fetchall()]


def membership_state(kb: str, username: str) -> str | None:
    """返回 `active` / `removed` / None（无行）。"""
    if not kb or not username:
        return None
    conn = None
    try:
        conn = _connect()
        _ensure_schema(conn)
        row = _fetch_one(
            conn,
            "SELECT status FROM kb_members WHERE kb = ? AND username = ?",
            (kb, username))
        return row["status"] if row else None
    finally:
        if conn is not None:
            conn.close()


def get_member(kb: str, username: str) -> dict | None:
    if not kb or not username:
        return None
    conn = None
    try:
        conn = _connect()
        _ensure_schema(conn)
        return _fetch_one(
            conn,
            "SELECT kb, username, role, status, invited_by, created, updated"
            " FROM kb_members WHERE kb = ? AND username = ?",
            (kb, username))
    finally:
        if conn is not None:
            conn.close()


def list_members(kb: str) -> list[dict]:
    """该库全部 active 成员（按 username 升序）。"""
    if not kb:
        return []
    conn = None
    try:
        conn = _connect()
        _ensure_schema(conn)
        return _fetch_all(
            conn,
            "SELECT kb, username, role, status, invited_by, created, updated"
            " FROM kb_members WHERE kb = ? AND status = ?"
            " ORDER BY username ASC",
            (kb, STATUS_ACTIVE))
    finally:
        if conn is not None:
            conn.close()


def is_active_owner(kb: str, username: str) -> bool:
    row = get_member(kb, username)
    return bool(row and row["role"] == "owner"
                and row["status"] == STATUS_ACTIVE)


def list_owner_kbs(username: str) -> list[str]:
    """该用户担任 active owner 的库名列表。"""
    if not username:
        return []
    conn = None
    try:
        conn = _connect()
        _ensure_schema(conn)
        rows = _fetch_all(
            conn,
            "SELECT kb FROM kb_members WHERE username = ? AND role = 'owner'"
            " AND status = ? ORDER BY kb ASC",
            (username, STATUS_ACTIVE))
        return [r["kb"] for r in rows]
    finally:
        if conn is not None:
            conn.close()


def has_members(kb: str) -> bool:
    """该库是否存在任何成员行（含 removed）——成员管理是否启用（v0.90 / PLAN 19.2）。"""
    if not kb:
        return False
    conn = None
    try:
        conn = _connect()
        _ensure_schema(conn)
        row = _fetch_one(
            conn, "SELECT 1 AS x FROM kb_members WHERE kb = ? LIMIT 1", (kb,))
        return row is not None
    finally:
        if conn is not None:
            conn.close()


def member_snapshot(kb: str, username: str) -> dict:
    """诊断快照：{"managed": bool, "state": "active"|"removed"|None, "role": str|None}。

    查询异常向上抛出，由调用方按 fail-closed 处理。"""
    managed = has_members(kb)
    row = get_member(kb, username) if (managed and username) else None
    return {
        "managed": managed,
        "state": row["status"] if row else None,
        "role": row["role"] if row else None,
    }


def register_owner(kb: str, username: str) -> None:
    """建库后登记 owner（自开事务；幂等 upsert）。"""
    if not kb or not username:
        raise ValueError("kb and username are required")
    now = time.time()
    with _schema_lock:
        conn = _connect()
        try:
            _ensure_schema(conn)
            db.execute(
                conn,
                "INSERT INTO kb_members (kb, username, role, status, invited_by,"
                " created, updated) VALUES (?, ?, 'owner', 'active', ?, ?, ?)"
                " ON CONFLICT (kb, username) DO UPDATE SET role='owner',"
                " status='active', invited_by=excluded.invited_by,"
                " updated=excluded.updated",
                (kb, username, username, now, now))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


# ------------------------------------------------------------- 事务内原语
# 以下函数接收调用方已开启事务的 conn，不自行提交/回滚/关闭，不取全局锁。

def activate(conn, kb: str, username: str, role: str, actor: str) -> bool:
    """激活成员（不存在则插入，removed 则改回 active，已 active 返回 False）。"""
    if (not kb or not username or role not in GRANTABLE_ROLES
            or role not in KB_MEMBER_ROLES):
        return False
    now = time.time()
    sql = "SELECT status FROM kb_members WHERE kb = ? AND username = ?"
    if db.is_postgres(conn):
        sql += " FOR UPDATE"
    row = _fetch_one(conn, sql, (kb, username))
    if row is not None:
        if row["status"] == STATUS_ACTIVE:
            return False
        cur = db.execute(
            conn,
            "UPDATE kb_members SET role = ?, status = ?, invited_by = ?,"
            " updated = ? WHERE kb = ? AND username = ? AND status = ?",
            (role, STATUS_ACTIVE, actor or "", now, kb, username,
             STATUS_REMOVED))
        return cur.rowcount == 1
    cur = db.execute(
        conn,
        "INSERT INTO kb_members (kb, username, role, status, invited_by,"
        " created, updated) VALUES (?, ?, ?, ?, ?, ?, ?)"
        " ON CONFLICT (kb, username) DO NOTHING",
        (kb, username, role, STATUS_ACTIVE, actor or "", now, now))
    return cur.rowcount == 1


def deactivate(conn, kb: str, username: str) -> bool:
    """移除成员（仅 active 且非 owner 生效）。"""
    if not kb or not username:
        return False
    now = time.time()
    cur = db.execute(
        conn,
        "UPDATE kb_members SET status = ?, updated = ?"
        " WHERE kb = ? AND username = ? AND status = ? AND role != 'owner'",
        (STATUS_REMOVED, now, kb, username, STATUS_ACTIVE))
    return cur.rowcount == 1


def transfer_ownership(conn, kb: str, from_user: str, to_user: str) -> bool:
    """负责人转让（同事务两步 UPDATE；任一 CAS 落败 raise RuntimeError）。"""
    if (not kb or not from_user or not to_user
            or from_user == to_user):
        return False
    now = time.time()
    sel = "SELECT role, status FROM kb_members WHERE kb = ? AND username = ?"
    if db.is_postgres(conn):
        sel += " FOR UPDATE"
    src = _fetch_one(conn, sel, (kb, from_user))
    dst = _fetch_one(conn, sel, (kb, to_user))
    if (not src or src["role"] != "owner"
            or src["status"] != STATUS_ACTIVE):
        return False
    if not dst or dst["status"] != STATUS_ACTIVE:
        return False
    cur = db.execute(
        conn,
        "UPDATE kb_members SET role = 'editor', updated = ?"
        " WHERE kb = ? AND username = ? AND role = 'owner' AND status = ?",
        (now, kb, from_user, STATUS_ACTIVE))
    if cur.rowcount != 1:
        raise RuntimeError("transfer_cas_failed")
    cur = db.execute(
        conn,
        "UPDATE kb_members SET role = 'owner', invited_by = ?, updated = ?"
        " WHERE kb = ? AND username = ? AND status = ?",
        (to_user, now, kb, to_user, STATUS_ACTIVE))
    if cur.rowcount != 1:
        raise RuntimeError("transfer_cas_failed")
    return True


def close_pending_for(conn, kb: str, username: str, now: float) -> list[str]:
    """系统关闭待决主体为 username 的本库 kb_* 审批，返回被关闭的 aid 列表。

    不提交事务（由调用方 commit）；调用方持有写锁/事务。
    """
    if not kb or not username:
        return []
    rows = _fetch_all(
        conn,
        "SELECT aid, tool, args FROM approvals WHERE status = 'pending'"
        " AND tool IN ('kb_join_request', 'kb_invite', 'kb_owner_transfer')",
        ())
    closed: list[str] = []
    for row in rows:
        try:
            import json
            args = json.loads(row.get("args") or "{}")
        except (ValueError, TypeError):
            continue
        if not isinstance(args, dict) or args.get("kb") != kb:
            continue
        tool = row.get("tool")
        if tool in ("kb_join_request", "kb_invite"):
            subject = args.get("username")
        else:
            subject = args.get("to")
        if subject != username:
            continue
        cur = db.execute(
            conn,
            "UPDATE approvals SET status = 'rejected', decided = ?,"
            " decided_by = 'system' WHERE aid = ? AND status = 'pending'",
            (now, row["aid"]))
        if cur.rowcount > 0:
            closed.append(row["aid"])
    return closed
