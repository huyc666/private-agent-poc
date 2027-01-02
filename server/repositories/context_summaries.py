"""context_summaries 表 + session_meta 代际锁读的 SQL（纯函数，不做事务控制）。"""
from __future__ import annotations

from typing import Any

from server import db


def get_summary(conn, session_id: str, version: int) -> dict | None:
    cur = conn.execute(
        "SELECT c.summary, c.count, c.generation, c.version"
        " FROM context_summaries AS c"
        " LEFT JOIN session_meta AS m ON m.session_id = c.session_id"
        " WHERE c.session_id = ? AND c.version = ?"
        " AND m.deleted IS NULL"
        " AND (m.session_id IS NULL OR m.generation = c.generation)",
        (session_id, version))
    row = cur.fetchone()
    if row is None:
        return None
    return {
        "summary": str(row[0]),
        "count": max(0, int(row[1])),
        "generation": int(row[2]),
        "version": int(row[3]),
    }


def lock_session_generation(conn, session_id: str) -> tuple[int, Any] | None:
    cur = conn.execute(
        "SELECT generation, deleted FROM session_meta WHERE session_id = ?"
        + db.lock_clause(conn), (session_id,))
    row = cur.fetchone()
    if row is None:
        return None
    return (int(row[0]), row[1])


def upsert_summary(conn, *, session_id: str, summary: str, count: int,
                   generation: int, version: int, updated: float) -> None:
    conn.execute(
        "INSERT INTO context_summaries"
        " (session_id, summary, count, generation, version, updated)"
        " VALUES (?, ?, ?, ?, ?, ?)"
        " ON CONFLICT(session_id) DO UPDATE SET"
        " summary = excluded.summary, count = excluded.count,"
        " generation = excluded.generation, version = excluded.version,"
        " updated = excluded.updated"
        " WHERE context_summaries.generation <= excluded.generation",
        (session_id, summary, count, generation, version, updated))


def delete_summary(conn, session_id: str) -> int:
    cur = conn.execute(
        "DELETE FROM context_summaries WHERE session_id = ?", (session_id,))
    return int(cur.rowcount or 0)
