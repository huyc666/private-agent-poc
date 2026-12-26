"""包装载：env 注入、工具/提示词/技能注册与签名指纹。"""
import logging
import hashlib
import os
from pathlib import Path
from .. import custom_tools, skills
from . import registry as _registry, store as _store
logger = logging.getLogger(__name__)
_injected_env: dict[str, str] = {}

def effective_env(pack: dict) -> dict:
    """包级环境变量的生效值：外部（.env / 系统环境）显式设置优先，否则用包声明的默认值。

    进程 env 里由上次挂载注入的键（值等于 `_injected_env` 快照）不算外部设置——
    否则改 pack.yaml 后热重载仍会读到旧注入值（阈值改了不生效）。

    空字符串视为「未设置」：文档生成包只登记 env 键名，默认值为空；工具里的
    `os.environ.get(KEY, fallback)` 只有在该键真正缺失时才会拿到 fallback。
    若把空串注入进程/沙箱 env，`float("")` 会直接失败。
    """
    out = {}
    for k, v in pack.get('env', {}).items():
        cur = os.environ.get(k)
        val = cur if cur is not None and _injected_env.get(k) != cur else v
        if str(val if val is not None else '').strip():
            out[k] = val
    return out

def load_pack_tools() -> list:
    """加载全部启用包的工具，返回 StructuredTool 列表。重名冲突跳过并告警。
    包级 env 默认值在挂载时注入进程环境（外部显式设置优先；上次注入过的键跟随
    pack.yaml 最新值覆盖，故改阈值后热重载即生效），沙箱模式则随 /run_tool 请求
    显式透传给隔离子进程。
    v0.17.2：跨包同名 env 键冲突检测——进程 env 只有一份，按加载顺序先到先得
    （平台包先加载），冲突时 WARNING 点名两包与值。
    检测只告警，不改变运行时语义：工具代码仍按原名读 env。"""
    tools = []
    seen: set[str] = set()
    external_keys = {k for k, v in os.environ.items() if _injected_env.get(k) != v}
    env_owners: dict[str, tuple[str, str]] = {}
    for pack in _registry.enabled_packs():
        for k, v in pack.get('env', {}).items():
            prev = env_owners.get(k)
            if prev is not None and prev[0] != pack['name']:
                if k in external_keys:
                    hint = '当前进程 env 已由外部显式设置，两包默认值均被覆盖'
                else:
                    hint = f"先加载的「{prev[0]}」生效，「{pack['name']}」的注入被忽略"
                logger.warning(f"[packs] WARNING: env 键「{k}」跨包冲突——包「{prev[0]}」（值 {prev[1]}）与「{pack['name']}」（值 {v}）均声明默认值；进程 env 只有一份，{hint}（按加载顺序先到先得）。如两包需要不同值请改用不同变量名")
            else:
                env_owners[k] = (pack['name'], v)
        eff_env = effective_env(pack)
        for k, v in eff_env.items():
            if k in external_keys:
                continue
            owner = env_owners.get(k)
            if owner is not None and owner[0] != pack['name']:
                continue
            os.environ[k] = v
            _injected_env[k] = v
        loaded = 0
        for path in pack['tools']:
            name = path.stem
            if name in seen:
                logger.warning(f"[packs] 工具名冲突「{name}」（包 {pack['name']}），跳过")
                continue
            if not custom_tools.NAME_PATTERN.match(name):
                logger.warning(f"[packs] 非法工具名「{name}」（包 {pack['name']}），跳过")
                continue
            tool = custom_tools.build_tool(path, pack=pack['name'], env=eff_env, allowed_roles=pack.get('allowed_roles'), allowed_departments=pack.get('allowed_departments'), knowledge_bases=pack.get('knowledge_bases'))
            if tool is None:
                logger.warning(f"[packs] {pack['name']}/{name} 构建失败，跳过")
                continue
            seen.add(name)
            tools.append(tool)
            loaded += 1
        if loaded:
            logger.info(f"[packs] 包「{pack['name']}」已挂载 {loaded} 个工具" + (f"（注入 env: {', '.join(eff_env)}）" if eff_env else ''))
    return tools

def prompt_fragments(role: str | None=None, department: str | None=None) -> str:
    """拼接全部启用包的 prompt.md 片段（注入系统提示词）。
    v0.17.18 包级 RBAC（PLAN 1.2）：role 给定时按 allowed_roles 过滤（提示层
    ——模型不看到受限包的用法说明；真正拦截在工具执行入口，防提示词注入绕过）。
    v0.17.26 部门维度（PLAN 2.3）：role 给定时同步按 allowed_departments 过滤
    （department 未显式给出则取当前对话上下文部门）。
    role=None 不过滤（管理/兼容口径）。"""
    dept = department
    if role and dept is None:
        from .. import auth
        dept = auth.current_department()
    parts = []
    for pack in _registry.enabled_packs():
        if pack['prompt']:
            if role and custom_tools.pack_scope_denied(pack['name'], pack.get('allowed_roles') or [], pack.get('allowed_departments') or [], role=role, department=dept):
                continue
            try:
                text = Path(pack['prompt']).read_text(encoding='utf-8', errors='replace').strip()
                if text:
                    parts.append(text)
            except Exception as e:
                logger.error(f"[packs] {pack['name']} 提示词读取失败: {e}")
    return '\n\n'.join(parts)

def register_pack_skills() -> None:
    """把全部启用包的技能目录注册进全局技能索引。
    v0.17.35 R4（复验报告）：注册父目录时附「已验证接受的具体技能目录名
    集合」（_parse_pack 已完成规范路径/resolve 包含/叶子包含/去重四重
    校验的 info["skills"]）与包根目录——索引/加载/签名三入口统一按这份
    集合过滤（skills._skill_entry_ok），未声明或被解析拒绝的兄弟技能
    不再经父目录进入任何入口。
    评审 C5：按真实父目录分组注册——解析期 resolve 可因包内链接使声明
    技能的父目录偏离 <pack>/skills（如 skills/x → ../tools），原
    skills[0].parent 的「共同父目录」前提被打破时会静默只注册第一个
    技能的父目录、其余合法技能陪葬（三口不一致）；逐父目录注册后畸形
    者自身仍被 allowed 过滤拒收（fail-closed）。正常包全部技能共居
    同一父目录，行为不变。"""
    for pack in _registry.enabled_packs():
        if not pack['skills']:
            continue
        by_parent: dict[Path, list[Path]] = {}
        for s in pack['skills']:
            by_parent.setdefault(s.parent, []).append(s)
        for parent, dirs in by_parent.items():
            texts = {s.name: pack.get('skill_texts', {}).get(str(s)) for s in dirs}
            skills.register_extra_dir(parent, source=f"pack:{pack['name']}", allowed={s.name for s in dirs}, root=pack['dir'], texts=texts)

def _file_sig(p: Path) -> str:
    """单文件内容哈希签名；读失败（权限/占用）返回 '?' 参与签名——异常
    状态的变化同样应触发重扫（检测层 fail-open 等于没有检测）。"""
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return '?'

def _rel_key(p: Path, root: Path) -> str:
    """签名条目键（包目录规范化相对路径，与 packsign HMAC 载荷同键）。
    relative_to 兜底（评审 C2）：扫描缓存填充后包目录（或其祖先）若被
    换成指向别处的链接，缓存条目路径与现算包根前缀分叉 → ValueError
    上抛会炸掉每轮对话开头的热检测且缓存永不失效——退化为绝对路径键
    继续参与比较，键形态变化即触发重扫重验，缓存经重建自愈。"""
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return str(p)

def packs_signature() -> tuple:
    """包目录签名（清单/工具/技能/提示词 + 运行时禁用集合），用于热重载检测。
    v0.17.35 R6（复验报告）：条目统一「规范化相对路径 + 内容哈希」二元组，
    键基准 = 包目录（pack.yaml / tools/<文件名>.py / skills/<目录>/… /
    prompt.md），与 packsign HMAC 载荷同键——附属文件纯重命名（内容不变，
    如 references/a.md→b.md）也触发热检测，跨目录交换位置同样可检，消除
    「缓存认为未变、强制重扫已 invalid」的信任状态不一致。读失败 '?'
    兜底保留（_file_sig）：异常状态的变化同样应触发重扫。
    v0.17.34 AC2 载荷补挂载技能目录全量文件、v0.17.33 mtime→内容哈希的
    决策沿用（双层互备口径不变）。
    v0.17.36 R9（复验报告）：每包条目构建包一层 (OSError, RuntimeError)
    捕获——包根/遍历遇链接循环（RuntimeError，含 RecursionError）→ 生成
    可比较的异常哨兵条目参与比较：不上抛（每轮对话开头的热检测不得
    中断）、健康包条目不受影响；哨兵随异常变化、故障恢复后条目回归
    正常形态，差异触发重扫重验、缓存经重建自愈（报告修复要求 1+3，
    异常结果不得缓存为永久可信）。"""
    sig = []
    for pack in _store.scan_packs():
        try:
            root = pack['dir'].resolve()
            hs = []
            manifest = pack['dir'] / 'pack.yaml'
            if manifest.is_file():
                hs.append(('pack.yaml', _file_sig(manifest)))
            for p in pack['tools']:
                hs.append((_rel_key(p, root), _file_sig(p)))
            for sdir in pack['skills']:
                for p in sorted(sdir.rglob('*')):
                    if p.is_file():
                        hs.append((_rel_key(p, root), _file_sig(p)))
            if pack['prompt'] and Path(pack['prompt']).is_file():
                hs.append(('prompt.md', _file_sig(Path(pack['prompt']))))
        except (OSError, RuntimeError) as e:
            hs = [(f'__error__:{type(e).__name__}', str(e)[:200])]
        sig.append((pack['name'], tuple(hs)))
    return (tuple(sig), tuple(sorted(_registry._disabled)))
