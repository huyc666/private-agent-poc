"""草稿编辑：字段与结构增删改、重新过门。"""
import json
import re
import time
from .. import audit, config, custom_tools, packs, usage
from . import diff as _diff, gaps as _gaps, gates as _gates, parsing as _parsing, postprocess as _postprocess, review as _review, store as _store, text as _text

def edit_pack_draft(draft_id: str, spec_json) -> str:
    """编辑 pending 草稿的完整 spec（v0.49.0）：仅创建人；保存后复检门禁。"""
    draft = _store._load_draft(draft_id)
    if draft is None:
        return f'草稿 {draft_id} 不存在'
    identity = usage.current_identity.get()
    username = getattr(identity, 'username', '') or 'anonymous'
    if draft.get('created_by') != username:
        return '无权操作：仅创建人可编辑草稿'
    if draft.get('status') != 'pending':
        return f"草稿状态为 {draft.get('status')}，不可编辑"
    if isinstance(spec_json, str):
        try:
            spec = json.loads(_parsing._strip_json_block(spec_json))
        except (json.JSONDecodeError, ValueError):
            return '编辑失败：spec 不是合法 JSON'
    elif isinstance(spec_json, dict):
        spec = json.loads(json.dumps(spec_json, ensure_ascii=False))
    else:
        return '编辑失败：spec 必须是 JSON 对象'
    if not isinstance(spec, dict):
        return '编辑失败：spec 必须是 JSON 对象'
    if str(spec.get('name') or '').strip().lower() != draft.get('name'):
        return f"编辑失败：包名不可修改（草稿为 {draft.get('name')}）；如需改名请放弃后重新生成"
    spec.pop('draft_id', None)
    for key, typ, label in (('env', dict, 'env'), ('tools', list, 'tools'), ('skills', list, 'skills'), ('models', list, 'models')):
        if key in spec and (not isinstance(spec[key], typ)):
            return f'编辑失败：{label} 类型不正确'
    return _save_edited_spec(draft, spec, username, getattr(identity, 'role', '') or '')
_FIELD_TOP_KEYS = {'version', 'description', 'prompt', 'permissions', 'env', 'requires_env', 'requires_modules', 'models', 'tools', 'skills'}

def _set_spec_field(spec: dict, path: str, value) -> str:
    """按 a/b/0/c 路径修改 spec 的单个字段；返回空串表示成功。"""
    if not isinstance(path, str) or not path.strip():
        return '字段路径不能为空'
    parts = path.strip().strip('/').split('/')
    if len(parts) > 12 or any((not p or p in ('.', '..') for p in parts)):
        return f'字段路径非法：{path}'
    if parts[0] == 'name':
        return '包名不可修改'
    if parts[0] not in _FIELD_TOP_KEYS:
        return f'不允许编辑字段：{parts[0]}'
    cur: object = spec
    for i, part in enumerate(parts[:-1]):
        if isinstance(cur, list):
            try:
                idx = int(part)
            except ValueError:
                return f'字段路径需要数组下标：{path}'
            if idx < 0 or idx >= len(cur):
                return f'数组下标越界：{path}'
            cur = cur[idx]
        elif isinstance(cur, dict):
            if part not in cur:
                return f"字段不存在：{'/'.join(parts[:i + 1])}"
            cur = cur[part]
        else:
            return f'字段路径无法继续：{path}'
    last = parts[-1]
    if isinstance(cur, list):
        try:
            idx = int(last)
        except ValueError:
            return f'字段路径需要数组下标：{path}'
        if idx < 0 or idx >= len(cur):
            return f'数组下标越界：{path}'
        if value is not None and (not isinstance(value, (str, int, float, bool, list, dict))):
            return f'字段值类型不支持：{path}'
        cur[idx] = value
        return ''
    if not isinstance(cur, dict):
        return f'字段路径无法写入：{path}'
    if last == 'name' and cur is spec:
        return '包名不可修改'
    if last not in cur and cur is not spec.get('env'):
        if len(parts) == 1 and last in _FIELD_TOP_KEYS:
            pass
        else:
            return f'字段不存在：{path}'
    if cur is spec.get('env'):
        if value is None:
            cur.pop(last, None)
            return ''
        if not re.match('^[A-Za-z_][A-Za-z0-9_]*$', str(last)):
            return f'环境变量名非法：{last}'
    if last == 'env' and value == '':
        value = None
    if value is not None and (not isinstance(value, (str, int, float, bool, list, dict))):
        return f'字段值类型不支持：{path}'
    cur[last] = value
    return ''
_STRUCT_TOP_ARRAYS = {'models', 'tools', 'skills', 'permissions', 'requires_env', 'requires_modules'}
_STRUCT_ITEM_ARRAYS = {'thresholds', 'formulas'}
_STRUCT_SCALAR_ARRAYS = {'permissions', 'requires_env', 'requires_modules'}

def _structure_array(spec: dict, path: str):
    """解析结构编辑的数组容器路径，返回 (array, key, error)。"""
    parts = str(path or '').strip().strip('/').split('/')
    if len(parts) == 1 and parts[0] in _STRUCT_TOP_ARRAYS:
        parent, key = (spec, parts[0])
    elif len(parts) == 3 and parts[0] == 'models' and parts[1].isdigit() and (parts[2] in _STRUCT_ITEM_ARRAYS):
        models = spec.get('models')
        if not isinstance(models, list):
            return (None, '', 'models 不是列表')
        idx = int(parts[1])
        if idx < 0 or idx >= len(models):
            return (None, '', f'模型下标越界：{path}')
        model = models[idx]
        if not isinstance(model, dict):
            return (None, '', f'模型不是对象：{path}')
        parent, key = (model, parts[2])
    else:
        return (None, '', '结构调整只支持 models/tools/skills/permissions/requires_env/requires_modules 或 models/<下标>/thresholds|formulas')
    arr = parent.get(key)
    if arr is None:
        arr = []
        parent[key] = arr
    if not isinstance(arr, list):
        return (None, '', f'{key} 不是列表')
    return (arr, key, '')

def _structure_item_key(key: str, item) -> str:
    if key == 'models':
        return str((item or {}).get('id') or '').strip()
    if key in ('tools', 'skills', 'thresholds', 'formulas'):
        return str((item or {}).get('name') or '').strip()
    return ''

def _add_spec_item(spec: dict, path: str, value) -> str:
    """向受控数组追加一项；返回空串表示成功。"""
    arr, key, err = _structure_array(spec, path)
    if err:
        return err
    if key in _STRUCT_SCALAR_ARRAYS:
        if not isinstance(value, str) or not value.strip():
            return f'{key} 只能追加非空字符串'
    else:
        if not isinstance(value, dict):
            return f'{key} 只能追加对象'
        item_key = _structure_item_key(key, value)
        if not item_key:
            label = 'id' if key == 'models' else 'name'
            return f'{key} 条目缺 {label}'
        if key == 'tools' and (not custom_tools.NAME_PATTERN.match(item_key)):
            return '工具名只允许小写字母、数字、下划线，且以字母/下划线开头'
        if key == 'skills' and (not re.match('^[a-z0-9][a-z0-9-]{0,49}$', item_key.lower())):
            return '技能名只允许小写字母、数字、连字符'
        if path == 'models' and len(arr) >= config.PACK_DRAFT_MAX_MODELS:
            return f'模型数不能超过 {config.PACK_DRAFT_MAX_MODELS} 个'
        if path == 'tools' and len(arr) >= packs.SPEC_MAX_TOOLS:
            return f'工具数不能超过 {packs.SPEC_MAX_TOOLS} 个'
        if path == 'skills' and len(arr) >= packs.SPEC_MAX_SKILLS:
            return f'技能数不能超过 {packs.SPEC_MAX_SKILLS} 个'
        existing = {_structure_item_key(key, x).lower() for x in arr if isinstance(x, dict)}
        if item_key.lower() in existing:
            return f'{key} 中已存在同名条目：{item_key}'
    arr.append(json.loads(json.dumps(value, ensure_ascii=False)))
    return ''

def _remove_spec_item(spec: dict, path: str) -> str:
    """从受控数组删除指定下标；返回空串表示成功。"""
    parts = str(path or '').strip().strip('/').split('/')
    if len(parts) < 2 or not parts[-1].isdigit():
        return '删除路径必须指向数组下标'
    parent_path = '/'.join(parts[:-1])
    arr, key, err = _structure_array(spec, parent_path)
    if err:
        return err
    idx = int(parts[-1])
    if idx < 0 or idx >= len(arr):
        return f'数组下标越界：{path}'
    del arr[idx]
    return ''

def _edit_gaps(spec: dict, draft: dict, gates: dict, base_spec: dict | None, doc_norm: str, doc_why: str) -> tuple[list[str], str]:
    """按编辑后的 spec 重算文档缺口，不修改 spec 本身。

    在副本上重跑三态后处理，避免把手工 env 修改/删除又回填回去；同时把
    当前门禁里可归为缺口的 G2/G3/规则模型丢失重新拼进来。
    """
    if not doc_norm:
        return (list(draft.get('gaps') or []), doc_why or '缺少源文档快照')
    _, gaps = _postprocess._postprocess_spec(json.loads(json.dumps(spec, ensure_ascii=False)), doc_norm, base_spec, backfill_percent=False)
    g2 = gates.get('G2') or {}
    if g2.get('status') == 'fail':
        issues = '；'.join((str(x)[:200] for x in (g2.get('issues') or [])[:3]))
        gaps.append('G2 溯源未通过（source_quote 未逐字命中）：' + (issues or '未返回详情'))
    syntax = _postprocess._tool_syntax_issues(spec)
    if syntax:
        gaps.append('工具代码语法错误（G3）：' + '；'.join(syntax[:3]))
    if base_spec is not None:
        old_models, old_thresholds = _gaps._rule_stats(base_spec)
        new_models, new_thresholds = _gaps._rule_stats(spec)
        if old_models and (not new_models or (old_thresholds and (not new_thresholds))):
            gaps.append(f'更新稿未保留既有规则模型（旧包 {old_models} 个模型 / {old_thresholds} 个阈值），落包会被阻止；请补齐 models 或放弃')
    return (gaps, '')

def _save_edited_spec(draft: dict, spec: dict, username: str, role: str, note: str='') -> str:
    """复检并保存编辑后的 spec，同时刷新 diff 与审批摘要。"""
    draft_id = str(draft.get('draft_id') or '')
    if str(spec.get('name') or '').strip().lower() != draft.get('name'):
        return f"编辑失败：包名不可修改（草稿为 {draft.get('name')}）；如需改名请放弃后重新生成"
    for key, typ, label in (('env', dict, 'env'), ('tools', list, 'tools'), ('skills', list, 'skills'), ('models', list, 'models')):
        if key in spec and (not isinstance(spec[key], typ)):
            return f'编辑失败：{label} 类型不正确'
    _text._normalize_spec_math(spec)
    env = spec.get('env')
    if not isinstance(env, dict):
        env = {}
        spec['env'] = env
    packs._backfill_threshold_values(spec.get('models') or [], env, fill_env=False)
    spec_bytes = json.dumps(spec, ensure_ascii=False).encode('utf-8')
    if len(spec_bytes) > config.PACK_DRAFT_MAX_TOTAL_BYTES:
        return f'编辑失败：草稿超过 {config.PACK_DRAFT_MAX_TOTAL_BYTES // 1024}KB 上限'
    old_models = json.dumps((draft.get('spec') or {}).get('models') or [], ensure_ascii=False, sort_keys=True)
    new_models = json.dumps(spec.get('models') or [], ensure_ascii=False, sort_keys=True)
    old_g2 = (draft.get('gates') or {}).get('G2')
    doc_norm, doc_why = _parsing._draft_doc_norm(draft)
    base_spec = _diff._base_spec_for(draft)
    if old_models == new_models and old_g2 is not None:
        g2 = old_g2
    elif doc_norm:
        g2 = _gates.gate_traceability(spec, doc_norm)
    else:
        g2 = {'status': 'skipped', 'issues': [doc_why or '草稿缺少源文档快照，G2 无法复检；请重新生成草稿']}
    legacy = bool(draft.get('legacy_target')) or _gaps._has_legacy_thresholds(spec)
    g1 = _gates.gate_structure(spec, legacy)
    env_issues = _review._env_consistency_issues(spec)
    if env_issues:
        g1 = {'status': 'fail', 'issues': (g1.get('issues') or []) + env_issues}
    gates = {'G1': g1, 'G2': g2, 'G3': _gates.gate_code(spec, legacy), 'G4': {'status': 'skipped', 'issues': ['既有包工具需要业务输入，未做空参冒烟']} if legacy else _gates.gate_sandbox(spec), 'G5': _gates.gate_formula(spec)}
    draft['spec'] = spec
    draft['gates'] = gates
    gaps, gap_why = _edit_gaps(spec, draft, gates, base_spec, doc_norm, doc_why)
    draft['gaps'] = gaps
    draft.pop('gap_ack', None)
    _gaps._ensure_gap_items(draft)
    draft['edited_ts'] = time.time()
    draft['edited_by'] = username
    _diff._refresh_draft_change(draft)
    try:
        _store._save_draft(draft)
    except OSError:
        return '编辑失败：草稿写入失败'
    audit.log(username, role, '编辑包草稿', draft_id, f"name={draft.get('name')} bytes={len(spec_bytes)}" + (f' {note}' if note else ''))
    failed = [g for g, r in gates.items() if r.get('status') == 'fail']
    gate_line = _gaps._gate_line(gates)
    msg = f"草稿 {draft_id} 已保存{('：' + note if note else '')}（编辑人 {username}）\n五道门：{gate_line}"
    if gap_why:
        msg += f'\n缺口未重算：{gap_why}'
    else:
        msg += f'\n缺口已重算：{len(gaps)} 项'
    if failed:
        msg += f"\n⚠️ 未通过的门：{'、'.join(failed)}（预览可看详情）"
    return msg

def edit_pack_draft_fields(draft_id: str, edits) -> str:
    """按字段路径批量编辑 pending 草稿（v0.51.0），只允许创建人。

    v0.52.0 起支持 op：set（默认）/ add（向受控数组追加）/ remove（删除
    数组元素），用于控制台结构编辑。
    """
    draft = _store._load_draft(draft_id)
    if draft is None:
        return f'草稿 {draft_id} 不存在'
    identity = usage.current_identity.get()
    username = getattr(identity, 'username', '') or 'anonymous'
    if draft.get('created_by') != username:
        return '无权操作：仅创建人可编辑草稿'
    if draft.get('status') != 'pending':
        return f"草稿状态为 {draft.get('status')}，不可编辑"
    if not isinstance(edits, list) or not edits:
        return '编辑失败：没有字段修改'
    if len(edits) > 200:
        return '编辑失败：单次最多修改 200 个字段'
    spec = json.loads(json.dumps(draft.get('spec') or {}, ensure_ascii=False))
    field_ops = 0
    struct_ops = 0
    for e in edits:
        if not isinstance(e, dict):
            return '编辑失败：字段修改项必须是对象'
        path = e.get('path')
        op = str(e.get('op') or 'set').strip().lower()
        if op == 'set':
            err = _set_spec_field(spec, str(path or ''), e.get('value'))
            if not err:
                field_ops += 1
        elif op == 'add':
            err = _add_spec_item(spec, str(path or ''), e.get('value'))
            if not err:
                struct_ops += 1
        elif op == 'remove':
            err = _remove_spec_item(spec, str(path or ''))
            if not err:
                struct_ops += 1
        else:
            return f'编辑失败：不支持的编辑操作 {op}'
        if err:
            return f'编辑失败：{err}'
    _sync_env_value_edits(spec, edits)
    notes = []
    if field_ops:
        notes.append(f'{field_ops} 项字段修改')
    if struct_ops:
        notes.append(f'{struct_ops} 项结构调整')
    return _save_edited_spec(draft, spec, username, getattr(identity, 'role', '') or '', note=' + '.join(notes))

def _sync_env_value_edits(spec: dict, edits) -> None:
    """编辑 env 时同步对应阈值的 value；编辑阈值 value 时同步 env。

    保证同一阈值两侧的数值一致，diff 与审批摘要只显示一条变化。
    """
    env = spec.get('env')
    if not isinstance(env, dict):
        env = {}
    for e in edits:
        if not isinstance(e, dict) or str(e.get('op') or 'set').strip().lower() != 'set':
            continue
        path = str(e.get('path') or '')
        value = packs._threshold_number(e.get('value'))
        if path.startswith('env/'):
            key = path.split('/', 1)[1].strip()
            if not key or value is None:
                continue
            for model in spec.get('models') or []:
                if not isinstance(model, dict):
                    continue
                for t in model.get('thresholds') or []:
                    if isinstance(t, dict) and str(t.get('env') or '').strip() == key:
                        t['value'] = value
        else:
            match = re.fullmatch('models/(\\d+)/thresholds/(\\d+)/value', path)
            if not match or value is None:
                continue
            models = spec.get('models') or []
            mi, ti = (int(match.group(1)), int(match.group(2)))
            if mi >= len(models) or not isinstance(models[mi], dict):
                continue
            thresholds = models[mi].get('thresholds') or []
            if ti >= len(thresholds) or not isinstance(thresholds[ti], dict):
                continue
            key = str(thresholds[ti].get('env') or '').strip()
            if key:
                env[key] = value
