"""schedulers.executor: 从 server/schedulers.py 等价拆出。"""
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

import server.schedulers.claims as _claims

async def execute_job(job: dict) -> str:
    """执行一个已 claim 的触发作业。

    顺序：身份重解析 → 定义级运行租约（互斥）→ 编排执行 → 尝试终态回写
    → finally 释放租约。停机取消时补偿标记实例 failed、回写 cancelled 后
    重新抛出，保持任务取消语义。
    """
    schedule_id = job.get("schedule_id", "")
    trigger_id = job.get("trigger_id", "")
    user, uerr = _claims._resolve_creator(job.get("creator", ""))
    if user is None:
        logger.warning("[scheduler] 触发拒绝（%s）：%s", schedule_id, uerr)
        _claims._finish_attempt(schedule_id, trigger_id, "denied", uerr)
        return f"自动触发未执行：{uerr}"
    if not _claims._acquire_run(schedule_id, job.get("definition_name", ""),
                        trigger_id, instance.db_now()):
        reason = "运行中互斥：同名流程上一轮仍在执行，本次跳过"
        logger.warning("[scheduler] 触发跳过（%s）：%s", schedule_id, reason)
        _claims._finish_attempt(schedule_id, trigger_id, "skipped", reason)
        return "自动触发未执行：同名流程上一轮仍在执行（运行中互斥）"
    identity = usage.Identity(username=user["username"], role=user["role"],
                              department=user.get("department", ""),
                              auth_source="local")
    # P2-1：本次执行独立 run_id，终态/取消补偿按它精确定位，不用
    # trigger_id 全局推断（接管/重入场景下会误读他轮实例）
    run_id = "wfr-" + secrets.token_hex(6)
    owner = instance.INSTANCE_ID
    lease_lost = {"value": False}
    main_task = asyncio.current_task()

    async def _lease_heartbeat() -> None:
        while True:
            await asyncio.sleep(instance.RUN_HEARTBEAT_INTERVAL)
            ok = await asyncio.to_thread(
                _claims._heartbeat_run, schedule_id, trigger_id, owner)
            if ok is None:
                continue
            if not ok:
                lease_lost["value"] = True
                logger.warning(
                    "[scheduler] 运行租约已被接管 schedule=%s trigger=%s",
                    schedule_id, trigger_id)
                if main_task is not None:
                    main_task.cancel()
                return

    heartbeat_task = asyncio.create_task(_lease_heartbeat())
    try:
        out = await orch.run_triggered(
            job["definition_name"], job.get("params") or {}, identity,
            trigger_source=job.get("trigger_source", "scheduled"),
            schedule_id=schedule_id, trigger_id=trigger_id,
            planned_at=job.get("planned_at"),
            event=job.get("event") or None, run_id=run_id)
        status = orch.instance_status_for_run(run_id)
        if status == "completed" or (not status and
                                     out.startswith("多角色编排完成")):
            _claims._finish_attempt(schedule_id, trigger_id, "completed",
                            run_id=run_id, owner=owner)
        else:
            reason = f"执行失败（实例状态：{status or '未知'}）"
            logger.warning("[scheduler] 自动触发执行失败 schedule=%s definition=%s：%s",
                           schedule_id, job.get("definition_name", ""), reason)
            _claims._finish_attempt(schedule_id, trigger_id, "failed",
                            reason, run_id=run_id, owner=owner)
        return out
    except asyncio.CancelledError:
        reason = "运行租约被接管" if lease_lost["value"] else "停机取消"
        orch.abort_instance_for_run(run_id, reason)
        if lease_lost["value"]:
            # 租约已被接管：即使 schedule 行已换主，也要给旧尝试落终态。
            _claims._finish_attempt(schedule_id, trigger_id, "abandoned", reason,
                            run_id=run_id)
        else:
            _claims._finish_attempt(schedule_id, trigger_id, "cancelled", reason,
                            run_id=run_id, owner=owner)
        raise
    except Exception as e:
        detail = " ".join(str(e).split())[:200]
        logger.error(
            "[scheduler] 自动触发执行失败 schedule=%s definition=%s（%s）：%s",
            schedule_id, job.get("definition_name", ""), type(e).__name__,
            detail)
        reason = f"执行异常（{type(e).__name__}）"
        if detail:
            reason += f"：{detail}"
        _claims._finish_attempt(schedule_id, trigger_id, "failed",
                        reason, run_id=run_id, owner=owner)
        return f"自动触发执行失败（{type(e).__name__}）"
    finally:
        heartbeat_task.cancel()
        await asyncio.gather(heartbeat_task, return_exceptions=True)
        _claims._release_run(schedule_id, trigger_id, owner)
