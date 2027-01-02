"""启动阶段 1–4：文件日志、集群登记、多实例告警与实例心跳。"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from server import config, errorlog, instance

logger = logging.getLogger("server.main")


async def _instance_heartbeat_loop() -> None:
    while True:
        await asyncio.sleep(instance.INSTANCE_HEARTBEAT_INTERVAL)
        if not await asyncio.to_thread(instance.heartbeat):
            logger.error("[instance] 心跳写入失败（实例 %s）", instance.INSTANCE_ID)


def _warn_sqlite_multi_instance(cluster_ok: bool) -> None:
    """v0.71：SQLite 后端 + 其他活实例 = 不支持的部署组合。"""
    if not cluster_ok or config.STATE_BACKEND != "sqlite":
        return
    peers = instance.live_ids() - {instance.INSTANCE_ID}
    if not peers:
        return
    shown = "、".join(sorted(peers)[:5])
    logger.warning(
        "[instance] WARNING: STATE_BACKEND=sqlite 但检测到其他活实例（%s）——"
        "SQLite 仅适合单实例部署，多实例共享同一状态文件会导致租约、审批"
        "与调度互相覆盖，且写锁竞争会让心跳超时、实例被误判死亡。多节点"
        "部署请改用 STATE_BACKEND=postgres。", shown)


def start_logging() -> Path | None:
    """PLAN 6.9：统一文件日志须最早装配——后续所有启动日志（含异常）都要落盘。"""
    log_path = errorlog.setup()
    if log_path is not None:
        logger.info(f"[errorlog] 文件日志已启用：{log_path}")
    return log_path


async def start_cluster(state) -> None:
    state.cluster_ok = instance.register()
    if not state.cluster_ok:
        logger.error("[instance] 集群登记失败：调度与审批后台执行器保持关闭（fail-closed）")
    # v0.71：SQLite 后端只支持单实例；出现其他活实例时启动即告警
    _warn_sqlite_multi_instance(state.cluster_ok)
    if state.cluster_ok:
        state.heartbeat_task = asyncio.create_task(
            _instance_heartbeat_loop(), name="instance-heartbeat")
