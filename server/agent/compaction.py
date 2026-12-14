"""agent.compaction: 从 server/agent.py 等价拆出。"""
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

import server.agent.state as _state

def _msg_text(msg) -> str:
    c = getattr(msg, "content", "")
    if isinstance(c, list):
        c = " ".join(str(p) for p in c)
    return str(c)

def _est_tokens(msg) -> int:
    """粗估单条消息 token：中日韩字符 ≈1 token/字，其余 ≈4 字符/token，加 8 壳开销。
    推理模型的思维链（additional_kwargs.reasoning_content）同样占用窗口，一并计入，
    否则推理型会话会低估触发时机。混合文本误差 ±30% 级别——触发线留了 40% 余量。"""
    c = _msg_text(msg)
    rc = str((getattr(msg, "additional_kwargs", None) or {}).get("reasoning_content", "") or "")
    text = c + rc
    if not text:
        return 8
    combined = text
    cjk = sum(1 for ch in combined if "\u4e00" <= ch <= "\u9fff")
    return cjk + (len(combined) - cjk) // 4 + 8

def _find_cut(msgs: list, budget_tokens: int) -> int:
    """从尾部向前保留 budget 内的消息，返回切割下标。
    成对完整性：切割点落在 ToolMessage 上时前移（避免工具结果悬空、其父
    AIMessage(tool_calls) 被裁掉导致 API 400）。"""
    total, i = 0, len(msgs)
    while i > 0:
        t = _est_tokens(msgs[i - 1])
        if total + t > budget_tokens and i < len(msgs):
            break
        total += t
        i -= 1
    while i < len(msgs) and getattr(msgs[i], "type", "") == "tool":
        i += 1
    return i

async def prepare_compaction(session_id: str, generation: int = 0) -> None:
    """轮前压缩：历史估算超阈值时，把窗口外新增消息滚动摘要进缓存。
    独立 LLM 调用（在主图事件流之外，不会向 SSE 漏事件/不产生假消息）；
    失败只回退纯窗口模式，不影响本轮对话。摘要写穿 STATE_DB，供多节点
    恢复同一模型视野（v0.59.0）。"""
    if not config.CONTEXT_COMPACT_ENABLED or STATE.agent is None or STATE.llm is None:
        return
    try:
        snap = await STATE.agent.aget_state({"configurable": {"thread_id": session_id}})
        msgs = snap.values.get("messages") or []
        if len(msgs) < 6:   # 过短没有压缩价值
            return
        cache = _state._compact_cache.get(session_id)
        if cache is None:
            try:
                persisted = await asyncio.to_thread(context_summary.get, session_id)
            except Exception as e:
                logger.warning(f"[agent] 读取持久化摘要失败（使用进程内缓存）: {e}")
                persisted = None
            if persisted:
                cache = {
                    "summary": persisted["summary"],
                    "count": persisted["count"],
                }
                _state._compact_cache[session_id] = cache
        cache = cache or {}
        total = sum(_est_tokens(m) for m in msgs)
        trigger = int(config.CONTEXT_MAX_TOKENS * config.CONTEXT_COMPACT_RATIO)
        if total <= trigger:
            return
        already = int(cache.get("count", 0))
        cut = _find_cut(msgs, config.CONTEXT_RECENT_TOKENS)
        if cut <= already:
            return
        seg_tokens = sum(_est_tokens(m) for m in msgs[already:cut])
        # 滞回：已有摘要且新增段不大时沿用旧摘要（避免每轮都烧一次摘要调用）
        if cache.get("summary") and seg_tokens < config.CONTEXT_SUMMARY_HYSTERESIS_TOKENS:
            return
        parts = []
        for m in msgs[already:cut]:
            role = getattr(m, "type", "?")
            text = _msg_text(m).strip()
            if getattr(m, "tool_calls", None):
                calls = ", ".join(c.get("name", "?") for c in m.tool_calls)
                parts.append(f"{role}: [调用工具 {calls}]")
            elif text:
                parts.append(f"{role}: {text[:300]}")
        transcript = "\n".join(parts) or "（无文本内容）"
        resp = await STATE.llm.ainvoke(_state._SUMMARY_TMPL.format(
            old=cache.get("summary") or "（无）", transcript=transcript))
        text = _msg_text(resp).strip()
        if text:
            if len(_state._compact_cache) >= _state._COMPACT_CACHE_MAX:
                for k in list(_state._compact_cache)[:_state._COMPACT_CACHE_MAX // 2]:
                    _state._compact_cache.pop(k, None)
            saved = True
            try:
                saved = await asyncio.to_thread(
                    context_summary.save, session_id, text, cut, generation)
            except Exception as e:
                logger.warning(f"[agent] 持久化摘要失败（仅保留进程内缓存）: {e}")
            if saved:
                _state._compact_cache[session_id] = {"summary": text, "count": cut}
                logger.info(f"[agent] 会话 {session_id} 上下文压缩：估算 {total} tokens 超阈值 "
                            f"{trigger}，已摘要前 {cut} 条消息（原始历史仍完整保留）")
            else:
                logger.warning(f"[agent] 会话 {session_id} 摘要代际已失效，丢弃本次压缩结果")
    except Exception as e:
        logger.warning(f"[agent] 上下文压缩失败（本轮回退纯窗口模式）: {e}")

async def _pre_model_hook(state: dict, config=None) -> dict:   # 参数名须为 config（RunnableCallable 按名注入）
    """pre_model_hook：每轮模型调用前改写模型视野。
    ① 命中摘要缓存时裁掉已摘要前缀、注入摘要 SystemMessage（尾部超触发线才裁）；
    ② 无摘要时总量超触发线才裁到近期窗口（否则全量保留）；
    ③ 切割点成对完整性同 _find_cut。
    返回 {"llm_input_messages": ...}——state 历史不动，只影响本次模型输入。"""
    from langchain_core.messages import SystemMessage

    from .. import config as _cfg   # 局部别名：形参 config 会遮蔽模块名
    msgs = state.get("messages") or []
    sid = ""
    try:
        sid = (config or {}).get("configurable", {}).get("thread_id", "")
    except Exception:
        pass
    trigger = int(_cfg.CONTEXT_MAX_TOKENS * _cfg.CONTEXT_COMPACT_RATIO)
    view = list(msgs)
    cache = _state._compact_cache.get(sid)
    if cache and cache.get("summary"):
        # 摘要分支：裁掉已摘要前缀注入摘要；尾部只在超过触发线时裁
        # （预算用触发线而非近期窗口——尾部是摘要未覆盖的新内容，误裁会丢）
        n = min(int(cache["count"]), len(msgs))
        view = [SystemMessage(content=(
            "[会话早期工作摘要（原始消息已归档；以下摘要用于延续上下文）]\n"
            + cache["summary"]))] + view[n:]
        tail = _find_cut(view[1:], trigger)
        view = [view[0]] + view[1 + tail:]
    else:
        # 无摘要分支：总量仍在模型窗口内（≤触发线）就全量保留——
        # 此前无条件裁到近期窗口，导致 8k~触发线 区间的历史既无摘要又被裁丢
        total = sum(_est_tokens(m) for m in view)
        if total > trigger:
            view = view[_find_cut(view, _cfg.CONTEXT_RECENT_TOKENS):]
    return {"llm_input_messages": view}
