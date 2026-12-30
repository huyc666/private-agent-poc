"""agent.checkpointer: 从 server/agent.py 等价拆出。"""
import asyncio
import contextlib
import json
import logging
import os
import re
import sys
import threading
import time
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Callable

import anyio
from langgraph.checkpoint.base import BaseCheckpointSaver

from .. import (approval, config, connectors, context_summary, custom_tools,
                db, limits, packs, sessions, skills, telemetry, usage,
                tools_admin)
from ..state import STATE

logger = logging.getLogger(__name__)

@asynccontextmanager
async def _open_postgres_checkpointer(url: str):
    """用连接池承载 checkpointer：数据库重启后由池自动换掉坏连接。"""
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    from server.topology_guard import validate_pool_limits
    cmin = getattr(config, "PG_CHECKPOINTER_POOL_MIN", 1)
    cmax = getattr(config, "PG_CHECKPOINTER_POOL_MAX", 8)
    validate_pool_limits(cmin, cmax, 1.0)
    pool = AsyncConnectionPool(
        url, min_size=cmin, max_size=cmax, open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0,
                "row_factory": dict_row},
        check=AsyncConnectionPool.check_connection)
    try:
        await pool.open(wait=True, timeout=10.0)
        saver = AsyncPostgresSaver(conn=pool)
        await saver.setup()  # 幂等建表
        yield saver
    finally:
        await pool.close()

async def _make_checkpointer() -> None:
    """按 CHECKPOINTER 配置创建 checkpointer（会话与审批中断现场的持久化层）。
    postgres 模式首次连接自动建表；连接失败时给出明确指引（fail-fast）。"""
    if config.CHECKPOINTER == "postgres":
        cm = _open_postgres_checkpointer(config.DATABASE_URL)
        try:
            STATE.checkpointer = await cm.__aenter__()
        except Exception as e:
            hint = ""
            if sys.platform == "win32":
                hint = ("（Windows 开发机不支持 postgres 模式：psycopg 异步与 "
                        "ProactorEventLoop 不兼容，请保持 CHECKPOINTER=memory，"
                        "到 Linux Docker 机器再启用）")
            raise RuntimeError(
                f"PostgreSQL checkpointer 连接失败: {e}{hint}。请确认已执行 "
                "docker compose -f docker/docker-compose.postgres.yml up -d，"
                "或将 .env 改回 CHECKPOINTER=memory") from e
        STATE.checkpointer_cm = cm
        logger.info(f"[agent] checkpointer: PostgresSaver @ {config.DATABASE_URL.split('@')[-1]}")
    else:
        from langgraph.checkpoint.memory import MemorySaver

        STATE.checkpointer = MemorySaver()
        logger.info("[agent] checkpointer: MemorySaver（进程内存，重启即丢；生产请改 CHECKPOINTER=postgres）")
    # v0.17.38 P0（spec 3.6）：统一包一层写提交终局校验——tombstoned 会话的
    # 一切 checkpoint 写入 fail-closed，在途图执行在下一个写点终止。
    # 纯委托代理；图编译期 ensure_valid_checkpointer 的 isinstance 校验经
    # 继承 BaseCheckpointSaver 满足（见 FencedCheckpointer 类注释）。
    STATE.checkpointer = FencedCheckpointer(STATE.checkpointer)

class FencedCheckpointer(BaseCheckpointSaver):
    """checkpoint 写提交前终局校验（v0.17.38 P0）：已删除会话（tombstone）的
    checkpoint 写入抛 SessionDeletedError——异常沿 astream_events 冒泡，
    stream_reply 以 error 事件收尾，在途执行终止（「删除后存储不增」的
    checkpoint 层栅栏，复核报告 §5 准入条件）。
    继承 BaseCheckpointSaver（普通 Generic 类，非 ABC、无抽象方法强制）：
    langgraph 在图编译期（StateGraph.compile → ensure_valid_checkpointer，
    langgraph/types.py）对 checkpointer 有 isinstance(BaseCheckpointSaver)
    校验（全量回归 test_build_agent_real_mode 暴露；此前只核查 Pregel 与
    create_react_agent，漏了该处）——继承即通过，委托设计不变。
    基类以 NotImplementedError 定义的其余公开方法会在类查找链上遮蔽
    __getattr__ 透传，故在类体之后批量改写为显式委托（见 _delegate_* 循环）。
    校验为进程内缓存优先的同步 SQLite 单键 SELECT——「校验→写入」之间
    无 await，单进程事件循环内原子（spec 3.7）。"""

    def __init__(self, inner) -> None:
        self._inner = inner
        # serde 对齐 inner（基类 __init__ 默认落 JsonPlusSerializer；Pregel
        # 写入序列化经 checkpointer.serde，须与被包装 saver 一致）
        super().__init__(serde=getattr(inner, "serde", None))

    def __getattr__(self, name) -> Any:
        return getattr(self._inner, name)

    @staticmethod
    def _check(config) -> None:
        sid = ((config or {}).get("configurable") or {}).get("thread_id", "")
        if sid and sessions.tombstoned(sid):
            raise sessions.SessionDeletedError(
                f"会话 {sid} 已删除，checkpoint 写入被拒（fail-closed）")

    async def aput(self, config, *args, **kwargs) -> Any:
        self._check(config)
        # N2 修复：透传 inner 返回值（BaseCheckpointSaver 契约 RunnableConfig，
        # langgraph aupdate_state/fork/bulk update 用返回值构造 next_config）
        return await self._inner.aput(config, *args, **kwargs)

    async def aput_writes(self, config, *args, **kwargs) -> None:
        self._check(config)
        await self._inner.aput_writes(config, *args, **kwargs)

    def put(self, config, *args, **kwargs) -> Any:
        self._check(config)
        return self._inner.put(config, *args, **kwargs)

    def alist(self, *args, **kwargs) -> Any:
        """N3 修复：基类 alist 是 async generator——生成器直传，不得经
        _delegate_async 包装成 coroutine（aget_state_history 等历史回溯
        路径直接 async for，coroutine 无 __aiter__）。"""
        return self._inner.alist(*args, **kwargs)

    def put_writes(self, config, *args, **kwargs) -> None:
        self._check(config)
        self._inner.put_writes(config, *args, **kwargs)

    def with_allowlist(self, *args, **kwargs) -> "FencedCheckpointer":
        """评审 C1（v0.17.38）：langgraph 在 LANGGRAPH_STRICT_MSGPACK=true 时经
        checkpointer.with_allowlist(...) 取「allowlist 包装的 saver」——裸透传
        inner 会返回无栅栏对象，该路径的 checkpoint 写静默绕过 tombstone 校验。
        重套 FencedCheckpointer，栅栏语义在任何派生 saver 上一致。"""
        return FencedCheckpointer(self._inner.with_allowlist(*args, **kwargs))

def _delegate_sync(name) -> Callable[..., Any]:
    def m(self, *args, **kwargs) -> Any:
        return getattr(self._inner, name)(*args, **kwargs)
    m.__name__ = name
    return m

def _delegate_async(name) -> Callable[..., Any]:
    async def m(self, *args, **kwargs) -> Any:
        return await getattr(self._inner, name)(*args, **kwargs)
    m.__name__ = name
    return m

async def close_checkpointer() -> None:
    """应用退出时关闭 PostgresSaver 连接（lifespan 里调用）。"""
    if STATE.checkpointer_cm is not None:
        await STATE.checkpointer_cm.__aexit__(None, None, None)
        STATE.checkpointer_cm = None

for _n in ("get", "get_tuple", "list", "delete_thread", "delete_for_runs",
           "copy_thread", "prune", "get_delta_channel_history",
           "get_next_version"):
    setattr(FencedCheckpointer, _n, _delegate_sync(_n))
for _n in ("aget", "aget_tuple", "adelete_thread",
           "adelete_for_runs", "acopy_thread", "aprune",
           "aget_delta_channel_history"):
    setattr(FencedCheckpointer, _n, _delegate_async(_n))
