"""启动阶段 15：装配 Agent 图。"""
from __future__ import annotations

from server import agent


async def start_agent(state) -> None:
    await agent.build_agent()
    state.agent_ready = True
