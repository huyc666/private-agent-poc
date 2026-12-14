"""agent.state: 从 server/agent.py 等价拆出。"""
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

_reload_lock = threading.Lock()

_session_locks: dict[str, asyncio.Lock] = {}

_SESSION_LOCKS_MAX = 1000  # 锁表阈值：超过时清理未持有项（防长运行内存膨胀）

def session_lock(session_id: str) -> asyncio.Lock:
    """取该会话的 asyncio 锁（惰性创建）。调用方用 async with 持锁执行整轮对话。"""
    if len(_session_locks) >= _SESSION_LOCKS_MAX:
        for k in [k for k, v in _session_locks.items() if not v.locked()]:
            _session_locks.pop(k, None)
    return _session_locks.setdefault(session_id, asyncio.Lock())

_compact_cache: dict[str, dict] = {}   # session_id -> {"summary": 摘要文本, "count": 已摘要消息数}

_COMPACT_CACHE_MAX = 1000              # 摘要缓存上限（摘要可随时重算，超限丢弃最早的）

_SUMMARY_TMPL = (
    "你是会话上下文压缩器。下面是同一会话的「已有摘要」和「新落入窗口外的消息记录」。"
    "把它们合并为一份工作摘要（600 字以内），必须保留：① 用户的任务目标；② 已完成的"
    "工作与产物（文件名/下载链接/技能/工具/包名原样保留）；③ 关键决策与用户明确约定；"
    "④ 未完成事项与待办；⑤ 涉及的文档与数据要点。用简洁的条目式中文，不要评论，"
    "不要编造记录里没有的信息。\n\n"
    "【已有摘要】\n{old}\n\n【新落入窗口外的消息】\n{transcript}\n\n直接输出摘要："
)
