"""Agent 运行时：LangGraph 图装配 + checkpointer 生命周期 + 流式输出编排。

职责边界（v0.13.0 重构后）：
- 内核工具定义        → server/tools_builtin.py（安全边界最小集合）
- 管理类工具与装配清单 → server/tools_admin.py（技能/自定义工具/领域包/多 Agent）
- Mock 演示剧本       → server/mock.py（与生产链路隔离）
- 进程级运行时状态     → server/state.py 的 STATE（AppState）
- 审批门              → server/approval.py 的 require_approval
本文件只负责：MCP 工具加载、Agent 图构建/热重载、checkpointer 生命周期、SSE 流式编排。

真实模式：连接 vLLM 的 OpenAI 兼容接口（工具调用走 hermes parser）。
Mock 模式：MOCK_LLM=true 时不依赖任何 GPU/模型，用于验证全链路。
"""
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

from . import (approval, config, connectors, context_summary, custom_tools, db,
               limits, packs, sessions, skills, telemetry, usage, tools_admin)
from .state import STATE
# FencedCheckpointer 继承基类以满足 langgraph 图编译期的 isinstance 校验
# （ensure_valid_checkpointer）；langgraph 为服务端硬依赖（requirements 固定）
from langgraph.checkpoint.base import BaseCheckpointSaver

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------- 出处块解析

_CITE_TAG = re.compile(r"<kb-citations>(\[.*?\])</kb-citations>", re.S)

# 工作流进度事件白名单（v0.17.46，PLAN 4.1）：仅透传名称为 wf_progress 的
# custom event，且只保留下列字段——其余 custom event 与字段一律忽略，
# 防止任意事件/任意字段注入用户可见流。
_WF_PROGRESS_NAME = "wf_progress"
_WF_PROGRESS_FIELDS = ("instance_id", "definition", "step", "step_index",
                       "total_steps", "status", "detail")

# 内部子图/草稿生成的模型 token 不进入用户可见流：多 Agent worker 用
# ma_worker，编排与草稿用 orchestration；工具事件与最终结果仍照常透出。
_INTERNAL_MODEL_TAGS = frozenset({"ma_worker", "orchestration"})


def parse_citations(text: str) -> tuple[str, list | None]:
    """从知识库检索工具输出剥离机器可读出处块（v0.17.25，PLAN 2.2）。

    工具输出 = 人读条文 + 尾部 <kb-citations>[...]</kb-citations>。本函数
    拆出两部分：给人看的文本（SSE/落库用，不再含标签）与 citations 结构
    （经服务端解析后以独立 SSE 事件直推前端出处卡片——出处数据不经模型
    转写，链接参数可信）。坏 JSON / 非 list 视为无出处，原样保留输出。"""
    m = _CITE_TAG.search(text)
    if not m:
        return text, None
    try:
        cites = json.loads(m.group(1))
    except ValueError:
        return text, None
    if not isinstance(cites, list):
        return text, None
    return (text[:m.start()] + text[m.end():]).rstrip(), cites


# ---------------------------------------------------------------- MCP 工具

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


# ---------------------------------------------------------------- Agent 构建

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
        + config.KB_QA_PROMPT)
    STATE.agent = create_react_agent(STATE.llm, tools, prompt=_dynamic_prompt,
                                     checkpointer=STATE.checkpointer,
                                     pre_model_hook=_pre_model_hook)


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

    from . import auth
    from . import memories

    system = getattr(STATE, "system_prompt_static", "") or (
        config.SYSTEM_PROMPT + skills.skill_index_prompt()
        + config.UPLOAD_PROMPT + config.WORKFLOW_PROMPT
        + config.KB_QA_PROMPT)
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
    await _make_checkpointer()
    _rebuild_graph()
    logger.info(f"[agent] 已连接模型 {config.MODEL_NAME} @ {config.LLM_BASE_URL}，工具: {STATE.tool_names}")


@asynccontextmanager
async def _open_postgres_checkpointer(url: str):
    """用连接池承载 checkpointer：数据库重启后由池自动换掉坏连接。"""
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    pool = AsyncConnectionPool(
        url, min_size=1, max_size=8, open=False,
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


# 基类 BaseCheckpointSaver 的其余公开方法（NotImplementedError 占位）批量
# 改写为对 inner 的显式委托——包装后读写路径行为与被包装 saver 完全一致。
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


for _n in ("get", "get_tuple", "list", "delete_thread", "delete_for_runs",
           "copy_thread", "prune", "get_delta_channel_history",
           "get_next_version"):
    setattr(FencedCheckpointer, _n, _delegate_sync(_n))
for _n in ("aget", "aget_tuple", "adelete_thread",
           "adelete_for_runs", "acopy_thread", "aprune",
           "aget_delta_channel_history"):
    setattr(FencedCheckpointer, _n, _delegate_async(_n))


async def close_checkpointer() -> None:
    """应用退出时关闭 PostgresSaver 连接（lifespan 里调用）。"""
    if STATE.checkpointer_cm is not None:
        await STATE.checkpointer_cm.__aexit__(None, None, None)
        STATE.checkpointer_cm = None


_reload_lock = threading.Lock()


def maybe_reload_custom_tools() -> None:
    """自定义工具/领域包/沙箱可达性/技能文件有变化时重建图（每轮对话开头检查，开销可忽略）。
    加锁串行化：并发会话同时检测到变化时只重建一次；调用方应经
    asyncio.to_thread 调用（沙箱探测是同步网络 IO，不能阻塞事件循环）。"""
    with _reload_lock:
        if (custom_tools.signature(), custom_tools._sandbox_up(),
                packs.packs_signature(), skills.signature(),
                connectors.signature()) != STATE.custom_sig:
            logger.info("[agent] 检测到自定义工具/领域包/沙箱/技能/连接器变化，重新绑定工具")
            _rebuild_graph()


def _extract_interrupt(state) -> dict | None:
    """从 LangGraph 状态中取出待审批中断（如有）。"""
    try:
        for task in state.tasks:
            for intr in getattr(task, "interrupts", None) or []:
                if isinstance(intr.value, dict) and intr.value.get("kind") == "approval":
                    return intr.value
    except Exception:
        pass
    return None


# ---------------------------------------------------------------- 流式输出

# ---- 同会话串行化（v0.16.4，v0.17.1 加固跨进程）----
# 对话本质串行：同一 session_id 的并发请求会导致 checkpointer 状态写冲突、
# 对话记录交错。本锁是**进程内快速路径**（同一进程内互斥，避免频繁写库）；
# 跨进程互斥由 main.py 配合的 STATE_DB 分布式租约（server/session_lock.py）承担。
_session_locks: dict[str, asyncio.Lock] = {}
_SESSION_LOCKS_MAX = 1000  # 锁表阈值：超过时清理未持有项（防长运行内存膨胀）


def session_lock(session_id: str) -> asyncio.Lock:
    """取该会话的 asyncio 锁（惰性创建）。调用方用 async with 持锁执行整轮对话。"""
    if len(_session_locks) >= _SESSION_LOCKS_MAX:
        for k in [k for k, v in _session_locks.items() if not v.locked()]:
            _session_locks.pop(k, None)
    return _session_locks.setdefault(session_id, asyncio.Lock())


# ---------------------------------------------------------------- 上下文压缩
# v0.17.7：历史超阈值时「窗口外旧消息 → 滚动摘要」，只改模型视野（pre_model_hook
# 产出 llm_input_messages），checkpointer 原始历史完整保留（界面恢复/审计不受影响）。
# 触发条件按 token 估算而非轮数（纯聊天一轮几百 token，读一次文档就是几千，方差太大）。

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
        cache = _compact_cache.get(session_id)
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
                _compact_cache[session_id] = cache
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
        resp = await STATE.llm.ainvoke(_SUMMARY_TMPL.format(
            old=cache.get("summary") or "（无）", transcript=transcript))
        text = _msg_text(resp).strip()
        if text:
            if len(_compact_cache) >= _COMPACT_CACHE_MAX:
                for k in list(_compact_cache)[:_COMPACT_CACHE_MAX // 2]:
                    _compact_cache.pop(k, None)
            saved = True
            try:
                saved = await asyncio.to_thread(
                    context_summary.save, session_id, text, cut, generation)
            except Exception as e:
                logger.warning(f"[agent] 持久化摘要失败（仅保留进程内缓存）: {e}")
            if saved:
                _compact_cache[session_id] = {"summary": text, "count": cut}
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

    from . import config as _cfg   # 局部别名：形参 config 会遮蔽模块名
    msgs = state.get("messages") or []
    sid = ""
    try:
        sid = (config or {}).get("configurable", {}).get("thread_id", "")
    except Exception:
        pass
    trigger = int(_cfg.CONTEXT_MAX_TOKENS * _cfg.CONTEXT_COMPACT_RATIO)
    view = list(msgs)
    cache = _compact_cache.get(sid)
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


async def stream_reply(messages: list[dict], session_id: str = "default",
                       user_id: str = "anonymous", run_id: str = "",
                       generation: int | None = None,
                       identity: "usage.Identity | None" = None,
                       resume_aid: str = "") -> AsyncIterator[dict]:
    """yield SSE 事件 dict：
    {"type":"token","content":...} / {"type":"tool",...} / {"type":"approval_required",...}
    / {"type":"done","usage":{...}} / {"type":"error"}

    generation（v0.17.38 P0，spec 3.4）：chat 开场绑定的会话代际。非 None 时
    在三类提交点做终局校验（旧代际 fail-closed 以 error 事件收尾）：
    每轮模型调用前 / 审批创建前 / 批准决议 resume 前（危险工具实际执行点）。
    None = 非会话态调用方（测试/回放）不栅栏。

    identity（v0.17.39，spec 3.3）：chat 端点由中间件解析结果构造的请求级
    不可变身份快照；注入 current_identity 后执行层（current_role/
    current_department）只读快照、与 HTTP 层同源。None = 非对话调用方，
    执行层维持既有契约（按 current_user 查本地表）。

    resume_aid（v0.35.0，spec approval-async）：后台 worker 恢复一条已批准
    的审批。非空时首个 payload 直接是 Command(resume={"approve": True})，
    messages 可为空；审批轮不再同步等待，遇 interrupt 即挂起返回。
    """
    # token 计量与审批身份上下文：UsageCallback / create_approval 读取这三个值做归属
    # （用户/会话/任务）——必须在 Mock 分支之前设置，Mock 演示剧本同样走审批流
    usage.current_user.set(user_id)
    usage.current_session.set(session_id)
    usage.current_run.set(run_id)
    # 代际栅栏快照（v0.17.44）：编排引擎在工具内部每步/每次模型调用前读取
    # 本 ContextVar，不依赖调用栈恰好共享局部变量。
    usage.current_generation.set(generation)
    # 请求级身份快照（v0.17.39）：ContextVar 并发隔离——asyncio 任务创建时
    # 复制上下文，本请求的 set 不泄漏给其他会话；非对话调用方传 None 即复位
    usage.current_identity.set(identity)

    def _fenced_off() -> bool:
        """代际终局校验：会话已删/代际过期 → True（fail-closed，调用方中止）。
        同步 SQLite 单键 SELECT，main 事件循环已用 to_thread 调用 stream 之外
        的写路径；此处为轮级低频调用，直查可接受（同 FencedCheckpointer 口径）。"""
        return generation is not None and not sessions.fence_ok(session_id, generation)

    if config.MOCK_LLM:
        if _fenced_off():
            # O1 修复（外部复验，用户裁决）：mock 演示流同样过代际 fencing——
            # 在途删除后不产出（与真实模型路径同口径，fail-closed）
            yield {"type": "error", "content": "会话已被删除，本轮回复已中止"}
            return
        from . import mock
        # v0.17.41 栅栏收口：演示内审批创建同样走代际栅栏（会话态两值在作用域内）
        async for ev in mock.mock_stream(messages[-1]["content"] if messages else "",
                                         session_id=session_id,
                                         generation=generation):
            yield ev
        return

    from langgraph.types import Command

    # 6.8 口径 B：run 墙钟起点——Mock 分支之后、任何真实模型工作之前，
    # 覆盖热加载、压缩、审批等待与全部终态路径（spec §2.1/§2.4）。
    started_at = time.time()
    started_mono = usage._mono()
    recorded = False
    watchdog: asyncio.Task | None = None
    timed_out = False

    async def _record_run(finished_mono: float, status: str) -> None:
        """终态落账：ok/error 在 yield 终态事件之前 await；内存标志保证一个 run
        只尝试写一次（finally 不重试）。异常只记类型名，绝不外泄、不阻塞主链路。"""
        nonlocal recorded
        if recorded:
            return
        recorded = True
        if watchdog is not None and not watchdog.done():
            watchdog.cancel()
        if not run_id:
            return
        try:
            # 客户端断连时此协程处于 anyio 取消域，取消会被逐轮重投，取消域内
            # 的 await 会立即中止（to_thread 的写因此丢失）；shield 让落账跑完，
            # 之后取消照常向上传播。
            with anyio.CancelScope(shield=True):
                await asyncio.to_thread(
                    usage.record_run, run_id, user_id, session_id, started_at,
                    time.time(),
                    max(0, int((finished_mono - started_mono) * 1000)), status)
        except Exception as e:
            logger.warning("[agent] run 墙钟落账失败: %s", type(e).__name__)

    current_task = asyncio.current_task()

    async def _wall_watchdog() -> None:
        nonlocal timed_out
        try:
            await asyncio.sleep(config.CHAT_TURN_TIMEOUT)
        except asyncio.CancelledError:
            return
        timed_out = True
        if current_task is not None:
            current_task.cancel()

    watchdog = asyncio.create_task(_wall_watchdog())

    try:
        # 自定义工具有变化时免重启热加载；探测含同步网络 IO，放到线程执行避免阻塞事件循环
        await asyncio.to_thread(maybe_reload_custom_tools)

        run_config = {
            "configurable": {"thread_id": session_id},
            "callbacks": telemetry.langchain_callbacks(),
            "recursion_limit": config.AGENT_RECURSION_LIMIT,
        }
        payload = {"messages": messages}
        # v0.35.0：后台恢复——首个 payload 是批准决议，直接推进中断现场
        if resume_aid:
            # v0.36.0 fail-closed：中断现场必须真实存在，否则 Command(resume=...)
            # 会在空会话上起一轮全新推理（模型拿到空消息列表回一句问候），
            # 并把「什么都没执行」记成执行完成。常见触发：CHECKPOINTER=memory
            # 时服务重启丢了现场，或管理员对一条本就没有图上下文的审批点了重试。
            try:
                pre_state = await STATE.agent.aget_state(run_config)
                pre_intr = _extract_interrupt(pre_state)
            except Exception:
                pre_intr = None
            if pre_intr is None:
                await _record_run(usage._mono(), "error")
                yield {"type": "error",
                       "content": ("审批对应的中断现场已不存在（服务可能重启过或"
                                   "会话已失效），本次无法自动续跑，请重新发起该操作。")}
                return
            payload = Command(resume={"approve": True})
        # 上下文压缩（v0.17.7）：轮前检查历史是否超阈值，超则滚动摘要（独立调用，
        # 不进主流事件流）；模型视野由 _pre_model_hook 在每次模型调用前裁剪
        await prepare_compaction(session_id, generation or 0)
        # 最近工具调用名（仅用于递归超限时的诊断日志，最多保留 12 个）
        recent_tools: list[str] = []

        for _round in range(5):  # 一次对话最多 5 轮审批，防死循环
            if _fenced_off():
                # 每轮模型调用前校验（spec 3.4.1）：已删除/代际过期不再烧模型调用，
                # checkpoint 层 FencedCheckpointer 兜底
                await _record_run(usage._mono(), "error")
                yield {"type": "error", "content": "会话已被删除，本轮回复已中止"}
                return
            try:
                async with contextlib.aclosing(STATE.agent.astream_events(
                        payload, config=run_config, version="v2")) as events:
                  async for event in events:
                    kind = event["event"]
                    if kind == "on_chat_model_stream":
                        if any(t in _INTERNAL_MODEL_TAGS
                               for t in event.get("tags", [])):
                            continue
                        chunk = event["data"]["chunk"]
                        # 推理模型的思维链（deepseek-reasoner/v4 类返回
                        # reasoning_content）：透出为 reasoning 事件供前端展示
                        # 参考；不落库正文（落库仍只收 token）
                        rc = (chunk.additional_kwargs or {}).get("reasoning_content")
                        if rc:
                            yield {"type": "reasoning", "content": rc}
                        if chunk.content:
                            yield {"type": "token", "content": chunk.content}
                    elif kind == "on_tool_start":
                        recent_tools.append(event.get("name", "?"))
                        del recent_tools[:-12]
                        yield {"type": "tool", "status": "start",
                               "name": event.get("name", "?")}
                    elif kind == "on_tool_end":
                        output = event["data"].get("output")
                        text = getattr(output, "content", output)
                        # 知识库检索工具输出尾部的机器可读出处块：剥离后以独立
                        # citations 事件直推前端（v0.17.25），工具文本不含标签；
                        # 截断在剥离之后进行，出处行保持完整
                        clean, cites = parse_citations(str(text))
                        if cites:
                            yield {"type": "citations", "citations": cites}
                        yield {"type": "tool", "status": "end",
                               "name": event.get("name", "?"),
                               "result": clean[:2000]}
                    elif kind == "on_custom_event":
                        # 工作流进度（v0.17.46，PLAN 4.1）：仅透传 wf_progress，
                        # 且只保留白名单字段；其余 custom event 一律忽略（防注入）
                        if event.get("name") != _WF_PROGRESS_NAME:
                            continue
                        data = event.get("data") or {}
                        if not isinstance(data, dict):
                            continue
                        progress = {k: data[k] for k in _WF_PROGRESS_FIELDS if k in data}
                        if progress:
                            yield {"type": "progress", **progress}
            except sessions.SessionDeletedError:
                # 评审 C4（v0.17.38）：checkpoint 栅栏异常（FencedCheckpointer 抛出，
                # 在途图执行在写点死亡）须以删除中止文案收尾——落入通用分支会被
                # 误报为「模型调用失败」，与三处栅栏点口径不一致
                await _record_run(usage._mono(), "error")
                yield {"type": "error", "content": "会话已被删除，本轮回复已中止"}
                return
            except db.DatabaseUnavailable as e:
                # 运行期整库断连：与普通模型失败区分，前端可展示可重试文案；
                # 本轮终态记为 error（run 计量本身 best-effort）。
                logger.warning(f"[agent] 对话执行时数据库不可用: {e}")
                await _record_run(usage._mono(), "error")
                yield {"type": "error", "code": "database_unavailable",
                       "content": ("数据库暂不可用，本轮回复已中止，请稍后重试。")}
                return
            except limits.QuotaExceeded:
                await _record_run(usage._mono(), "error")
                yield {"type": "error", "code": "quota_exceeded",
                       "content": "费用配额已用尽，请联系管理员"}
                return
            except TimeoutError:
                await _record_run(usage._mono(), "error")
                yield {"type": "error", "code": "model_timeout",
                       "content": "模型请求超时，请稍后重试或缩短问题范围"}
                return
            except Exception as e:
                # resume 轮抛错：executed_at 不标记，记录保持「已批准但未执行」
                # （审计可见，绝不让失败被误报为已执行）
                # 全项目评审问题1：SSE 直达用户，不回显原始异常文本（P1-3 约定：
                # 可能携带绝对路径/DATABASE_URL 等部署细节），细节仅进服务端日志
                if type(e).__name__ == "APITimeoutError":
                    await _record_run(usage._mono(), "error")
                    yield {"type": "error", "code": "model_timeout",
                           "content": "模型请求超时，请稍后重试或缩短问题范围"}
                    return
                if type(e).__name__ == "GraphRecursionError":
                    # 单轮工具调用轮次超限：记录最近工具链，便于定位循环
                    logger.error(
                        "[agent] 单轮递归超限 limit=%s tools=%s: %s",
                        config.AGENT_RECURSION_LIMIT,
                        " > ".join(recent_tools) or "(无工具调用)", e)
                else:
                    logger.error(f"[agent] 模型调用失败: {e}")
                await _record_run(usage._mono(), "error")
                hint = ("本轮工具调用轮次过多，请把请求拆成更小的步骤后重试"
                        if type(e).__name__ == "GraphRecursionError" else
                        "请稍后重试或联系管理员")
                yield {"type": "error",
                       "content": f"模型调用失败（{type(e).__name__}），{hint}"}
                return
            if resume_aid:
                # 后台恢复轮跑完（未抛错）：标记 executed_at（审计区分「已批准已执行」
                # 与「已批准但执行丢失」）；worker 随后置 resume_state='done'
                try:
                    await asyncio.to_thread(approval.mark_executed, resume_aid)
                except db.DatabaseUnavailable as e:
                    # 执行已经发生，不能因审计标记写失败把结果改判为失败；
                    # 交由 worker/运维在恢复后核对。
                    logger.warning(
                        f"[agent] 审批 {resume_aid} 执行完成但标记失败: {e}")
                resume_aid = ""

            # 检查是否因危险操作审批而中断
            try:
                state = await STATE.agent.aget_state(run_config)
                intr = _extract_interrupt(state)
            except Exception:
                intr = None
            if intr is None:
                break

            tool = intr.get("tool", "?")
            args = intr.get("args", {})
            # 审批创建点校验（spec 3.4.2，报告验收 2）：会话已删/代际过期 →
            # 不创建 pending（fail-closed），本轮中止
            if generation is not None:
                aid = approval.create_approval_fenced(session_id, generation, tool, args)
                if aid is None:
                    await _record_run(usage._mono(), "error")
                    yield {"type": "error", "content": "会话已被删除，本轮回复已中止"}
                    return
            else:
                aid = approval.create_approval(tool, args)
            yield {"type": "approval_required", "approval_id": aid,
                   "tool": tool, "args": args}
            # v0.35.0 挂起即返回：审批人可能数小时后才处理，本协程不能一直占着
            # SSE 连接与会话租约。决议由后台 worker 认领并 resume 中断现场
            # （approval_worker.resume_once）。决议/删除的竞争校验由 worker 侧
            # 的代际栅栏（FencedCheckpointer + sessions.fence_ok）承担。
            await _record_run(usage._mono(), "ok")
            yield {"type": "approval_pending", "approval_id": aid, "tool": tool}
            return

        # done 事件携带本次任务与本会话的 token 消耗（前端展示 + 调用方可自行累计）
        # 6.8：先落 run 墙钟再 yield，保证 done 内的 usage.run.wall_ms 与数据行同源。
        await _record_run(usage._mono(), "ok")
        # P2-1（评审 2026-11-10）：done 前的两次同步查库合并到一次 to_thread，
        # 不在事件循环线程执行；顺序仍是「先落账、后查询」，AC1 不受影响。
        try:
            run_usage, session_usage = await asyncio.to_thread(
                lambda: (usage.run_usage(run_id) if run_id else {},
                         usage.session_usage(session_id)))
        except db.DatabaseUnavailable as e:
            logger.warning(f"[agent] done 前用量查询失败（降级为空）: {e}")
            run_usage, session_usage = {}, {}
        yield {"type": "done", "usage": {
            "run": run_usage, "session": session_usage}}
    except limits.QuotaExceeded:
        await _record_run(usage._mono(), "error")
        yield {"type": "error", "code": "quota_exceeded",
               "content": "费用配额已用尽，请联系管理员"}
    except asyncio.CancelledError:
        if timed_out:
            if current_task is not None and hasattr(current_task, "uncancel"):
                current_task.uncancel()
            await _record_run(usage._mono(), "timeout")
            yield {"type": "error", "code": "turn_timeout",
                   "content": "本轮处理超过时间上限，已中止，请缩小问题范围后重试。"}
            return
        await _record_run(usage._mono(), "cancelled")
        raise
    except GeneratorExit:
        # 生成器被显式 aclose()（客户端断连/租约接管）→ 取消终态
        await _record_run(usage._mono(), "cancelled")
        raise
    except BaseException:
        # 未走终态捕获点的异常退出 → error 终态
        await _record_run(usage._mono(), "error")
        raise
