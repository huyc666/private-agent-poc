"""schedulers.schema: 从 server/schedulers.py 等价拆出。"""
import asyncio
import fnmatch
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from .. import audit, auth, config, custom_tools, db, instance
from .. import orchestration as orch, usage
from ..state import STATE

logger = logging.getLogger(__name__)

MIN_INTERVAL_SECONDS = 60        # interval_seconds 生产下限（注入时钟不影响）

SCHED_LOOP_INTERVAL = 30.0      # 调度循环轮询周期

STALE_RUNNING_GRACE = 3600.0    # 启动清扫：running 超过该时长视为重启遗留

RUN_LEASE_TTL = instance.RUN_LEASE_TTL

ATTEMPT_CAPACITY = 100_000      # 触发尝试表容量上限（对齐 audit 10 万条先例）

ATTEMPT_TRIM_RATIO = 0.9        # 超限后保留比例（裁最旧 10%）

_SCHED_LOCK = threading.Lock()  # 建表互斥（首次调用并发场景）

def _connect() -> sqlite3.Connection:
    conn = db.connect("state")
    conn.row_factory = sqlite3.Row
    if db.is_postgres(conn):
        return conn
    conn.execute("PRAGMA busy_timeout=3000")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn

def _ensure_columns(conn: sqlite3.Connection, table: str,
                    columns: tuple) -> None:
    """存量库幂等增列（沿 v0.17.22 ALTER 先例）。"""
    if db.is_postgres(conn):
        return
    existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    for col, ddl in columns:
        if col not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

def _ensure_schema(conn: sqlite3.Connection) -> None:
    if db.is_postgres(conn):
        return
    conn.execute("""
        CREATE TABLE IF NOT EXISTS workflow_schedules (
            schedule_id        TEXT PRIMARY KEY,
            definition_name    TEXT NOT NULL,
            params_json        TEXT NOT NULL DEFAULT '{}',
            interval_seconds   INTEGER NOT NULL DEFAULT 0,
            event_scope        TEXT NOT NULL DEFAULT '',
            name_filter        TEXT NOT NULL DEFAULT '',
            status             TEXT NOT NULL DEFAULT 'active',
            creator            TEXT NOT NULL,
            creator_role       TEXT NOT NULL DEFAULT '',
            creator_department TEXT NOT NULL DEFAULT '',
            next_run           REAL,
            claimed_at         REAL,
            running_since      REAL,
            running_trigger_id TEXT NOT NULL DEFAULT '',
            running_owner      TEXT NOT NULL DEFAULT '',
            running_heartbeat  REAL,
            created_at         REAL NOT NULL
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS workflow_trigger_attempts (
            attempt_id     TEXT PRIMARY KEY,
            schedule_id    TEXT NOT NULL,
            trigger_id     TEXT NOT NULL,
            trigger_source TEXT NOT NULL,
            definition_name TEXT NOT NULL DEFAULT '',
            creator        TEXT NOT NULL DEFAULT '',
            result         TEXT NOT NULL,
            reason         TEXT NOT NULL DEFAULT '',
            outcome        TEXT NOT NULL DEFAULT '',
            finished_at    REAL,
            run_id         TEXT NOT NULL DEFAULT '',
            owner_id       TEXT NOT NULL DEFAULT '',
            payload_json   TEXT NOT NULL DEFAULT '{}',
            created_at     REAL NOT NULL
        )
    """)
    # v0.17.49 补丁：运行租约（P1-1）与尝试终态（P2-3）列
    _ensure_columns(conn, "workflow_schedules", (
        ("running_since", "REAL"),
        ("running_trigger_id", "TEXT NOT NULL DEFAULT ''"),
        ("running_owner", "TEXT NOT NULL DEFAULT ''"),
        ("running_heartbeat", "REAL")))
    _ensure_columns(conn, "workflow_trigger_attempts", (
        ("outcome", "TEXT NOT NULL DEFAULT ''"),
        ("finished_at", "REAL"),
        ("run_id", "TEXT NOT NULL DEFAULT ''"),
        ("owner_id", "TEXT NOT NULL DEFAULT ''")))
    # 事件 × 调度唯一触发键（幂等）
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS uq_wf_attempt_key"
                 " ON workflow_trigger_attempts(schedule_id, trigger_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wf_sched_due"
                 " ON workflow_schedules(status, next_run)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wf_sched_event"
                 " ON workflow_schedules(status, event_scope)")
