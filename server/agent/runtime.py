"""agent.runtime: 从 server/agent.py 等价拆出。"""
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

import server.agent.checkpointer as _checkpointer
import server.agent.compaction as _compaction
import server.agent.state as _state

async def load_mcp_tools() -> list:
    """拉起本地 MCP Server 与企业连接器（type=mcp）并汇总工具列表。

    每个 Server 独立 try：单个连接器配置错误/进程起不来只丢它自己的工具，
    不影响内置 local-tools 与其他连接器（spec 7.1 §2.3）。连接器工具在主进程
    侧包装执行前 RBAC——MCP 子进程取不到 contextvars 身份。
    全部失败时返回空列表（降级不阻断启动）。"""
    try:
        from langchain_mcp_adapters.client import MultiServerMCPClient
    except Exception as e:
        logger.error(f"[agent] MCP 工具加载失败（忽略，仅用内置工具继续）: {e}")
        return []
    servers: dict = {}
    try:
        servers["local-tools"] = {
            "command": sys.executable,
            "args": [str(config.MCP_SERVER_SCRIPT)],
            "transport": "stdio",
        }
    except Exception as e:
        logger.error(f"[agent] 内置 MCP Server 配置失败: {e}")
    try:
        servers.update(connectors.mcp_servers())
    except Exception as e:
        logger.warning(f"[agent] 连接器 MCP 配置加载失败（忽略）: {e}")
    if not servers:
        return []
    tools: list = []
    client = MultiServerMCPClient(servers)
    for name in servers:
        try:
            got = await client.get_tools(server_name=name)
        except Exception as e:
            logger.error(f"[agent] MCP 工具加载失败（server={name}，忽略）: {e}")
            continue
        if name != "local-tools":
            conn = connectors.get(name)
            if conn is not None:
                got = [connectors.guard_mcp_tool(t, conn) for t in got]
        tools.extend(got)
    return tools

def _rebuild_graph() -> None:
    """组装 内置 + MCP + 自定义 + 领域包工具 并重建 Agent 图。
    自定义工具/领域包变化时调用本函数即可免重启生效（checkpointer 复用，会话不丢）。
    同名工具先挂载者优先（内置 > MCP > 自定义 > 领域包）：ToolNode 按名做
    dict 赋值、后写静默覆盖先写，此前 pack 同名工具会无声遮蔽 custom/builtin
    版本且无人知晓（全项目评审问题2）——此处显式去重 + 告警，冲突可发现。"""
    # SEC-4（v0.17.32）：热重载前强制失效包扫描缓存并重新验签。此前 scan_packs
    # 缓存启动时的验签结果，运行中篡改包文件（mtime 变化触发热重载）后重载仍
    # 沿用旧验签——签名包退化为「启动时校验」。此处重扫即重验：篡改包在强制
    # 验签模式下变 invalid/unavailable，工具不再挂载（fail-closed）。
    packs.invalidate_scan_cache()
    connector_tool_list = connectors.http_tools()
    tools = tools_admin.builtin_langchain_tools() + connector_tool_list
    tools += list(STATE.mcp_tool_list)
    tools += custom_tools.load_langchain_tools()
    pack_tool_list = packs.load_pack_tools()
    tools += pack_tool_list
    seen: set[str] = set()
    deduped: list = []
    for t in tools:
        if t.name in seen:
            logger.warning(f"[agent] 工具名冲突：跳过后挂载的「{t.name}」"
                           "（保留先挂载版本；挂载顺序：内置 > 连接器 > MCP > 自定义 > 领域包）")
            continue
        seen.add(t.name)
        deduped.append(t)
    tools = deduped
    # 仅登记真正挂载进主图的 pack 工具（被冲突跳过者不进调研 worker 装配）
    _pack_ids = {id(p) for p in pack_tool_list}
    STATE.pack_tools = {t.name: t for t in tools if id(t) in _pack_ids}
    _connector_ids = {id(t) for t in connector_tool_list}
    STATE.connector_tools = {t.name: t for t in tools if id(t) in _connector_ids}
    STATE.tool_names = [t.name for t in tools]
    # 签名同时包含沙箱可达性/领域包状态/技能文件/连接器注册表：任一变化都会触发重绑
    STATE.custom_sig = (custom_tools.signature(), custom_tools._sandbox_up(),
                        packs.packs_signature(), skills.signature(),
                        connectors.signature())

    # 技能索引 = 内核 skills/ + 当前启用领域包的 skills/（禁用包后其技能随之消失）
    skills.reset_extra_dirs()
    packs.register_pack_skills()

    if config.MOCK_LLM or STATE.llm is None:
        return

    from langgraph.prebuilt import create_react_agent

    # checkpointer 是 interrupt 审批流的前提（中断现场需要落盘才能恢复）
    # 静态系统提示词 = 基础 + 通用技能索引 + 上传说明 + 知识库问答规范
    # （图重建时刷新）；领域包片段 PLAN 1.2 起随 _dynamic_prompt 按角色每轮
    # 注入（包级 RBAC 提示层）；本人专属技能索引按请求身份在 _dynamic_prompt
    # 里每轮动态注入（v0.17.9）
    STATE.system_prompt_static = (
        config.SYSTEM_PROMPT + skills.skill_index_prompt()
        + config.UPLOAD_PROMPT + config.WORKFLOW_PROMPT
        + config.KB_QA_PROMPT + config.UI_CARD_PROMPT
        + config.APPROVAL_TRIGGER_PROMPT)
    STATE.agent = create_react_agent(STATE.llm, tools, prompt=_dynamic_prompt,
                                     checkpointer=STATE.checkpointer,
                                     pre_model_hook=_compaction._pre_model_hook)

def _dynamic_prompt(state: dict) -> list:
    """动态系统提示词（v0.17.9）：静态部分 + 按当前请求身份注入的领域包片段
    （PLAN 1.2 包级 RBAC：按角色过滤受限包的 prompt.md）+ 专属技能索引与
    专属自定义工具索引（v0.17.12）。
    v0.20.0：用户记忆召回注入（PLAN 8.1）——新会话开场时按当前用户 ID
    查询启用记忆，筛选相关条目注入系统提示；注入量控制（默认 ≤2000 tokens，
    不挤压上下文窗口）。
    prompt callable 与 str prompt 同约定：state["messages"] 已是 pre_model_hook
    裁剪后的模型视野，返回 [SystemMessage] + messages。每轮模型调用执行一次，
    只扫描本人专属目录（通用索引已随图重建缓存，无重复扫描成本）。"""
    from langchain_core.messages import SystemMessage

    from .. import auth
    from .. import memories

    system = getattr(STATE, "system_prompt_static", "") or (
        config.SYSTEM_PROMPT + skills.skill_index_prompt()
        + config.UPLOAD_PROMPT + config.WORKFLOW_PROMPT
        + config.KB_QA_PROMPT + config.UI_CARD_PROMPT
        + config.APPROVAL_TRIGGER_PROMPT)
    fragments = packs.prompt_fragments(role=auth.current_role(),
                                       department=auth.current_department())
    if fragments:
        system += "\n\n" + fragments
    extra = skills.personal_index_prompt(skills.current_scope())
    if extra:
        system += extra
    tool_extra = custom_tools.personal_index_prompt()
    if tool_extra:
        system += tool_extra
    # 用户记忆召回注入（PLAN 8.1）
    identity = usage.current_identity.get()
    if identity is not None:
        try:
            max_tokens = int(os.environ.get("MEMORY_MAX_TOKENS", "2000"))
            items = memories.get_active(identity.username, limit_tokens=max_tokens)
            if items:
                # PLAN 8.3：按分类加权排序（preference > project > fact > context）
                CATEGORY_PRIORITY = {"preference": 0, "project": 1,
                                     "fact": 2, "context": 3}
                items.sort(key=lambda m: CATEGORY_PRIORITY.get(m["category"], 99))
                memory_lines = [f"- [{item['category']}] {item['content']}"
                                for item in items]
                system += f"\n\n---\n\n用户记忆（{len(items)} 条）：\n" + "\n".join(memory_lines)
                if len(items) < len(memories.list_all(identity.username, enabled=1)):
                    total = len(memories.list_all(identity.username, enabled=1))
                    system += f"\n（共 {total} 条，仅显示最近 {len(items)} 条）"
        except Exception as e:
            logger.warning(f"[agent] 记忆召回失败（{type(e).__name__}），不影响对话")
    msgs = state.get("messages") or []
    return [SystemMessage(content=system)] + list(msgs)

async def build_agent() -> None:
    """在应用启动时调用一次。Mock 模式下只登记工具名。"""
    # 启动即打印压缩配置（评审 P3：阈值配错/忘配时在日志一眼可见，不必等触发）
    if config.CONTEXT_COMPACT_ENABLED:
        logger.info(f"[agent] 上下文压缩：触发线 "
                    f"{int(config.CONTEXT_MAX_TOKENS * config.CONTEXT_COMPACT_RATIO):,} tokens"
                    f"（窗口 {config.CONTEXT_MAX_TOKENS:,} × {config.CONTEXT_COMPACT_RATIO:g}），"
                    f"近窗 {config.CONTEXT_RECENT_TOKENS:,}")
    STATE.mcp_tool_list = []
    if config.MCP_ENABLED:
        STATE.mcp_tool_list = await load_mcp_tools()
        STATE.mcp_tools = {t.name: t for t in STATE.mcp_tool_list}

    if config.MOCK_LLM:
        _rebuild_graph()
        logger.info("[agent] MOCK_LLM=true，使用 Mock 模式（不连接模型）")
        return

    from langchain_core.messages import AIMessageChunk
    from langchain_openai import ChatOpenAI

    class _ReasoningChatOpenAI(ChatOpenAI):
        """ChatOpenAI + DeepSeek 风格思维链透传（v0.17.7）。
        langchain-openai 的通用转换器会丢弃 delta.reasoning_content（其文档明示
        「reasoning 字段不提取，请用 provider 专属子类」），而思维链是前端
        「💭 思考过程」展示的数据来源。这里以最小侵入把该字段挂回
        AIMessageChunk.additional_kwargs，供 agent 流式管线透出 reasoning 事件。
        覆盖的是私有转换方法：升级 langchain-openai 后需复核签名。"""

        def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class,
                                               base_generation_info) -> Any:
            gen = super()._convert_chunk_to_generation_chunk(
                chunk, default_chunk_class, base_generation_info)
            if gen is not None and isinstance(gen.message, AIMessageChunk):
                choices = chunk.get("choices") or []
                delta = (choices[0].get("delta") or {}) if choices else {}
                rc = delta.get("reasoning_content")
                if rc:
                    gen.message.additional_kwargs["reasoning_content"] = rc
            return gen

        async def _check_quota_before_llm(self) -> None:
            try:
                await asyncio.to_thread(
                    limits.check_quota, usage.current_user.get() or "anonymous")
            except db.DatabaseUnavailable as exc:
                raise limits.QuotaExceeded("quota store unavailable") from exc

        async def _agenerate(self, *args, **kwargs):
            await self._check_quota_before_llm()
            return await super()._agenerate(*args, **kwargs)

        async def _astream(self, *args, **kwargs):
            await self._check_quota_before_llm()
            async for chunk in super()._astream(*args, **kwargs):
                yield chunk

    STATE.llm = _ReasoningChatOpenAI(
        model=config.MODEL_NAME,
        base_url=config.LLM_BASE_URL,
        api_key=config.LLM_API_KEY,
        temperature=config.TEMPERATURE,
        max_tokens=config.MAX_TOKENS,
        timeout=config.LLM_REQUEST_TIMEOUT,
        max_retries=config.LLM_MAX_RETRIES,
        streaming=True,
        stream_usage=True,  # 流式末帧携带 usage_metadata，token 计量依赖
        callbacks=[usage.UsageCallback().handler],  # 挂在 LLM 上：主 Agent 与 worker 全覆盖
    )
    await _checkpointer._make_checkpointer()
    _rebuild_graph()
    logger.info(f"[agent] 已连接模型 {config.MODEL_NAME} @ {config.LLM_BASE_URL}，工具: {STATE.tool_names}")

def maybe_reload_custom_tools() -> None:
    """自定义工具/领域包/沙箱可达性/技能文件有变化时重建图（每轮对话开头检查，开销可忽略）。
    加锁串行化：并发会话同时检测到变化时只重建一次；调用方应经
    asyncio.to_thread 调用（沙箱探测是同步网络 IO，不能阻塞事件循环）。"""
    with _state._reload_lock:
        if (custom_tools.signature(), custom_tools._sandbox_up(),
                packs.packs_signature(), skills.signature(),
                connectors.signature()) != STATE.custom_sig:
            logger.info("[agent] 检测到自定义工具/领域包/沙箱/技能/连接器变化，重新绑定工具")
            _rebuild_graph()
