"""知识库管理端点（admin 专属，v0.79 / PLAN P14）。

把原先只能命令行完成的三件事收口到控制台：
  1. 建库 / 上传文档 / 删除文档 / 重建索引（tools/build_kb.py 的 HTTP 入口）
  2. 领域包授权编辑（knowledge_bases / allowed_roles / allowed_departments
     文本级改写 pack.yaml，保留注释；强制签名模式下自动重签）
  3. 库盘点（文档清单、索引元数据、声明包与授权 —— 只读视图）
全部写动作记审计；管理端点沿用 _admin_guard（开放模式不可用 / 401 / 403）；
v0.86（PLAN 18.2）起文档维护四端点（重建/上传/删除/导入）改用
webdeps._kb_maintain_guard：admin 或该库 active owner/editor 放行，其余 403。
v0.108（PLAN 24.5）起路由只负责守卫、请求校验、状态码映射与线程池调用；
写盘/审计/重建编排在 server.kb_admin.maintenance，CSV 渲染在
server.kb_search_audit.export_csv。
"""
import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response

from server import kb_admin, kb_search_audit
from server.contracts.common import ErrorResponse
from server.contracts.kb import (
    KbCreateResponse, KbInventoryResponse, KbSearchPreviewResponse)
from server.webdeps import (KbCreateRequest, PackScopeRequest, _admin_guard,
                            _kb_maintain_guard)
from tools import build_kb

logger = logging.getLogger(__name__)

router = APIRouter()

_MAX_UPLOAD_BYTES = build_kb.kb_parsers.MAX_FILE_MB * 1024 * 1024


def _operator(request: Request) -> tuple[str, str]:
    user = getattr(request.state, "user", None) or {}
    return user.get("username", ""), user.get("role", "")


@router.get("/api/admin/kb", response_model=KbInventoryResponse,
             responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}})
async def admin_list_kb(request: Request) -> Any:
    """知识库盘点：库清单、文档、索引状态、声明包与授权。"""
    if err := _admin_guard(request):
        return err
    data = await asyncio.to_thread(kb_admin.list_libraries)
    return data


@router.post("/api/admin/kb", response_model=KbCreateResponse,
              responses={400: {"model": ErrorResponse}, 401: {"model": ErrorResponse},
                         403: {"model": ErrorResponse}})
async def admin_create_kb(request: Request, req: KbCreateRequest) -> Any:
    """新建空知识库。"""
    if err := _admin_guard(request):
        return err
    name = req.name.strip().lower()
    operator, role = _operator(request)
    try:
        message = await asyncio.to_thread(
            kb_admin.create_library_with_owner, name, operator, role)
    except kb_admin.KbAdminError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"ok": True, "name": name, "message": message}


@router.post("/api/admin/kb/{name}/rebuild")
async def admin_rebuild_kb(request: Request, name: str) -> Any:
    """重建知识库索引（阻塞操作放线程池，事件循环不被卡住）。"""
    if err := _kb_maintain_guard(request, name):
        return err
    name = name.strip().lower()
    operator, role = _operator(request)
    try:
        stats = await asyncio.to_thread(kb_admin.rebuild_with_audit, name, operator, role)
    except kb_admin.KbAdminError as exc:
        message = str(exc)
        code = 404 if "不存在" in message else (409 if "正在重建" in message else 400)
        return JSONResponse({"error": message}, status_code=code)
    except Exception as exc:  # 构建期异常不回显路径
        logger.warning("[kb] 重建索引失败 %s: %s", name, type(exc).__name__)
        return JSONResponse(
            {"error": f"重建索引失败（{type(exc).__name__}），详见服务日志"},
            status_code=500)
    return {"ok": True, "name": name, "rebuild": stats}


@router.post("/api/admin/kb/{name}/docs")
async def admin_upload_kb_doc(request: Request, name: str, doc: str = "") -> Any:
    """上传文档到知识库（raw body，非 multipart）并自动重建索引。"""
    if err := _kb_maintain_guard(request, name):
        return err
    name = name.strip().lower()
    raw_len = request.headers.get("content-length")
    if raw_len:
        try:
            declared = int(raw_len)
        except ValueError:
            return JSONResponse({"error": "非法 Content-Length"}, status_code=400)
        if declared > _MAX_UPLOAD_BYTES:
            return JSONResponse(
                {"error": f"文件超过单文件解析上限（{build_kb.kb_parsers.MAX_FILE_MB}MB）"},
                status_code=413)
    body = await request.body()
    if len(body) > _MAX_UPLOAD_BYTES:
        return JSONResponse(
            {"error": f"文件超过单文件解析上限（{build_kb.kb_parsers.MAX_FILE_MB}MB）"},
            status_code=413)
    operator, role = _operator(request)
    try:
        data = await asyncio.to_thread(
            kb_admin.upload_document, name, doc, body, operator, role)
    except kb_admin.KbAdminError as exc:
        message = str(exc)
        return JSONResponse({"error": message},
                            status_code=404 if "不存在" in message and "知识库" in message else 400)
    except Exception as exc:
        logger.warning("[kb] 保存文档失败 %s/%s: %s", name, doc, type(exc).__name__)
        return JSONResponse({"error": "文档保存失败，详见服务日志"}, status_code=500)
    return data


@router.delete("/api/admin/kb/{name}/docs/{doc:path}")
async def admin_delete_kb_doc(request: Request, name: str, doc: str) -> Any:
    """删除知识库文档并自动重建索引。"""
    if err := _kb_maintain_guard(request, name):
        return err
    name = name.strip().lower()
    operator, role = _operator(request)
    try:
        data = await asyncio.to_thread(
            kb_admin.delete_document_and_reindex, name, doc, operator, role)
    except kb_admin.KbAdminError as exc:
        message = str(exc)
        return JSONResponse({"error": message},
                            status_code=404 if ("不存在" in message or "文档" in message and "非法" not in message) else 400)
    return data


@router.get("/api/admin/kb/{name}/search", response_model=KbSearchPreviewResponse,
             responses={400: {"model": ErrorResponse}, 401: {"model": ErrorResponse},
                        403: {"model": ErrorResponse}, 404: {"model": ErrorResponse},
                        500: {"model": ErrorResponse}})
async def admin_search_kb(request: Request, name: str, q: str = "",
                          top_k: int = 5, as_role: str = "",
                          as_department: str = "") -> Any:
    """检索预览：返回 BM25 / 向量两通道明细与 RRF 融合结果（只读）。

    as_role / as_department（v0.81）：按模拟身份附带一段 RBAC 判定明细，
    用来核对「这个角色/部门能不能检索到该库」；不传则只返回检索结果。
    """
    if err := _admin_guard(request):
        return err
    name = name.strip().lower()
    user = getattr(request.state, "user", None) or {}
    try:
        data = await asyncio.to_thread(
            kb_admin.search_preview, name, q, top_k=top_k,
            as_role=(as_role.strip() or None),
            as_department=(as_department.strip() or None),
            actor_username=user.get("username", "") or "",
            actor_role=user.get("role", "") or "",
            actor_department=user.get("department", "") or "")
    except kb_admin.KbAdminError as exc:
        message = str(exc)
        code = 404 if "不存在" in message and "知识库" in message else 400
        return JSONResponse({"error": message}, status_code=code)
    except Exception as exc:
        logger.warning("[kb] 检索预览失败 %s: %s", name, type(exc).__name__)
        return JSONResponse(
            {"error": f"检索预览失败（{type(exc).__name__}），详见服务日志"},
            status_code=500)
    return data


@router.get("/api/admin/kb/{name}/chunks")
async def admin_kb_chunks(request: Request, name: str, doc: str = "",
                          offset: int = 0, limit: int = 50) -> Any:
    """文档分块明细：核对切分边界、锚点与向量覆盖情况（只读）。"""
    if err := _admin_guard(request):
        return err
    name = name.strip().lower()
    try:
        data = await asyncio.to_thread(
            kb_admin.doc_chunks, name, doc, offset=offset, limit=limit)
    except kb_admin.KbAdminError as exc:
        message = str(exc)
        code = 404 if "不存在" in message and "知识库" in message else 400
        return JSONResponse({"error": message}, status_code=code)
    return data


@router.post("/api/admin/kb/{name}/import")
async def admin_import_kb_zip(request: Request, name: str, overwrite: int = 0) -> Any:
    """ZIP 批量导入（raw body）：解包校验后逐个写盘，再统一重建一次索引。"""
    if err := _kb_maintain_guard(request, name):
        return err
    name = name.strip().lower()
    limit = kb_admin.MAX_IMPORT_BYTES
    raw_len = request.headers.get("content-length")
    if raw_len:
        try:
            declared = int(raw_len)
        except ValueError:
            return JSONResponse({"error": "非法 Content-Length"}, status_code=400)
        if declared > limit:
            return JSONResponse(
                {"error": f"压缩包超过上限（{limit // (1024 * 1024)}MB）"},
                status_code=413)
    body = await request.body()
    if len(body) > limit:
        return JSONResponse(
            {"error": f"压缩包超过上限（{limit // (1024 * 1024)}MB）"},
            status_code=413)
    operator, role = _operator(request)
    try:
        data = await asyncio.to_thread(
            kb_admin.import_archive, name, "import.zip", body,
            overwrite=bool(overwrite), operator=operator, role=role)
    except kb_admin.KbAdminError as exc:
        message = str(exc)
        code = 404 if "不存在" in message and "知识库" in message else 400
        return JSONResponse({"error": message}, status_code=code)
    except Exception as exc:
        logger.warning("[kb] ZIP 导入失败 %s: %s", name, type(exc).__name__)
        return JSONResponse(
            {"error": f"ZIP 导入失败（{type(exc).__name__}），详见服务日志"},
            status_code=500)
    return data


@router.put("/api/admin/packs/{name}/scope")
async def admin_pack_scope(request: Request, name: str, req: PackScopeRequest) -> Any:
    """编辑领域包授权字段（文本级改写 pack.yaml，保留注释）。"""
    if err := _admin_guard(request):
        return err
    operator, role = _operator(request)
    status, message = await asyncio.to_thread(
        kb_admin.apply_pack_scope, name,
        knowledge_bases=req.knowledge_bases,
        allowed_roles=req.allowed_roles,
        allowed_departments=req.allowed_departments,
        operator=operator, role=role)
    if status == "not_found":
        return JSONResponse({"error": message}, status_code=404)
    if status in ("refused", "invalid"):
        return JSONResponse({"error": message}, status_code=400)
    if status != "ok":
        return JSONResponse({"error": message}, status_code=500)
    return {"ok": True, "name": name, "message": message}


@router.get("/api/admin/kb/{name}/doc-acl")
async def admin_kb_get_doc_acl(request: Request, name: str) -> Any:
    """查看知识库文档级可见范围规则（admin 或该库负责人）。"""
    if err := _kb_maintain_guard(request, name):
        return err
    name = name.strip().lower()
    try:
        data = await asyncio.to_thread(kb_admin.get_doc_acl, name)
    except kb_admin.KbAdminError as exc:
        message = str(exc)
        code = 404 if "知识库" in message and "不存在" in message else 400
        return JSONResponse({"error": message}, status_code=code)
    return data


@router.put("/api/admin/kb/{name}/doc-acl")
async def admin_kb_set_doc_acl(request: Request, name: str) -> Any:
    """设置单篇文档的密级/白名单可见范围。"""
    if err := _kb_maintain_guard(request, name):
        return err
    name = name.strip().lower()
    try:
        body = await request.json()
    except Exception:  # noqa: BLE001 - 非法 JSON 统一 400
        return JSONResponse({"error": "请求体必须是 JSON"}, status_code=400)
    if not isinstance(body, dict):
        return JSONResponse({"error": "请求体必须是 JSON 对象"}, status_code=400)
    doc = body.get("doc", "")
    if not isinstance(doc, str):
        return JSONResponse({"error": "非法文档名"}, status_code=400)
    try:
        data = await asyncio.to_thread(
            kb_admin.set_doc_acl, name, doc,
            classification=body.get("classification", "internal"),
            allow_users=body.get("allow_users"),
            allow_roles=body.get("allow_roles"),
            allow_departments=body.get("allow_departments"))
    except kb_admin.KbAdminError as exc:
        message = str(exc)
        code = 404 if "知识库" in message and "不存在" in message else 400
        return JSONResponse({"error": message}, status_code=code)
    operator, role = _operator(request)
    rule = data.get("rule") or {}
    kb_admin.audit_action(operator, "修改文档可见范围", f"{name}/{data.get('doc', doc)}",
                          role=role, detail=f"classification={rule.get('classification', '')}")
    return data


@router.delete("/api/admin/kb/{name}/doc-acl")
async def admin_kb_clear_doc_acl(request: Request, name: str,
                                 doc: str = "") -> Any:
    """清除单篇文档的可见范围规则（恢复继承）。"""
    if err := _kb_maintain_guard(request, name):
        return err
    name = name.strip().lower()
    try:
        data = await asyncio.to_thread(kb_admin.clear_doc_acl, name, doc)
    except kb_admin.KbAdminError as exc:
        message = str(exc)
        code = 404 if "知识库" in message and "不存在" in message else 400
        return JSONResponse({"error": message}, status_code=code)
    operator, role = _operator(request)
    kb_admin.audit_action(operator, "修改文档可见范围", f"{name}/{data.get('doc', doc)}",
                          role=role, detail="removed")
    return data


@router.get("/api/admin/kb/search-audit")
async def admin_kb_search_audit(request: Request, actor: str = "",
                                kb: str = "", since: int = 0,
                                until: int = 0, limit: int = 200) -> Any:
    """知识库检索审计流水（admin 专属，倒序）。"""
    if err := _admin_guard(request):
        return err
    records = await asyncio.to_thread(
        kb_search_audit.query, actor=actor.strip(), kb=kb.strip(),
        since_ms=since, until_ms=until, limit=limit)
    return {"records": records}


@router.get("/api/admin/kb/search-audit/export")
async def admin_kb_search_audit_export(request: Request, actor: str = "",
                                       kb: str = "", since: int = 0,
                                       until: int = 0, limit: int = 1000) -> Any:
    """导出知识库检索审计 CSV（UTF-8 BOM，列不含正文）。"""
    if err := _admin_guard(request):
        return err
    records = await asyncio.to_thread(
        kb_search_audit.query, actor=actor.strip(), kb=kb.strip(),
        since_ms=since, until_ms=until, limit=limit)
    return Response(
        content=kb_search_audit.export_csv(records).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition":
                 'attachment; filename="kb_search_audit.csv"'})
