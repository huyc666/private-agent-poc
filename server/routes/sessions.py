"""会话 REST 端点（列表/历史/删除）与归属判定、删除编排。
自 server/main.py 原样搬迁。"""
import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from server import (agent, approval, audit, auth, context_summary,
                    notifications, session_lock, sessions)
from server.webdeps import SessionClaimRequest, _acl_identity

logger = logging.getLogger(__name__)

router = APIRouter()


def _can_access_session(identity: dict, session_id: str) -> bool:
    """user/approver 角色只能访问归属自己的会话；admin 保留全局视图（管理职责）。
    v0.62：认证模式下 anonymous 不再被隐式放行；非 admin 一律以
    resolve_owner 归一化后的命名归属判定。"""
    if identity["role"] == "admin":
        return True
    return sessions.resolve_owner(session_id) == identity["username"]


def _session_tombstoned(identity: dict | None, session_id: str) -> bool:
    """tombstone 会话对非 admin 按不存在处理（404，spec 3.2.3）：删除即终局，
    非 admin 不可再读/删（消息已清，404 防探测会话曾存在）；admin 全局视图
    保留治理语义（审计可见「该会话曾被删除」）。开放模式无身份 → 不启用
    该语义（行为同旧版）。"""
    if not identity or identity.get("role") == "admin":
        return False
    meta = sessions.get_meta(session_id)
    return meta is not None and meta["deleted"] is not None


async def _purge_session(session_id: str) -> int:
    """删除编排（v0.17.37 P0-1，spec 3.3）：删除 = 不可逆终局，覆盖全存储面。
    返回删除的消息条数。
    1) tombstone 先封禁入口——此后该 ID 的任何复用（chat/注册）被拒；
    2) 展示记录物理删除（既有行为）；
    3) checkpointer thread 物理删除（MemorySaver / AsyncPostgresSaver 同口径
       原生支持 adelete_thread）；异常记日志不阻断——tombstone 已封禁入口，
       残留数据不可达（报告「checkpoint 无法可靠删除时至少永久封禁」的
       兜底语义）；
    4) 进程内压缩摘要缓存；
    5) 挂起审批 → rejected（decided_by=system，fail-closed，等待方轮询即中止）；
    6) 会话租约行清除（运行中请求心跳续租失败自动中止，lease.lost 已有语义）；
    7) 持久化压缩摘要物理删除；异常记日志不阻断——tombstone 已封禁读取。
    并发决策（spec 记录）：删除不取会话租约（治理动作即时性，不等待审批
    挂起中的长租约）；与运行中 chat 极端并发下可能残留少量 checkpoint，
    但封禁已生效、残留不可达。"""
    await asyncio.to_thread(sessions.mark_deleted, session_id)
    deleted = await asyncio.to_thread(sessions.delete_session, session_id)
    cp = agent.STATE.checkpointer
    if cp is not None:
        try:
            await cp.adelete_thread(session_id)
        except Exception as e:
            logger.error(f"[sessions] checkpoint 删除失败（tombstone 已封禁，"
                         f"残留不可达）: {e}")
    agent._compact_cache.pop(session_id, None)
    await asyncio.to_thread(approval.reject_pending_for_session, session_id)
    await asyncio.to_thread(session_lock.purge, session_id)
    try:
        await asyncio.to_thread(context_summary.delete, session_id)
    except Exception as e:
        logger.error(f"[sessions] 持久化摘要删除失败（tombstone 已封禁，"
                     f"残留不可达）: {e}")
    return deleted


@router.get("/api/sessions")
async def session_list(request: Request, limit: int = 50, offset: int = 0,
                       owner: str = "") -> dict:
    """会话列表（对话记录来自 SQLite，重启后仍在）。
    user/approver 只列自己的会话；admin 列全部，并可用 owner=anonymous +
    offset 分页发现未认领存量会话（v0.62）。"""
    ident = _acl_identity(request)
    uid = ""
    if ident and ident["role"] in ("user", "approver"):
        uid = ident["username"]
    elif ident and ident["role"] == "admin" and owner.strip() == "anonymous":
        uid = "anonymous"
    # limit<=0 回退默认（全项目评审问题3：SQLite LIMIT 负数 = 全量返回，防绕过 200 条上限）
    return {"sessions": sessions.list_sessions(
        limit=min(limit if limit > 0 else 50, 200), user_id=uid,
        offset=max(offset, 0))}


def _claim_conflict(identity: dict, owner: str = "") -> JSONResponse:
    """认领冲突响应：非 admin 隐藏存在性，admin 明确 409 并附现属主。"""
    if identity["role"] == "admin":
        return JSONResponse({"error": "会话已被认领", "owner": owner},
                            status_code=409)
    return JSONResponse({"error": "not found"}, status_code=404)


@router.post("/api/sessions/{session_id}/claim")
async def session_claim(request: Request, session_id: str,
                        req: SessionClaimRequest | None = None) -> Any:
    """显式认领匿名会话（v0.62）：普通用户认领给自己，admin 可代认领。"""
    ident = _acl_identity(request)
    if not ident:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    actor = ident["username"]
    is_admin = ident["role"] == "admin"
    target = ((req.owner if req else "") or "").strip()[:64]
    if is_admin:
        target = target or actor
        if target == "anonymous" or auth.user_by_name(target) is None:
            return JSONResponse({"error": "目标用户不存在或已吊销"},
                                status_code=404)
    else:
        if target and target != actor:
            return JSONResponse({"error": "只能认领给自己"}, status_code=403)
        target = actor

    owner = await asyncio.to_thread(sessions.resolve_owner, session_id)
    if owner is None:
        return JSONResponse({"error": "not found"}, status_code=404)
    meta = sessions.get_meta(session_id)
    if meta is not None and meta["deleted"] is not None:
        return JSONResponse({"error": "not found"}, status_code=404)

    claimed_now = False
    if owner != "anonymous":
        if owner != target:
            return _claim_conflict(ident, owner)
    else:
        result = await asyncio.to_thread(
            sessions.claim_session, session_id, target)
        if result == "ok":
            claimed_now = True
        elif result == "taken":
            latest = sessions.get_meta(session_id)
            if latest is not None and latest["deleted"] is not None:
                return JSONResponse({"error": "not found"}, status_code=404)
            if latest is None or latest["owner_id"] != target:
                return _claim_conflict(
                    ident, latest["owner_id"] if latest is not None else "")
        else:
            return JSONResponse({"error": "not found"}, status_code=404)

    latest = sessions.get_meta(session_id)
    if latest is None or latest["deleted"] is not None:
        return JSONResponse({"error": "not found"}, status_code=404)

    if claimed_now:
        audit.log(actor, ident["role"], "session_claim", target=target,
                  detail=f"session:{session_id}")
        if target != actor:
            try:
                notifications.create(
                    session_id=session_id, owner_id=target,
                    admin_id=actor, action="claim")
            except Exception as e:
                logger.warning(
                    f"[sessions] 认领通知写入失败，不阻塞主链路"
                    f"（{type(e).__name__}）")
    return {"ok": True, "owner": target}


@router.get("/api/sessions/{session_id}/history")
async def session_history(request: Request, session_id: str, limit: int = 0) -> Any:
    """一个会话的最近 N 条消息（默认 SESSION_MAX_HISTORY）。user 角色限本人
    会话；tombstone 会话（非 admin）按不存在处理（404，v0.17.37 P0-1）。"""
    ident = _acl_identity(request)
    if ident:
        if _session_tombstoned(ident, session_id):
            return JSONResponse({"error": "not found"}, status_code=404)
        if not _can_access_session(ident, session_id):
            return JSONResponse({"error": "forbidden"}, status_code=403)
        # PLAN 8.4：admin 查看他人会话时创建通知 + 审计
        if ident["role"] == "admin":
            owner = sessions.resolve_owner(session_id)
            if owner and owner not in (ident["username"], "anonymous"):
                notifications.create(
                    session_id=session_id,
                    owner_id=owner,
                    admin_id=ident["username"],
                    action="view"
                )
                audit.log(ident["username"], ident["role"],
                          "admin_view_session", target=owner)
    return {"session_id": session_id, "messages": sessions.history(session_id, limit)}


@router.delete("/api/sessions/{session_id}")
async def session_delete(request: Request, session_id: str) -> Any:
    """删除会话（隐私/治理，v0.17.37 P0-1 语义升级：删除 = 不可逆终局）。
    覆盖全存储面（_purge_session）：展示记录 + checkpointer 模型上下文 +
    压缩摘要缓存 + 挂起审批（fail-closed）+ 会话租约，并写 tombstone
    永久封禁该 ID——删除后任何人（含原属主）不得以该 ID 接续旧上下文。
    user/approver 限本人会话；admin 全局视图。"""
    ident = _acl_identity(request)
    if ident:
        if _session_tombstoned(ident, session_id):
            return JSONResponse({"error": "not found"}, status_code=404)
        if not _can_access_session(ident, session_id):
            return JSONResponse({"error": "forbidden"}, status_code=403)
    return {"deleted": await _purge_session(session_id)}


@router.get("/api/sessions/{session_id}/notifications")
async def get_session_notifications(request: Request, session_id: str):
    """查询会话未读通知（PLAN 8.4，仅归属用户可见）。"""
    ident = _acl_identity(request)
    if not ident:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    owner = sessions.resolve_owner(session_id)
    if owner != ident["username"]:
        return JSONResponse({"error": "仅会话归属用户可见"}, status_code=403)
    return notifications.list_unread(session_id, ident["username"])


@router.post("/api/sessions/{session_id}/notifications/{notification_id}/read")
async def mark_notification_read(request: Request, session_id: str,
                                  notification_id: int):
    """标记通知已读（PLAN 8.4）。"""
    ident = _acl_identity(request)
    if not ident:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    ok = notifications.mark_read(notification_id, ident["username"])
    if not ok:
        return JSONResponse({"error": "通知不存在或无权限"}, status_code=404)
    return {"ok": True}
