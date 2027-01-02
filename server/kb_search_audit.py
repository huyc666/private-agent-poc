"""知识库检索审计（v0.94 / PLAN 19.6）。

STATE_DB 表 `kb_search_audit`：只记录查询人、库、入口、结果与命中文档名，
不存储正文、片段或标题；写入失败仅告警，不阻塞检索主流程。
"""
from __future__ import annotations

import csv
import io
import json
import logging
import sqlite3
import threading
import time

from . import db

logger = logging.getLogger("server.kb_search_audit")

MAX_DOCS = 200
MAX_DOC_LEN = 200

_DDL = (
    "CREATE TABLE IF NOT EXISTS kb_search_audit ("
    " id INTEGER PRIMARY KEY AUTOINCREMENT,"
    " ts BIGINT NOT NULL,"
    " actor TEXT NOT NULL DEFAULT '',"
    " role TEXT NOT NULL DEFAULT '',"
    " department TEXT NOT NULL DEFAULT '',"
    " kb TEXT NOT NULL DEFAULT '',"
    " surface TEXT NOT NULL DEFAULT '',"
    " query TEXT NOT NULL DEFAULT '',"
    " outcome TEXT NOT NULL DEFAULT '',"
    " reason TEXT NOT NULL DEFAULT '',"
    " hit_count INTEGER NOT NULL DEFAULT 0,"
    " hit_docs TEXT NOT NULL DEFAULT '[]',"
    " denied_count INTEGER NOT NULL DEFAULT 0,"
    " denied_docs TEXT NOT NULL DEFAULT '[]')"
)
_DDL_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_kb_search_audit_ts"
    " ON kb_search_audit(ts)",
    "CREATE INDEX IF NOT EXISTS idx_kb_search_audit_kb"
    " ON kb_search_audit(kb)",
)

_schema_lock = threading.Lock()
_schema_ready: set = set()


def _connect():
    return db.connect("state")


def _ensure_schema(conn) -> None:
    if db.is_postgres(conn):
        return
    key = id(conn)
    with _schema_lock:
        conn.execute(_DDL)
        for stmt in _DDL_INDEXES:
            conn.execute(stmt)
        _schema_ready.add(key)


def init() -> None:
    conn = None
    try:
        conn = _connect()
        _ensure_schema(conn)
        conn.commit()
    finally:
        if conn is not None:
            conn.close()


def export_csv(records: list[dict]) -> str:
    """把检索审计记录渲染成 UTF-8 BOM 的 CSV 文本（列不含正文/片段/标题）。"""
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerow(["时间", "查询人", "角色", "部门", "知识库", "入口",
                     "结果", "原因", "命中文档", "拒绝文档"])
    for rec in records:
        ts = int(rec.get("ts") or 0) / 1000.0
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))
        writer.writerow([
            stamp, rec.get("actor", ""), rec.get("role", ""),
            rec.get("department", ""), rec.get("kb", ""),
            rec.get("surface", ""), rec.get("outcome", ""),
            rec.get("reason", ""),
            ";".join(rec.get("hit_docs") or []),
            ";".join(rec.get("denied_docs") or []),
        ])
    return buf.getvalue()


def _cut(value, limit: int) -> str:
    if value is None:
        return ""
    return str(value)[:limit]


def _clean_docs(docs) -> list:
    if not docs:
        return []
    result: list = []
    seen = set()
    for item in docs:
        if not isinstance(item, str):
            continue
        name = item.strip()
        if not name:
            continue
        name = name[:MAX_DOC_LEN]
        if name in seen:
            continue
        seen.add(name)
        result.append(name)
        if len(result) >= MAX_DOCS:
            break
    return result


def log(actor, role, department, kb, surface, query, outcome, reason="",
        hit_docs=None, denied_docs=None) -> None:
    hits = _clean_docs(hit_docs)
    denied = _clean_docs(denied_docs)
    try:
        conn = _connect()
        try:
            _ensure_schema(conn)
            db.execute(
                conn,
                "INSERT INTO kb_search_audit"
                " (ts, actor, role, department, kb, surface, query, outcome,"
                "  reason, hit_count, hit_docs, denied_count, denied_docs)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    int(time.time() * 1000),
                    _cut(actor, 64),
                    _cut(role, 16),
                    _cut(department, 64),
                    _cut(kb, 100),
                    _cut(surface, 16),
                    _cut(query, 200),
                    _cut(outcome, 16),
                    _cut(reason, 80),
                    len(hits),
                    json.dumps(hits, ensure_ascii=False),
                    len(denied),
                    json.dumps(denied, ensure_ascii=False),
                ),
            )
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:  # 审计失败不阻塞检索
        logger.warning("检索审计写入失败：%s: %s", type(exc).__name__, exc)


def _parse_list(raw) -> list:
    if isinstance(raw, list):
        return raw
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return value if isinstance(value, list) else []


def _row_to_dict(row) -> dict:
    data = dict(row)
    hits = _parse_list(data.get("hit_docs"))
    denied = _parse_list(data.get("denied_docs"))
    data["hit_docs"] = hits
    data["denied_docs"] = denied
    data["hit_count"] = len(hits)
    data["denied_count"] = len(denied)
    return data


def query(actor="", kb="", since_ms=0, until_ms=0, limit=200) -> list:
    try:
        bound = int(limit)
    except (TypeError, ValueError):
        bound = 200
    bound = max(1, min(1000, bound))
    clauses = []
    params: list = []
    if actor:
        clauses.append("actor = ?")
        params.append(str(actor))
    if kb:
        clauses.append("kb = ?")
        params.append(str(kb))
    if since_ms:
        clauses.append("ts >= ?")
        params.append(int(since_ms))
    if until_ms:
        clauses.append("ts <= ?")
        params.append(int(until_ms))
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    sql = ("SELECT id, ts, actor, role, department, kb, surface, query,"
           " outcome, reason, hit_count, hit_docs, denied_count, denied_docs"
           " FROM kb_search_audit" + where +
           " ORDER BY ts DESC, id DESC LIMIT ?")
    params.append(bound)
    conn = None
    try:
        conn = _connect()
        _ensure_schema(conn)
        conn.row_factory = sqlite3.Row
        rows = db.execute(conn, sql, tuple(params)).fetchall()
        return [_row_to_dict(row) for row in rows]
    finally:
        if conn is not None:
            conn.close()


def get(audit_id):
    try:
        ident = int(audit_id)
    except (TypeError, ValueError):
        return None
    conn = None
    try:
        conn = _connect()
        _ensure_schema(conn)
        conn.row_factory = sqlite3.Row
        row = db.execute(
            conn,
            "SELECT id, ts, actor, role, department, kb, surface, query,"
            " outcome, reason, hit_count, hit_docs, denied_count, denied_docs"
            " FROM kb_search_audit WHERE id = ?",
            (ident,),
        ).fetchone()
        return _row_to_dict(row) if row is not None else None
    finally:
        if conn is not None:
            conn.close()
