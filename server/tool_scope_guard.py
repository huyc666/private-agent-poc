"""领域包工具的导入/自定义工具范围守卫（24.5 自 custom_tools 拆出）。"""
import json
import logging

logger = logging.getLogger("server.custom_tools")


def pack_role_denied(pack: str, allowed_roles: list | None,
                     role: str | None = None) -> str | None:
    """领域包 allowed_roles 执行侧校验（PLAN 1.2 包级 RBAC）。返回拒绝文案或
    None（放行）。语义：未配置（空列表）不限制；admin 全局视图放行（开放模式/
    匿名按 auth.current_role 契约同为 admin，行为等同不限制）；其余角色严格
    白名单。执行入口校验是最终权限边界——提示层过滤（包片段）只防误触，
    防不了提示词注入，二者缺一不可。"""
    if not allowed_roles:
        return None
    if role is None:
        from server import auth
        role = auth.current_role()
    if role == "admin" or role in allowed_roles:
        return None
    return (f"领域包「{pack}」仅限 {'、'.join(allowed_roles)} 角色使用，"
            "当前身份无权限调用")


def _norm_dept(value: str | None) -> str:
    """部门值归一化（strip + casefold，PLAN 2.3）：防空格/大小写差异造成
    「部门名看似相同却不匹配」的静默失效。"""
    return (value or "").strip().casefold()


def pack_scope_denied(pack: str, allowed_roles: list | None,
                      allowed_departments: list | None = None,
                      role: str | None = None,
                      department: str | None = None) -> str | None:
    """包级 RBAC 双维度执行侧校验（PLAN 1.2 角色 + PLAN 2.3 部门，两维 AND）。
    返回拒绝文案或 None（放行）。语义：任一维度未配置 = 该维度不限制；admin
    全局视图对两个维度均放行（开放模式/匿名按 auth.current_role 契约同为
    admin，行为等同不限制）；部门命中用归一化比较（strip + casefold），
    未分配部门（空串）不命中任何白名单（fail-closed，最小权限）。执行入口
    校验是最终权限边界——提示层过滤只防误触，防不了提示词注入。"""
    denied = pack_role_denied(pack, allowed_roles, role=role)
    if denied:
        return denied
    if not allowed_departments:
        return None
    if role is None:
        from server import auth
        role = auth.current_role()
    if role == "admin":
        return None  # 全局视图：跨部门放行
    if department is None:
        from server import auth
        department = auth.current_department()
    norm = _norm_dept(department)
    if norm and norm in {_norm_dept(d) for d in allowed_departments}:
        return None
    shown = "、".join(str(d) for d in allowed_departments)
    return (f"领域包「{pack}」仅限 {shown} 部门使用，当前身份无权限调用")


def kb_pack_tool_denied(knowledge_bases: list | None) -> str | None:
    """声明了 knowledge_bases 的包执行侧授权（v0.90 / PLAN 19.2）：全部声明库经
    kb_access.kb_recall_allowed 放行才执行（ALL 语义，fail-closed）；拒绝文案固定，
    不暴露库名/包内路径。每次调用实时解析身份（不缓存）。"""
    kbs = [str(k).strip() for k in (knowledge_bases or []) if str(k).strip()]
    if not kbs:
        return None
    from server import kb_access
    try:
        username, role, department = kb_access.current_kb_identity()
    except Exception:
        return kb_access.KB_TOOL_DENIED
    for kb in kbs:
        try:
            if not kb_access.kb_recall_allowed(kb, role, department,
                                               username=username):
                return kb_access.KB_TOOL_DENIED
        except Exception:
            return kb_access.KB_TOOL_DENIED
    return None


def _guard_pack_tool(tool, pack: str, allowed_roles: list | None,
                     allowed_departments: list | None = None,
                     knowledge_bases: list | None = None):
    """包级 RBAC 执行侧包装：替换 StructuredTool 的执行入口（func/coroutine），
    调用前先做角色+部门校验（PLAN 2.3）。声明了 knowledge_bases 的包（v0.90 /
    PLAN 19.2）改由 kb_pack_tool_denied 逐库判定成员/授权（含无 RBAC 配置的包）。
    args_schema 与描述已按原函数构建，仅替换执行函数不影响参数定义；同步/异步
    两条路径分别包装。"""
    kbs = [str(k).strip() for k in (knowledge_bases or []) if str(k).strip()]
    if tool is None or not (allowed_roles or allowed_departments or kbs):
        return tool

    def _identity() -> tuple:
        try:
            from server import kb_access
            username, role, department = kb_access.current_kb_identity()
            return (username, role, department or "")
        except Exception:  # noqa: BLE001
            return (None, None, "")

    def _audit(outcome: str, reason: str = "", hit_docs=None) -> None:
        try:
            from server import kb_search_audit
            username, role, department = _identity()
            kb_search_audit.log(
                username or "", role or "", department or "",
                kbs[0] if kbs else pack, "pack_tool", "", outcome, reason,
                hit_docs=hit_docs or [])
        except Exception:  # noqa: BLE001 - 审计失败不阻塞工具调用
            logger.warning("[custom-tools] 检索审计写入失败（pack_tool）")

    def _hit_docs(result) -> list:
        if not isinstance(result, str):
            return []
        start = result.find("<kb-citations>")
        end = result.find("</kb-citations>")
        if start < 0 or end <= start:
            return []
        raw = result[start + len("<kb-citations>"):end].strip()
        try:
            items = json.loads(raw)
        except ValueError:
            return []
        docs: list = []
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    doc = item.get("doc")
                    if isinstance(doc, str) and doc and doc not in docs:
                        docs.append(doc)
        return docs

    def _deny() -> str | None:
        denied = pack_scope_denied(pack, allowed_roles, allowed_departments)
        if denied:
            _audit("denied", "pack_scope")
            return denied
        if kbs:
            denied = kb_pack_tool_denied(kbs)
            if denied:
                _audit("denied", "kb_access")
                return denied
        return None

    if tool.func is not None:
        orig = tool.func

        def _guarded(*args, **kwargs):
            denied = _deny()
            if denied:
                return denied
            from server import kb_doc_acl
            ident = _identity()
            try:
                with kb_doc_acl.identity_scope(*ident):
                    result = orig(*args, **kwargs)
            except Exception:
                _audit("error", "exception")
                raise
            docs = _hit_docs(result)
            _audit("ok" if docs else "empty", "", docs)
            return result

        tool.func = _guarded
    if getattr(tool, "coroutine", None) is not None:
        orig_coro = tool.coroutine

        async def _guarded_async(*args, **kwargs):
            denied = _deny()
            if denied:
                return denied
            from server import kb_doc_acl
            ident = _identity()
            try:
                with kb_doc_acl.identity_scope(*ident):
                    result = await orig_coro(*args, **kwargs)
            except Exception:
                _audit("error", "exception")
                raise
            docs = _hit_docs(result)
            _audit("ok" if docs else "empty", "", docs)
            return result

        tool.coroutine = _guarded_async
    return tool
