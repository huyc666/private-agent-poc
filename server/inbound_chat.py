"""连接器入站对话编排（自 connectors.py 迁出，v0.68）。"""
import asyncio
import contextlib
import logging
import os
import secrets

from . import (agent, approval, config, connectors, db, limits, model_admission, session_lock,
               sessions, usage)

logger = logging.getLogger(__name__)


async def deliver_inbound(name: str, text: str, session_id: str = "",
                          user: str = "") -> dict:
    """把外部消息作为一轮用户对话送入 Agent，返回回复文本。

    复用 chat 端点的会话串行化与代际栅栏：session_lock + SessionLease +
    fence_value + append_fenced；审批中断立即终止（不自动批准）。
    """
    conn = connectors.get(name)
    if conn is None or not conn["enabled"]:
        return {"status": "error", "error": "连接器不存在或未启用"}
    inbound = conn.get("inbound") or {}
    if not inbound.get("enabled"):
        return {"status": "error", "error": "连接器未开启入站"}
    role = str(inbound.get("role") or "user")
    department = str(inbound.get("department") or "")
    denied = connectors._scope_denied(conn, role=role, department=department)
    if denied:
        return {"status": "error", "error": denied}
    if len(text) > config.CHAT_MAX_MESSAGE_CHARS:
        return {
            "status": "error",
            "error": "消息过长，请缩短后重试或使用文件上传",
            "code": "message_too_long",
            "http_status": 400,
        }

    sid = session_id.strip()[:64] or \
        f"{inbound.get('session_prefix') or 'conn'}-{secrets.token_hex(6)}"
    # 入站会话一律挂在连接器命名空间下：外部系统无法用 user 字段冒认平台
    # 账号去读写他人会话（即便持有共享密钥，也只能碰自己命名空间里的会话）。
    owner = f"connector:{name}"
    if user.strip():
        owner = f"{owner}:{user.strip()}"[:64]
    try:
        await asyncio.to_thread(limits.check_quota, owner)
    except limits.QuotaExceeded:
        return {
            "status": "error",
            "error": "费用配额已用尽，请联系管理员",
            "code": "quota_exceeded",
            "http_status": 429,
        }
    except db.DatabaseUnavailable:
        return {
            "status": "error",
            "error": "service_unavailable",
            "code": "service_unavailable",
            "http_status": 503,
        }
    run_id = f"conn-{secrets.token_hex(6)}"
    from server import capacity_metrics
    capacity_metrics.mark_request_start()
    slot_lease = limits.SlotLease(owner, run_id)
    try:
        await slot_lease.__aenter__()
    except limits.ConcurrencyLimit:
        return {
            "status": "error",
            "error": "当前请求过多，请稍后重试",
            "code": "concurrency_limit",
            "http_status": 429,
        }
    except db.DatabaseUnavailable:
        return {
            "status": "error",
            "error": "service_unavailable",
            "code": "service_unavailable",
            "http_status": 503,
        }
    try:
        return await _deliver_inbound_with_slot(
            name, conn, text, sid, owner, role, department, run_id)
    finally:
        await slot_lease.__aexit__(None, None, None)


async def _deliver_inbound_with_slot(
        name: str, conn: dict, text: str, sid: str, owner: str, role: str,
        department: str, run_id: str) -> dict:
    verdict = sessions.register_session(sid, owner)
    if verdict == "deleted":
        return {"status": "error", "error": "会话已删除"}
    if verdict == "taken":
        meta = sessions.get_meta(sid)
        if (meta or {}).get("owner_id") != owner:
            return {"status": "error", "error": "会话归属冲突"}

    identity = usage.Identity(username=owner, role=role,
                              department=department, auth_source="connector")
    collected: list[str] = []
    approval_id = ""
    status = "ok"
    err_code = ""
    err_http = 0
    try:
        async with asyncio.timeout(config.CONNECTOR_INBOUND_TIMEOUT):
            async with agent.session_lock(sid):
                lease = session_lock.SessionLease(sid, f"{run_id}@{os.getpid()}")
                try:
                    await lease.__aenter__()
                except session_lock.LeaseTimeout as e:
                    return {"status": "error", "error": str(e)}
                try:
                    gen = await asyncio.to_thread(sessions.fence_value, sid)
                    if gen is None:
                        return {"status": "error", "error": "会话已删除"}
                    # 与 chat 路径同口径：挂起中的审批现场不能被新消息覆盖
                    # （v0.35.0 起挂起窗口从 120s 拉长到 APPROVAL_TTL，风险面变大）。
                    if await asyncio.to_thread(approval.has_open_approval, sid):
                        return {"status": "error",
                                "error": "本会话有未完成的审批操作，请先处理后再发送"}
                    ok = await asyncio.to_thread(
                        sessions.append_fenced, sid, gen, owner, "user", text)
                    if not ok:
                        return {"status": "error", "error": "会话已删除"}
                    async with contextlib.aclosing(agent.stream_reply(
                            [{"role": "user", "content": text}],
                            session_id=sid, user_id=owner, run_id=run_id,
                            generation=gen, identity=identity)) as agen:
                        async for ev in agen:
                            if getattr(lease, "lost", False):
                                status = "error"
                                break
                            if ev["type"] == "token":
                                collected.append(ev["content"])
                            elif ev["type"] in ("approval_required", "approval_pending"):
                                approval_id = str(ev.get("approval_id") or "")
                                status = "approval_pending"
                                break
                            elif ev["type"] == "error":
                                status = "error"
                                err_code = str(ev.get("code") or "")
                                if ev.get("http_status"):
                                    err_http = int(ev["http_status"])
                                collected.append(str(ev.get("content") or ""))
                                break
                    reply = "".join(collected).strip()
                    if status == "ok" and reply:
                        await asyncio.to_thread(
                            sessions.append_fenced, sid, gen, owner,
                            "assistant", reply)
                finally:
                    await lease.__aexit__()
    except model_admission.ModelAdmissionTimeout as e:
        return {"status": "error", "code": e.code, "http_status": 429,
                "retry_after": e.retry_after_seconds,
                "error": "当前模型繁忙，请稍后重试", "reply": ""}
    except model_admission.ModelAdmissionUnavailable as e:
        return {"status": "error", "code": e.code, "http_status": 503,
                "error": "模型准入服务暂不可用，请稍后重试", "reply": ""}
    except TimeoutError:
        return {"status": "error", "error": "连接器入站处理超时"}
    except Exception as e:
        logger.warning(f"[connectors] 入站处理失败 {name}: {type(e).__name__}: {e}")
        return {"status": "error", "error": "入站处理失败"}

    reply = "".join(collected).strip()
    result = {"status": status, "session_id": sid, "reply": reply}
    if status == "error" and err_code in ("model_admission_timeout", "model_admission_unavailable"):
        result["code"] = err_code
        result["http_status"] = err_http or (429 if err_code == "model_admission_timeout" else 503)
    if approval_id:
        result["approval_id"] = approval_id
    if status == "ok":
        await asyncio.to_thread(
            connectors.send_callback, conn,
            {"connector": name, "session_id": sid, "text": text, "reply": reply})
    return result
