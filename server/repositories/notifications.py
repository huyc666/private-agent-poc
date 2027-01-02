"""session_notifications 表的 SQL（纯函数，首参 conn，不做事务控制）。"""
from __future__ import annotations

from server import db


def insert(conn, *, session_id: str, owner_id: str, admin_id: str,
           action: str, created_at: float) -> int:
    cur = conn.execute(
        "INSERT INTO session_notifications "
        "(session_id, owner_id, admin_id, action, created_at) "
        "VALUES (?, ?, ?, ?, ?) RETURNING id",
        (session_id, owner_id, admin_id, action, created_at))
    row = cur.fetchone()
    return int(row[0])


def mark_task_read(conn, *, like: str, owner_id: str, now: float) -> int:
    cur = conn.execute(
        "UPDATE session_notifications SET read_at = ? "
        "WHERE owner_id = ? AND read_at IS NULL AND action LIKE ?",
        (now, owner_id, like))
    return int(cur.rowcount or 0)


def list_unread(conn, *, session_id: str, owner_id: str) -> list[dict]:
    cur = conn.execute(
        "SELECT id, session_id, owner_id, admin_id, action, "
        "created_at, read_at FROM session_notifications "
        "WHERE session_id = ? AND owner_id = ? AND read_at IS NULL "
        "ORDER BY created_at DESC",
        (session_id, owner_id))
    return db.fetch_dicts(cur)


def mark_read(conn, *, notification_id: int, owner_id: str,
              now: float) -> bool:
    cur = conn.execute(
        "UPDATE session_notifications SET read_at = ? "
        "WHERE id = ? AND owner_id = ?",
        (now, notification_id, owner_id))
    return cur.rowcount > 0
