"""user_memories 表的 SQL（纯函数，首参 conn，不做事务控制）。"""
from __future__ import annotations

from server import db


def insert_memory(conn, *, user_id: str, content: str, category: str,
                  now: float, expires_at: float | None) -> int:
    cur = conn.execute(
        "INSERT INTO user_memories (user_id, content, category, created, "
        "updated, expires_at, enabled) VALUES (?, ?, ?, ?, ?, ?, 1) "
        "RETURNING id",
        (user_id, content, category, now, now, expires_at))
    row = cur.fetchone()
    return int(row[0])


def list_active(conn, user_id: str, now: float) -> list[dict]:
    cur = conn.execute(
        "SELECT id, content, category, updated FROM user_memories "
        "WHERE user_id = ? AND enabled = 1 "
        "AND (expires_at IS NULL OR expires_at > ?) "
        "ORDER BY updated DESC",
        (user_id, now))
    return db.fetch_dicts(cur)


def touch(conn, ids: list[int], now: float) -> int:
    if not ids:
        return 0
    placeholders = ",".join("?" * len(ids))
    cur = conn.execute(
        f"UPDATE user_memories SET updated = ? WHERE id IN ({placeholders})",
        (now, *ids))
    return int(cur.rowcount or 0)


def list_memories(conn, *, user_id: str | None = None,
                  enabled: int | None = None,
                  category: str | None = None) -> list[dict]:
    where_clauses = []
    params = []
    if user_id:
        where_clauses.append("user_id = ?")
        params.append(user_id)
    if enabled is not None:
        where_clauses.append("enabled = ?")
        params.append(enabled)
    if category:
        where_clauses.append("category = ?")
        params.append(category)
    where_sql = " AND ".join(where_clauses) if where_clauses else "1=1"
    cur = conn.execute(
        "SELECT id, user_id, content, category, created, updated, "
        "expires_at, enabled FROM user_memories "
        f"WHERE {where_sql} ORDER BY updated DESC",
        params)
    return db.fetch_dicts(cur)


def update_memory(conn, memory_id: int, user_id: str, updates: dict) -> bool:
    set_clause = ", ".join(f"{key} = ?" for key in updates)
    params = list(updates.values()) + [memory_id, user_id]
    cur = conn.execute(
        f"UPDATE user_memories SET {set_clause} "
        "WHERE id = ? AND user_id = ?",
        params)
    return cur.rowcount > 0


def delete_memory(conn, memory_id: int, user_id: str) -> bool:
    cur = conn.execute(
        "DELETE FROM user_memories WHERE id = ? AND user_id = ?",
        (memory_id, user_id))
    return cur.rowcount > 0


def delete_memories(conn, ids: list[int], user_id: str) -> int:
    if not ids:
        return 0
    placeholders = ",".join("?" * len(ids))
    cur = conn.execute(
        f"DELETE FROM user_memories WHERE id IN ({placeholders}) "
        "AND user_id = ?",
        (*ids, user_id))
    return int(cur.rowcount or 0)


def delete_expired(conn, now: float) -> int:
    cur = conn.execute(
        "DELETE FROM user_memories "
        "WHERE expires_at IS NOT NULL AND expires_at < ?",
        (now,))
    return int(cur.rowcount or 0)
