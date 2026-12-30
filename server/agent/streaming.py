"""agent.streaming: 从 server/agent.py 等价拆出。"""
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

from .. import (approval, capacity_metrics, config, connectors, context_summary,
                custom_tools, db, limits, model_admission, packs, sessions, skills,
                telemetry, usage, tools_admin, ui_cards)
from ..state import STATE

logger = logging.getLogger(__name__)

import server.agent.compaction as _compaction
import server.agent.runtime as _runtime

_CITE_TAG = re.compile(r"<kb-citations>(\[.*?\])</kb-citations>", re.S)

_WF_PROGRESS_NAME = "wf_progress"

_WF_PROGRESS_FIELDS = ("instance_id", "definition", "step", "step_index",
                       "total_steps", "status", "detail")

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
        from .. import mock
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
    ledger_t0 = time.monotonic()
    try:
        cm_waits = capacity_metrics.begin_turn()
    except Exception:
        cm_waits = []
    ledger_st: dict = {"graph_start_mono": None, "call_t0": None, "first_tok": None,
                       "ttft_ms": None, "gen_ms": 0.0, "tool_ms": 0.0, "open_tools": []}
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
        try:
            now_l = time.monotonic()
            turn_ms_l = (now_l - ledger_t0) * 1000.0
            entry_ms_l = ((ledger_st["graph_start_mono"] or now_l)
                          - (capacity_metrics.request_entry_mono() or ledger_t0)) * 1000.0
            called_model = (ledger_st["call_t0"] is not None
                            or ledger_st["ttft_ms"] is not None or cm_waits)
            ledger_obj = {
                "run_id": run_id, "session_id": session_id,
                "task_id": str(usage.current_task.get() or ""),
                "status": status,
                "entry_ms": round(max(0.0, entry_ms_l), 3),
                "model_wait_ms": round(sum(cm_waits), 3) if called_model else None,
                "model_wait_max_ms": round(max(cm_waits), 3) if cm_waits else (0.0 if called_model else None),
                "ttft_ms": (round(ledger_st["ttft_ms"], 3)
                            if ledger_st["ttft_ms"] is not None else None),
                "gen_ms": (round(ledger_st["gen_ms"], 3) if called_model else None),
                "tool_ms": round(ledger_st["tool_ms"], 3),
                "turn_ms": round(turn_ms_l, 3),
            }
            capacity_metrics.record_turn_ledger_safe(ledger_obj)
            if ledger_obj["ttft_ms"] is not None:
                capacity_metrics.record_histogram("turn_ttft_ms", ledger_obj["ttft_ms"])
            capacity_metrics.record_histogram("turn_total_ms", turn_ms_l)
        except Exception:
            logger.debug("[capacity] 阶段账本记录忽略异常", exc_info=False)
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
        await asyncio.to_thread(_runtime.maybe_reload_custom_tools)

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
        await _compaction.prepare_compaction(session_id, generation or 0)
        # 最近工具调用名（仅用于递归超限时的诊断日志，最多保留 12 个）
        recent_tools: list[str] = []

        for _round in range(5):  # 一次对话最多 5 轮审批，防死循环
            if ledger_st["graph_start_mono"] is None:
                ledger_st["graph_start_mono"] = time.monotonic()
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
                    if kind == "on_chat_model_start" and not any(
                            t in _INTERNAL_MODEL_TAGS for t in event.get("tags", [])):
                        ledger_st["call_t0"] = time.monotonic()
                        ledger_st["first_tok"] = None
                    elif kind == "on_chat_model_end" and not any(
                            t in _INTERNAL_MODEL_TAGS for t in event.get("tags", [])):
                        if ledger_st["call_t0"] is not None:
                            end_t = ledger_st["first_tok"] or ledger_st["call_t0"]
                            ledger_st["gen_ms"] += max(
                                0.0, (time.monotonic() - end_t) * 1000.0)
                            ledger_st["call_t0"] = None
                    elif kind == "on_chat_model_stream":
                        if any(t in _INTERNAL_MODEL_TAGS
                               for t in event.get("tags", [])):
                            continue
                        chunk = event["data"]["chunk"]
                        # 推理模型的思维链（deepseek-reasoner/v4 类返回
                        # reasoning_content）：透出为 reasoning 事件供前端展示
                        # 参考；不落库正文（落库仍只收 token）
                        rc = (chunk.additional_kwargs or {}).get("reasoning_content")
                        if rc or chunk.content:
                            if ledger_st["call_t0"] is None:
                                ledger_st["call_t0"] = time.monotonic()
                            if ledger_st["first_tok"] is None:
                                ft = time.monotonic()
                                ledger_st["first_tok"] = ft
                                if ledger_st["ttft_ms"] is None:
                                    ledger_st["ttft_ms"] = (ft - ledger_st["call_t0"]) * 1000.0
                        if rc:
                            yield {"type": "reasoning", "content": rc}
                        if chunk.content:
                            yield {"type": "token", "content": chunk.content}
                    elif kind == "on_tool_start":
                        ledger_st["open_tools"].append((event.get("name", "?"), time.monotonic()))
                        recent_tools.append(event.get("name", "?"))
                        del recent_tools[:-12]
                        yield {"type": "tool", "status": "start",
                               "name": event.get("name", "?")}
                    elif kind == "on_tool_end":
                        tname = event.get("name", "?")
                        for idx in range(len(ledger_st["open_tools"]) - 1, -1, -1):
                            if ledger_st["open_tools"][idx][0] == tname:
                                _, t_open = ledger_st["open_tools"].pop(idx)
                                dur_ms = max(0.0, (time.monotonic() - t_open) * 1000.0)
                                ledger_st["tool_ms"] += dur_ms
                                with contextlib.suppress(Exception):
                                    capacity_metrics.record_tool_duration(tname, dur_ms)
                                break
                        output = event["data"].get("output")
                        text = getattr(output, "content", output)
                        # 知识库检索工具输出尾部的机器可读出处块：剥离后以独立
                        # citations 事件直推前端（v0.17.25），工具文本不含标签；
                        # 截断在剥离之后进行，出处行保持完整
                        clean, cites = parse_citations(str(text))
                        if cites:
                            yield {"type": "citations", "citations": cites}
                        if event.get("name") == "render_ui_card":
                            clean, cards = ui_cards.parse_ui_cards(clean)
                            for card in cards:
                                yield {"type": "ui_card", "card": card}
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
            except model_admission.ModelAdmissionTimeout as e:
                await _record_run(usage._mono(), "error")
                yield {"type": "error", "code": e.code,
                       "content": "当前模型繁忙，请稍后重试",
                       "retry_after": e.retry_after_seconds}
                return
            except model_admission.ModelAdmissionUnavailable as e:
                await _record_run(usage._mono(), "error")
                yield {"type": "error", "code": e.code,
                       "content": "模型准入服务暂不可用，请稍后重试"}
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
    except model_admission.ModelAdmissionTimeout as e:
        await _record_run(usage._mono(), "error")
        yield {"type": "error", "code": e.code,
               "content": "当前模型繁忙，请稍后重试",
               "retry_after": e.retry_after_seconds}
    except model_admission.ModelAdmissionUnavailable as e:
        await _record_run(usage._mono(), "error")
        yield {"type": "error", "code": e.code,
               "content": "模型准入服务暂不可用，请稍后重试"}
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
