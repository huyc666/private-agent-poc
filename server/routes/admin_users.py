"""管理控制台端点（admin 专属）：用户与 Key 管理（PLAN 3.1）+
包管理（PLAN 3.2）+ 目录用户同步（PLAN 7.2）+ 沙箱镜像重建（PLAN 7.4）+
生产就绪自检（v0.30.0）+ 包生命周期补全（v0.36.0）。
自 server/main.py 原样搬迁。"""
import asyncio
import logging
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from server import (agent, audit, auth, ldap_auth, pack_market, packs,
                    preflight, sandbox_build)
from server.webdeps import (AdminDepartmentSet, AdminPasswordSet,
                            AdminRoleSet, AdminUserCreate, AdminUserOption,
                            LdapSyncRequest, PackInstallRequest,
                            PreflightRequest, SandboxRebuildRequest,
                            _admin_guard)

logger = logging.getLogger(__name__)

router = APIRouter()


# ---- PLAN 3.1 管理控制台：用户与 Key 管理（admin 专属，CLI 能力收口到页面）----

def _audit(operator: str, action: str, target: str, role: str = "") -> None:
    """管理动作结构化日志（AC10）+ 统一审计落库（PLAN 6.3）。
    绝不打印明文 Key 等敏感值。"""
    logger.info(f"[admin] {operator} {action} {target}")
    audit.log(operator, role, action, target=target)


@router.get("/api/admin/users")
async def admin_list_users(request: Request) -> Any:
    """用户全量清单（AC2）：口径与 CLI list 一致，状态判定（正常/已过期/已吊销）
    由前端按 revoked / expires_at 呈现。"""
    if err := _admin_guard(request):
        return err
    return {"users": auth.list_users()}


@router.post("/api/admin/users")
async def admin_create_user(request: Request, req: AdminUserCreate) -> Any:
    """建用户（AC3）：响应携带一次性明文 Key，服务端不落日志不复存。"""
    if err := _admin_guard(request):
        return err
    key = auth.add_user(req.username, role=req.role, days=req.days,
                        department=req.department)
    if key is None:
        return JSONResponse(
            {"error": "创建失败：用户名已存在、为保留名（shared）、超长（>64 字）或角色非法"},
            status_code=400)
    _audit(request.state.user["username"], "创建用户", req.username.strip(),
           role=request.state.user["role"])
    return {"key": key}


@router.post("/api/admin/users/{username}/rotate")
async def admin_rotate_key(request: Request, username: str,
                           req: AdminUserOption) -> Any:
    """轮换 Key（AC4）：旧 Key 立即失效。已吊销用户拒绝轮换——rotate 会清
    吊销位，须封死「借轮换复活」的口子（吊销不可恢复，spec 澄清 4）。"""
    if err := _admin_guard(request):
        return err
    # 评审问题1：路径参数先归一化（auth 层 set_role 等会 strip），否则带空格
    # 变体（如 %20admin）可绕过「不能操作自己」的自保护比较
    username = (username or "").strip()
    if auth.user_by_name(username) is None:
        return JSONResponse({"error": "用户不存在或已吊销"}, status_code=404)
    key = auth.rotate_user(username, days=req.days)
    if key is None:
        return JSONResponse({"error": "用户不存在"}, status_code=404)
    _audit(request.state.user["username"], "轮换 Key", username,
           role=request.state.user["role"])
    return {"key": key}


@router.post("/api/admin/users/{username}/password")
async def admin_reset_password(request: Request, username: str,
                               req: AdminPasswordSet) -> Any:
    """重置密码（AC5）：长度服务端强校验，明文不落日志。"""
    if err := _admin_guard(request):
        return err
    username = (username or "").strip()
    if auth.user_by_name(username) is None:
        return JSONResponse({"error": "用户不存在或已吊销"}, status_code=404)
    if len(req.password or "") < auth.MIN_PASSWORD_LEN:
        return JSONResponse(
            {"error": f"密码至少 {auth.MIN_PASSWORD_LEN} 位"}, status_code=400)
    if not auth.set_password(username, req.password):
        return JSONResponse({"error": "密码设置失败"}, status_code=400)
    _audit(request.state.user["username"], "重置密码", username,
           role=request.state.user["role"])
    return {"ok": True}


@router.post("/api/admin/users/{username}/role")
async def admin_set_role(request: Request, username: str, req: AdminRoleSet) -> Any:
    """设角色（AC6）：立即生效；admin 不能把自己的角色改为非 admin
    （防最后一个管理员自锁，端点层判定——CLI 保持原行为）。"""
    if err := _admin_guard(request):
        return err
    username = (username or "").strip()
    if req.role not in auth.ROLES:
        return JSONResponse({"error": "非法角色"}, status_code=400)
    operator = request.state.user["username"]
    if operator == username and req.role != "admin":
        return JSONResponse(
            {"error": "不能把自己的角色改为非 admin"}, status_code=400)
    if not auth.set_role(username, req.role):
        return JSONResponse({"error": "用户不存在或已吊销"}, status_code=404)
    _audit(operator, "设角色", f"{username} → {req.role}",
           role=request.state.user["role"])
    return {"ok": True}


@router.post("/api/admin/users/{username}/department")
async def admin_set_department(request: Request, username: str,
                               req: AdminDepartmentSet) -> Any:
    """设部门（AC7）：空串清除；调岗即时生效（报表/知识库分库权限按新部门）。"""
    if err := _admin_guard(request):
        return err
    username = (username or "").strip()
    if not auth.set_department(username, req.department):
        return JSONResponse({"error": "用户不存在或已吊销"}, status_code=404)
    _audit(request.state.user["username"], "设部门",
           f"{username} → {req.department.strip() or '（清空）'}",
           role=request.state.user["role"])
    return {"ok": True}


@router.post("/api/admin/users/{username}/revoke")
async def admin_revoke_user(request: Request, username: str) -> Any:
    """吊销账号（AC8）：pak- Key 与 pat- 令牌立即失效，不可恢复（无解禁）。"""
    if err := _admin_guard(request):
        return err
    username = (username or "").strip()
    operator = request.state.user["username"]
    if operator == username:
        return JSONResponse({"error": "不能吊销自己"}, status_code=400)
    if not auth.revoke_user(username):
        return JSONResponse({"error": "用户不存在或已吊销"}, status_code=404)
    _audit(operator, "吊销账号", username, role=request.state.user["role"])
    return {"ok": True}


# ---- PLAN 3.2 包与审批面板：包管理端点（admin 专属，packs.py 函数收口到页面）----

def _pack_toggle_result(result: tuple[str, str]) -> dict | JSONResponse:
    """启停结构化结果 → HTTP 响应（评审①：按状态分流，不靠文案子串猜测）。"""
    status, msg = result
    if status == "ok":
        return {"ok": True, "message": msg}
    return JSONResponse(
        {"error": msg},
        status_code={"not_found": 404, "refused": 400, "error": 500}[status])


@router.get("/api/admin/packs")
async def admin_list_packs(request: Request) -> Any:
    """包全量清单（AC1）：口径与 packs.list_packs 管理视图一致，含平台包。"""
    if err := _admin_guard(request):
        return err
    return {"packs": packs.list_packs()}


@router.post("/api/admin/packs/{name}/disable")
async def admin_disable_pack(request: Request, name: str) -> Any:
    """停用领域包（AC2/AC3）：立即生效并持久化（STATE_DB disabled_packs 表）。
    平台包拒停（400，前端按钮隐藏只是体验层，服务端是防线）。"""
    if err := _admin_guard(request):
        return err
    result = packs._toggle_pack(name.strip(), enable=False)
    if result[0] == "ok":  # 仅成功动作记审计（AC4）
        _audit(request.state.user["username"], "停用包", name.strip(),
               role=request.state.user["role"])
    return _pack_toggle_result(result)


@router.post("/api/admin/packs/{name}/enable")
async def admin_enable_pack(request: Request, name: str) -> Any:
    """启用领域包（AC2/AC3）：status≠ok 拒启（400，不把故障包引进运行时）。"""
    if err := _admin_guard(request):
        return err
    result = packs._toggle_pack(name.strip(), enable=True)
    if result[0] == "ok":  # 仅成功动作记审计（AC4）
        _audit(request.state.user["username"], "启用包", name.strip(),
               role=request.state.user["role"])
    return _pack_toggle_result(result)


# ---- PLAN 7.2 目录用户同步（admin 专属，显式动作，不在启动时自动跑）----

@router.post("/api/admin/ldap/sync")
async def admin_ldap_sync(request: Request, req: LdapSyncRequest) -> Any:
    """批量同步目录用户：默认 dry_run（只报告不落库），实跑需显式 dry_run=false。
    只增不删：已吊销账号跳过，角色不覆盖（授权仍在本平台）。"""
    if err := _admin_guard(request):
        return err
    if not ldap_auth.enabled():
        return JSONResponse({"error": "LDAP 未启用或配置不完整"}, status_code=400)
    result = await asyncio.to_thread(auth.sync_directory_users, req.dry_run)
    if not req.dry_run:
        _audit(request.state.user["username"], "LDAP 用户同步",
               f"新建 {result['created']} / 更新 {result['updated']}"
               f" / 跳过 {result['skipped']}",
               role=request.state.user["role"])
    return result


# ---- PLAN 7.4 沙箱镜像自动构建（admin 专属，部署动作，默认 dry_run）----

@router.post("/api/admin/sandbox/rebuild")
async def admin_sandbox_rebuild(request: Request, req: SandboxRebuildRequest) -> Any:
    """按已启用包的 requires_modules 重建沙箱镜像。

    默认 dry_run：只汇总依赖并写 sandbox/requirements.pack.txt，不调用 docker。
    真实构建需显式 dry_run=false（会拉取 pip 依赖并重启沙箱容器）。
    构建完成后清理包扫描缓存，使依赖检查按新镜像重新判定。
    """
    if err := _admin_guard(request):
        return err
    result = await asyncio.to_thread(sandbox_build.build_image, req.dry_run,
                                     req.recreate)
    if not req.dry_run:
        _audit(request.state.user["username"], "沙箱镜像重建",
               f"{result.get('status')} / {len(result.get('modules') or [])} 个依赖",
               role=request.state.user["role"])
    if result.get("status") != "ok":
        return JSONResponse(result, status_code=500)
    if not req.dry_run:
        packs.invalidate_scan_cache()
    return result


# ---- v0.30.0 生产就绪自检（admin 专属，只读，结果在响应体内）----

@router.post("/api/admin/preflight")
async def admin_preflight(request: Request, req: PreflightRequest) -> Any:
    """运行上线自检：只读探测，不修改任何配置与运行状态。

    结果体固定为 {"ok", "counts", "checks"}——自检失败不是 HTTP 错误，
    因此始终 200，由调用方按 ok/counts 判定。非 dry-run 概念不适用。
    """
    if err := _admin_guard(request):
        return err
    result = await asyncio.to_thread(preflight.run, None, not req.skip_network)
    counts = result["counts"]
    _audit(request.state.user["username"], "生产自检",
           f"{counts['pass']} 通过 / {counts['warn']} 警告"
           f" / {counts['fail']} 失败",
           role=request.state.user["role"])
    return result


# ---- v0.36.0 包生命周期补全（admin 专属，控制台直接操作，不经图内审批）----
# 说明：这些端点本身已由 _admin_guard 限定为管理员，等价于「人工审批已通过」；
# 图内 approval 只服务于对话里模型主动发起的危险动作。

@router.post("/api/admin/pack-market/install")
async def admin_pack_market_install(request: Request,
                                    req: PackInstallRequest) -> Any:
    """从包市场安装一个包（写入 packs/ 并热加载）。version 留空取最高版本。"""
    if err := _admin_guard(request):
        return err
    text = await asyncio.to_thread(pack_market.execute_install_sync,
                                   req.name, req.version)
    if not text.startswith("安装成功"):
        return JSONResponse({"ok": False, "message": text}, status_code=400)
    packs.invalidate_scan_cache()
    await asyncio.to_thread(agent.maybe_reload_custom_tools)
    _audit(request.state.user["username"], "包市场安装",
           f"{req.name}@{req.version or 'latest'}",
           role=request.state.user["role"])
    return {"ok": True, "message": text}


@router.post("/api/admin/packs/{name}/sign")
async def admin_pack_sign(name: str, request: Request) -> Any:
    """为手工放入的包签名（需配置 PACK_SIGNING_KEY）。"""
    if err := _admin_guard(request):
        return err
    text = await asyncio.to_thread(packs.sign_pack, name)
    if "不存在" in text:
        return JSONResponse({"ok": False, "message": text}, status_code=404)
    if text.startswith("签名失败"):
        return JSONResponse({"ok": False, "message": text}, status_code=400)
    if text.startswith("领域包") and "已签名" in text:
        _audit(request.state.user["username"], "包签名", name.strip().lower(),
               role=request.state.user["role"])
    return {"ok": True, "message": text}


@router.post("/api/admin/packs/{name}/delete")
async def admin_pack_delete(name: str, request: Request) -> Any:
    """删除整个领域包目录（不可恢复）。平台包在 packs.delete_pack 之外不受保护，
    因此这里额外拦截 platform=true 的包，避免误删核心包。"""
    if err := _admin_guard(request):
        return err
    target = name.strip().lower()
    info = {p["name"]: p for p in packs.list_packs()}.get(target)
    if info and info.get("platform"):
        return JSONResponse(
            {"ok": False, "message": f"平台包「{target}」不可删除"},
            status_code=400)
    text = await asyncio.to_thread(packs.delete_pack, name)
    if "不存在" in text:
        return JSONResponse({"ok": False, "message": text}, status_code=404)
    if "失败" in text:
        return JSONResponse({"ok": False, "message": text}, status_code=400)
    await asyncio.to_thread(agent.maybe_reload_custom_tools)
    _audit(request.state.user["username"], "删除包", target,
           role=request.state.user["role"])
    return {"ok": True, "message": text}
