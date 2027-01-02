"""启动阶段 16–17：审批周期扫描、遗留调度恢复、调度器与审批执行器循环。"""
from __future__ import annotations

import asyncio
import logging

from server import approval, approval_worker, config, instance

logger = logging.getLogger("server.main")

APPROVAL_SCAN_INTERVAL = 300.0  # 周期扫描间隔（秒）：收尾悬挂 resuming + 失败转 abandoned


async def _approval_scan_loop() -> None:
    """后台周期任务（v0.35.0 起口径变更）：
    1) 收尾悬挂的 resume_state='resuming'（worker 进程崩溃留下的租约态）→ failed；
    2) 已明确失败的 approved 记录 → abandoned（审计可见执行丢失）。
    「approved 且未执行」不再是丢失，而是待执行队列，由 approval_worker 消费。
    v0.17.3：循环体异常容错——单次扫描失败只记日志继续，后台任务不会静默死亡。
    宽限期：resume 上限的两倍，避免误伤正在跑的长任务。"""
    grace = config.APPROVAL_RESUME_TIMEOUT * 2 + APPROVAL_SCAN_INTERVAL
    while True:
        await asyncio.sleep(APPROVAL_SCAN_INTERVAL)
        try:
            stale = await asyncio.to_thread(approval.reset_stale_resuming, grace)
            if stale:
                logger.warning(f"[approval] 周期扫描：{stale} 条悬挂的后台执行标记为 failed")
            n = await asyncio.to_thread(approval.mark_abandoned, grace)
            if n:
                logger.info(f"[approval] 周期扫描：{n} 条执行失败的审批标记为 abandoned")
        except Exception as e:
            # 单次失败不终止任务：DB 短暂锁竞争/瞬时错误恢复后下一轮自动重试
            logger.warning(f"[approval] 周期扫描失败（下轮重试）: {e}")


async def start_workers(state) -> None:
    from server import schedulers
    if state.cluster_ok:
        state.scan_task = asyncio.create_task(_approval_scan_loop())
        now = instance.db_now()
        dead = instance.dead_ids(now) - {instance.INSTANCE_ID}
        await asyncio.to_thread(schedulers.recover_orphaned_runs, now, dead)
        schedulers.start_loop()
        state.scheduler_started = True
        # v0.35.0：审批后台执行器——批准后由它认领并 resume 中断现场，
        # 执行不再依赖发起请求的 SSE 连接存活
        approval_worker.start_loop()
        state.approval_worker_started = True
