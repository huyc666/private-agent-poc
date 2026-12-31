"""审批端点：审批记录查询与危险操作决议。自 server/main.py 原样搬迁。"""
import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from server import approval, approval_worker, audit, kb_collab
from server.contracts.approval import ApprovalDecisionResponse, ApprovalListResponse
from server.webdeps import ApproveRequest, _acl_identity

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/api/approvals", response_model=ApprovalListResponse,
            response_model_exclude_unset=True)
async def approval_list(request: Request, limit: int = 50) -> dict:
    """最近审批记录（审计）：工具、参数摘要、状态（pending/approved/rejected/
    expired/abandoned，abandoned = 已批准但执行丢失，见 approval.mark_abandoned）。
    user 角色看自己创建的（全部状态）+ 待自己决议的共享知识库审批（v0.86）；
    approver/admin 看全部。"""
    ident = _acl_identity(request)
    # limit<=0 回退默认（全项目评审问题3：SQLite LIMIT 负数 = 全量返回，防绕过 200 条上限）
    lim = min(limit if limit > 0 else 50, 200)
    if ident and ident.get("role") == "user":
        uid = ident.get("username", "")
        own = approval.list_recent(limit=lim, user_id=uid)
        decidable = kb_collab.list_decidable_for(uid, lim)
        merged: list[dict] = []
        seen: set = set()
        for row in own:
            if row.get("aid") not in seen:
                seen.add(row.get("aid"))
                merged.append(row)
        for row in decidable:
            if row.get("aid") not in seen:
                seen.add(row.get("aid"))
                merged.append(row)
        merged.sort(key=lambda r: r.get("created") or 0, reverse=True)
        return {"approvals": merged[:lim]}
    return {"approvals": approval.list_recent(limit=lim, user_id="")}


@router.post("/api/approve", response_model=ApprovalDecisionResponse,
              response_model_exclude_unset=True,
              responses={403: {"model": ApprovalDecisionResponse},
                         409: {"model": ApprovalDecisionResponse}},
              openapi_extra={"x-error-codes": ["forbidden", "conflict", "not_found_or_decided"]})
async def approve(req: ApproveRequest, request: Request) -> Any:
    """前端提交危险操作审批决定。
    决议权限（v0.17.9 收紧）：仅 admin/approver 可决议任何 pending——此前
    「user 可决议自己创建的」存在自审自批漏洞（发起者自己批准即可放行
    危险操作）；user 角色发起的审批等待 approver/admin 决议。
    ok=false 时 error 区分 forbidden（无权限）与 not_found（不存在/已决议）。"""
    u = request.state.user or {"username": "", "role": "admin"}  # 开放模式：任何人可决议（旧行为）
    result = approval.resolve(req.approval_id, req.approve, u["username"], u["role"])
    if result == "ok":
        try:
            audit.log(u["username"], u["role"],
                      "审批通过" if req.approve else "审批驳回",
                      target=req.approval_id)
        except Exception as exc:
            logger.warning("[approval] 审计写入失败: %s", type(exc).__name__)
        if req.approve:
            # v0.35.0：唤醒后台 worker 认领并 resume 中断现场。不在此协程里
            # 直接 resume——HTTP 请求不该承担长任务（工具可能跑满 120 秒）。
            approval_worker.wake()
        return {"ok": True}
    if result == "forbidden":
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    if result == "not_applicable":
        return JSONResponse({"ok": False, "error": "not_applicable"}, status_code=409)
    return {"ok": False, "error": "not_found_or_decided"}


@router.post("/api/approvals/{aid}/retry", response_model=ApprovalDecisionResponse,
              response_model_exclude_unset=True,
              responses={403: {"model": ApprovalDecisionResponse},
                         404: {"model": ApprovalDecisionResponse}},
              openapi_extra={"x-error-codes": ["forbidden", "not_retryable"]})
async def approval_retry(aid: str, request: Request) -> Any:
    """人工重试「后台执行失败」的审批（v0.36.0）。

    只把 resume_state='failed' 重置为待执行并唤醒 worker；绝不自动触发——
    失败可能已产生部分副作用，重放是人的决定，且必须留审计。
    只有 approved + failed 才可重试（pending/rejected/done/resuming 一律 404）。
    """
    u = request.state.user or {"username": "", "role": "admin"}
    if u.get("role") not in ("admin", "approver"):
        return JSONResponse({"ok": False, "error": "forbidden"}, status_code=403)
    ok = await asyncio.to_thread(approval.requeue_failed, aid)
    if not ok:
        return JSONResponse({"ok": False, "error": "not_retryable"}, status_code=404)
    audit.log(u.get("username", ""), u.get("role", ""), "审批执行重试", target=aid)
    approval_worker.wake()
    return {"ok": True}
