"""启动状态（24.5）：记录已获得的资源，供正常关闭与失败回滚按需清理。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass


@dataclass
class StartupState:
    cluster_ok: bool = False
    heartbeat_task: asyncio.Task | None = None
    scan_task: asyncio.Task | None = None
    agent_ready: bool = False
    scheduler_started: bool = False
    approval_worker_started: bool = False
    sampler_started: bool = False
