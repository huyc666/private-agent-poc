"""包扫描与清单解析：目录枚举、pack.yaml 解析、扫描缓存。"""
import logging
import os
import re
from pathlib import Path, PurePosixPath
import yaml
from .. import config, custom_tools, packsign
logger = logging.getLogger(__name__)
NAME_PATTERN = re.compile('^[a-z0-9][a-z0-9-]{0,49}$')
KB_NAME_PATTERN = re.compile('^[a-z0-9][a-z0-9_-]{0,63}$')
_scan_cache: list[dict] | None = None
CORE_VERSION = '0.17.7'

def _version_tuple(v: str) -> tuple:
    """"0.9.0" -> (0, 9, 0)，无法解析的段按 0 处理。"""
    parts = []
    for seg in str(v).strip().split('.'):
        digits = ''.join((c for c in seg if c.isdigit()))
        parts.append(int(digits) if digits else 0)
    return tuple((parts + [0, 0, 0])[:3])

def _check_core_version(spec: str) -> str | None:
    """校验 core_version 约束（支持 ">=x.y.z" 与精确版本；空 = 不约束）。
    返回 None 表示满足，否则返回错误文案。"""
    spec = spec.strip()
    if not spec:
        return None
    cur = _version_tuple(CORE_VERSION)
    if spec.startswith('>='):
        req = _version_tuple(spec[2:])
        if cur < req:
            return f'包要求内核版本 {spec}，当前内核 {CORE_VERSION}'
        return None
    req = _version_tuple(spec)
    if cur != req:
        return f'包要求内核版本 =={spec}，当前内核 {CORE_VERSION}'
    return None

def _packs_dir() -> Path:
    d = config.PACKS_DIR
    d.mkdir(parents=True, exist_ok=True)
    return d

def _new_pack_info(pack_dir: Path) -> dict:
    """_parse_pack 的初始骨架；v0.17.36 R9：扫描异常兜底条目复用同一形状
    （保证下游 list_packs / enabled_packs / packs_signature 消费的键完整）。"""
    return {'name': pack_dir.name, 'version': '', 'description': '', 'status': 'ok', 'error': '', 'tools': [], 'skills': [], 'skill_texts': {}, 'prompt': '', 'env': {}, 'platform': False, 'requires_modules': [], 'dir': pack_dir}

def _parse_pack(pack_dir: Path) -> dict:
    """解析并校验单个包的 pack.yaml。返回 PackInfo dict。"""
    info = _new_pack_info(pack_dir)
    manifest = pack_dir / 'pack.yaml'
    if not manifest.is_file():
        info['status'] = 'error'
        info['error'] = '缺少 pack.yaml'
        return info
    try:
        data = yaml.safe_load(manifest.read_text(encoding='utf-8')) or {}
    except Exception as e:
        info['status'] = 'error'
        info['error'] = 'pack.yaml 解析失败（YAML 格式错误，详见服务日志）'
        logger.warning(f'[packs] {pack_dir.name} pack.yaml 解析失败: {e}')
        return info
    if not isinstance(data, dict):
        info['status'] = 'error'
        info['error'] = 'pack.yaml 必须是键值结构'
        return info
    name = str(data.get('name', '')).strip()
    if not NAME_PATTERN.match(name):
        info['status'] = 'error'
        info['error'] = f'非法包名「{name}」（只允许小写字母/数字/连字符）'
        return info
    core_err = _check_core_version(str(data.get('core_version', '')))
    if core_err:
        info['status'] = 'unavailable'
        info['error'] = core_err
        return info
    if name != pack_dir.name:
        info['status'] = 'error'
        info['error'] = f'包名「{name}」与目录名「{pack_dir.name}」不一致'
        return info
    info['name'] = name
    info['version'] = str(data.get('version', ''))
    info['description'] = str(data.get('description', ''))
    perms = data.get('permissions') or []
    info['permissions'] = [str(p) for p in perms] if isinstance(perms, list) else []
    raw_roles = data.get('allowed_roles')
    if raw_roles is None:
        info['allowed_roles'] = []
    else:
        valid_roles = {'user', 'approver', 'admin'}
        if not isinstance(raw_roles, list) or not raw_roles:
            info['status'] = 'error'
            info['error'] = 'allowed_roles 必须是非空角色列表（不限制请删除该字段）'
            return info
        roles = [str(r).strip() for r in raw_roles]
        bad = sorted({r for r in roles if r not in valid_roles})
        if bad:
            info['status'] = 'error'
            info['error'] = f'allowed_roles 含非法角色 {bad}（合法值: user / approver / admin）'
            return info
        info['allowed_roles'] = sorted(set(roles))
    raw_bases = data.get('knowledge_bases')
    if raw_bases is None:
        info['knowledge_bases'] = []
    else:
        if isinstance(raw_bases, str):
            raw_bases = [raw_bases]
        if not isinstance(raw_bases, list) or not raw_bases or any((not isinstance(b, str) or not KB_NAME_PATTERN.match(b) for b in raw_bases)):
            info['status'] = 'error'
            info['error'] = 'knowledge_bases 必须是非空库名字符串列表（小写字母/数字/连字符/下划线，≤64 字符）'
            return info
        info['knowledge_bases'] = sorted(set(raw_bases))
    raw_depts = data.get('allowed_departments')
    if raw_depts is None:
        info['allowed_departments'] = []
    else:
        if not isinstance(raw_depts, list) or not raw_depts:
            info['status'] = 'error'
            info['error'] = 'allowed_departments 必须是非空部门名列表（不限制请删除该字段）'
            return info
        bad = [str(d) for d in raw_depts if not isinstance(d, str) or not d.strip() or len(d.strip()) > 64 or any((ord(ch) < 32 for ch in d))]
        if bad:
            info['status'] = 'error'
            info['error'] = f'allowed_departments 含非法部门名 {bad}（须为非空字符串，≤64 字符，不含控制字符）'
            return info
        info['allowed_departments'] = sorted({d.strip() for d in raw_depts})
    info['signature'] = str(data.get('signature', '') or '')
    info['trust'] = packsign.trust_status(pack_dir, info['signature'])
    if packsign.is_enforced() and info['trust'] != 'signed':
        info['status'] = 'unavailable'
        info['error'] = '签名校验失败：包未签名或内容被篡改（管理员可用 sign_pack 工具或 tools/sign_pack.py 重新签名）' if info['trust'] != 'invalid' else '签名校验失败：签名与包内容不一致（疑似篡改，请审计后重新签名）'
        return info
    missing = [v for v in data.get('requires_env') or [] if not os.environ.get(str(v))]
    if missing:
        info['status'] = 'unavailable'
        info['error'] = f"缺少环境变量: {', '.join(missing)}"
        return info
    from .. import sandbox_build
    declared_mods = sandbox_build.normalize_modules(data.get('requires_modules') or [])
    info['requires_modules'] = declared_mods
    if declared_mods:
        missing_mods, mode = sandbox_build.missing_modules(declared_mods)
        if missing_mods:
            info['status'] = 'unavailable'
            info['dependency_mode'] = mode
            if mode == 'sandbox-down':
                info['error'] = f"沙箱不可达或镜像过旧（缺少 /modules 端点），无法确认 Python 模块依赖: {', '.join(missing_mods)}（请先恢复沙箱服务并重建镜像：/api/admin/sandbox/rebuild）"
            elif mode == 'sandbox':
                info['error'] = f"沙箱镜像缺少 Python 模块: {', '.join(missing_mods)}（请管理员重建沙箱镜像：/api/admin/sandbox/rebuild）"
            else:
                info['error'] = f"缺少 Python 模块: {', '.join(missing_mods)}（local 模式请在 Agent 环境 pip install）"
            return info
        info['dependency_mode'] = mode
    raw_env = data.get('env') or {}
    if isinstance(raw_env, dict):
        info['env'] = {str(k): str(v) for k, v in raw_env.items()}
    else:
        info['status'] = 'error'
        info['error'] = 'pack.yaml 的 env 段必须是键值结构'
        return info
    info['platform'] = bool(data.get('platform'))
    tool_stems: set[str] = set()
    for rel in data.get('tools') or []:
        p = _resolve_in_pack(pack_dir, rel, '工具', name)
        if p is not None and p.is_file() and (p.suffix == '.py'):
            if p.stem in tool_stems:
                logger.warning(f'[packs] {name}: 工具名重复，跳过: {rel}')
                continue
            tool_stems.add(p.stem)
            info['tools'].append(p)
        else:
            logger.warning(f'[packs] {name}: 工具文件不存在，跳过: {rel}')
    for p in info['tools']:
        bad_imports = custom_tools.check_tool_imports(p.read_text(encoding='utf-8', errors='replace'), strict=False)
        if bad_imports:
            info['status'] = 'unavailable'
            info['error'] = f"工具「{p.stem}」未通过 import 体检：{'；'.join(bad_imports)}"
            return info
    skill_dirs: set[str] = set()
    for rel in data.get('skills') or []:
        p = _resolve_in_pack(pack_dir, rel, '技能', name)
        if p is None:
            continue
        leaf = (p / 'SKILL.md').resolve()
        if not leaf.is_file():
            logger.warning(f'[packs] {name}: 技能目录缺少 SKILL.md，跳过: {rel}')
        elif pack_dir.resolve() not in leaf.parents:
            logger.warning(f'[packs] {name}: SKILL.md 指向包目录之外，跳过: {rel}')
        elif str(p) in skill_dirs:
            logger.warning(f'[packs] {name}: 技能目录重复声明，跳过: {rel}')
        else:
            skill_dirs.add(str(p))
            info['skills'].append(p)
            info['skill_texts'][str(p)] = leaf.read_text(encoding='utf-8', errors='replace')
    prompt_rel = data.get('prompt')
    if prompt_rel:
        p = _resolve_in_pack(pack_dir, prompt_rel, '提示词', name)
        if p is not None and p.is_file():
            info['prompt'] = str(p)
        else:
            logger.warning(f'[packs] {name}: 提示词文件不存在，跳过: {prompt_rel}')
    return info

def _resolve_in_pack(pack_dir: Path, rel, kind: str, name: str) -> Path | None:
    """包资源路径解析（v0.17.34 AC3 规范白名单 + v0.17.33 越界校验，
    均跳过并告警、fail-closed）：
    1. manifest 引用必须是规范相对路径——工具 tools/<文件名>.py（平铺
       一层，与沙箱执行路径 /packs/<pack>/tools/<name>.py 完全一致）、
       技能 skills/<一级目录>、提示词 prompt.md。复验实测此前允许包内
       任意路径：清单引用 code/x.py 会挂载但不在签名与变更检测载荷内
       （篡改后 status=ok 且 signed 双绿），声明路径与沙箱执行路径也可能
       脱钩；白名单一举闭合两处（可挂载资源全部落在 packsign 载荷的
       tools/** + skills/** + prompt.md 内）。
    2. resolve 后仍在包目录内（v0.17.33 AC2，复验 R2）：越界（../、
       绝对路径、符号链接出界）拒收——规范路径的文件名成分仍可能是
       指向包外的链接，两道检查各拦一类，缺一不可。
    """
    raw = str(rel)
    if '\\' in raw:
        logger.warning(f'[packs] {name}: {kind}路径非规范（不得包含反斜杠），跳过: {rel}')
        return None
    parts = PurePosixPath(raw).parts
    if kind == '工具':
        canonical = len(parts) == 2 and parts[0] == 'tools' and parts[1].endswith('.py')
    elif kind == '技能':
        canonical = len(parts) == 2 and parts[0] == 'skills' and (parts[1] not in ('', '.', '..'))
    else:
        canonical = raw == 'prompt.md'
    if not canonical:
        logger.warning(f'[packs] {name}: {kind}路径非规范（工具须为 tools/<文件名>.py 平铺 / 技能须为 skills/<一级目录> / 提示词须为 prompt.md），跳过: {rel}')
        return None
    p = (pack_dir / raw).resolve()
    if pack_dir.resolve() not in p.parents:
        logger.warning(f'[packs] {name}: {kind}路径越界（不在包目录内），跳过: {rel}')
        return None
    if kind == '技能' and (pack_dir / 'skills').resolve() not in p.parents:
        logger.warning(f'[packs] {name}: 技能目录解析后不在 skills 树内（包内目录链接），跳过: {rel}')
        return None
    return p

def invalidate_scan_cache() -> None:
    """包目录被创建/删除/签名后调用，下次扫描重新读盘（v0.16.1）。"""
    global _scan_cache
    _scan_cache = None

def scan_packs() -> list[dict]:
    """扫描 PACKS_DIR 下全部包（含不可用/损坏的），按名称排序。
    结果带内存缓存：包目录的写入口（create/delete/sign）均已失效缓存；
    手工改盘（含运行中篡改包文件）经 agent._rebuild_graph 开头强制失效
    缓存重扫并重新验签（SEC-4，v0.17.32）——热重载同样遵循强制验签语义。"""
    global _scan_cache
    if _scan_cache is None:
        result = []
        for sub in sorted(_packs_dir().iterdir()):
            if sub.is_dir() and (not sub.name.startswith(('.', '_'))):
                try:
                    result.append(_parse_pack(sub))
                except (OSError, RuntimeError) as e:
                    info = _new_pack_info(sub)
                    info['status'] = 'error'
                    info['error'] = '包扫描异常（链接循环或 IO 错误，详见服务日志）'
                    logger.warning(f'[packs] {sub.name}: {type(e).__name__}: {e}')
                    result.append(info)
        _mark_shared_kb_tool_conflicts(result)
        _scan_cache = result
    return list(_scan_cache)

def _mark_shared_kb_tool_conflicts(result: list[dict]) -> None:
    """PLAN 2.4 校验层强约束（fail-closed）：多包声明**同一知识库**且存在**同名
    工具**时，相关包整包 status=error。共享库场景下重名检索工具会被加载器静默
    跳过（先加载者生效），导致其中一个包的检索能力悄然缺失——与其靠告警自觉，
    不如拒绝加载（spec 2.4 澄清 1 选 B；与 2.3 AC6 的配置错误 fail-closed 先例
    一致）。不共享库的同名工具不受影响（维持加载器既有「跳过 + 告警」）。
    判定覆盖全部扫描到的正常包（含被 ENABLED_PACKS 排除的）：运行时随时可能
    启用，扫描期把冲突暴露为显式错误更可预期。以包名作键（扫描期内唯一，
    评审修复：id() 作键对 dict 拷贝/重建易碎）。"""
    ok = [p for p in result if p['status'] == 'ok']
    kb_packs: dict[str, list[str]] = {}
    by_name = {p['name']: p for p in ok}
    for p in ok:
        for kb in p.get('knowledge_bases') or []:
            kb_packs.setdefault(kb, []).append(p['name'])
    shared = {kb for kb, names in kb_packs.items() if len(names) > 1}
    if not shared:
        return
    tool_owners: dict[str, list[str]] = {}
    for p in ok:
        for t in p['tools']:
            tool_owners.setdefault(t.stem, []).append(p['name'])
    reasons: dict[str, str] = {}
    for kb in sorted(shared):
        names = set(kb_packs[kb])
        for tool, owners in tool_owners.items():
            group = sorted(set(owners) & names)
            if len(group) < 2:
                continue
            for name in group:
                others = '、'.join((n for n in group if n != name))
                msg = f'与包「{others}」共享知识库「{kb}」但存在同名工具「{tool}」——共享库各包必须使用不同的检索工具名（重名工具会被静默跳过）'
                reasons[name] = f'{reasons[name]}；{msg}' if name in reasons else msg
    for name, msg in reasons.items():
        p = by_name[name]
        p['status'] = 'error'
        p['error'] = msg
