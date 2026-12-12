"""包草稿端点（v0.48.0 阶段4）：清单 / 详情（Markdown 预览）/ 确认落包 / 放弃。

身份口径对齐 orchestration_drafts：request.state.user 构造 usage.Identity 显式
下传；权限状态机在 pack_draft 层判定（owner 可见自己的，approver/admin 看全部；
控制台确认 = 审批人/管理员非本人代批，对话内确认走 approval 中断审批）。
"""
import re
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from server import auth, pack_draft, usage

router = APIRouter()

_DRAFT_ID_RE = re.compile(r"pkd-[a-f0-9]{16}")


def _identity(request: Request) -> usage.Identity:
    u = request.state.user
    if not auth.enabled() or u is None:
        return usage.Identity(username=(u or {}).get("username", ""),
                              role="admin", department="", auth_source="open")
    return usage.Identity(username=u["username"], role=u["role"],
                          department=u.get("department", ""),
                          auth_source=getattr(request.state, "auth_via", "")
                          or "bearer")


def _as(ident: usage.Identity, fn, *args):
    """以显式身份执行复用逻辑（内部读 usage.current_identity）。"""
    token = usage.current_identity.set(ident)
    try:
        return fn(*args)
    finally:
        usage.current_identity.reset(token)


def _respond(result: dict) -> Any:
    status = int(result.get("status", 500))
    body = {k: v for k, v in result.items() if k != "status"}
    return JSONResponse(body, status_code=status)


@router.get("/api/pack-drafts")
async def pack_draft_list(request: Request) -> dict:
    """包草稿清单：user 仅本人；approver/admin 全部。"""
    return {"drafts": pack_draft.list_drafts_for(_identity(request))}


@router.post("/api/pack-drafts/update")
async def pack_draft_update(request: Request) -> Any:
    """管理员从文档生成既有包更新草稿。

    运行时包提示词可能自带「不得放宽阈值」等约束，会阻止对话内模型主动调用
    更新工具；包更新属于后台管理动作，控制台由管理员直接触发生成流水线，
    再交由审批人代批，避免运行时角色自行决定自身规则变更。
    """
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "请求体不是合法 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "请求体必须是 JSON 对象"}, status_code=400)
    target = str(body.get("target_pack") or "").strip()
    doc_path = str(body.get("doc_path") or "").strip()
    requirements = str(body.get("requirements") or "").strip()
    if not target:
        return JSONResponse({"error": "缺少 target_pack"}, status_code=400)
    if not doc_path and not str(body.get("doc_text") or "").strip():
        return JSONResponse({"error": "缺少 doc_path 或 doc_text"}, status_code=400)

    ident = _identity(request)
    if auth.enabled() and ident.role != "admin":
        return JSONResponse(
            {"error": "仅管理员可从文档生成包更新草稿"}, status_code=403)

    token = usage.current_identity.set(ident)
    try:
        msg = await pack_draft.draft_pack_from_doc(
            doc_path=doc_path,
            doc_text=str(body.get("doc_text") or ""),
            requirements=requirements,
            target_pack=target)
    finally:
        usage.current_identity.reset(token)
    if msg.startswith("生成失败"):
        return JSONResponse({"error": msg}, status_code=400)
    m = _DRAFT_ID_RE.search(msg)
    if not m:
        return JSONResponse({"error": "草稿已生成但未返回 draft_id"}, status_code=500)
    return {"message": msg, "draft_id": m.group(0)}


@router.get("/api/pack-drafts/{draft_id}")
async def pack_draft_detail(request: Request, draft_id: str) -> Any:
    """草稿详情：元数据 + gaps/五道门 + Markdown 预览文本 + can_* 按钮位。"""
    return _respond(pack_draft.draft_detail(draft_id, _identity(request)))


@router.post("/api/pack-drafts/{draft_id}/edit")
async def pack_draft_edit(request: Request, draft_id: str) -> Any:
    """编辑 pending 草稿 spec（仅创建人），保存后复检门禁。"""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "请求体不是合法 JSON"}, status_code=400)
    spec = body.get("spec") if isinstance(body, dict) else None
    if not isinstance(spec, dict):
        return JSONResponse({"error": "缺少 spec 对象"}, status_code=400)
    ident = _identity(request)
    msg = _as(ident, pack_draft.edit_pack_draft, draft_id, spec)
    if msg.startswith("无权"):
        return JSONResponse({"error": msg}, status_code=403)
    if "不存在" in msg:
        return JSONResponse({"error": msg}, status_code=404)
    if "不可编辑" in msg:
        return JSONResponse({"error": msg}, status_code=409)
    if msg.startswith("编辑失败"):
        return JSONResponse({"error": msg}, status_code=400)
    return {"message": msg}


@router.post("/api/pack-drafts/{draft_id}/fields")
async def pack_draft_edit_fields(request: Request, draft_id: str) -> Any:
    """按字段路径批量编辑 pending 草稿（创建人）。"""
    try:
        body = await request.json()
    except Exception:
        return JSONResponse({"error": "请求体不是合法 JSON"}, status_code=400)
    edits = body.get("edits") if isinstance(body, dict) else None
    if not isinstance(edits, list) or not edits:
        return JSONResponse({"error": "缺少 edits 数组"}, status_code=400)
    ident = _identity(request)
    msg = _as(ident, pack_draft.edit_pack_draft_fields, draft_id, edits)
    if msg.startswith("无权"):
        return JSONResponse({"error": msg}, status_code=403)
    if "不存在" in msg:
        return JSONResponse({"error": msg}, status_code=404)
    if "不可编辑" in msg:
        return JSONResponse({"error": msg}, status_code=409)
    if msg.startswith("编辑失败"):
        return JSONResponse({"error": msg}, status_code=400)
    return {"message": msg}


@router.post("/api/pack-drafts/{draft_id}/confirm")
async def pack_draft_confirm(request: Request, draft_id: str) -> Any:
    """控制台确认落包（审批人/管理员代批，禁自审自批）。

    请求体可选：{"acknowledged_gaps": ["gap-..."], "reason": "..."}。
    阻断级缺口返回 409；提示级缺口未逐项确认或未填理由返回 409/400。
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}
    ack = body.get("acknowledged_gaps") or []
    reason = str(body.get("reason") or "")
    result = pack_draft.confirm_pack_draft_console(
        draft_id, _identity(request), ack, reason)
    if result.get("status") == 200:
        from .. import tools_admin
        tools_admin._reload_graph()
    return _respond(result)


@router.post("/api/pack-drafts/{draft_id}/discard")
async def pack_draft_discard(request: Request, draft_id: str) -> Any:
    """放弃草稿（仅创建人）。"""
    ident = _identity(request)
    msg = _as(ident, pack_draft.discard_pack_draft, draft_id)
    if msg.startswith("无权"):
        return JSONResponse({"error": msg}, status_code=403)
    if "不存在" in msg:
        return JSONResponse({"error": msg}, status_code=404)
    if "不可丢弃" in msg:
        return JSONResponse({"error": msg}, status_code=409)
    return {"message": msg}
