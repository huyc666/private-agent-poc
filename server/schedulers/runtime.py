"""schedulers.runtime: 从 server/schedulers.py 等价拆出。"""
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

from .. import audit, auth, config, custom_tools, db, instance, model_admission
from .. import orchestration as orch, usage
from ..state import STATE

logger = logging.getLogger(__name__)

import server.schedulers.claims as _claims
import server.schedulers.executor as _executor
import server.schedulers.schema as _schema

def _task_done(task: asyncio.Task) -> None:
    _TASKS.discard(task)
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.warning("[scheduler] 触发任务失败（%s）：%s",
                       type(exc).__name__, exc)

_GATE: asyncio.Semaphore | None = None
_GATE_LOOP: asyncio.AbstractEventLoop | None = None
_GATE_LIMIT: int | None = None

def _gate() -> asyncio.Semaphore:
    """进程内调度执行闸门（PLAN 10.6）：按事件循环与配置上限惰性重建。

    asyncio.Semaphore 绑定首次阻塞时的运行循环，测试会反复新建循环，
    因此循环变化或上限调整时重建；旧闸门的等待者在 stop_loop 中被取消。
    """
    global _GATE, _GATE_LOOP, _GATE_LIMIT
    loop = asyncio.get_running_loop()
    limit = config.SCHEDULER_MAX_CONCURRENT
    if _GATE is None or _GATE_LOOP is not loop or _GATE_LIMIT != limit:
        _GATE = asyncio.Semaphore(limit)
        _GATE_LOOP = loop
        _GATE_LIMIT = limit
    return _GATE

async def _run_gated(job: dict) -> None:
    """受闸门约束执行单个作业；超出上限的作业在此内存排队。"""
    started = False
    try:
        async with _gate():
            started = True
            with model_admission.call_kind("background"):
                await _executor.execute_job(job)
    except asyncio.CancelledError:
        if not started:
            # 排队期间停机：作业从未执行，主动落终态，避免留成
            # 「triggered 但无终态」等实例判死后才由恢复清扫收尾。
            _claims._finish_attempt(
                job.get("schedule_id", ""), job.get("trigger_id", ""),
                "cancelled", "停机取消（排队未执行）")
        raise

_QUEUE_WARN_MULTIPLE = 8

def _dispatch(job: dict) -> asyncio.Task:
    task = asyncio.create_task(_run_gated(job))
    _TASKS.add(task)
    task.add_done_callback(_task_done)
    step = max(config.SCHEDULER_MAX_CONCURRENT, 1) * _QUEUE_WARN_MULTIPLE
    depth = len(_TASKS)
    if depth >= step and depth % step == 0:
        logger.warning(
            "[scheduler] 调度队列积压 %d 个作业（并发上限 %d），"
            "触发会延迟；请检查模型侧排队或调大 SCHEDULER_MAX_CONCURRENT",
            depth, config.SCHEDULER_MAX_CONCURRENT)
    return task

async def dispatch_upload_event(*, rel_path: str, uploader: str,
                                scope: str, chars: int) -> None:
    """上传端点事件挂钩入口：白名单载荷、自界异常隔离（旁路不阻塞）。"""
    event_id = "evt-" + secrets.token_hex(6)
    try:
        jobs = await asyncio.to_thread(
            _claims.on_file_uploaded, event_id=event_id, rel_path=rel_path,
            uploader=uploader, scope=scope, chars=chars,
            occurred_at=time.time())
    except Exception as e:
        logger.warning("[scheduler] 上传事件处理失败（%s），上传不受影响",
                       type(e).__name__)
        return
    for job in jobs:
        try:
            _dispatch(job)
        except Exception as e:
            # 逐作业隔离（P2-4）：单个派发失败不影响其余命中调度
            logger.warning("[scheduler] 触发作业派发失败（%s），其余继续",
                           type(e).__name__)

_TASKS: set[asyncio.Task] = set()

_LOOP_TASK: asyncio.Task | None = None

def multi_worker() -> bool:
    """多 worker 部署检测（uvicorn --workers 传导 WEB_CONCURRENCY）。"""
    raw = os.environ.get("WEB_CONCURRENCY", "")
    try:
        return int(raw) > 1
    except (TypeError, ValueError):
        return False

def is_running() -> bool:
    """调度循环是否存活（readiness 用；不触发任何扫描）。"""
    task = _LOOP_TASK
    return task is not None and not task.done()

async def scheduler_loop(interval: float = _schema.SCHED_LOOP_INTERVAL) -> None:
    """领导者协调循环：持续抢租约，仅领导者扫描到点调度与周期恢复。"""
    next_scan = 0.0
    next_recovery = 0.0
    tick = min(interval, 10.0)
    while True:
        await asyncio.sleep(tick)
        try:
            leader = await asyncio.to_thread(
                instance.acquire_lease, "scheduler", instance.INSTANCE_ID,
                instance.SCHEDULER_LEADER_TTL)
            if not leader:
                continue
            now = await asyncio.to_thread(instance.db_now)
            if now >= next_scan:
                jobs = await asyncio.to_thread(_claims.process_due, now)
                for job in jobs:
                    _dispatch(job)
                next_scan = now + interval
            if now >= next_recovery:
                await asyncio.to_thread(
                    _claims.recover_orphaned_runs, now,
                    instance.dead_ids(now) - {instance.INSTANCE_ID})
                await asyncio.to_thread(instance.cleanup_instances, now)
                next_recovery = now + instance.RECOVERY_INTERVAL
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("[scheduler] 单轮触发失败（%s，下轮重试）：%s",
                           type(e).__name__, e)

def start_loop(interval: float = _schema.SCHED_LOOP_INTERVAL) -> None:
    """启动调度循环（lifespan 调用；需在事件循环内）。

    fail-closed 守护：多 worker 拒启 + WARNING；同进程二次启动拒绝。
    进程内其他存活 app 实例（异事件循环，测试嵌套场景）已持有循环时，
    本实例跳过启动并 WARNING——进程内始终保持单个调度循环。
    """
    global _LOOP_TASK
    if not config.SCHEDULER_ENABLED:
        logger.info("[scheduler] SCHEDULER_ENABLED=false，本节点不参与调度选主")
        return
    if multi_worker():
        logger.warning(
            "[scheduler] 检测到多 worker 部署（WEB_CONCURRENCY>1），调度循环"
            "拒绝启动——多进程会重复触发定时流程；请以单进程运行服务。")
        return
    if _LOOP_TASK is not None and not _LOOP_TASK.done():
        loop = _LOOP_TASK.get_loop()
        if loop.is_closed():
            pass  # 宿主循环已关的残留任务（上个 lifespan 未走 shutdown）视为过期
        elif loop is asyncio.get_running_loop():
            raise RuntimeError("调度循环已在本进程启动，拒绝二次启动")
        else:
            logger.warning("[scheduler] 进程内其他 app 实例已持有调度循环，"
                           "本实例跳过启动（进程内单循环约定）")
            return
    _LOOP_TASK = asyncio.create_task(scheduler_loop(interval))

async def stop_loop() -> None:
    """停机：取消并等待本事件循环的调度循环与在途任务（无未观察异常）。

    异循环持有的任务（嵌套实例场景）不动——由其宿主 lifespan 负责。
    """
    global _LOOP_TASK
    loop = asyncio.get_running_loop()
    task = _LOOP_TASK
    if task is not None and task.get_loop() is loop:
        _LOOP_TASK = None
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        instance.release_lease("scheduler", instance.INSTANCE_ID)
    mine = [t for t in list(_TASKS) if t.get_loop() is loop]
    for t in mine:
        t.cancel()
    if mine:
        await asyncio.gather(*mine, return_exceptions=True)
    for t in mine:
        _TASKS.discard(t)
