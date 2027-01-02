"""后端启动装配（PLAN 24.5）：lifespan 只做编排与清理，阶段函数独立可测。"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from server.bootstrap.agent_stage import start_agent
from server.bootstrap.config_warnings import warn_configuration
from server.bootstrap.foundation import start_cluster, start_logging
from server.bootstrap.integrations import start_connectors, start_sandbox
from server.bootstrap.sampling import start_sampling
from server.bootstrap.state import StartupState
from server.bootstrap.storage import start_storage
from server.bootstrap.teardown import rollback, shutdown
from server.bootstrap.workers import start_workers

logger = logging.getLogger("server.main")

__all__ = ["StartupState", "lifespan", "rollback", "shutdown"]

async def _startup(state) -> None:
    stage = "start_logging"
    try:
        start_logging()
        stage = "start_cluster"
        await start_cluster(state)
        stage = "start_storage"
        await start_storage()
        stage = "warn_configuration"
        warn_configuration()
        stage = "start_connectors"
        await start_connectors()
        stage = "start_sandbox"
        await start_sandbox()
        stage = "start_agent"
        await start_agent(state)
        stage = "start_workers"
        await start_workers(state)
        stage = "start_sampling"
        await start_sampling(state)
    except BaseException as exc:
        logger.error("[bootstrap] 启动阶段 %s 失败（%s），开始清理已启动资源",
                     stage, type(exc).__name__)
        raise


@asynccontextmanager
async def lifespan(app):
    state = StartupState()
    try:
        await _startup(state)
    except BaseException:
        await rollback(state)
        raise
    try:
        yield
    finally:
        await shutdown(state)
