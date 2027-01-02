"""启动阶段 18：容量采样循环。"""
from __future__ import annotations


async def start_sampling(state) -> None:
    from server import capacity_metrics
    await capacity_metrics.start_loop_sampler()
    state.sampler_started = True
