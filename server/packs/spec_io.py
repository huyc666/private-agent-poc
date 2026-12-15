"""文档转包落盘：spec 读写、阈值回填与原子写入。"""
import logging
import json
import os
import re
from pathlib import Path
import yaml
from .. import config, custom_tools, packsign, skills
from . import store as _store
logger = logging.getLogger(__name__)
SPEC_MAX_TOOLS = 3
SPEC_MAX_SKILLS = 2
SPEC_MAX_ENV_KEYS = 40

def read_pack_as_spec(name: str) -> dict:
    """把既有领域包还原成生成器同构的 spec（v0.49.0 更新草稿用）。

    只读、不修改包；包不可用（缺依赖/签名失败/清单损坏）时抛 ValueError，
    避免把不完整内容喂给模型。技能描述与指令从 SKILL.md 反解。
    """
    name = str(name or '').strip().lower()
    if not _store.NAME_PATTERN.match(name):
        raise ValueError('包名只允许小写字母、数字、连字符')
    pack_dir = _store._packs_dir() / name
    if not (pack_dir / 'pack.yaml').is_file():
        raise ValueError(f'领域包「{name}」不存在')
    info = _store._parse_pack(pack_dir)
    if info['status'] != 'ok':
        raise ValueError(f"领域包「{name}」当前不可用：{info['error']}")
    try:
        data = yaml.safe_load((pack_dir / 'pack.yaml').read_text(encoding='utf-8')) or {}
    except Exception:
        raise ValueError(f'领域包「{name}」清单解析失败')
    try:
        models = _load_pack_models(pack_dir)
    except ValueError as e:
        raise ValueError(f'领域包「{name}」{e}')
    prompt = ''
    if info['prompt']:
        prompt = Path(info['prompt']).read_text(encoding='utf-8', errors='replace')
    tools = []
    for p in info['tools']:
        tools.append({'name': p.stem, 'code': p.read_text(encoding='utf-8', errors='replace')})
    skills_spec = []
    for sdir in info['skills']:
        text = info['skill_texts'].get(str(sdir), '')
        if not text:
            text = (sdir / 'SKILL.md').read_text(encoding='utf-8', errors='replace')
        meta = skills._parse_skill_md(text)
        m = re.match('^---\\s*\\n.*?\\n---\\s*\\n?', text, re.DOTALL)
        instructions = text[m.end():] if m else text
        skills_spec.append({'name': sdir.name, 'description': meta.get('description') or '', 'instructions': instructions.strip()})
    env = {str(k): str(v if v is not None else '') for k, v in (info.get('env') or {}).items()}
    _backfill_threshold_values(models, env)
    return {'name': name, 'version': info.get('version') or '0.1.0', 'description': info.get('description') or '', 'prompt': prompt.strip(), 'permissions': list(data.get('permissions') or []), 'env': env, 'requires_env': [str(v) for v in data.get('requires_env') or []], 'requires_modules': list(info.get('requires_modules') or []), 'models': models, 'tools': tools, 'skills': skills_spec}

def _load_pack_models(pack_dir: Path) -> list[dict]:
    """读取 rules.json 侧车；缺失返回空列表，损坏时抛 ValueError。"""
    path = pack_dir / 'rules.json'
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        raise ValueError('规则模型文件 rules.json 解析失败')
    models = data.get('models') if isinstance(data, dict) else data
    if not isinstance(models, list):
        raise ValueError('规则模型文件 rules.json 格式错误（models 必须是列表）')
    if any((not isinstance(m, dict) for m in models)):
        raise ValueError('规则模型文件 rules.json 含非法条目')
    return models

def _is_legacy_pack_dir(pack_dir: Path) -> bool:
    """是否为 v0.55.0 从 pack.yaml env 迁移出的旧包。"""
    rules_file = pack_dir / 'rules.json'
    if not rules_file.is_file():
        return False
    try:
        data = json.loads(rules_file.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return False
    if data.get('source') == 'pack.yaml:env':
        return True
    return any((isinstance(t, dict) and t.get('status') == 'legacy' for m in data.get('models') or [] if isinstance(m, dict) for t in m.get('thresholds') or []))

def is_legacy_pack(name: str) -> bool:
    """既有包是否按兼容口径处理（无 rules.json 或由 v0.55.0 迁移）。"""
    pack_dir = _store._packs_dir() / str(name or '').strip().lower()
    if not pack_dir.is_dir():
        return False
    if not (pack_dir / 'rules.json').is_file():
        return True
    return _is_legacy_pack_dir(pack_dir)

def _threshold_count(models: list[dict]) -> int:
    return sum((len(m.get('thresholds') or []) for m in models if isinstance(m, dict)))

def _threshold_number(value) -> str | None:
    """把阈值数值规范成字符串；非纯数值返回 None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            num = float(value)
        except (TypeError, ValueError, OverflowError):
            return None
        return str(int(num)) if num.is_integer() else str(num)
    text = str(value).strip().replace(',', '').replace('，', '')
    if not re.fullmatch('[-+]?\\d+(?:\\.\\d+)?', text):
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    return str(int(num)) if num.is_integer() else str(num)

def _infer_threshold_value(threshold: dict) -> str | None:
    """从 value / 纯数值 expr / 唯一数字的原文片段恢复阈值数值。"""
    for field in ('value', 'expr'):
        number = _threshold_number(threshold.get(field))
        if number is not None:
            return number
    quote = str(threshold.get('source_quote') or '')
    numbers = list(dict.fromkeys(re.findall('[-+]?\\d+(?:\\.\\d+)?', quote)))
    if len(numbers) == 1:
        return _threshold_number(numbers[0])
    return None

def _backfill_threshold_values(models: list[dict], env: dict, fill_env: bool=True) -> None:
    """只补缺失值：provided 阈值的 value 与 env 值互相对齐。"""
    for model in models:
        if not isinstance(model, dict):
            continue
        for threshold in model.get('thresholds') or []:
            if not isinstance(threshold, dict) or threshold.get('status') != 'provided':
                continue
            key = str(threshold.get('env') or '').strip()
            number = _threshold_number(threshold.get('value'))
            if number is None and key:
                number = _threshold_number(env.get(key))
            if number is None:
                number = _infer_threshold_value(threshold)
            if number is None:
                continue
            threshold['value'] = number
            if fill_env and key and (not str(env.get(key) or '').strip()):
                env[key] = number

def write_pack_from_spec(spec: dict, overwrite: bool=False) -> str:
    """按完整 spec 落包：N 工具 / N 技能 / 完整 env，原子换名（v0.48.0）。

    调用方负责先走审批（pack_draft.confirm_pack_draft 经
    approval.require_approval("create_pack", …)）。spec 结构：
    {"name","description","prompt","permissions","env","requires_env",
     "requires_modules","models":[...],"tools":[{"name","code"}],
     "skills":[{"name","description","instructions"}]}
    原子性：先写 packs/.tmp-<name>-<hex>/，全部成功再 os.replace 换名；
    任一步失败清理临时目录，packs/ 不出现半成品（对齐 pack_market
    _atomic_swap 口径）。overwrite=True 用于既有包更新（v0.49.0）：先把
    旧目录换成 .bak-<name>-<hex>，再换入新目录，失败回滚旧包。
    """
    import secrets
    import shutil
    from .. import audit, usage
    name = str(spec.get('name') or '').strip().lower()
    if not _store.NAME_PATTERN.match(name):
        return '落包失败：包名只允许小写字母、数字、连字符（如 weather-ops）'
    pack_dir = _store._packs_dir() / name
    if pack_dir.exists() and (not overwrite):
        return f'落包失败：领域包「{name}」已存在：packs/{name}'
    if overwrite and (not pack_dir.exists()):
        return f'更新失败：领域包「{name}」不存在或已被删除'
    legacy_pack = bool(overwrite and is_legacy_pack(name))
    description = str(spec.get('description') or '').strip()
    if not description:
        return '落包失败：description 不能为空（展示给模型判断何时使用）'
    tools_spec = spec.get('tools') or []
    skills_spec = spec.get('skills') or []
    env = spec.get('env') or {}
    models_spec = spec.get('models') or []
    if not isinstance(models_spec, list):
        return '落包失败：models 必须是列表'
    models_spec = [m for m in models_spec if isinstance(m, dict)]
    _backfill_threshold_values(models_spec, env)
    if not legacy_pack:
        if len(tools_spec) > SPEC_MAX_TOOLS:
            return f'落包失败：工具数 {len(tools_spec)} 超过上限 {SPEC_MAX_TOOLS}'
        if len(skills_spec) > SPEC_MAX_SKILLS:
            return f'落包失败：技能数 {len(skills_spec)} 超过上限 {SPEC_MAX_SKILLS}'
        if len(env) > SPEC_MAX_ENV_KEYS:
            return f'落包失败：env 键数 {len(env)} 超过上限 {SPEC_MAX_ENV_KEYS}'
    bad_keys = [k for k in env if not re.match('^[A-Za-z_][A-Za-z0-9_]*$', str(k))]
    if bad_keys:
        return f'落包失败：env 包含非法变量名 {bad_keys}'
    if overwrite:
        try:
            old_models = _load_pack_models(pack_dir)
        except ValueError as e:
            return f'更新失败：{e}，拒绝覆盖'
        old_thresholds = _threshold_count(old_models)
        new_thresholds = _threshold_count(models_spec)
        if old_models and (not models_spec):
            return f'更新失败：新 spec 未包含规则模型（旧包 {len(old_models)} 个模型 / {old_thresholds} 个阈值），拒绝静默删除；请补齐 models 或放弃更新'
        if old_thresholds and (not new_thresholds):
            return f'更新失败：新 spec 未包含任何规则阈值（旧包 {old_thresholds} 个），拒绝静默删除；请补齐 models 或放弃更新'
    tool_names: set[str] = set()
    for t in tools_spec:
        tname = str(t.get('name') or '').strip()
        if tname == 'formula_eval':
            return '落包失败：工具名 formula_eval 为保留名（共享公式求值器）'
        if tname in tool_names:
            return f'落包失败：工具名重复 {tname}'
        tool_names.add(tname)
        err = custom_tools.validate_tool_code(tname, str(t.get('code') or ''), strict=config.SANDBOX_TOOL_IMPORT_STRICT and (not legacy_pack), max_code_bytes=custom_tools.LEGACY_MAX_CODE_BYTES if legacy_pack else None)
        if err:
            return f'落包失败（工具 {tname} 未通过校验）：{err}'
    skill_names: set[str] = set()
    for s in skills_spec:
        sname = str(s.get('name') or '').strip().lower()
        if not skills.NAME_PATTERN.match(sname):
            return f'落包失败：技能名 {sname} 非法（小写字母/数字/连字符）'
        if sname in skill_names:
            return f'落包失败：技能名重复 {sname}'
        skill_names.add(sname)
    manifest: dict = {'name': name, 'version': str(spec.get('version') or '0.1.0'), 'description': description, 'core_version': f'>={_store.CORE_VERSION}', 'requires_env': [str(v) for v in spec.get('requires_env') or []]}
    if env:
        manifest['env'] = {str(k): str(v) for k, v in env.items()}
    if spec.get('requires_modules'):
        manifest['requires_modules'] = [str(m) for m in spec['requires_modules']]
    if spec.get('permissions'):
        manifest['permissions'] = [str(p) for p in spec['permissions']]
    if tools_spec:
        manifest['tools'] = [f"tools/{t['name'].strip()}.py" for t in tools_spec]
    if skills_spec:
        manifest['skills'] = [f"skills/{str(s['name']).strip().lower()}" for s in skills_spec]
    prompt = str(spec.get('prompt') or '').strip()
    if prompt:
        manifest['prompt'] = 'prompt.md'
    tmp_dir = _store._packs_dir() / f'.tmp-{name}-{secrets.token_hex(4)}'
    try:
        tmp_dir.mkdir(parents=True)
        (tmp_dir / 'pack.yaml').write_text(yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding='utf-8')
        if prompt:
            (tmp_dir / 'prompt.md').write_text(prompt + '\n', encoding='utf-8')
        for t in tools_spec:
            tdir = tmp_dir / 'tools'
            tdir.mkdir(exist_ok=True)
            code = str(t.get('code') or '')
            (tdir / f"{t['name'].strip()}.py").write_text(code if code.endswith('\n') else code + '\n', encoding='utf-8')
        if tools_spec:
            helper_src = Path(__file__).resolve().parents[1] / 'formula_eval.py'
            if not helper_src.is_file():
                raise OSError('共享公式求值器源文件缺失')
            (tmp_dir / 'tools' / 'formula_eval.py').write_text(helper_src.read_text(encoding='utf-8'), encoding='utf-8')
        rules_doc: dict = {'version': 1, 'models': models_spec}
        if legacy_pack and (not models_spec):
            rules_doc['source'] = 'pack.yaml:env'
        (tmp_dir / 'rules.json').write_text(json.dumps(rules_doc, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
        for s in skills_spec:
            sname = str(s['name']).strip().lower()
            sdir = tmp_dir / 'skills' / sname
            sdir.mkdir(parents=True, exist_ok=True)
            sdesc = str(s.get('description') or sname).strip()
            sins = str(s.get('instructions') or '（待补充指令）').strip()
            (sdir / 'SKILL.md').write_text(f'---\nname: {sname}\ndescription: {sdesc}\n---\n\n{sins}\n', encoding='utf-8')
        if overwrite:
            backup_dir = _store._packs_dir() / f'.bak-{name}-{secrets.token_hex(4)}'
            os.replace(pack_dir, backup_dir)
            try:
                os.replace(tmp_dir, pack_dir)
            except Exception:
                os.replace(backup_dir, pack_dir)
                backup_dir = None
                raise
            shutil.rmtree(backup_dir, ignore_errors=True)
        else:
            if pack_dir.exists():
                shutil.rmtree(tmp_dir, ignore_errors=True)
                return f'落包失败：领域包「{name}」已存在：packs/{name}'
            os.replace(tmp_dir, pack_dir)
    except Exception as e:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        logger.warning(f'[packs] {name}: write_pack_from_spec 落盘失败: {e}')
        return f'落包失败：写入异常（{type(e).__name__}），未产生半成品包'
    _store.invalidate_scan_cache()
    signed_note = ''
    if packsign.is_enforced():
        try:
            sig = packsign.sign_pack_files(pack_dir)
        except (OSError, UnicodeEncodeError) as e:
            logger.warning(f'[packs] {name}: 自动签名失败（{type(e).__name__}）')
            sig = ''
        signed_note = '\n已自动签名（可信路径：内容经审批后落盘）。' if sig else '\n⚠️ 自动签名失败：包将不可用，请用 sign_pack 重新签名。'
    ident = usage.current_identity.get()
    actor = getattr(ident, 'username', '') or 'anonymous'
    role = getattr(ident, 'role', '') or ''
    audit.log(actor, role, '包草稿更新落包' if overwrite else '包草稿落包', target=name, detail=str(spec.get('draft_id') or '')[:200])
    caps = f'{len(tools_spec)} 工具 / {len(skills_spec)} 技能 / {len(env)} 阈值键'
    verb = '已更新' if overwrite else '已落包'
    return f'领域包「{name}」{verb}：packs/{name}（{caps}）{signed_note}\n（无需重启，下一轮对话起挂载；可用 list_packs 查看）'
