"""集群实例登记与通用租约（v0.63）。

只依赖 STATE_DB 的 SQLite/PostgreSQL 双后端，不引入额外依赖。实例心跳与
租约时间在 PostgreSQL 使用数据库时钟，SQLite 使用本机 ``time.time()``；
调用方需要可重复测试时显式传入 ``now``。
"""
import logging
import os
import socket
import sqlite3
import time
import uuid

from . import db

logger = logging.getLogger(__name__)

INSTANCE_HEARTBEAT_INTERVAL = 10.0
INSTANCE_TTL = 45.0
SCHEDULER_LEADER_TTL = 60.0
SCHEDULER_LEADER_RENEW = 20.0
RUN_HEARTBEAT_INTERVAL = 15.0
RUN_LEASE_TTL = 90.0
RECOVERY_INTERVAL = 30.0
APPROVAL_RESUME_HEARTBEAT = 30.0
APPROVAL_RESUME_LEASE_TTL = 120.0
INSTANCE_RETENTION = 7 * 24 * 3600.0

INSTANCE_ID = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"


def _connect():
    conn = db.connect("state")
    conn.row_factory = sqlite3.Row
    _ensure_schema(conn)
    return conn


def _ensure_schema(conn) -> None:
    if db.is_postgres(conn):
        return
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cluster_instances (
            instance_id  TEXT PRIMARY KEY,
            hostname     TEXT NOT NULL DEFAULT '',
            pid          INTEGER NOT NULL DEFAULT 0,
            started_at   DOUBLE PRECISION NOT NULL,
            heartbeat_at DOUBLE PRECISION NOT NULL,
            stopped_at   DOUBLE PRECISION,
            version      TEXT NOT NULL DEFAULT ''
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_cluster_instances_heartbeat"
        " ON cluster_instances(heartbeat_at)")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS cluster_leases (
            lease_name   TEXT PRIMARY KEY,
            owner_id     TEXT NOT NULL,
            acquired_at  DOUBLE PRECISION NOT NULL,
            heartbeat_at DOUBLE PRECISION NOT NULL,
            expires_at   DOUBLE PRECISION NOT NULL
        )
    """)


def clock(conn=None) -> float:
    """当前时间：PostgreSQL 用数据库时钟，SQLite 用本机时钟。"""
    if conn is not None and db.is_postgres(conn):
        row = conn.execute(
            "SELECT EXTRACT(EPOCH FROM clock_timestamp())").fetchone()
        if row is not None:
            return float(row[0])
    return time.time()


def db_now() -> float:
    """通过业务库取当前时间；调用方不能复用连接时使用。"""
    conn = _connect()
    try:
        return clock(conn)
    finally:
        conn.close()


def register(now: float | None = None, version: str = "0.63") -> bool:
    """幂等登记本实例。失败返回 False，调用方应 fail-closed。"""
    try:
        conn = _connect()
        try:
            ts = clock(conn) if now is None else now
            conn.execute(
                "INSERT INTO cluster_instances (instance_id, hostname, pid,"
                " started_at, heartbeat_at, stopped_at, version)"
                " VALUES (?,?,?,?,?,NULL,?)"
                " ON CONFLICT(instance_id) DO UPDATE SET"
                " hostname=excluded.hostname, pid=excluded.pid,"
                " heartbeat_at=excluded.heartbeat_at, stopped_at=NULL,"
                " version=excluded.version",
                (INSTANCE_ID, socket.gethostname(), os.getpid(), ts, ts,
                 version))
            conn.commit()
            return True
        finally:
            conn.close()
    except Exception as exc:
        logger.error("[instance] 登记失败：%s", type(exc).__name__)
        return False


def heartbeat(now: float | None = None) -> bool:
    """只更新本实例心跳；行不存在（或 DB 失败）返回 False。"""
    try:
        conn = _connect()
        try:
            ts = clock(conn) if now is None else now
            cur = conn.execute(
                "UPDATE cluster_instances SET heartbeat_at=?, stopped_at=NULL"
                " WHERE instance_id=?", (ts, INSTANCE_ID))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()
    except Exception as exc:
        logger.error("[instance] 心跳失败：%s", type(exc).__name__)
        return False


def stop(now: float | None = None) -> bool:
    """正常关机标记；不删除历史行。"""
    try:
        conn = _connect()
        try:
            ts = clock(conn) if now is None else now
            cur = conn.execute(
                "UPDATE cluster_instances SET stopped_at=?, heartbeat_at=?"
                " WHERE instance_id=?", (ts, ts, INSTANCE_ID))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()
    except Exception as exc:
        logger.error("[instance] 停机标记失败：%s", type(exc).__name__)
        return False


def live_ids(now: float | None = None) -> set[str]:
    try:
        conn = _connect()
        try:
            ts = clock(conn) if now is None else now
            rows = conn.execute(
                "SELECT instance_id FROM cluster_instances"
                " WHERE stopped_at IS NULL AND heartbeat_at >= ?",
                (ts - INSTANCE_TTL,)).fetchall()
            return {row[0] for row in rows}
        finally:
            conn.close()
    except Exception as exc:
        logger.error("[instance] 活实例查询失败：%s", type(exc).__name__)
        return set()


def dead_ids(now: float | None = None) -> set[str]:
    """已停止或心跳过期的实例；恢复方需再排除自己。"""
    try:
        conn = _connect()
        try:
            ts = clock(conn) if now is None else now
            rows = conn.execute(
                "SELECT instance_id FROM cluster_instances"
                " WHERE stopped_at IS NOT NULL OR heartbeat_at < ?",
                (ts - INSTANCE_TTL,)).fetchall()
            return {row[0] for row in rows}
        finally:
            conn.close()
    except Exception as exc:
        logger.error("[instance] 失联实例查询失败：%s", type(exc).__name__)
        return set()


def acquire_lease(name: str, owner: str, ttl: float,
                  now: float | None = None) -> bool:
    try:
        conn = _connect()
        try:
            ts = clock(conn) if now is None else now
            conn.execute(
                "INSERT INTO cluster_leases (lease_name, owner_id,"
                " acquired_at, heartbeat_at, expires_at)"
                " VALUES (?,?,?,?,?)"
                " ON CONFLICT(lease_name) DO UPDATE SET"
                " owner_id=excluded.owner_id,"
                " acquired_at=excluded.acquired_at,"
                " heartbeat_at=excluded.heartbeat_at,"
                " expires_at=excluded.expires_at"
                " WHERE cluster_leases.expires_at < excluded.heartbeat_at"
                " OR cluster_leases.owner_id = excluded.owner_id",
                (name, owner, ts, ts, ts + ttl))
            conn.commit()
            row = conn.execute(
                "SELECT owner_id FROM cluster_leases WHERE lease_name=?",
                (name,)).fetchone()
            return bool(row and row[0] == owner)
        finally:
            conn.close()
    except Exception as exc:
        logger.error("[instance] 租约抢占失败 %s：%s", name, type(exc).__name__)
        return False


def renew_lease(name: str, owner: str, ttl: float,
                now: float | None = None) -> bool:
    try:
        conn = _connect()
        try:
            ts = clock(conn) if now is None else now
            cur = conn.execute(
                "UPDATE cluster_leases SET heartbeat_at=?, expires_at=?"
                " WHERE lease_name=? AND owner_id=? AND expires_at >= ?",
                (ts, ts + ttl, name, owner, ts))
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()
    except Exception as exc:
        logger.error("[instance] 租约续约失败 %s：%s", name, type(exc).__name__)
        return False


def release_lease(name: str, owner: str) -> None:
    try:
        conn = _connect()
        try:
            conn.execute(
                "DELETE FROM cluster_leases WHERE lease_name=? AND owner_id=?",
                (name, owner))
            conn.commit()
        finally:
            conn.close()
    except Exception as exc:
        logger.warning("[instance] 租约释放失败 %s：%s", name, type(exc).__name__)


def cleanup_instances(now: float | None = None) -> int:
    """领导者低频清理 7 天前的停止/失联行（活实例不删）。"""
    try:
        conn = _connect()
        try:
            ts = clock(conn) if now is None else now
            cur = conn.execute(
                "DELETE FROM cluster_instances"
                " WHERE (stopped_at IS NOT NULL AND stopped_at < ?)"
                " OR (stopped_at IS NULL AND heartbeat_at < ?)",
                (ts - INSTANCE_RETENTION, ts - INSTANCE_RETENTION))
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()
    except Exception as exc:
        logger.warning("[instance] 实例历史清理失败：%s", type(exc).__name__)
        return 0
