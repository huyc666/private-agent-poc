"""审批后台执行器（v0.35.0，spec approval-async）。

职责：把「已批准但还没执行」的审批记录认领下来，在后台 resume LangGraph
中断现场，使执行不再依赖发起请求的 SSE 连接存活。

为什么必须 resume 而不是重放：`approval.require_approval` 的 `execute` 是
闭包（捕获工具实现、作用域、审批人身份等），脱离图上下文无法重建。

安全边界：
- 认领是单条原子 UPDATE（claim_for_resume），多 worker/多进程互斥；
- 失败不自动重试：置 resume_state='failed' + 审计，交给人工判断；
- resume 超时/异常一律 fail-closed，不产生半执行状态。
"""
import asyncio
import contextlib
import logging
import os

from . import (
    approval, audit, auth, config, db, instance, limits, session_lock,
    sessions, usage,
)
import server.agent.state as _agent_state
import server.agent.streaming as _agent_streaming

logger = logging.getLogger(__name__)
_ACTIVE_RESUMES: set[str] = set()

_loop_task: asyncio.Task | None = None
_wake: asyncio.Event | None = None  # 懒创建（须在事件循环内）


def _wake_event() -> asyncio.Event:
    global _wake
    if _wake is None:
        _wake = asyncio.Event()
    return _wake


def wake() -> None:
    """决议后主动唤醒 worker，避免最多一个轮询间隔的延迟。"""
    try:
        _wake_event().set()
    except RuntimeError:
        pass  # 无事件循环（测试/脚本）时忽略


def is_running() -> bool:
    """审批后台执行器是否存活（readiness 用）。"""
    task = _loop_task
    return task is not None and not task.done()


async def _notify(session_id: str, owner: str, action: str) -> None:
    """落一条会话通知（复用 8.4 通知表），失败不阻塞执行结论。"""
    try:
        from . import notifications
        await asyncio.to_thread(
            notifications.create, session_id, owner, "system", action[:120])
    except Exception as e:
        logger.warning("[approval-worker] 通知写入失败: %s", type(e).__name__)


def _resolve_identity_scope(owner: str) -> tuple[str, str]:
    """按审批发起者还原 (role, department)。

    连接器入站会话的 owner 形如 `connector:<name>[:<user>]`，不在 api_users
    表里，若按本地表查会 fallback 成 user/"" —— 这会把 inbound.role 配成
    approver 的连接器在后台 resume 时降权，导致工具 RBAC 拒绝。故先按
    前缀从连接器配置还原，其余走本地用户表（查不到即 user/""，fail-closed）。
    """
    if owner.startswith("connector:"):
        parts = owner.split(":")
        name = parts[1] if len(parts) > 1 else ""
        try:
            from . import connectors
            conn = connectors.get(name) if name else None
        except Exception:  # 连接器模块异常不影响 resume 主流程
            conn = None
        inbound = (conn or {}).get("inbound") or {}
        role = str(inbound.get("role") or "user")
        department = str(inbound.get("department") or "")
        return role, department
    user = auth.user_by_name(owner)
    return (user or {}).get("role") or "user", (user or {}).get("department") or ""


async def resume_once(aid: str) -> str:
    """在并发槽保护下认领并执行一条审批；无槽位时不认领。"""
    try:
        rec = await asyncio.to_thread(
            approval._query_one,
            "SELECT aid, user_id FROM approvals WHERE aid = ?", (aid,))
    except Exception as exc:
        logger.info("[approval-worker] 审批 %s 查询失败，稍后重试（%s）",
                    aid, type(exc).__name__)
        return "skipped"
    if not rec:
        return "skipped"
    owner = rec.get("user_id") or "anonymous"
    slot_lease = limits.SlotLease(owner, f"apr-{aid}")
    try:
        await slot_lease.__aenter__()
    except (limits.ConcurrencyLimit, db.DatabaseUnavailable) as e:
        logger.info("[approval-worker] 审批 %s 未获得并发槽（%s）",
                    aid, type(e).__name__)
        return "skipped"
    try:
        return await _resume_once_claimed(aid)
    finally:
        await slot_lease.__aexit__(None, None, None)


async def _resume_once_claimed(aid: str) -> str:
    """认领并执行一条审批。返回 "done" / "failed" / "skipped"。"""
    if not await asyncio.to_thread(approval.claim_for_resume, aid):
        return "skipped"

    _ACTIVE_RESUMES.add(aid)
    lost = {"value": False}
    stop_heartbeat = asyncio.Event()

    async def _heartbeat() -> None:
        while True:
            try:
                await asyncio.wait_for(
                    stop_heartbeat.wait(), timeout=instance.APPROVAL_RESUME_HEARTBEAT)
                return
            except asyncio.TimeoutError:
                pass
            if not await asyncio.to_thread(approval.renew_resume, aid):
                lost["value"] = True
                logger.warning(
                    "[approval-worker] 审批 %s resume 所有权已被接管", aid)
                return

    heartbeat_task = asyncio.create_task(_heartbeat())

    rec = await asyncio.to_thread(
        approval._query_one,
        "SELECT aid, tool, user_id, session_id FROM approvals WHERE aid = ?", (aid,))
    if not rec:
        await asyncio.to_thread(approval.mark_resume_failed, aid, "记录丢失")
        stop_heartbeat.set()
        await asyncio.gather(heartbeat_task, return_exceptions=True)
        _ACTIVE_RESUMES.discard(aid)
        return "failed"

    session_id = rec.get("session_id") or ""
    owner = rec.get("user_id") or "anonymous"
    tool = rec.get("tool") or ""
    if not session_id:
        logger.warning("[approval-worker] 审批 %s 无 session_id，无法 resume", aid)
        await asyncio.to_thread(approval.mark_resume_failed, aid, "无会话")
        stop_heartbeat.set()
        await asyncio.gather(heartbeat_task, return_exceptions=True)
        _ACTIVE_RESUMES.discard(aid)
        return "failed"

    role, department = await asyncio.to_thread(_resolve_identity_scope, owner)
    identity = usage.Identity(username=owner, role=role,
                              department=department, auth_source="approval-worker")

    run_id = f"apr-{aid}"
    collected: list[str] = []
    error_text = ""
    fence_gen: int | None = None
    pending_aid = ""
    pending_tool = tool
    done_reserved = False
    try:
        async with asyncio.timeout(config.APPROVAL_RESUME_TIMEOUT):
            # 与 chat 路径同口径：会话锁 + 租约 + 代际栅栏。会话已被删除时
            # fence_value 为 None，直接放弃（fail-closed，不写脏数据）。
            async with _agent_state.session_lock(session_id):
                lease = session_lock.SessionLease(
                    session_id, f"{run_id}@{os.getpid()}")
                await lease.__aenter__()
                try:
                    gen = await asyncio.to_thread(
                        sessions.fence_value, session_id)
                    if gen is None:
                        error_text = "会话已删除"
                    else:
                        fence_gen = gen
                        async with contextlib.aclosing(_agent_streaming.stream_reply(
                                [], session_id=session_id, user_id=owner,
                                run_id=run_id, generation=gen,
                                identity=identity, resume_aid=aid)) as agen:
                            async for ev in agen:
                                if lease.lost or lost["value"]:
                                    error_text = "会话租约被其他进程接管"
                                    break
                                kind = ev.get("type")
                                if kind == "token":
                                    collected.append(ev.get("content") or "")
                                elif kind == "error":
                                    error_text = ev.get("content") or "未知错误"
                                    break
                                elif kind == "approval_pending":
                                    # 二次审批：本轮再次挂起，新的 pending 记录
                                    # 已生成，等下一轮决议（不算失败）。记下新单号，
                                    # 循环结束后要在会话里留说明（v0.36.0）。
                                    pending_aid = str(ev.get("approval_id") or "")
                                    pending_tool = str(ev.get("tool") or tool)
                                    break
                finally:
                    await lease.__aexit__()
    except TimeoutError:
        error_text = f"后台执行超时（>{int(config.APPROVAL_RESUME_TIMEOUT)}s）"
    except session_lock.LeaseTimeout as e:
        error_text = f"会话租约获取失败（{e}）"
    except Exception as e:
        logger.warning("[approval-worker] resume 异常 aid=%s: %s", aid, type(e).__name__)
        error_text = f"后台执行异常（{type(e).__name__}）"
    finally:
        stop_heartbeat.set()
        await asyncio.gather(heartbeat_task, return_exceptions=True)
        _ACTIVE_RESUMES.discard(aid)

    if lost["value"]:
        error_text = "resume 所有权已被接管"

    if not error_text and pending_aid:
        # 二次挂起：上一轮已执行完，但下一步又撞上审批门。必须留痕——
        # 否则用户会以为整件事做完了。新审批单已落库，独立于本会话存活。
        note = ("⏸ 上一轮操作已完成，但在下一步又遇到需要审批的动作"
                f"（{pending_tool}），已挂起等待处理。"
                f"新审批单 {pending_aid} 已在「记录 → 审批」中，处理后会继续执行。")
        reserved = await asyncio.to_thread(approval.mark_resume_done, aid)
        if reserved:
            ok = await asyncio.to_thread(
                sessions.append_fenced, session_id, fence_gen, owner,
                "assistant", note)
            if not ok:
                logger.warning(
                    "[approval-worker] 审批 %s 二次挂起的说明未落库（会话已删）", aid)
            await asyncio.to_thread(
                audit.log, "system", "system", "审批续跑再次挂起", aid,
                f"新审批 {pending_aid}"[:200])
            await _notify(session_id, owner,
                          f"approval_resumed_pending:{pending_tool}:{pending_aid}")
            logger.info(
                "[approval-worker] 审批 %s 续跑后再次挂起（新单 %s）",
                aid, pending_aid)
            return "done"
        error_text = "resume 所有权已被接管"

    if not error_text:
        text = "".join(collected).strip()
        if text:
            # 先原子占用终态，再写消息：接管方看到 done 后不会重放本单。
            reserved = await asyncio.to_thread(approval.mark_resume_done, aid)
            if not reserved:
                error_text = "resume 所有权已被接管"
            else:
                done_reserved = True
                ok = await asyncio.to_thread(
                    sessions.append_fenced, session_id, fence_gen, owner,
                    "assistant", text)
                if not ok:
                    logger.warning(
                        "[approval-worker] 审批 %s 结果未落库（会话已删）", aid)

    if error_text:
        marked = await asyncio.to_thread(
            approval.mark_resume_failed, aid, error_text)
        if not marked:
            return "skipped"
        await asyncio.to_thread(
            audit.log, "system", "system", "审批后台执行失败", aid, error_text[:200])
        await _notify(session_id, owner, f"approval_failed:{tool}:{error_text[:120]}")
        return "failed"

    if not done_reserved:
        done_reserved = await asyncio.to_thread(approval.mark_resume_done, aid)
    if not done_reserved:
        return "skipped"
    await asyncio.to_thread(
        audit.log, "system", "system", "审批后台执行完成", aid, tool[:32])
    await _notify(session_id, owner, f"approval_done:{tool}")
    logger.info("[approval-worker] 审批 %s 后台执行完成（会话 %s）", aid, session_id)
    return "done"


async def scan_once() -> int:
    """扫一轮待执行队列。返回本轮实际处理（含失败）条数。"""
    rows = await asyncio.to_thread(approval.list_resumable, 20)
    handled = 0
    for row in rows:
        aid = row.get("aid") or ""
        if not aid:
            continue
        try:
            status = await resume_once(aid)
        except Exception as e:  # 单条异常不拖垮整轮
            logger.warning("[approval-worker] 处理 %s 失败: %s", aid, type(e).__name__)
            continue
        if status in ("done", "failed"):
            handled += 1
    return handled


async def _loop() -> None:
    while True:
        try:
            n = await scan_once()
            if n:
                logger.info("[approval-worker] 本轮处理 %d 条待执行审批", n)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.warning("[approval-worker] 轮询失败（下轮重试）: %s", type(e).__name__)
        ev = _wake_event()
        ev.clear()
        try:
            await asyncio.wait_for(ev.wait(), timeout=config.APPROVAL_WORKER_INTERVAL)
        except asyncio.TimeoutError:
            pass


def start_loop() -> asyncio.Task:
    """在事件循环内启动后台任务（lifespan 调用）。幂等。"""
    global _loop_task
    if _loop_task is not None and not _loop_task.done():
        return _loop_task
    _loop_task = asyncio.create_task(_loop(), name="approval-worker")
    logger.info("[approval-worker] 已启动（间隔 %.0fs，resume 上限 %.0fs）",
                config.APPROVAL_WORKER_INTERVAL, config.APPROVAL_RESUME_TIMEOUT)
    return _loop_task


async def stop_loop() -> None:
    global _loop_task
    task, _loop_task = _loop_task, None
    for aid in list(_ACTIVE_RESUMES):
        with contextlib.suppress(Exception):
            await asyncio.to_thread(
                approval.mark_resume_failed, aid, "停机取消",
                approval.WORKER_ID)
        _ACTIVE_RESUMES.discard(aid)
    if task is None or task.done():
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:
        pass
