"""会话上下文压缩摘要持久化（v0.59.0）。

摘要原先是进程内 ``agent._compact_cache``，多副本部署时仅对生成它的副本
可见；请求漂移到另一副本后，旧历史会退化为纯窗口裁剪。本模块把摘要写入
STATE_DB，使同一会话在任意副本都能恢复同一份模型视野。

一致性口径：
- 摘要带 ``generation``，只允许当前会话代际写入（删除后旧代际 fail-closed）；
- 读取时过滤 tombstone 与版本不匹配行；
- 摘要可重建，DB 故障时调用方回退进程内缓存/纯窗口模式，不阻断对话。
"""
from __future__ import annotations

import sqlite3
import threading
import time

from . import db, sessions

SUMMARY_VERSION = 1

_lock = threading.Lock()


def _ensure_schema(conn: sqlite3.Connection) -> None:
    if db.is_postgres(conn):
        return
    sessions._ensure_schema(conn)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS context_summaries (
            session_id TEXT PRIMARY KEY,
            summary TEXT NOT NULL,
            count INTEGER NOT NULL,
            generation INTEGER NOT NULL DEFAULT 0,
            version INTEGER NOT NULL DEFAULT 1,
            updated REAL NOT NULL
        )""")


def get(session_id: str) -> dict | None:
    """读取活跃会话的当前版本摘要；无记录/已删除/版本过期返回 None。"""
    with _lock:
        conn = db.connect("state")
        try:
            _ensure_schema(conn)
            row = conn.execute(
                "SELECT c.summary, c.count, c.generation, c.version"
                " FROM context_summaries AS c"
                " LEFT JOIN session_meta AS m ON m.session_id = c.session_id"
                " WHERE c.session_id = ? AND c.version = ?"
                " AND m.deleted IS NULL"
                " AND (m.session_id IS NULL OR m.generation = c.generation)",
                (session_id, SUMMARY_VERSION)).fetchone()
            if row is None:
                return None
            return {
                "summary": str(row[0]),
                "count": max(0, int(row[1])),
                "generation": int(row[2]),
                "version": int(row[3]),
            }
        finally:
            conn.close()


def save(session_id: str, summary: str, count: int,
         generation: int = 0) -> bool:
    """当前代际写入摘要；会话已删除或代际不符时 fail-closed 返回 False。"""
    text = (summary or "").strip()
    if not text:
        return False
    gen = int(generation or 0)
    cut = max(0, int(count))
    with _lock:
        conn = db.connect("state")
        try:
            _ensure_schema(conn)
            conn.isolation_level = None
            db.execute(conn, "BEGIN IMMEDIATE")
            if db.is_postgres(conn):
                meta = conn.execute(
                    "SELECT generation, deleted FROM session_meta"
                    " WHERE session_id = ? FOR UPDATE", (session_id,)).fetchone()
            else:
                meta = conn.execute(
                    "SELECT generation, deleted FROM session_meta"
                    " WHERE session_id = ?", (session_id,)).fetchone()
            if meta is None:
                if gen != 0:
                    conn.rollback()
                    return False
            elif meta[1] is not None or int(meta[0]) != gen:
                conn.rollback()
                return False
            conn.execute(
                "INSERT INTO context_summaries"
                " (session_id, summary, count, generation, version, updated)"
                " VALUES (?,?,?,?,?,?)"
                " ON CONFLICT(session_id) DO UPDATE SET"
                " summary=excluded.summary, count=excluded.count,"
                " generation=excluded.generation, version=excluded.version,"
                " updated=excluded.updated"
                " WHERE context_summaries.generation <= excluded.generation",
                (session_id, text, cut, gen, SUMMARY_VERSION, time.time()))
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def delete(session_id: str) -> int:
    """物理删除会话摘要，返回删除行数。"""
    with _lock:
        conn = db.connect("state")
        try:
            _ensure_schema(conn)
            cur = conn.execute(
                "DELETE FROM context_summaries WHERE session_id = ?",
                (session_id,))
            deleted = int(cur.rowcount or 0)
            conn.commit()
            return deleted
        finally:
            conn.close()
