"""正常关闭（S1–S10）与启动失败回滚（只清理已获得资源）。"""
from __future__ import annotations

import asyncio
import logging

from server import agent, errorlog, instance, telemetry

logger = logging.getLogger("server.main")


async def shutdown(state) -> None:
    from server import approval_worker, capacity_metrics, schedulers
    if state.sampler_started:
        await capacity_metrics.stop_loop_sampler()
    await approval_worker.stop_loop()  # 先停执行器，再关 checkpointer
    await schedulers.stop_loop()  # 4.2：取消并等待在途触发任务
    await asyncio.to_thread(instance.release_lease, "scheduler", instance.INSTANCE_ID)
    if state.heartbeat_task is not None:
        state.heartbeat_task.cancel()
        await asyncio.gather(state.heartbeat_task, return_exceptions=True)
    if state.cluster_ok:
        await asyncio.to_thread(instance.stop)
    if state.scan_task is not None:
        state.scan_task.cancel()  # 周期扫描随服务退出结束
        await asyncio.gather(state.scan_task, return_exceptions=True)
    telemetry.flush()  # 关闭前冲刷 Langfuse 缓冲的观测数据
    await agent.close_checkpointer()  # 关闭 PostgresSaver 连接（若启用）
    errorlog.shutdown()
async def rollback(state) -> None:
    """启动阶段失败后的清理：只清理已经获得的资源，每步独立容错。"""

    async def _step(name, coro) -> None:
        try:
            await coro
        except Exception as exc:
            logger.warning("[bootstrap] 清理失败 %s: %s", name, type(exc).__name__)

    if state.sampler_started:
        from server import capacity_metrics
        await _step("capacity_metrics.stop_loop_sampler",
                    capacity_metrics.stop_loop_sampler())
    if state.approval_worker_started:
        from server import approval_worker
        await _step("approval_worker.stop_loop", approval_worker.stop_loop())
    if state.scheduler_started:
        from server import schedulers
        await _step("schedulers.stop_loop", schedulers.stop_loop())
    await _step("instance.release_lease", asyncio.to_thread(
        instance.release_lease, "scheduler", instance.INSTANCE_ID))
    if state.heartbeat_task is not None:
        state.heartbeat_task.cancel()
        await _step("heartbeat_task", asyncio.gather(
            state.heartbeat_task, return_exceptions=True))
    if state.cluster_ok:
        await _step("instance.stop", asyncio.to_thread(instance.stop))
    if state.scan_task is not None:
        state.scan_task.cancel()
        await _step("scan_task", asyncio.gather(
            state.scan_task, return_exceptions=True))
    if state.agent_ready:
        await _step("telemetry.flush", _sync_call(telemetry.flush))
        await _step("agent.close_checkpointer", agent.close_checkpointer())
    await _step("errorlog.shutdown", _sync_call(errorlog.shutdown))


async def _sync_call(fn) -> None:
    fn()
