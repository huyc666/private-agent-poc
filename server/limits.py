"""v0.67 容量治理：API 限流、跨节点并发槽、滚动 24h 费用配额。"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import threading
import time
import uuid
from pathlib import Path

import anyio

from . import config, db, instance, usage

logger = logging.getLogger(__name__)

SLOT_TTL = 60.0
SLOT_HEARTBEAT_INTERVAL = 15.0

_lock = threading.Lock()
_schema_lock = threading.Lock()
_schema_ready_key: tuple[str, str] = ("", "")
_rate_disabled_warned = False


class ConcurrencyLimit(RuntimeError):
    """当前无可用对话并发槽位。"""

    def __init__(self, *args):
        super().__init__(*args)
        try:
            from . import capacity_metrics
            capacity_metrics.inc("business_429_total")
        except Exception:
            pass


class QuotaExceeded(RuntimeError):
    """滚动 24h 费用配额已用尽。"""


def _path() -> Path:
    return Path(config.STATE_DB)


def _connect():
    return db.connect("state")


def _ensure_schema(conn) -> None:
    if db.is_postgres(conn):
        return
    conn.execute("""
        CREATE TABLE IF NOT EXISTS api_rate_limits (
            bucket_key TEXT PRIMARY KEY,
            window_start REAL NOT NULL,
            count INTEGER NOT NULL
        )""")
    conn.execute("""
        CREATE TABLE IF NOT EXISTS concurrency_slots (
            scope TEXT NOT NULL,
            slot INTEGER NOT NULL,
            owner TEXT NOT NULL,
            expires_at REAL NOT NULL,
            PRIMARY KEY (scope, slot)
        )""")


def _init_schema() -> None:
    global _schema_ready_key
    path = str(_path())
    key = (path, str(config.STATE_BACKEND))
    if _schema_ready_key == key:
        return
    with _schema_lock:
        if _schema_ready_key == key:
            return
        conn = None
        try:
            conn = _connect()
            _ensure_schema(conn)
            conn.commit()
        except db.DatabaseUnavailable:
            raise
        except Exception as exc:
            raise db.DatabaseUnavailable("容量状态库不可用") from exc
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.close()
        _schema_ready_key = key


def _reset_schema_cache() -> None:
    global _schema_ready_key
    with _schema_lock:
        _schema_ready_key = ("", "")


def check_rate_limit(username: str | None, host: str | None,
                     now: float | None = None) -> tuple[bool, int]:
    """固定 60 秒窗口限流；返回 (是否放行, Retry-After 秒)。"""
    global _rate_disabled_warned
    limit = int(config.API_RATE_LIMIT_PER_MINUTE or 0)
    if limit <= 0:
        if not _rate_disabled_warned:
            _rate_disabled_warned = True
            logger.warning("[limits] API_RATE_LIMIT_PER_MINUTE=0，API 限流已关闭")
        return True, 0
    ts = time.time() if now is None else float(now)
    window = math.floor(ts / 60.0) * 60.0
    key = f"user:{username}" if username else f"ip:{host or 'unknown'}"
    retry_after = max(1, int(math.ceil(window + 60.0 - ts)))
    _init_schema()
    conn = _connect()
    try:
        if db.is_postgres(conn):
            # 多节点并发申请同一批槽位时串行化事务内的「过期清理→选槽→插入」。
            conn.execute(
                "SELECT pg_advisory_xact_lock(?)", (670067,)).fetchone()
        else:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "INSERT INTO api_rate_limits (bucket_key, window_start, count)"
            " VALUES (?, ?, 1)"
            " ON CONFLICT(bucket_key) DO UPDATE SET"
            " count = CASE WHEN api_rate_limits.window_start = excluded.window_start"
            " THEN api_rate_limits.count + 1 ELSE 1 END,"
            " window_start = excluded.window_start"
            " RETURNING count", (key, window)).fetchone()
        conn.commit()
        count = int(row[0])
        return (count <= limit), (0 if count <= limit else retry_after)
    except Exception as exc:
        with contextlib.suppress(Exception):
            conn.rollback()
        if isinstance(exc, db.DatabaseUnavailable):
            raise
        raise db.DatabaseUnavailable("限流状态库不可用") from exc
    finally:
        conn.close()


def _active_slots(conn, now: float) -> dict[str, set[int]]:
    out: dict[str, set[int]] = {}
    rows = conn.execute(
        "SELECT scope, slot FROM concurrency_slots WHERE expires_at >= ?",
        (now,)).fetchall()
    for row in rows:
        out.setdefault(str(row[0]), set()).add(int(row[1]))
    return out


def _pick_free(used: set[int], size: int) -> int | None:
    for slot in range(max(0, size)):
        if slot not in used:
            return slot
    return None


def acquire_slots(owner: str, user_id: str, now: float | None = None) -> bool:
    """原子申请 global 与 user 两个作用域各一个槽位；任一满则全部回滚。"""
    ts = time.time() if now is None else float(now)
    g_size = int(config.CHAT_GLOBAL_CONCURRENCY)
    u_size = int(config.CHAT_USER_CONCURRENCY)
    user_scope = f"user:{user_id or 'anonymous'}"
    _init_schema()
    conn = _connect()
    try:
        if db.is_postgres(conn):
            # 多节点并发申请同一批槽位时串行化事务内的「过期清理→选槽→插入」。
            conn.execute(
                "SELECT pg_advisory_xact_lock(?)", (670068,)).fetchone()
        else:
            conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM concurrency_slots WHERE expires_at < ?", (ts,))
        active = _active_slots(conn, ts)
        g_slot = _pick_free(active.get("global", set()), g_size)
        u_slot = _pick_free(active.get(user_scope, set()), u_size)
        if g_slot is None or u_slot is None:
            conn.rollback()
            return False
        expires = ts + float(SLOT_TTL)
        conn.execute(
            "INSERT INTO concurrency_slots (scope, slot, owner, expires_at)"
            " VALUES (?, ?, ?, ?)", ("global", g_slot, owner, expires))
        conn.execute(
            "INSERT INTO concurrency_slots (scope, slot, owner, expires_at)"
            " VALUES (?, ?, ?, ?)", (user_scope, u_slot, owner, expires))
        conn.commit()
        return True
    except Exception as exc:
        with contextlib.suppress(Exception):
            conn.rollback()
        if isinstance(exc, db.DatabaseUnavailable):
            raise
        raise db.DatabaseUnavailable("并发槽状态库不可用") from exc
    finally:
        conn.close()


def renew_slots(owner: str, now: float | None = None) -> bool:
    ts = time.time() if now is None else float(now)
    _init_schema()
    conn = _connect()
    try:
        cur = conn.execute(
            "UPDATE concurrency_slots SET expires_at = ? WHERE owner = ?",
            (ts + float(SLOT_TTL), owner))
        conn.commit()
        return cur.rowcount > 0
    except Exception as exc:
        with contextlib.suppress(Exception):
            conn.rollback()
        if isinstance(exc, db.DatabaseUnavailable):
            raise
        raise db.DatabaseUnavailable("并发槽状态库不可用") from exc
    finally:
        conn.close()


def release_slots(owner: str) -> None:
    _init_schema()
    conn = _connect()
    try:
        conn.execute("DELETE FROM concurrency_slots WHERE owner = ?", (owner,))
        conn.commit()
    finally:
        conn.close()


def slot_counts() -> dict[str, int]:
    _init_schema()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT scope, COUNT(*) FROM concurrency_slots WHERE expires_at >= ?"
            " GROUP BY scope", (time.time(),)).fetchall()
        return {str(r[0]): int(r[1]) for r in rows if int(r[1]) > 0}
    finally:
        conn.close()


class SlotLease:
    """对话并发槽异步租约：持有期间自动心跳，退出或异常时释放。"""

    def __init__(self, user_id: str, run_id: str = "") -> None:
        suffix = run_id or uuid.uuid4().hex[:12]
        self.user_id = user_id or "anonymous"
        self.run_id = suffix
        self.owner = f"{instance.INSTANCE_ID}:{suffix}"
        self._heartbeat: asyncio.Task | None = None

    async def _beat(self) -> None:
        while True:
            await asyncio.sleep(SLOT_HEARTBEAT_INTERVAL)
            try:
                await asyncio.to_thread(renew_slots, self.owner)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("[limits] 并发槽心跳失败: %s", type(exc).__name__)

    async def __aenter__(self) -> "SlotLease":
        ok = await asyncio.to_thread(acquire_slots, self.owner, self.user_id)
        if not ok:
            raise ConcurrencyLimit("concurrency limit reached")
        self._heartbeat = asyncio.create_task(self._beat())
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._heartbeat is not None:
            self._heartbeat.cancel()
            with contextlib.suppress(BaseException):
                await self._heartbeat
            self._heartbeat = None
        with anyio.CancelScope(shield=True):
            try:
                await asyncio.to_thread(release_slots, self.owner)
            except Exception as exc:
                logger.warning("[limits] 并发槽释放失败: %s", type(exc).__name__)


def check_quota(user_id: str, now: float | None = None) -> None:
    """滚动 24h 费用配额软上限；两项配额均为 0 时不触碰 USAGE_DB。"""
    user_quota = float(config.USER_COST_QUOTA_24H or 0.0)
    global_quota = float(config.GLOBAL_COST_QUOTA_24H or 0.0)
    if user_quota <= 0 and global_quota <= 0:
        return
    ts = time.time() if now is None else float(now)
    since = ts - 86400.0

    def _rolling(*args, **kwargs) -> float:
        try:
            return usage.rolling_cost(*args, **kwargs)
        except db.DatabaseUnavailable:
            raise
        except Exception as exc:
            raise db.DatabaseUnavailable("费用库不可用") from exc

    if user_quota > 0:
        used = _rolling(since, user_id=user_id or "anonymous")
        if used >= user_quota:
            raise QuotaExceeded("user cost quota exceeded")
    if global_quota > 0:
        used_all = _rolling(since)
        if used_all >= global_quota:
            raise QuotaExceeded("global cost quota exceeded")
