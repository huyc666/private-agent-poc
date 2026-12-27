"""管理类工具：技能 / 自定义工具 / 领域包 / 多 Agent 编排，以及内核工具装配清单。

这些工具是 Agent 对自身能力的「运行时管理接口」，全部经审批门
（approval.require_approval）保护危险操作，fail-closed。

能力分层约定：
- 内核工具（tools_builtin.py）：安全边界相关的最小集合
- 平台包/领域包工具：经 packs.load_pack_tools() 挂载，不在本文件
- 本文件工具：上述两类能力的生命周期管理

注意：enable/disable/create/delete_pack 改变能力边界后需重建 Agent 图，
通过 _reload_graph() 懒导入 agent 模块实现（避免与 agent.py 的循环依赖）。
"""
import logging

from . import (approval, config, custom_tools, pack_market, packs,
               sandbox_build, skills)
from .state import STATE
from .tools_builtin import (calculate_formula, delete_workspace_file,
                            list_uploaded_docs, merge_memory, read_text_file,
                            render_ui_card, run_python_code, save_memory,
                            save_output_file)
from .tools_kb_collab import (kb_apply_join, kb_create_library,
                              kb_decide_request, kb_invite_member,
                              kb_list_libraries, kb_list_members,
                              kb_list_my_approvals, kb_remove_member,
                              kb_transfer_owner)

logger = logging.getLogger(__name__)


def _reload_graph() -> None:
    """管理操作改变能力边界后重建 Agent 图（懒导入避免与 agent.py 循环依赖）。"""
    from . import agent
    agent.maybe_reload_custom_tools()


# ---------------------------------------------------------------- 技能工具

def list_skills_tool() -> str:
    """列出当前可用的技能（名称 + 一句话描述）：通用技能 + 本人专属技能
    （user 角色创建的技能仅本人可见，他人专属技能不在列表中）。"""
    items = skills.list_skills(skills.current_scope())
    if not items:
        return "当前没有可用技能。可以用 create_skill 工具创建一个。"
    return "\n".join(f"- {s['name']}: {s['description']}" for s in items)


def load_skill(name: str) -> str:
    """加载指定技能的完整指令内容（SKILL.md）。任务匹配某个技能描述时先调用本工具获取指令。
    可加载通用技能与本人专属技能；他人专属技能不可见。"""
    content = skills.load_skill(name, skills.current_scope())
    return content if content is not None else f"技能「{name}」不存在，可用 list_skills_tool 查看全部技能"


def create_skill(name: str, description: str, instructions: str,
                 overwrite: bool = False) -> str:
    """创建一个新技能，或在技能已存在时（overwrite=true）整体替换其指令内容。
    name 为小写字母/数字/连字符（如 weekly-report）；description 一句话说明何时使用；
    instructions 为完整 Markdown 指令。技能已存在且未显式传 overwrite=true 时会拒绝
    （防止误覆盖）；更新场景请把 overwrite 设为 true 并在回复中说明将替换原内容。
    存储分流（v0.17.41 起共享层收口审批门）：user 角色创建的技能落本人专属域
    skills_personal/<域>/（仅本人可见，自助落盘免审批）；approver/admin/开放模式
    创建的是全员可见的共享技能（skills/），属危险操作，执行前需用户批准。"""
    from . import auth
    name = name.strip().lower()  # 统一规范化：审批展示与实际落盘同名（对齐 create_pack）
    if auth.current_role() == "user" and skills.current_scope() is not None:
        # 专属域写入：影响面限于本人会话，自助落盘免审批（与自定义工具同原则）
        return skills.create_skill(name, description, instructions,
                                   overwrite=overwrite)
    # 共享技能 = 全员可见能力资产：与 create_custom_tool/create_pack 同口径走审批门
    return approval.require_approval(
        "create_skill",
        {"name": name, "description": description, "overwrite": overwrite,
         "instructions_preview": instructions[:300]},
        "技能创建",
        lambda: skills.create_skill(name, description, instructions,
                                    overwrite=overwrite))


# ---------------------------------------------------------------- 自定义工具（对话式创建，免重启）

def list_custom_tools() -> str:
    """列出当前可用的自定义工具（通用工具 + 当前身份可见的专属工具，含名称与
    功能描述）。user 角色仅见本人专属域工具；approver/admin 全局视图（专属工具
    以「域/工具名」列出）；开放模式仅通用工具。"""
    from . import auth
    items = custom_tools.list_custom_tools()
    role = auth.current_role()
    scope = custom_tools.current_scope()
    extra: list[dict] = []
    if auth.enabled():
        # 审查问题3修复：开放模式无专属域概念，短路避免误建 custom_tools_personal/
        # 目录、也避免列出 run_custom_tool 实际拒绝执行的遗留工具（与技能层对齐）
        if role == "user" and scope:
            extra = custom_tools.list_personal_tools(scope)
        elif role in ("approver", "admin"):
            extra = custom_tools.list_personal_all()
    if not items and not extra:
        return "当前没有自定义工具。可以用 create_custom_tool 工具创建一个。"
    lines = [f"- {t['name']}: {t['description']}" for t in items]
    if role == "user" and scope:
        # 本人专属视图：条目来自 list_personal_tools（无 scope 键），平铺名称
        # （与 run_custom_tool 的 name 参数一致，无需「域/」前缀）
        lines += [f"- {t['name']}: {t['description']}（本人专属，经 run_custom_tool 调用）"
                  for t in extra]
    else:
        # 全局视图：带「域/」前缀，跨域同名经 run_custom_tool 以「域/工具名」消歧
        lines += [f"- {t['scope']}/{t['name']}: {t['description']}"
                  f"（专属域：{t['scope']}，经 run_custom_tool 以「域/工具名」调用）"
                  for t in extra]
    return "\n".join(lines)


async def create_custom_tool(name: str, code: str) -> str:
    """创建一个新的自定义工具（写入可执行 Python 代码，通用工具属危险操作、
    执行前需用户批准）。name 为小写字母/数字/下划线（如 dice_roll）；code 为
    完整 Python 源文件，必须定义一个与 name 同名、带 docstring 的顶层函数
    （docstring 即工具描述，会展示给模型），参数带类型注解、返回 str。
    存储按角色分流（v0.17.12）：user 角色创建的工具落本人专属域
    custom_tools_personal/<域>/（仅本人会话可见可用，自助落盘免审批，下一轮
    对话起经 run_custom_tool 调用）；approver/admin 创建通用工具
    （custom_tools/，全员可用，仍走审批门）。"""
    from . import auth
    scope = custom_tools.current_scope() if auth.current_role() == "user" else None
    err = custom_tools.validate_tool_code(
        name, code, strict=config.SANDBOX_TOOL_IMPORT_STRICT)
    if err:
        return f"创建失败：{err}"
    if scope is not None:
        # 专属域写入：影响面限于本人会话，自助落盘免审批（与技能层同原则）
        return custom_tools.write_custom_tool(name, code, scope=scope)
    return approval.require_approval(
        "create_custom_tool", {"name": name, "code_preview": code[:300]},
        "工具创建", lambda: custom_tools.write_custom_tool(name, code))


async def delete_custom_tool(name: str) -> str:
    """删除一个已存在的自定义工具。删除通用工具属危险操作（执行前需用户批准）；
    user 角色删除本人专属域工具为自助操作（免审批）。删除后无需重启，
    下一轮对话起不再可调用。"""
    from . import auth
    role = auth.current_role()
    scope = custom_tools.current_scope() if role == "user" else None
    if scope is not None and custom_tools.personal_tool_path(name, scope) is not None:
        # 本人专属工具：自助删除，免审批
        return custom_tools.delete_custom_tool_file(name, scope=scope)
    if not any(t["name"] == name for t in custom_tools.list_custom_tools()):
        return f"自定义工具「{name}」不存在，可用 list_custom_tools 查看全部自定义工具"
    return approval.require_approval(
        "delete_custom_tool", {"name": name}, "工具删除",
        lambda: custom_tools.delete_custom_tool_file(name))


async def run_custom_tool(name: str, args: dict) -> str:
    """调用专属自定义工具（user 创建的专属域工具不直接挂载，需经本工具调用）。
    name 为工具名（本人专属域），全局视图角色可用「域/工具名」消歧跨域同名；
    args 为参数对象，键与工具函数参数一致。通用自定义工具已直接挂载，
    直接调用即可，无需经本工具。他人专属工具不可见也不可调用。"""
    return await custom_tools.run_personal_tool(name, args)

# run_custom_tool 的参数名 args 与 Python *args 约定冲突，Pydantic v2
# validate_arguments 会生成 v__args 内部字段，导致 StructuredTool.from_function
# 调用时传递多余参数（TypeError: got an unexpected keyword argument 'v__args'）。
# 显式指定 args_schema 绕过 infer_schema 的自动推断。
from pydantic import BaseModel


class _RunCustomToolArgs(BaseModel):
    name: str
    args: dict


# ---------------------------------------------------------------- 领域包管理

def list_packs() -> str:
    """列出全部领域包（Domain Pack）及其状态：名称、版本、描述、是否启用、包含的工具与技能。领域包是通用内核之上的可插拔领域能力单元。"""
    items = packs.list_packs()
    if not items:
        return "当前没有领域包（packs/ 目录为空）。"
    lines = []
    trust_map = {"signed": "🔏已签名", "unsigned": "🔓未签名",
                 "invalid": "⚠️签名无效", "signed-unverified": "🔏已签名(未校验)"}
    for p in items:
        if p["status"] != "ok":
            state = f"⚠️ 不可用（{p['error']}）"
        elif p.get("platform"):
            state = "🏛 平台包（始终启用）"
        else:
            state = "✅ 已启用" if p["enabled"] else "⏸ 已禁用"
        caps = []
        if p["tools"]:
            caps.append("工具: " + ", ".join(p["tools"]))
        if p["skills"]:
            caps.append("技能: " + ", ".join(p["skills"]))
        if p.get("permissions"):
            caps.append("权限声明: " + ", ".join(p["permissions"]))
        caps.append(trust_map.get(p.get("trust", "unsigned"), "🔓未签名"))
        lines.append(f"- **{p['name']}** v{p['version']} {state}\n"
                     f"  {p['description']}" + ("\n  " + "；".join(caps) if caps else ""))
    return "\n".join(lines)


async def enable_pack(name: str) -> str:
    """启用一个领域包（危险操作：会为 Agent 挂载新的可执行工具，执行前需用户批准）。name 为包名（如 weather-ops），可用 list_packs 查看。启用后无需重启立即生效（运行时内存态）。"""
    name = name.strip().lower()  # 统一规范化：检查与执行用同一个名字
    known = {p["name"] for p in packs.list_packs()}
    if name not in known:
        return f"领域包「{name}」不存在，可用 list_packs 查看全部领域包"

    def _do() -> str:
        result = packs.enable_pack(name)
        _reload_graph()  # 立即重建图，免重启生效
        return result

    # 审批卡片上展示信任状态与权限声明，让审批人知情决策
    info = {p["name"]: p for p in packs.list_packs()}.get(name, {})
    args = {"name": name, "trust": info.get("trust", "unsigned"),
            "permissions": info.get("permissions", [])}
    return approval.require_approval("enable_pack", args, "启用", _do)


async def disable_pack(name: str) -> str:
    """禁用一个领域包（危险操作：会改变 Agent 能力边界，执行前需用户批准）。禁用后该包的工具/技能/提示词立即从 Agent 移除，无需重启（运行时内存态，重启后按 ENABLED_PACKS 配置恢复）。平台包（platform=true，跨领域通用能力）不可禁用。"""
    name = name.strip().lower()  # 统一规范化：检查与执行用同一个名字
    info = {p["name"]: p for p in packs.list_packs()}
    if name not in info:
        return f"领域包「{name}」不存在，可用 list_packs 查看全部领域包"
    if info[name].get("platform"):
        # 平台包治理规则：运行时不可禁用，直接拒绝（不发起审批）
        return packs.disable_pack(name)

    def _do() -> str:
        result = packs.disable_pack(name)
        _reload_graph()  # 立即重建图，免重启生效
        return result

    return approval.require_approval("disable_pack", {"name": name}, "禁用", _do)


async def create_pack(name: str, description: str, prompt: str = "",
                      tool_name: str = "", tool_code: str = "",
                      skill_name: str = "", skill_description: str = "",
                      skill_instructions: str = "",
                      env: dict = None,
                      requires_env: list = None,
                      requires_modules: list = None,
                      permissions: list = None,
                      platform: bool = False) -> str:
    """创建一个新的领域包（危险操作：会在 packs/ 下写入可执行代码与配置，执行前需用户批准）。
    name 为小写字母/数字/连字符（如 finance-ops）；description 一句话说明该领域包的能力；
    可同时携带一个初始工具（tool_name + tool_code，与 create_custom_tool 同样的代码约定：
    同名顶层函数、docstring 即描述、参数带类型注解、返回 str、文件完全自包含不得 import server 模块）、
    一个初始技能（skill_name + skill_description + skill_instructions）和领域提示词 prompt。
    包级配置（可选）：env 为环境变量默认值字典（仅外部未显式设置时注入，如 {"FINANCE_API_URL": "http://internal:8080"}）；
    requires_env 为必须由部署方提供的环境变量名列表（缺失则整包不加载）；
    requires_modules 为依赖的 Python 模块名列表（缺失则整包不加载，私有化环境不自动安装）；
    permissions 为权限声明列表（如 ["network", "filesystem"]，展示在审批卡片与 list_packs 上供审批人知情决策）；
    platform=True 创建平台包（跨领域通用基础能力，始终启用、运行时不可禁用，谨慎使用）。
    创建后无需重启，下一轮对话起自动挂载；强制信任模式（PACK_SIGNING_KEY）下落盘即自动签名。"""
    name = name.strip().lower()  # 统一规范化
    known = {p["name"] for p in packs.list_packs()}
    if name in known:
        return f"领域包「{name}」已存在，可用 list_packs 查看全部领域包"

    def _do() -> str:
        result = packs.create_pack(name, description, prompt, tool_name, tool_code,
                                   skill_name, skill_description, skill_instructions,
                                   env=env, requires_env=requires_env,
                                   requires_modules=requires_modules,
                                   permissions=permissions, platform=platform)
        _reload_graph()  # 立即重建图，免重启生效
        return result

    return approval.require_approval(
        "create_pack",
        {"name": name, "description": description,
         "with_tool": bool(tool_name), "with_skill": bool(skill_name),
         "permissions": permissions or [],
         "code_preview": tool_code[:300] if tool_code else ""},
        "创建", _do)


async def draft_pack_from_doc(doc_path: str = "", doc_text: str = "",
                              requirements: str = "",
                              target_pack: str = "") -> str:
    """从业务文档生成领域包草稿（v0.48.0）。
    doc_path 为 uploads/ 下的文档路径（相对工作区），或 doc_text 直接粘贴文档全文
    （二选一）；requirements 为可选补充要求。流程：模型阅读文档产出包 spec →
    阈值三态后处理（provided/derived/missing）→ 五道门体检（结构/溯源/代码/
    沙箱/公式）→ 草稿落仓待确认。草稿不会自动生效，需 preview_pack_draft 查看、
    confirm_pack_draft 审批落包。文档超过 2 万字符或含敏感凭据时会被拒绝/脱敏。
    target_pack 填既有包名时生成更新草稿（v0.49.0）：读取当前包内容，输出完整
    新 spec 并附新旧 diff，确认后原子替换该包。"""
    from . import pack_draft
    return await pack_draft.draft_pack_from_doc(
        doc_path, doc_text, requirements, target_pack)


def edit_pack_draft(draft_id: str, spec_json: str) -> str:
    """编辑待确认包草稿的完整 spec JSON（仅创建人，v0.49.0）。
    spec_json 为 JSON 对象字符串；包名不可修改。保存后重跑 G1/G3/G4/G5，
    模型部分未变时保留原 G2，变化时 G2 标 skipped；缺口会随新 spec 重算。"""
    from . import pack_draft
    return pack_draft.edit_pack_draft(draft_id, spec_json)


def list_pack_drafts() -> str:
    """列出全部包草稿（draft_id / 包名 / 状态 / 创建人），供确认或丢弃前查看。"""
    from . import pack_draft
    return pack_draft.list_pack_drafts()


def preview_pack_draft(draft_id: str) -> str:
    """预览包草稿：阈值表、工具/技能清单、提示词摘要、gaps、五道门结果。
    仅创建人或审批角色可见。"""
    from . import pack_draft
    return pack_draft.preview_pack_draft(draft_id)


async def confirm_pack_draft(draft_id: str, acknowledged_gaps: str = "",
                             reason: str = "") -> str:
    """确认包草稿并落包（危险操作：会在 packs/ 下写入可执行代码与配置，
    执行前需用户批准）。仅创建人可发起；批准后原子落盘并自动签名
    （强制信任模式下），下一轮对话起挂载。
    acknowledged_gaps 为已逐项知悉的提示级缺口 ID（逗号分隔）；存在提示级
    缺口时 reason 必填。阻断级缺口或门禁未通过时不能落包。"""
    from . import pack_draft
    result = pack_draft.confirm_pack_draft(
        draft_id, acknowledged_gaps, reason)
    if "已落包" in result or "已更新" in result:
        _reload_graph()  # 立即重建图，免重启生效
    return result


def discard_pack_draft(draft_id: str) -> str:
    """放弃一份待确认的包草稿（仅创建人可操作）。已落包的草稿不可丢弃。"""
    from . import pack_draft
    return pack_draft.discard_pack_draft(draft_id)


async def install_pack_from_market(name: str, version: str = "") -> str:
    """从包市场安装一个领域包（危险操作：会在 packs/ 下写入来自实例外部
    的可执行代码与配置，执行前需用户批准）。
    name 为索引中的包名；version 为空时安装该包的最大版本（纯数字三段
    比较），指定时须精确匹配。流程：取索引（配置远端则消费远端，
    fail-closed 不回退内置）→ 下载 zip 校验 sha256 → 流式解包防护
    （路径穿越/符号链接拒绝/扩展名白名单/实际字节累计超限中止）→
    强制模式下装前验签 → 版本比较（已装版本不低于待装则拒绝）→
    审批 → 审批后重验签 → 原子换名入 packs/。无需重启，下一轮对话起生效。"""
    name = name.strip().lower()

    def _do() -> str:
        result = pack_market.execute_install_sync(name, version)
        _reload_graph()  # 落盘后重建图，免重启生效
        return result

    return approval.require_approval(
        "install_pack_from_market",
        {"name": name, "version": version},
        "安装", _do)


async def sign_pack(name: str) -> str:
    """为手工放入 packs/ 的领域包签名（危险操作：签名即授予信任，执行前需用户批准）。
    仅在配置 PACK_SIGNING_KEY 的强制信任模式（见 README「能力分层与信任模型」）下有意义；
    签名前请先人工审计包内代码——签名后任何修改都会使签名失效（篡改即自动失效）。"""
    name = name.strip().lower()
    known = {p["name"] for p in packs.list_packs()}
    if name not in known:
        return f"领域包「{name}」不存在，可用 list_packs 查看全部领域包"

    def _do() -> str:
        result = packs.sign_pack(name)
        _reload_graph()  # 签名后信任状态变化，重建图立即生效
        return result

    return approval.require_approval("sign_pack", {"name": name}, "签名", _do)


async def rebuild_sandbox_image(dry_run: bool = True) -> str:
    """按已启用领域包的 requires_modules 重建沙箱镜像（危险操作：会拉取 pip
    依赖、重建并重启沙箱容器，执行前需用户批准）。

    dry_run=True（默认）只汇总依赖并写 sandbox/requirements.pack.txt，不调用
    docker；dry_run=False 才真实构建。构建完成后包扫描缓存失效，缺依赖的包
    在下一轮对话起按新镜像判定。未配置 docker / 沙箱执行模式为 local 时仍可
    构建，但该构建只影响 sandbox 模式。"""
    def _do() -> str:
        result = sandbox_build.build_image(dry_run, True)
        if result.get("status") != "ok":
            return f"沙箱镜像构建失败：{result.get('message', '未知错误')}"
        if not dry_run:
            packs.invalidate_scan_cache()
            _reload_graph()
        return result.get("message", "已完成")

    declared = sandbox_build.collect_requires_modules()
    return approval.require_approval(
        "rebuild_sandbox_image",
        {"dry_run": bool(dry_run), "modules": sorted(declared)},
        "沙箱镜像重建", _do)


async def delete_pack(name: str) -> str:
    """删除一个领域包（危险操作：整个包目录连同工具/技能/提示词被删除且不可恢复，执行前需用户批准）。删除后无需重启，下一轮对话起其能力全部消失。"""
    name = name.strip().lower()  # 统一规范化
    known = {p["name"] for p in packs.list_packs()}
    if name not in known:
        return f"领域包「{name}」不存在，可用 list_packs 查看全部领域包"

    def _do() -> str:
        result = packs.delete_pack(name)
        _reload_graph()  # 立即重建图，免重启生效
        return result

    return approval.require_approval("delete_pack", {"name": name}, "删除", _do)


# ---------------------------------------------------------------- 多 Agent 编排

def _worker_tools() -> list:
    """worker 执行者可用的安全工具子集（不含删文件/建工具/跑沙箱等危险能力）。"""
    from langchain_core.tools import StructuredTool

    tools = [
        StructuredTool.from_function(
            func=read_text_file, name="read_text_file",
            description=read_text_file.__doc__),
        StructuredTool.from_function(
            func=list_uploaded_docs, name="list_uploaded_docs",
            description=list_uploaded_docs.__doc__),
        StructuredTool.from_function(
            func=save_output_file, name="save_output_file",
            description=save_output_file.__doc__),
    ]
    # 平台包/领域包工具也授予 worker（与主 Agent 一致的能力边界，重名不重复添加；
    # 时间/计算等通用能力自 v0.12.0 起来自平台包 core-utils，经此路径进入）
    have = {t.name for t in tools}
    for t in STATE.pack_tools.values():
        if t.name not in have:
            tools.append(t)
    # 工作区文件类 MCP 工具（word_count/list_workspace_files）已移除（全项目评审
    # 问题5：MCP 独立进程取不到用户身份上下文，做不了多用户域隔离），仅保留天气
    for n in ("get_city_weather",):
        if n in STATE.mcp_tools:  # MCP 工具可用时一并授予 worker
            tools.append(STATE.mcp_tools[n])
    return tools


async def orchestrate_subtasks(task: str) -> str:
    """多 Agent 并行编排：把一个复杂任务拆成 2~4 个可独立完成的子任务，多个执行
    Agent 并行处理（各自可用读文件/存产出/计算等工具），最后整合为一份完整的
    中文 Markdown 回答。适用于需要多角度拆解的任务：多角度调研、方案对比、
    批量文档处理、多维度分析等；简单问答、单点查询不要使用本工具。
    task 为完整的任务描述。"""
    if STATE.llm is None:
        return "多 Agent 编排需要真实模型支持（当前为 Mock 模式）"
    from . import multi_agent
    try:
        return await multi_agent.run_orchestration(task, STATE.llm, _worker_tools())
    except Exception as e:
        # 不回显原始异常文本（P1-3 约定），细节仅进服务端日志
        logger.error(f"[tools] 多 Agent 编排执行失败: {e}")
        return f"多 Agent 编排执行失败（{type(e).__name__}），请稍后重试"


async def run_orchestration(name: str, task: str = "",
                            params: dict | None = None,
                            attachments: list[str] | None = None) -> str:
    """按已创建的编排定义执行一次多角色流程（v0.17.44，PLAN 5.1；
    v0.17.46 起支持参数，PLAN 4.1）。
    定义由配置文件或 create_orchestration 工具创建；子角色只能使用安全工具
    清单中、且发起者本人有权限使用的工具；全局定义全员可见，个人定义仅本人
    可见。适合固定角色分工的流程（审核-修订-复核、拆解-调研-汇总等）；
    一次性自由拆解仍可用 orchestrate_subtasks。name 为定义名；task 为总任务
    （定义含 task_template 时可省略）；params 为可选参数对象，须与定义声明的
    params 匹配（缺必填/未知参数/类型不符/超长会被拒绝且不产生实例）。
    attachments 为本次申请的材料文件列表（uploads/<域>/<文件名> 或
    /api/files/... 链接）：用户上传了申请单、发票、证明等材料并要求走流程时
    必须传入，审核人才能在待办里看到；不要只在 task 文本里提一句。"""
    from . import orchestration
    return await orchestration.run_orchestration(
        name, task, params=params, attachments=attachments)


async def create_orchestration(content: str, overwrite: bool = False) -> str:
    """创建一份多角色编排定义（v0.17.44，PLAN 5.1）。content 为完整 YAML 文本：
    name/version/roles/steps，可选 aggregate 与 max_parallel。user 角色创建到
    个人域（自助、仅本人可见）；approver/admin 创建全局定义，必须经审批。
    overwrite 仅在明确覆盖同名定义时传 true。"""
    from . import orchestration
    return await orchestration.create_orchestration(content, overwrite=overwrite)


def list_orchestrations() -> str:
    """列举当前身份可见的编排定义（名称/版本/描述/参数声明/归属，
    v0.17.46，PLAN 4.1）。只读、无审批门。触发流程前先用本工具发现
    可用定义及其参数要求，再用 run_orchestration 触发。"""
    from . import orchestration
    return orchestration.list_orchestrations()


def list_workflow_instances(definition_name: str = "", limit: int = 20) -> str:
    """查询流程执行实例历史（实例 ID/定义/状态/发起者/开始时间，
    v0.17.46，PLAN 4.1）。definition_name 可选，按定义名过滤；limit 默认 20、
    上限 100。只读、无审批门；普通用户仅见本人发起的实例。"""
    from . import orchestration
    return orchestration.list_workflow_instances(
        definition_name=definition_name, limit=limit)


# ---------------------------------------------------------------- 4.3 文档生成流程草稿


async def draft_orchestration_from_doc(doc_path: str,
                                       requirements: str = "") -> str:
    """从已上传文档生成流程草稿（v0.17.51，PLAN 4.3）。doc_path 用
    「uploads/<域>/<文件名>」形式的相对路径（本人文件域内，不得跨域）；
    requirements 可选，补充业务要求。生成结果只落草稿目录、不启用：
    角色工具限白名单内（本地读写/检索类），文档要求但清单外的能力只在
    生成说明里列为工具缺口，不生成任何代码。确认为可用定义需本人确认
    （全局域走审批）。文档上限 20000 字符，超出请拆分。"""
    from . import orchestration
    return await orchestration.draft_orchestration_from_doc(
        doc_path, requirements)


def list_orchestration_drafts() -> str:
    """列举当前身份可见的流程草稿（草稿 ID/定义名/状态/归属/域，
    v0.17.51，PLAN 4.3）。只读。普通用户仅见本人草稿，approver/admin 全部。
    草稿尚未启用，确认后才会写入可用定义。"""
    from . import orchestration
    return orchestration.list_orchestration_drafts()


async def confirm_orchestration_draft(draft_id: str) -> str:
    """登记确认一份流程草稿（v0.17.51，PLAN 4.3）。个人域返回待确认提示，
    必须由本人在对话页确认卡点击「确认启用」（模型不能代替确认）；
    global 域发起审批，不直接启用。"""
    from . import orchestration
    return await orchestration.confirm_orchestration_draft(draft_id)


def discard_orchestration_draft(draft_id: str) -> str:
    """丢弃一份流程草稿（v0.17.51，PLAN 4.3）。仅本人可丢弃；pending
    直接置 discarded；已确认草稿只清理草稿资产，已启用定义不受影响。"""
    from . import orchestration
    return orchestration.discard_orchestration_draft(draft_id)


# ---------------------------------------------------------------- 4.2 调度管理


def create_schedule(definition_name: str, interval_seconds: int = 0,
                    params: dict | None = None, event_scope: str = "",
                    name_filter: str = "") -> str:
    """为编排定义登记自动触发（v0.17.49，PLAN 4.2）：定时（interval_seconds，
    下限 60，首次到点=登记时间+interval）和/或文件上传事件（event_scope 为
    上传者域的精确绑定，可选 name_filter 文件名过滤）。params 须与定义声明
    匹配；仅 approver/admin 可登记。例：登记每 10 分钟执行：
    create_schedule("weekly-report", 600, {"week": "2026-W45"})。"""
    from . import schedulers
    out = schedulers.create_schedule(
        definition_name, interval_seconds=interval_seconds, params=params,
        event_scope=event_scope, name_filter=name_filter)
    if out["status"] != "ok":
        return f"调度登记失败：{out['error']}"
    parts = []
    if out.get("next_run_text"):
        parts.append(f"下次到点 {out['next_run_text']}")
    if out.get("event_scope"):
        detail = f"事件触发（域「{out['event_scope']}」"
        if out.get("name_filter"):
            detail += f"，文件名匹配 {out['name_filter']}"
        parts.append(detail + "）")
    return (f"调度已登记：{out['schedule_id']}"
            f"（{'；'.join(parts)}，定义「{definition_name}」）")


def list_schedules() -> str:
    """列举当前身份可见的调度登记（ID/定义/触发方式/参数摘要/创建者/状态，
    v0.17.49，PLAN 4.2）。只读。普通用户仅见本人登记，approver/admin 全部。"""
    from . import schedulers
    return schedulers.list_schedules()


def delete_schedule(schedule_id: str) -> str:
    """删除调度登记（v0.17.49，PLAN 4.2）。仅创建者本人或 admin 可删；
    删除只停止未来触发，在途实例自然结束。schedule_id 见 list_schedules。"""
    from . import schedulers
    out = schedulers.delete_schedule(schedule_id)
    if out["status"] != "ok":
        return f"调度删除失败：{out['error']}"
    return f"调度已删除：{schedule_id}"


def list_trigger_attempts(schedule_id: str = "", limit: int = 20) -> str:
    """查询调度触发历史（v0.17.49，PLAN 4.2）：每次尝试的结果
    （triggered/skipped/denied）、原因与时间——跳过/失效原因经此查询，
    不只存在日志。schedule_id 可选过滤；普通用户仅见本人调度的记录。"""
    from . import schedulers
    return schedulers.list_trigger_attempts(
        schedule_id=schedule_id, limit=limit)


# ---------------------------------------------------------------- 工具装配清单

BUILTIN_TOOLS = [read_text_file, list_uploaded_docs, save_output_file,
                 run_python_code, calculate_formula, delete_workspace_file,
                 save_memory,
                 merge_memory,
                 list_skills_tool, load_skill, create_skill,
                 list_custom_tools, create_custom_tool, delete_custom_tool,
                 run_custom_tool,
                 list_packs, enable_pack, disable_pack, create_pack,
                 delete_pack, install_pack_from_market,
                 sign_pack, rebuild_sandbox_image, orchestrate_subtasks,
                 run_orchestration, create_orchestration,
                 list_orchestrations, list_workflow_instances,
                 create_schedule, list_schedules, delete_schedule,
                 list_trigger_attempts,
                 draft_orchestration_from_doc, list_orchestration_drafts,
                 confirm_orchestration_draft, discard_orchestration_draft,
                 draft_pack_from_doc, list_pack_drafts, preview_pack_draft,
                 edit_pack_draft, confirm_pack_draft, discard_pack_draft,
                 kb_list_libraries, kb_create_library, kb_apply_join,
                 kb_invite_member, kb_list_members, kb_remove_member,
                 kb_transfer_owner, kb_list_my_approvals, kb_decide_request,
                 render_ui_card]


def builtin_langchain_tools() -> list:
    """包装为 LangChain StructuredTool（内置工具不依赖第三方，始终可用）。
    注意：通用业务能力（时间/计算等）不在此处——它们是平台包 core-utils 的工具，
    经 packs.load_pack_tools() 挂载，与内核运行时管理工具分层。"""
    from langchain_core.tools import StructuredTool

    return [
        StructuredTool.from_function(
            func=read_text_file, name="read_text_file",
            description=read_text_file.__doc__),
        StructuredTool.from_function(
            func=list_uploaded_docs, name="list_uploaded_docs",
            description=list_uploaded_docs.__doc__),
        StructuredTool.from_function(
            func=save_output_file, name="save_output_file",
            description=save_output_file.__doc__),
        StructuredTool.from_function(
            func=save_memory, name="save_memory",
            description=save_memory.__doc__),
        StructuredTool.from_function(
            func=merge_memory, name="merge_memory",
            description=merge_memory.__doc__),
        StructuredTool.from_function(
            func=run_python_code, name="run_python_code",
            description=run_python_code.__doc__),
        StructuredTool.from_function(
            func=calculate_formula, name="calculate_formula",
            description=calculate_formula.__doc__),
        StructuredTool.from_function(
            coroutine=delete_workspace_file, name="delete_workspace_file",
            description=delete_workspace_file.__doc__),
        StructuredTool.from_function(
            func=list_skills_tool, name="list_skills_tool",
            description=list_skills_tool.__doc__),
        StructuredTool.from_function(
            func=load_skill, name="load_skill",
            description=load_skill.__doc__),
        StructuredTool.from_function(
            func=create_skill, name="create_skill",
            description=create_skill.__doc__),
        StructuredTool.from_function(
            func=list_custom_tools, name="list_custom_tools",
            description=list_custom_tools.__doc__),
        StructuredTool.from_function(
            coroutine=create_custom_tool, name="create_custom_tool",
            description=create_custom_tool.__doc__),
        StructuredTool.from_function(
            coroutine=delete_custom_tool, name="delete_custom_tool",
            description=delete_custom_tool.__doc__),
        StructuredTool.from_function(
            coroutine=run_custom_tool, name="run_custom_tool",
            description=run_custom_tool.__doc__,
            args_schema=_RunCustomToolArgs),
        StructuredTool.from_function(
            func=list_packs, name="list_packs",
            description=list_packs.__doc__),
        StructuredTool.from_function(
            coroutine=enable_pack, name="enable_pack",
            description=enable_pack.__doc__),
        StructuredTool.from_function(
            coroutine=disable_pack, name="disable_pack",
            description=disable_pack.__doc__),
        StructuredTool.from_function(
            coroutine=create_pack, name="create_pack",
            description=create_pack.__doc__),
        StructuredTool.from_function(
            coroutine=delete_pack, name="delete_pack",
            description=delete_pack.__doc__),
        StructuredTool.from_function(
            coroutine=sign_pack, name="sign_pack",
            description=sign_pack.__doc__),
        StructuredTool.from_function(
            coroutine=rebuild_sandbox_image, name="rebuild_sandbox_image",
            description=rebuild_sandbox_image.__doc__),
        StructuredTool.from_function(
            coroutine=install_pack_from_market, name="install_pack_from_market",
            description=install_pack_from_market.__doc__),
        StructuredTool.from_function(
            coroutine=orchestrate_subtasks, name="orchestrate_subtasks",
            description=orchestrate_subtasks.__doc__),
        StructuredTool.from_function(
            coroutine=run_orchestration, name="run_orchestration",
            description=run_orchestration.__doc__),
        StructuredTool.from_function(
            coroutine=create_orchestration, name="create_orchestration",
            description=create_orchestration.__doc__),
        StructuredTool.from_function(
            func=list_orchestrations, name="list_orchestrations",
            description=list_orchestrations.__doc__),
        StructuredTool.from_function(
            func=list_workflow_instances, name="list_workflow_instances",
            description=list_workflow_instances.__doc__),
        StructuredTool.from_function(
            func=create_schedule, name="create_schedule",
            description=create_schedule.__doc__),
        StructuredTool.from_function(
            func=list_schedules, name="list_schedules",
            description=list_schedules.__doc__),
        StructuredTool.from_function(
            func=delete_schedule, name="delete_schedule",
            description=delete_schedule.__doc__),
        StructuredTool.from_function(
            func=list_trigger_attempts, name="list_trigger_attempts",
            description=list_trigger_attempts.__doc__),
        StructuredTool.from_function(
            coroutine=draft_orchestration_from_doc,
            name="draft_orchestration_from_doc",
            description=draft_orchestration_from_doc.__doc__),
        StructuredTool.from_function(
            func=list_orchestration_drafts, name="list_orchestration_drafts",
            description=list_orchestration_drafts.__doc__),
        StructuredTool.from_function(
            coroutine=confirm_orchestration_draft,
            name="confirm_orchestration_draft",
            description=confirm_orchestration_draft.__doc__),
        StructuredTool.from_function(
            func=discard_orchestration_draft,
            name="discard_orchestration_draft",
            description=discard_orchestration_draft.__doc__),
        StructuredTool.from_function(
            coroutine=draft_pack_from_doc, name="draft_pack_from_doc",
            description=draft_pack_from_doc.__doc__),
        StructuredTool.from_function(
            func=list_pack_drafts, name="list_pack_drafts",
            description=list_pack_drafts.__doc__),
        StructuredTool.from_function(
            func=preview_pack_draft, name="preview_pack_draft",
            description=preview_pack_draft.__doc__),
        StructuredTool.from_function(
            func=edit_pack_draft, name="edit_pack_draft",
            description=edit_pack_draft.__doc__),
        StructuredTool.from_function(
            coroutine=confirm_pack_draft, name="confirm_pack_draft",
            description=confirm_pack_draft.__doc__),
        StructuredTool.from_function(
            func=discard_pack_draft, name="discard_pack_draft",
            description=discard_pack_draft.__doc__),
        StructuredTool.from_function(
            func=kb_list_libraries, name="kb_list_libraries",
            description=kb_list_libraries.__doc__),
        StructuredTool.from_function(
            func=kb_create_library, name="kb_create_library",
            description=kb_create_library.__doc__),
        StructuredTool.from_function(
            func=kb_apply_join, name="kb_apply_join",
            description=kb_apply_join.__doc__),
        StructuredTool.from_function(
            func=kb_invite_member, name="kb_invite_member",
            description=kb_invite_member.__doc__),
        StructuredTool.from_function(
            func=kb_list_members, name="kb_list_members",
            description=kb_list_members.__doc__),
        StructuredTool.from_function(
            func=kb_remove_member, name="kb_remove_member",
            description=kb_remove_member.__doc__),
        StructuredTool.from_function(
            func=kb_transfer_owner, name="kb_transfer_owner",
            description=kb_transfer_owner.__doc__),
        StructuredTool.from_function(
            func=kb_list_my_approvals, name="kb_list_my_approvals",
            description=kb_list_my_approvals.__doc__),
        StructuredTool.from_function(
            func=kb_decide_request, name="kb_decide_request",
            description=kb_decide_request.__doc__),
        StructuredTool.from_function(
            func=render_ui_card, name="render_ui_card",
            description=render_ui_card.__doc__),
    ]
