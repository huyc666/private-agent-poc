"""企业连接器端点（PLAN 7.1）：只读列表 + 入站触发。

入站端点不依赖用户凭据（外部系统没有 PAP 账号），因此必须在
auth_middleware 白名单内，自身以 HMAC-SHA256 共享密钥 + 时间戳窗口完成
鉴权（spec 7.1 §2.4）；验签失败一律 401，且不产生任何会话写入。
"""
import asyncio
import json
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from server import auth, config, connectors, inbound_chat
from server.webdeps import _acl_identity

logger = logging.getLogger(__name__)

router = APIRouter()


def _unauthorized() -> JSONResponse:
    return JSONResponse({"error": "未登录"}, status_code=401)


@router.get("/api/connectors")
async def list_connectors(request: Request) -> Any:
    if auth.enabled() and not _acl_identity(request):
        return _unauthorized()
    return {"connectors": await asyncio.to_thread(connectors.list_connectors),
            "enabled": config.CONNECTORS_ENABLED}


@router.post("/api/connectors/inbound/{name}")
async def inbound(name: str, request: Request) -> Any:
    conn = connectors.get(name)
    if conn is None or not conn["enabled"] or not (conn.get("inbound") or {}).get("enabled"):
        # 不区分「不存在 / 未启用 / 未开入站」，避免探测注册表
        return JSONResponse({"error": "not found"}, status_code=404)
    body = await request.body()
    if len(body) > config.CONNECTOR_MAX_BYTES:
        return JSONResponse({"error": "payload too large"}, status_code=413)
    err = connectors.verify_inbound(
        conn, request.headers.get("X-PAP-Timestamp", ""),
        request.headers.get("X-PAP-Signature", ""), body)
    if err == "secret":
        # 未配置密钥 = 该连接器入站未开通（fail-closed，不暴露给外部）
        return JSONResponse({"error": "inbound disabled"}, status_code=503)
    if err:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return JSONResponse({"error": "invalid json"}, status_code=400)
    if not isinstance(data, dict):
        return JSONResponse({"error": "invalid json"}, status_code=400)
    text = str(data.get("text") or "").strip()
    if not text:
        return JSONResponse({"error": "text required"}, status_code=400)
    result = await inbound_chat.deliver_inbound(
        name, text, session_id=str(data.get("session_id") or ""),
        user=str(data.get("user") or ""))
    status = result.get("http_status")
    if status is None:
        status = 200 if result.get("status") in ("ok", "approval_pending") else 400
    return JSONResponse(result, status_code=status)
