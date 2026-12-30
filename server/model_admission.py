"""PLAN 22.2 PG 分布式模型推理准入控制（ModelAdmission）。

PG 后端以事务级咨询锁 670069 + model_admission_slots 表实现跨节点原子配额；
SQLite 仅支持本地单实例开发测试。22.2 只提供准入模块，不修改任何模型调用点。
"""
from __future__ import annotations

import contextlib
import contextvars
import logging
import random
import threading
import time
import uuid

import anyio
import asyncio

from . import config, db, instance

logger = logging.getLogger(__name__)

PG_ADVISORY_LOCK_KEY = 670069
VALID_KINDS = ("interactive", "background")

current_kind: contextvars.ContextVar[str] = contextvars.ContextVar(
    "model_admission_kind", default="interactive")
last_wait_ms: contextvars.ContextVar[float] = contextvars.ContextVar(
    "model_admission_last_wait_ms", default=0.0)
_in_model_call: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "model_admission_in_call", default=False)

_schema_lock = threading.Lock()
_schema_ready_key: tuple[str, str] = ("", "")


class ModelAdmissionUnavailable(RuntimeError):
    code = "model_admission_unavailable"
    http_status = 503
    retryable = True

    def __init__(self, message: str = "模型推理准入服务暂不可用"):
        super().__init__(message)
        with contextlib.suppress(Exception):
            from . import capacity_metrics
            capacity_metrics.inc("model_503_total")
            capacity_metrics.inc("model_admission_unavailable_total")


class ModelAdmissionTimeout(RuntimeError):
    code = "model_admission_timeout"
    http_status = 429
    retryable = True

    def __init__(self, message: str = "模型推理准入排队超时",
                 retry_after_seconds: int = 2):
        super().__init__(message)
        self.retry_after_seconds = retry_after_seconds
        with contextlib.suppress(Exception):
            from . import capacity_metrics
            capacity_metrics.inc("model_429_total")
            capacity_metrics.inc("model_admission_timeout_total")


class ModelAdmissionInvalidKind(ValueError):
    code = "model_admission_invalid_kind"


def _validate_kind(kind: str) -> None:
    if kind not in VALID_KINDS:
        raise ModelAdmissionInvalidKind(
            f"非法模型准入类型: {kind!r}（须为 interactive 或 background）")


def _connect():
    return db.connect("state")


def _ensure_schema(conn) -> None:
    if db.is_postgres(conn):
        return
    conn.execute("""
        CREATE TABLE IF NOT EXISTS model_admission_slots (
            lease_id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            owner TEXT NOT NULL,
            session_id TEXT NOT NULL DEFAULT '',
            run_id TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL,
            heartbeat_at REAL NOT NULL,
            expires_at REAL NOT NULL
        )""")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_model_admission_expires"
        " ON model_admission_slots(expires_at)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_model_admission_kind_exp"
        " ON model_admission_slots(kind, expires_at)")


def _init_schema() -> None:
    global _schema_ready_key
    key = (str(config.STATE_DB), str(config.STATE_BACKEND))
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
        except Exception as exc:
            raise ModelAdmissionUnavailable("模型准入存储不可用") from exc
        finally:
            if conn is not None:
                with contextlib.suppress(Exception):
                    conn.close()
        _schema_ready_key = key


def _reset_schema_cache() -> None:
    global _schema_ready_key
    with _schema_lock:
        _schema_ready_key = ("", "")


def _can_admit(kind: str, inter: int, bg: int, total: int) -> bool:
    inter_limit = int(config.MODEL_INTERACTIVE_LIMIT)
    bg_limit = int(config.MODEL_BACKGROUND_LIMIT)
    total_limit = int(config.MODEL_TOTAL_INFLIGHT_LIMIT)
    reserve = max(0, int(config.MODEL_BACKGROUND_MIN_RESERVE))
    if kind == "background":
        return bg < min(bg_limit, total_limit) and total < total_limit
    effective_total_cap = total_limit - max(0, reserve - bg)
    return inter < inter_limit and (total + 1) <= effective_total_cap


def acquire_lease(kind: str, owner: str, session_id: str = "",
                  run_id: str = "", now: float | None = None) -> str | None:
    _validate_kind(kind)
    ts = time.time() if now is None else float(now)
    ttl = float(config.MODEL_ADMISSION_LEASE_TTL)
    lease_id = uuid.uuid4().hex
    _init_schema()
    conn = None
    try:
        conn = _connect()
        if db.is_postgres(conn):
            conn.execute("SELECT pg_advisory_xact_lock(?)",
                         (PG_ADVISORY_LOCK_KEY,)).fetchone()
        else:
            conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM model_admission_slots WHERE expires_at < ?", (ts,))
        rows = conn.execute(
            "SELECT kind, COUNT(*) AS n FROM model_admission_slots GROUP BY kind"
        ).fetchall()
        counts = {str(r[0]): int(r[1]) for r in rows}
        inter = counts.get("interactive", 0)
        bg = counts.get("background", 0)
        if not _can_admit(kind, inter, bg, inter + bg):
            conn.commit()
            return None
        conn.execute(
            "INSERT INTO model_admission_slots"
            " (lease_id, kind, owner, session_id, run_id, created_at, heartbeat_at, expires_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (lease_id, kind, owner, session_id, run_id, ts, ts, ts + ttl))
        conn.commit()
        return lease_id
    except ModelAdmissionUnavailable:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.rollback()
        raise
    except Exception as exc:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.rollback()
        raise ModelAdmissionUnavailable("模型准入服务暂不可用") from exc
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def renew_lease(lease_id: str, owner: str, now: float | None = None) -> bool:
    if not lease_id or not owner:
        return False
    ts = time.time() if now is None else float(now)
    new_exp = ts + float(config.MODEL_ADMISSION_LEASE_TTL)
    _init_schema()
    conn = None
    try:
        conn = _connect()
        cur = conn.execute(
            "UPDATE model_admission_slots SET heartbeat_at=?, expires_at=?"
            " WHERE lease_id=? AND owner=? AND expires_at>=?",
            (ts, new_exp, lease_id, owner, ts))
        changed = int(getattr(cur, "rowcount", 0) or 0)
        conn.commit()
        return changed == 1
    except Exception as exc:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.rollback()
        raise ModelAdmissionUnavailable("模型准入续租失败") from exc
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def release_lease(lease_id: str, owner: str) -> bool:
    if not lease_id or not owner:
        return False
    _init_schema()
    conn = None
    try:
        conn = _connect()
        cur = conn.execute(
            "DELETE FROM model_admission_slots WHERE lease_id=? AND owner=?",
            (lease_id, owner))
        changed = int(getattr(cur, "rowcount", 0) or 0)
        conn.commit()
        return changed == 1
    except Exception as exc:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.rollback()
        raise ModelAdmissionUnavailable("模型准入释放失败") from exc
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


def active_counts(now: float | None = None) -> dict:
    ts = time.time() if now is None else float(now)
    _init_schema()
    conn = None
    try:
        conn = _connect()
        rows = conn.execute(
            "SELECT kind, COUNT(*) AS n FROM model_admission_slots"
            " WHERE expires_at >= ? GROUP BY kind", (ts,)).fetchall()
        counts = {str(r[0]): int(r[1]) for r in rows}
        inter = counts.get("interactive", 0)
        bg = counts.get("background", 0)
        return {"interactive": inter, "background": bg, "total": inter + bg}
    except Exception as exc:
        raise ModelAdmissionUnavailable("模型准入查询失败") from exc
    finally:
        if conn is not None:
            with contextlib.suppress(Exception):
                conn.close()


class ModelAdmissionGrant:
    def __init__(self, kind: str, session_id: str = "", run_id: str = "",
                 timeout: float | None = None, owner_prefix: str | None = None):
        _validate_kind(kind)
        self.kind = kind
        self.session_id = session_id
        self.run_id = run_id
        self.timeout = float(config.MODEL_ADMISSION_WAIT_TIMEOUT if timeout is None else timeout)
        self.owner_prefix = owner_prefix or instance.INSTANCE_ID
        self.lease_id = ""
        self.owner = ""
        self.wait_ms = 0.0
        self.acquired = False
        self._lost = False
        self._heartbeat_task: asyncio.Task | None = None

    @property
    def lost(self) -> bool:
        return self._lost

    async def _beat(self) -> None:
        interval = max(0.05, float(config.MODEL_ADMISSION_HEARTBEAT_INTERVAL))
        while True:
            await asyncio.sleep(interval)
            try:
                ok = await asyncio.to_thread(
                    renew_lease, self.lease_id, self.owner)
            except Exception as exc:
                logger.warning("[model_admission] 心跳续租异常: %s", type(exc).__name__)
                continue
            if not ok:
                self._lost = True
                return

    async def __aenter__(self) -> "ModelAdmissionGrant":
        if not config.MODEL_ADMISSION_ENABLED:
            self.acquired = False
            return self
        start = time.monotonic()
        deadline = start + max(0.0, self.timeout)
        while True:
            candidate_owner = f"{self.owner_prefix}:{uuid.uuid4().hex[:8]}"
            lease_id = await asyncio.to_thread(
                acquire_lease, self.kind, candidate_owner, self.session_id, self.run_id)
            if lease_id is not None:
                self.lease_id = lease_id
                self.owner = candidate_owner
                self.acquired = True
                self.wait_ms = (time.monotonic() - start) * 1000.0
                self._heartbeat_task = asyncio.create_task(self._beat())
                return self
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ModelAdmissionTimeout()
            await asyncio.sleep(min(random.uniform(0.05, 0.15), remaining))

    async def __aexit__(self, exc_type, exc, tb) -> bool:
        if self._heartbeat_task is not None:
            self._heartbeat_task.cancel()
            with contextlib.suppress(BaseException):
                await self._heartbeat_task
            self._heartbeat_task = None
        if self.acquired and self.lease_id:
            with anyio.CancelScope(shield=True):
                try:
                    await asyncio.to_thread(release_lease, self.lease_id, self.owner)
                except Exception as e:
                    logger.warning("[model_admission] 租约释放失败: %s", type(e).__name__)
            self.acquired = False
        return False


def acquire(kind: str, session_id: str = "", run_id: str = "",
            timeout: float | None = None,
            owner_prefix: str | None = None) -> ModelAdmissionGrant:
    return ModelAdmissionGrant(
        kind=kind, session_id=session_id, run_id=run_id,
        timeout=timeout, owner_prefix=owner_prefix)


@contextlib.contextmanager
def call_kind(kind: str):
    _validate_kind(kind)
    token = current_kind.set(kind)
    try:
        yield
    finally:
        current_kind.reset(token)


@contextlib.asynccontextmanager
async def model_call_scope(session_id: str = "", run_id: str = "", timeout: float | None = None):
    """模型单次生成/流租约作用域；嵌套重入不重复占槽。"""
    if not config.MODEL_ADMISSION_ENABLED or _in_model_call.get():
        yield None
        return
    kind = current_kind.get()
    async with acquire(kind, session_id=session_id, run_id=run_id, timeout=timeout) as grant:
        last_wait_ms.set(grant.wait_ms)
        with contextlib.suppress(Exception):
            from . import capacity_metrics
            capacity_metrics.record_model_wait(grant.wait_ms, kind=kind)
            capacity_metrics.inc("model_calls_total", labels={"kind": kind})
        logger.debug("[model_admission] kind=%s wait_ms=%.1f lease=%s",
                     kind, grant.wait_ms, grant.lease_id)
        tok = _in_model_call.set(True)
        try:
            yield grant
        finally:
            _in_model_call.reset(tok)


class _SyncGrant:
    def __init__(self, lease_id: str, kind: str, owner: str, acquired: bool, wait_ms: float):
        self.lease_id = lease_id
        self.kind = kind
        self.owner = owner
        self.acquired = acquired
        self.wait_ms = wait_ms


@contextlib.contextmanager
def acquire_sync(kind: str = "background", session_id: str = "", run_id: str = "",
                 timeout: float | None = None, owner_prefix: str | None = None):
    """同步调用路径的模型准入租约（用于同步 ChatOpenAI.invoke）。"""
    _validate_kind(kind)
    if not config.MODEL_ADMISSION_ENABLED:
        yield _SyncGrant("", kind, "", False, 0.0)
        return
    wait_timeout = float(config.MODEL_ADMISSION_WAIT_TIMEOUT if timeout is None else timeout)
    owner = f"{owner_prefix or instance.INSTANCE_ID}:{uuid.uuid4().hex[:8]}"
    start = time.monotonic()
    deadline = start + max(0.0, wait_timeout)
    lease_id = None
    while True:
        lease_id = acquire_lease(kind, owner, session_id, run_id)
        if lease_id is not None:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ModelAdmissionTimeout()
        time.sleep(min(random.uniform(0.05, 0.15), remaining))
    stop = threading.Event()

    def _renew_loop() -> None:
        interval = max(0.05, float(config.MODEL_ADMISSION_HEARTBEAT_INTERVAL))
        while not stop.wait(interval):
            try:
                renew_lease(lease_id, owner)
            except Exception:
                logger.debug("[model_admission] 同步租约续租异常")

    th = threading.Thread(target=_renew_loop, name="model-adm-renew", daemon=True)
    th.start()
    try:
        yield _SyncGrant(lease_id, kind, owner, True, (time.monotonic() - start) * 1000.0)
    finally:
        stop.set()
        th.join(timeout=2.0)
        try:
            release_lease(lease_id, owner)
        except Exception as exc:
            logger.warning("[model_admission] 同步租约释放失败: %s", type(exc).__name__)
