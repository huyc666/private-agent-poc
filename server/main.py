"""FastAPI 入口：应用装配（lifespan/中间件）+ 静态页面 + 健康检查；
业务端点按资源域拆在 server/routes/（编码规范批 4），本文件末尾 register(app) 挂载。

启动：python server/main.py [--host 0.0.0.0] [--port 7100]

无状态化说明（P2，v0.13.0 起）：
- 对话记录存 SQLite（sessions.py / STATE_DB），重启不丢，不再是进程内存 dict；
- 审批记录同样落库（approval.py），跨进程可决议；
- 模型上下文由 LangGraph checkpointer 持有（memory/postgres），
  因此真实模式下每次请求只把「新用户消息」交给图——历史由 checkpointer 接续，
  避免了旧实现「全量历史 + checkpointer 追加」导致的上下文重复。
"""
import asyncio
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, JSONResponse

from server import (agent, approval, auth, config, db, connectors,
                    custom_tools, errorlog, file_assets, limits, packs,
                    readiness, telemetry)
from server.bootstrap import lifespan
from server.bootstrap.config_warnings import _warn_ldap_weak_transport
from server.bootstrap.foundation import _warn_sqlite_multi_instance
from server.bootstrap.migrations import (_migrate_legacy_file_dirs,
                                         _migrate_scope_dirs)
from server.contracts.auth import HealthResponse, PublicHealthResponse
from server.webdeps import _bearer_token

logger = logging.getLogger(__name__)


app = FastAPI(title="Private Agent Platform", lifespan=lifespan,
              docs_url=None, redoc_url=None)
errorlog.install(app)  # PLAN 6.9：请求 ID + 全局异常处理器（不泄露栈）


@app.get("/docs", include_in_schema=False)
def docs_page() -> Any:
    """离线 Swagger UI：静态资源全部 vendor 到 web/vendor/，不引 CDN。"""
    return get_swagger_ui_html(
        openapi_url="/openapi.json",
        title="Private Agent Platform - Swagger UI",
        swagger_js_url="/vendor/swagger-ui-bundle.js",
        swagger_css_url="/vendor/swagger-ui.css",
        swagger_favicon_url="/vendor/swagger-ui-favicon.png",
    )


async def _rate_limit_guard(request: Request) -> JSONResponse | None:
    """对 /api/* 做全局限流（探针已在前方豁免）。"""
    if not request.url.path.startswith("/api/"):
        return None
    user = request.state.user or {}
    username = user.get("username") if isinstance(user, dict) else None
    host = request.client.host if request.client else "unknown"
    try:
        ok, retry_after = await asyncio.to_thread(
            limits.check_rate_limit, username, host)
    except db.DatabaseUnavailable:
        return JSONResponse({"error": "service_unavailable"}, status_code=503)
    if not ok:
        return JSONResponse(
            {"error": "rate_limited", "message": "请求过于频繁，请稍后重试"},
            status_code=429, headers={"Retry-After": str(retry_after)})
    return None


@app.middleware("http")
async def auth_middleware(request: Request, call_next) -> Any:
    """认证中间件：开放模式放行（user=None，各端点按旧行为处理）；
    认证模式下 /api/*（除 /api/health 与 /api/auth/login）必须持有效身份——
    反向代理身份头（SSO 钩子）、Bearer 凭据（pak- Key / pat- 令牌）或
    pap_token 登录 Cookie（v0.17.37 P0-2：登录态迁 HttpOnly Cookie，
    凭据优先级 SSO 头 > Bearer > Cookie），身份解析后写入
    request.state.user，成为 user_id 的唯一可信来源。
    CSRF 纵深（spec 4.5）：Cookie 身份的非 GET/HEAD/OPTIONS 的 /api/* 请求
    必须带 X-Requested-With 自定义头（跨站表单/导航无法附加），否则 403；
    login/logout 豁免；Bearer/SSO 头凭据不自动随请求携带，免校验。"""
    request.state.user = None
    request.state.auth_via = ""  # header / bearer / cookie（v0.17.39 供端点构造身份快照）
    path = request.url.path
    # 探针必须在身份解析前放行：残留 Cookie / 失效 Bearer 不应触发认证库查询，
    # 否则依赖故障时 liveness 会被认证链路连带拖垮（v0.65）。
    if path in ("/api/liveness", "/api/readiness"):
        return await call_next(request)
    if not auth.enabled():
        limited = await _rate_limit_guard(request)
        if limited is not None:
            return limited
        return await call_next(request)
    token = _bearer_token(request)
    # SSO 钩子：身份解析唯一入口（身份头模式优先，其次 Bearer，最后 Cookie）。
    # v0.17.4（安全审计 F2）：身份头必须来自受信代理白名单才生效——
    # 未命中白名单/未配置白名单一律忽略（fail-closed），直连端口伪造头无效。
    header_user = ""
    header_department = ""
    if config.AUTH_IDENTITY_HEADER:
        if auth.proxy_ip_allowed(request.client.host if request.client else None):
            header_user = request.headers.get(config.AUTH_IDENTITY_HEADER, "")
            # 部门头（v0.17.11 PLAN 6.1）：同样只在受信代理来源生效
            if config.AUTH_IDENTITY_DEPARTMENT_HEADER:
                header_department = request.headers.get(
                    config.AUTH_IDENTITY_DEPARTMENT_HEADER, "")
        elif request.headers.get(config.AUTH_IDENTITY_HEADER):
            logger.warning("[auth] 身份头来自非受信来源（不在 AUTH_PROXY_ALLOWED_IPS 白名单），"
                           "已忽略（防伪造冒充）")
    auth_via = ""  # header / bearer / cookie（CSRF 校验只针对 cookie 身份）
    if header_user:
        auth_via = "header"
    elif token:
        auth_via = "bearer"
    else:
        token = request.cookies.get("pap_token", "")
        if token:
            auth_via = "cookie"
    # 解析涉及 SQLite 同步调用，挪到线程池避免阻塞事件循环（v0.16.1）
    request.state.user = await asyncio.to_thread(
        auth.resolve_identity, token, header_user, header_department)
    # Bearer 失效回退 Cookie 身份：迁移期旧客户端可能残留过期 Bearer
    # （历史 localStorage 令牌），不阻断新 Cookie 会话
    if auth_via == "bearer" and request.state.user is None and not header_user:
        cookie_token = request.cookies.get("pap_token", "")
        if cookie_token:
            request.state.user = await asyncio.to_thread(
                auth.resolve_identity, cookie_token, "", header_department)
            if request.state.user is not None:
                auth_via = "cookie"
    # v0.67：身份解析后、401/CSRF 之前限流；未认证请求按来源 IP 计入。
    limited = await _rate_limit_guard(request)
    if limited is not None:
        return limited
    # 连接器入站（PLAN 7.1）：外部系统没有 PAP 账号，端点自身用 HMAC 共享
    # 密钥验签（routes/connectors.py），故在此豁免用户凭据校验；其余
    # /api/connectors 端点仍要求登录身份。
    if path.startswith("/api/") \
            and path not in ("/api/health", "/api/readiness", "/api/liveness",
                             "/api/auth/login") \
            and not path.startswith("/api/connectors/inbound/") \
            and request.state.user is None:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    # CSRF 纵深（v0.17.37 P0-2，spec 4.5）：置于 401 之后——只对
    # 已认证的 cookie 会话校验，未认证请求仍统一回 401
    if auth_via == "cookie" and request.method not in ("GET", "HEAD", "OPTIONS") \
            and path.startswith("/api/") \
            and path not in ("/api/auth/login", "/api/auth/logout") \
            and request.headers.get("X-Requested-With") != "XMLHttpRequest":
        return JSONResponse({"error": "csrf"}, status_code=403)
    request.state.auth_via = auth_via
    _resp = await call_next(request)
    from server import capacity_metrics as _cm
    _cm.record_http_response(getattr(_resp, "status_code", 200))
    return _resp


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(config.PROJECT_ROOT / "web" / "index.html")


@app.get("/console")
async def console_page() -> FileResponse:
    """管理控制台页面（v0.17.29，PLAN 3.1）。页面级路径不受认证中间件拦截
    （与 / 同口径），登录态由页面自行经 /api/health 判定后展示遮罩或跳转。"""
    return FileResponse(config.PROJECT_ROOT / "web" / "console.html")


@app.get("/tokens.css")
async def tokens_css() -> FileResponse:
    """共享设计 token（v0.17.28 快赢体系落盘，聊天页与控制台共用单一来源）。
    白名单式静态文件，不做任意路径文件服务。"""
    return FileResponse(config.PROJECT_ROOT / "web" / "tokens.css",
                        media_type="text/css")


@app.get("/assets/{path:path}")
async def frontend_asset(path: str) -> Any:
    """前端 ES Module / CSS 白名单资源（v0.68）：只读 web/assets 下常规
    .js/.css 文件，拒绝穿越、目录、未知后缀与符号链接逃逸，不做目录列举。"""
    if not path or "\\" in path or ".." in path or "\x00" in path:
        return JSONResponse({"error": "资源不存在"}, status_code=404)
    suffix = Path(path).suffix.lower()
    if suffix not in (".js", ".css"):
        return JSONResponse({"error": "资源不存在"}, status_code=404)
    base = (config.PROJECT_ROOT / "web" / "assets").resolve()
    try:
        target = (base / path).resolve()
        target.relative_to(base)
    except (OSError, ValueError):
        return JSONResponse({"error": "资源不存在"}, status_code=404)
    if not target.is_file():
        return JSONResponse({"error": "资源不存在"}, status_code=404)
    media = "application/javascript" if suffix == ".js" else "text/css"
    return FileResponse(target, media_type=media,
                        headers={"Cache-Control": "no-store"})


@app.get("/api/health", response_model=PublicHealthResponse | HealthResponse,
         response_model_exclude_unset=True)
async def health(request: Request) -> dict:
    file_ok = await asyncio.to_thread(file_assets.check_roots)
    bad_asset = next(
        (p for p in file_assets.ASSET_PREFIXES if file_ok[p] != "ok"), "ok")
    # 认证模式未携带有效 Key：只回最小信息（不泄露模型/工具/包等内部状态）
    if auth.enabled() and request.state.user is None:
        ok = await asyncio.to_thread(db.probe, "state")
        return {"status": "ok" if ok and bad_asset == "ok" else "degraded",
                "auth_enabled": True, "file_assets": bad_asset}
    state_ok, usage_ok = await asyncio.gather(
        asyncio.to_thread(db.probe, "state"),
        asyncio.to_thread(db.probe, "usage"),
    )
    status = "ok" if state_ok and bad_asset == "ok" else "degraded"
    pack_list: list = []
    pending = None
    try:
        pack_list = await asyncio.to_thread(packs.list_packs)
    except Exception as e:
        logger.warning(f"[health] 能力包列表读取失败: {e}")
    if state_ok:
        try:
            pending = await asyncio.to_thread(approval.pending_count)
        except Exception as e:
            logger.warning(f"[health] 待审批数量读取失败: {e}")
            status = "degraded"
    info = {
        "status": status,
        "auth_enabled": auth.enabled(),
        "file_assets": bad_asset,
        "state_db": "ok" if state_ok else "unavailable",
        "usage_db": "ok" if usage_ok else "unavailable",
        "mode": "mock" if config.MOCK_LLM else "live",
        "model": config.MODEL_NAME,
        "llm_base_url": config.LLM_BASE_URL,
        "tools": agent.STATE.tool_names,
        "mcp_enabled": config.MCP_ENABLED,
        "ldap_enabled": config.LDAP_ENABLED,
        "connectors_enabled": config.CONNECTORS_ENABLED,
        "connectors": [c["name"] for c in connectors.list_connectors() if c["enabled"]],
        "custom_tools_exec": custom_tools.exec_mode(),
        "sandbox_auto_build": config.SANDBOX_AUTO_BUILD,
        "packs": pack_list,
        "langfuse_enabled": telemetry.enabled(),
        "langfuse_connected": telemetry.get_client() is not None,
        "pending_approvals": pending,
    }
    if request.state.user is not None:
        info["identity"] = request.state.user  # 前端徽章显示服务端确认的身份
    return info


@app.get("/api/liveness")
async def liveness() -> JSONResponse:
    """轻量存活探针（v0.65）：不查 DB/文件/模型/沙箱。"""
    return JSONResponse(
        {"status": "alive"},
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/readiness")
async def readiness_endpoint() -> JSONResponse:
    """就绪探针（v0.65）：按部署形态并发检查关键依赖，失败返回 503。"""
    status_code, body = await readiness.snapshot()
    return JSONResponse(
        body, status_code=status_code, headers={"Cache-Control": "no-store"})


# ---------------------------------------------------------------- 文档上传（v0.17.7）
# _docx_to_text 已迁往 server/routes/files.py（批 4 收尾，仅上传端点使用）


# ---------------------------------------------------------------- 知识库定位（v0.17.25，PLAN 2.2）

@app.get("/vendor/{name}")
def vendor_file(name: str) -> Any:
    """本地 vendor 静态资源（离线前端约束：mammoth 等第三方库 vendor 到
    web/vendor/，内网断网可用，不引 CDN）。仅纯文件名，防穿越。"""
    if not name or name != Path(name).name or ".." in name \
            or "/" in name or "\\" in name:
        return JSONResponse({"error": "非法资源名"}, status_code=404)
    p = config.PROJECT_ROOT / "web" / "vendor" / name
    if not p.is_file():
        return JSONResponse({"error": "资源不存在"}, status_code=404)
    media = "application/javascript" if name.endswith(".js") else \
        "text/css" if name.endswith(".css") else \
        "image/png" if name.endswith(".png") else "application/octet-stream"
    return FileResponse(str(p), media_type=media)


# 知识库权限判定与库根目录定位已迁往 server/kb_access.py（批 4 收尾，
# 纠正 routes → main 反向依赖；测试 monkeypatch 锚点随迁该模块）。


# ---- 路由注册（编码规范批 4：按资源域拆出 server/routes/，端点实现原样搬迁）----
from server.routes import register  # noqa: E402

register(app)


def _parse_host_port() -> tuple[str, int]:
    host, port = "0.0.0.0", 7100
    argv = sys.argv[1:]
    for i, a in enumerate(argv):
        if a == "--host" and i + 1 < len(argv):
            host = argv[i + 1]
        elif a.startswith("--host="):
            host = a.split("=", 1)[1]
        elif a == "--port" and i + 1 < len(argv):
            port = int(argv[i + 1])
        elif a.startswith("--port="):
            port = int(a.split("=", 1)[1])
    if os.environ.get("PORT"):
        port = int(os.environ["PORT"])
    return host, port


if __name__ == "__main__":
    import uvicorn

    host, port = _parse_host_port()
    logger.info(f"Private Agent Platform 启动于 http://localhost:{port}  (模式: {'mock' if config.MOCK_LLM else 'live'})")
    uvicorn.run(app, host=host, port=port)
