"""包脚手架：创建、签名与删除。"""
import logging
import re
import yaml
from .. import config, custom_tools, packsign, skills
from . import registry as _registry, store as _store
logger = logging.getLogger(__name__)

def create_pack(name: str, description: str, prompt: str='', tool_name: str='', tool_code: str='', skill_name: str='', skill_description: str='', skill_instructions: str='', env: dict | None=None, requires_env: list | None=None, requires_modules: list | None=None, permissions: list | None=None, platform: bool=False) -> str:
    """创建领域包骨架（调用方负责先走审批）。任选一个初始工具/技能/提示词，
    以及包级配置（env 默认值 / requires_env / requires_modules）。
    platform=True 创建平台包（跨领域通用能力，始终启用、运行时不可禁用）。
    落盘即被热重载签名捕获，下一轮对话起挂载。"""
    name = name.strip().lower()
    if not _store.NAME_PATTERN.match(name):
        return '创建失败：包名只允许小写字母、数字、连字符（如 weather-ops）'
    pack_dir = _store._packs_dir() / name
    if pack_dir.exists():
        return f'领域包「{name}」已存在：packs/{name}'
    if not description.strip():
        return '创建失败：description 不能为空（展示给模型判断何时使用）'
    tool_name = tool_name.strip()
    if tool_name:
        if '/' in tool_name or '\\' in tool_name:
            return '创建失败：工具名不能包含路径分隔符'
        err = custom_tools.validate_tool_code(tool_name, tool_code, strict=config.SANDBOX_TOOL_IMPORT_STRICT)
        if err:
            return f'创建失败（工具未通过校验）：{err}'
    skill_name = skill_name.strip().lower()
    if skill_name and (not skills.NAME_PATTERN.match(skill_name)):
        return '创建失败：技能名只允许小写字母、数字、连字符（如 weekly-report）'
    manifest: dict = {'name': name, 'version': '0.1.0', 'description': description.strip(), 'core_version': f'>={_store.CORE_VERSION}', 'requires_env': [str(v) for v in requires_env or []]}
    if env:
        bad_keys = [k for k in env if not re.match('^[A-Za-z_][A-Za-z0-9_]*$', str(k))]
        if bad_keys:
            return f'创建失败：env 包含非法变量名 {bad_keys}'
        manifest['env'] = {str(k): str(v) for k, v in env.items()}
    if requires_modules:
        manifest['requires_modules'] = [str(m) for m in requires_modules]
    if permissions:
        manifest['permissions'] = [str(p) for p in permissions]
    if platform:
        manifest['platform'] = True
    if tool_name:
        manifest['tools'] = [f'tools/{tool_name}.py']
    if skill_name:
        manifest['skills'] = [f'skills/{skill_name}']
    if prompt.strip():
        manifest['prompt'] = 'prompt.md'
    pack_dir.mkdir(parents=True)
    (pack_dir / 'pack.yaml').write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding='utf-8')
    made = []
    if prompt.strip():
        (pack_dir / 'prompt.md').write_text(prompt.strip() + '\n', encoding='utf-8')
        made.append('提示词 prompt.md')
    if tool_name:
        tdir = pack_dir / 'tools'
        tdir.mkdir(exist_ok=True)
        (tdir / f'{tool_name}.py').write_text(tool_code if tool_code.endswith('\n') else tool_code + '\n', encoding='utf-8')
        made.append(f'工具 {tool_name}')
    if skill_name:
        sdir = pack_dir / 'skills' / skill_name
        sdir.mkdir(parents=True, exist_ok=True)
        content = f"---\nname: {skill_name}\ndescription: {(skill_description or skill_name).strip()}\n---\n\n{(skill_instructions or '（待补充指令）').strip()}\n"
        (sdir / 'SKILL.md').write_text(content, encoding='utf-8')
        made.append(f'技能 {skill_name}')
    caps = '、'.join(made) if made else '（空骨架，可后续往目录里加 tools/skills/prompt）'
    _store.invalidate_scan_cache()
    signed_note = ''
    if packsign.is_enforced():
        try:
            sig = packsign.sign_pack_files(pack_dir)
        except (OSError, UnicodeEncodeError) as e:
            logger.warning(f'[packs] {name}: 自动签名失败——包资源读取异常（{type(e).__name__}），未写入签名')
            sig = ''
        signed_note = '\n已自动签名（可信路径：内容经审批后落盘）。' if sig else '\n⚠️ 自动签名失败：包资源读取异常（文件被占用/权限不足？），包将不可用；请排查后用 sign_pack 重新签名。'
    return f'领域包「{name}」已创建：packs/{name}\n包含：{caps}{signed_note}\n（无需重启，下一轮对话起挂载；可用 list_packs 查看，对话中说「禁用/启用该包」可即时切换能力边界）'

def sign_pack(name: str) -> str:
    """为手工放入的包签名（调用方负责先走审批）。仅在配置 PACK_SIGNING_KEY 后可用。
    签名使包进入可信集；签名前管理员应人工审计包内代码。"""
    if not packsign.is_enforced():
        return '未配置 PACK_SIGNING_KEY（开放模式），所有包本就可加载，无需签名。\n要启用强制信任模式，请在 .env 配置 PACK_SIGNING_KEY 后重启。'
    name = name.strip().lower()
    pack_dir = _store._packs_dir() / name
    if not (pack_dir / 'pack.yaml').is_file():
        return f'领域包「{name}」不存在或缺少 pack.yaml'
    try:
        sig = packsign.sign_pack_files(pack_dir)
    except (OSError, UnicodeEncodeError) as e:
        logger.warning(f'[packs] 「{name}」签名生成失败：包资源读取异常（{type(e).__name__}），未写入签名')
        return '签名失败：包资源读取异常（文件被占用/权限不足？），请排查后重试；未写入任何签名。'
    if not sig:
        return '签名失败：PACK_SIGNING_KEY 不可用'
    _store.invalidate_scan_cache()
    return f'领域包「{name}」已签名：{sig[:40]}…\n（签名随内容变化失效：今后任何修改都需重新签名，篡改即自动失效）'

def delete_pack(name: str) -> str:
    """删除整个领域包目录（调用方负责先走审批）。"""
    import shutil
    name = name.strip().lower()
    if not _store.NAME_PATTERN.match(name):
        return '删除失败：非法包名'
    pack_dir = _store._packs_dir() / name
    if not pack_dir.is_dir():
        return f'领域包「{name}」不存在'
    _registry._disabled.discard(name)
    shutil.rmtree(pack_dir)
    _store.invalidate_scan_cache()
    return f'领域包「{name}」已删除：packs/{name}\n（无需重启，下一轮对话起其工具/技能/提示词全部消失）'
