"""知识库访问判定与根目录定位（批 4 收尾：自 server/main.py 迁出，纠正
routes → main 的反向依赖）。

叶子模块：只依赖 packs / custom_tools，不反向引用 main 或 routes。
测试 monkeypatch 锚点即本模块（_kb_home / _declared_kb_packs）。
"""
from pathlib import Path

from . import config, custom_tools, packs

KB_TOOL_DENIED = "无权访问该知识库，请联系管理员或知识库所有者。"


def _kb_home() -> Path:
    """知识库根目录（kb/<库名>/<文档名>）。独立函数便于测试替身注入。"""
    return config.KB_HOME


def _declared_kb_packs() -> list[dict]:
    """启用包中声明了 knowledge_bases 的清单（kb 名 → 包归属 + 包级 RBAC）。
    独立函数便于测试替身注入。"""
    return [p for p in packs.enabled_packs() if p.get("knowledge_bases")]


def kb_allowed(kb: str, role: str | None, department: str | None = None,
               packs_list: list[dict] | None = None,
               username: str | None = None) -> bool:
    """定位端点权限（fail-closed，PLAN 2.4 多包 OR 合并）：kb 名必须被启用包
    knowledge_bases 声明，且**任一声明包**按「角色 + 部门」双重校验通过即放行
    （跨领域通用库形态：同一库挂多个领域包，各包自治授权，任一授权链成立即可见；
    任一维度未配置 = 该维度放行，与工具层/提示层同口径；role=None 视为开放模式
    放行；admin 全局视图跨部门放行；未分配部门不命中白名单）。堵住「包 RBAC 挡了
    检索工具、定位端点仍可枚举翻库」的旁路（PLAN 2.2 澄清 4）。
    全部声明包拒绝或库未声明 → False（不区分「不存在」与「无权」）。

    v0.86（PLAN 18.2）：username 非空时先查 kb_members 成员表——active 成员
    放行（含未被任何启用包声明的共享库），removed 成员直接拒绝（覆盖领域包
    RBAC），无成员记录再回退上述领域包 RBAC；成员查询异常 fail-closed 返回
    False。username 为空/None 时行为与旧版一致；role=None 仅在已声明库内放行。"""
    # v0.86（PLAN 18.2）：username 非空时先查 kb_members 成员表：
    # active 成员放行（含未声明库）；removed 成员拒绝（优先于领域包 RBAC）；
    # 无成员记录回退原有领域包 RBAC；查询异常 fail-closed 拒绝。
    if username:
        try:
            from . import kb_members
            state = kb_members.membership_state(kb, username)
        except Exception:
            return False
        if state == "active":
            return True
        if state == "removed":
            return False
    for p in (packs_list if packs_list is not None else _declared_kb_packs()):
        if kb in (p.get("knowledge_bases") or []):
            if role is None:
                return True  # 开放模式（认证关闭）
            # 角色+部门判定复用 pack_scope_denied（与提示层/执行层同一实现，防口径漂移）；
            # department=None 归一为 "" 保持本函数纯函数语义（不回落上下文，fail-closed）
            if custom_tools.pack_scope_denied(
                    p.get("name", kb), p.get("allowed_roles") or [],
                    p.get("allowed_departments") or [],
                    role=role, department=department or "") is None:
                return True
    return False


def kb_recall_allowed(kb: str, role: str | None, department: str | None = None,
                      username: str | None = None,
                      packs_list: list[dict] | None = None) -> bool:
    """统一召回授权（v0.90 / PLAN 19.2）：所有检索入口的单一判定。

    - 启用成员管理（kb_members 有该库任意一行，含 removed）：成员状态权威——
      active 放行；removed 与无成员行（含 admin、开放模式匿名）一律拒绝；
      无 username 拒绝。
    - 未启用成员管理：回退 kb_allowed（声明包 RBAC；开放模式 role=None 仅声明库放行，
      兼容 18.2 之前语义）。
    任何查询异常 fail-closed 返回 False。"""
    try:
        from . import kb_members
        managed = kb_members.has_members(kb)
    except Exception:
        return False
    if managed:
        if not username:
            return False
        try:
            return kb_members.membership_state(kb, username) == "active"
        except Exception:
            return False
    return kb_allowed(kb, role, department, packs_list=packs_list,
                      username=username)


def current_kb_identity() -> tuple[str | None, str | None, str | None]:
    """当前调用身份 (username, role, department)，与路由层口径一致（返回副本，
    不缓存；每次调用实时解析 ContextVar / current_user）。"""
    from . import auth, usage
    ident = usage.current_identity.get()
    if ident is not None:
        return (ident.username or None, ident.role, ident.department or "")
    if not auth.enabled():
        return (None, None, None)
    username = usage.current_user.get() or ""
    username = "" if username == "anonymous" else username
    return (username or None, auth.current_role(), auth.current_department() or "")
