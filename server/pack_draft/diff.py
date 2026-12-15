"""差异与审批摘要：spec 对比、变化描述、摘要生成。"""
import difflib
from .. import packs
from . import gaps as _gaps, text as _text

def _unified(label: str, old: str, new: str, limit: int=50) -> list[str]:
    diff = list(difflib.unified_diff(str(old or '').splitlines(), str(new or '').splitlines(), fromfile=f'{label}·当前', tofile=f'{label}·新', lineterm='', n=2))
    if not diff:
        return []
    if len(diff) > limit:
        diff = diff[:limit] + [f'...（省略 {len(diff) - limit} 行）']
    return ['```diff', *diff, '```']

def _threshold_items(spec: dict) -> list[tuple[str, str, str, dict]]:
    """展开 (key, 模型名, 阈值名, 阈值对象)，key 用于稳定比较。"""
    items = []
    for mi, model in enumerate(spec.get('models') or []):
        if not isinstance(model, dict):
            continue
        model_name = str(model.get('id') or f'模型{mi + 1}')
        for ti, threshold in enumerate(model.get('thresholds') or []):
            if not isinstance(threshold, dict):
                continue
            name = str(threshold.get('name') or f'阈值{ti + 1}')
            items.append((f'{model_name}/{name}', model_name, name, threshold))
    return items

def _formula_items(spec: dict) -> list[tuple[str, str, str, dict]]:
    items = []
    for mi, model in enumerate(spec.get('models') or []):
        if not isinstance(model, dict):
            continue
        model_name = str(model.get('id') or f'模型{mi + 1}')
        for fi, formula in enumerate(model.get('formulas') or []):
            if not isinstance(formula, dict):
                continue
            name = str(formula.get('name') or f'公式{fi + 1}')
            items.append((f'{model_name}/{name}', model_name, name, formula))
    return items

def diff_pack_specs(old: dict, new: dict) -> str:
    """既有包与更新 spec 的 Markdown 差异（v0.49.0），总长 ≤20KB。"""
    name = str(new.get('name') or old.get('name') or '')
    lines = [f'### 更新差异「{name}」']
    changed = False
    for label, key in (('描述', 'description'), ('版本', 'version')):
        before = str(old.get(key) or '').strip()
        after = str(new.get(key) or '').strip()
        if before != after:
            changed = True
            lines.append(f'- {label}：修改（`{_text._clip(before)}` → `{_text._clip(after)}`）')
    old_prompt = str(old.get('prompt') or '')
    new_prompt = str(new.get('prompt') or '')
    if old_prompt.strip() != new_prompt.strip():
        changed = True
        lines.append(f'\n#### 提示词（{len(old_prompt)} → {len(new_prompt)} 字符）')
        lines.extend(_unified('prompt.md', old_prompt, new_prompt, 60))
    old_th = {k: t for k, _, _, t in _threshold_items(old)}
    new_th = {k: t for k, _, _, t in _threshold_items(new)}
    th_added = sorted(set(new_th) - set(old_th))
    th_removed = sorted(set(old_th) - set(new_th))
    th_modified = []
    for key in sorted(set(old_th) & set(new_th)):
        a, b = (old_th[key], new_th[key])
        diffs = []
        for field, label in (('expr', '表达式'), ('value', '数值'), ('op', '比较符'), ('status', '状态'), ('env', '环境变量'), ('source_quote', '原文依据')):
            before = str(a.get(field) or '').strip()
            after = str(b.get(field) or '').strip()
            if before != after:
                diffs.append(f'{label} `{_text._clip(before, 60)}` → `{_text._clip(after, 60)}`')
        if diffs:
            th_modified.append((key, diffs))
    if th_added or th_removed or th_modified:
        changed = True
        lines.append('\n#### 规则阈值')
        if th_added and (not old_th):
            lines.append(f'- 新增 {len(th_added)} 项规则阈值（旧包未保存规则模型）')
        else:
            lines.extend((f'- 新增 `{k}`' for k in th_added))
        lines.extend((f'- 删除 `{k}`' for k in th_removed))
        for key, diffs in th_modified:
            lines.append(f'- 修改 `{key}`：' + '；'.join(diffs))
    old_fm = {k: f for k, _, _, f in _formula_items(old)}
    new_fm = {k: f for k, _, _, f in _formula_items(new)}
    fm_added = sorted(set(new_fm) - set(old_fm))
    fm_removed = sorted(set(old_fm) - set(new_fm))
    fm_modified = [key for key in sorted(set(old_fm) & set(new_fm)) if str(old_fm[key].get('expr') or '').strip() != str(new_fm[key].get('expr') or '').strip()]
    if fm_added or fm_removed or fm_modified:
        changed = True
        lines.append('\n#### 公式')
        if fm_added and (not old_fm):
            lines.append(f'- 新增 {len(fm_added)} 项计算公式（旧包未保存规则模型）')
        else:
            lines.extend((f"- 新增 `{k}`：`{_text._clip(new_fm[k].get('expr'), 80)}`" for k in fm_added))
        lines.extend((f'- 删除 `{k}`' for k in fm_removed))
        lines.extend((f"- 修改 `{k}`：`{_text._clip(old_fm[k].get('expr'), 80)}` → `{_text._clip(new_fm[k].get('expr'), 80)}`" for k in fm_modified))
    old_env = old.get('env') or {}
    new_env = new.get('env') or {}
    added = sorted(set(new_env) - set(old_env))
    removed = sorted(set(old_env) - set(new_env))
    modified = sorted((k for k in set(old_env) & set(new_env) if str(old_env[k]) != str(new_env[k])))
    if added or removed or modified:
        changed = True
        lines.append('\n#### 环境变量')
        lines.extend((f'- 新增 `{k}` = `{_text._clip(new_env[k], 60)}`' for k in added))
        lines.extend((f'- 删除 `{k}`（原值 `{_text._clip(old_env[k], 60)}`）' for k in removed))
        lines.extend((f'- 修改 `{k}`：`{_text._clip(old_env[k], 60)}` → `{_text._clip(new_env[k], 60)}`' for k in modified))
    old_tools = {str(t.get('name')): str(t.get('code') or '') for t in old.get('tools') or [] if isinstance(t, dict)}
    new_tools = {str(t.get('name')): str(t.get('code') or '') for t in new.get('tools') or [] if isinstance(t, dict)}
    t_added = sorted(set(new_tools) - set(old_tools))
    t_removed = sorted(set(old_tools) - set(new_tools))
    t_modified = sorted((k for k in set(old_tools) & set(new_tools) if old_tools[k].strip() != new_tools[k].strip()))
    if t_added or t_removed or t_modified:
        changed = True
        lines.append('\n#### 工具')
        lines.extend((f'- 新增 `{k}`（{len(new_tools[k])} 字符）' for k in t_added))
        lines.extend((f'- 删除 `{k}`' for k in t_removed))
        for k in t_modified:
            lines.append(f'- 修改 `{k}`（{len(old_tools[k])} → {len(new_tools[k])} 字符）')
            lines.extend(_unified(f'tools/{k}.py', old_tools[k], new_tools[k], 40))
    old_skills = {str(s.get('name')): s for s in old.get('skills') or [] if isinstance(s, dict)}
    new_skills = {str(s.get('name')): s for s in new.get('skills') or [] if isinstance(s, dict)}
    s_added = sorted(set(new_skills) - set(old_skills))
    s_removed = sorted(set(old_skills) - set(new_skills))
    s_modified = sorted((k for k in set(old_skills) & set(new_skills) if str(old_skills[k].get('description') or '') != str(new_skills[k].get('description') or '') or str(old_skills[k].get('instructions') or '').strip() != str(new_skills[k].get('instructions') or '').strip()))
    if s_added or s_removed or s_modified:
        changed = True
        lines.append('\n#### 技能')
        lines.extend((f"- 新增 `{k}`：{_text._clip(new_skills[k].get('description'))}" for k in s_added))
        lines.extend((f'- 删除 `{k}`' for k in s_removed))
        for k in s_modified:
            lines.append(f"- 修改 `{k}`：{_text._clip(old_skills[k].get('description'))} → {_text._clip(new_skills[k].get('description'))}")
            lines.extend(_unified(f'skills/{k}/SKILL.md', str(old_skills[k].get('instructions') or ''), str(new_skills[k].get('instructions') or ''), 40))
    if not changed:
        lines.append('- 未检测到实质差异')
    text = '\n'.join(lines)
    if len(text) > 20000:
        text = text[:19900] + '\n\n...（差异过长，已截断）'
    return text

def _threshold_rows(spec: dict) -> list[dict]:
    rows = []
    for m in spec.get('models') or []:
        if not isinstance(m, dict):
            continue
        for t in m.get('thresholds') or []:
            if isinstance(t, dict):
                rows.append({'model': m, 'threshold': t})
    return rows

def _env_labels(spec: dict) -> dict[str, str]:
    labels = {}
    for row in _threshold_rows(spec):
        t = row['threshold']
        key = str(t.get('env') or '').strip()
        if key:
            labels[key] = str(t.get('name') or key)
    return labels

def _number(value):
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None

def _change_word(old, new) -> str:
    a, b = (_number(old), _number(new))
    if a is None or b is None or a == b:
        return ''
    return '（数值上调）' if b > a else '（数值下调）'

def _describe_spec_changes(old: dict, new: dict) -> tuple[list[str], bool]:
    """把 spec 差异转成审批人可以快速扫读的中文句子。"""
    changes: list[str] = []
    removed_capability = False
    for label, key in (('包描述', 'description'), ('版本', 'version')):
        before = str(old.get(key) or '').strip()
        after = str(new.get(key) or '').strip()
        if before != after:
            changes.append(f'{label}由「{_text._clip(before, 60)}」调整为「{_text._clip(after, 60)}」')
    old_prompt = str(old.get('prompt') or '')
    new_prompt = str(new.get('prompt') or '')
    if old_prompt.strip() != new_prompt.strip():
        changes.append(f'角色提示词已更新（{len(old_prompt)} → {len(new_prompt)} 字符）')
    old_env = old.get('env') or {}
    new_env = new.get('env') or {}
    labels = _env_labels(new)
    labels.update(_env_labels(old))
    added = sorted(set(new_env) - set(old_env))
    removed = sorted(set(old_env) - set(new_env))
    modified = sorted((k for k in set(old_env) & set(new_env) if str(old_env[k]) != str(new_env[k])))
    threshold_env_updates = set()
    for key in sorted(set(old_env) & set(new_env)):
        old_t = next((t for _, _, _, t in _threshold_items(old) if t.get('env') == key), None)
        new_t = next((t for _, _, _, t in _threshold_items(new) if t.get('env') == key), None)
        if old_t is not None and new_t is not None and (str(old_t.get('value') or '') != str(new_t.get('value') or '')):
            threshold_env_updates.add(key)
    for key in added:
        label = labels.get(key, key)
        value = _text._clip(new_env[key], 60) or '空'
        if label == key:
            changes.append(f'新增规则参数「{key}」，值 {value}')
        else:
            changes.append(f'新增规则参数「{label}」（{key} = {value}）')
    for key in removed:
        removed_capability = True
        label = labels.get(key, key)
        value = _text._clip(old_env[key], 60) or '空'
        if label == key:
            changes.append(f'移除规则参数「{key}」（原值 {value}）')
        else:
            changes.append(f'移除规则参数「{label}」（{key}，原值 {value}）')
    for key in modified:
        if key in threshold_env_updates:
            continue
        before = _text._clip(old_env[key], 60) or '空'
        after = _text._clip(new_env[key], 60) or '空'
        changes.append(f'调整「{labels.get(key, key)}」：{before} → {after}{_change_word(old_env[key], new_env[key])}')
    old_th = {k: (m, n, t) for k, m, n, t in _threshold_items(old)}
    new_th = {k: (m, n, t) for k, m, n, t in _threshold_items(new)}
    th_added = sorted(set(new_th) - set(old_th))
    if th_added and (not old_th):
        changes.append(f'新增 {len(th_added)} 项规则阈值（旧包未保存规则模型）')
    else:
        for key in th_added:
            model, name, t = new_th[key]
            changes.append(f"新增阈值「{name}」（模型 {model}）：{_text._clip(t.get('expr'), 60) or '未给表达式'}")
    for key in sorted(set(old_th) - set(new_th)):
        removed_capability = True
        model, name, _ = old_th[key]
        changes.append(f'删除阈值「{name}」（模型 {model}）')
    for key in sorted(set(old_th) & set(new_th)):
        model, name, old_t = old_th[key]
        new_t = new_th[key][2]
        diffs = []
        for field, label in (('expr', '表达式'), ('value', '数值'), ('op', '比较符'), ('status', '状态'), ('env', '环境变量')):
            before = str(old_t.get(field) or '').strip()
            after = str(new_t.get(field) or '').strip()
            if before != after:
                word = _change_word(before, after) if field == 'value' else ''
                diffs.append(f'{label}「{_text._clip(before, 50)}」→「{_text._clip(after, 50)}」{word}')
        if diffs:
            changes.append(f'调整阈值「{name}」（模型 {model}）：' + '；'.join(diffs))
    old_fm = {k: (m, n, f) for k, m, n, f in _formula_items(old)}
    new_fm = {k: (m, n, f) for k, m, n, f in _formula_items(new)}
    fm_added = sorted(set(new_fm) - set(old_fm))
    if fm_added and (not old_fm):
        changes.append(f'新增 {len(fm_added)} 项计算公式（旧包未保存规则模型）')
    else:
        for key in fm_added:
            model, name, f = new_fm[key]
            changes.append(f"新增公式「{name}」（模型 {model}）：{_text._clip(f.get('expr'), 60)}")
    for key in sorted(set(old_fm) - set(new_fm)):
        removed_capability = True
        model, name, _ = old_fm[key]
        changes.append(f'删除公式「{name}」（模型 {model}）')
    for key in sorted(set(old_fm) & set(new_fm)):
        model, name, old_f = old_fm[key]
        new_f = new_fm[key][2]
        if str(old_f.get('expr') or '').strip() != str(new_f.get('expr') or '').strip():
            changes.append(f"调整公式「{name}」（模型 {model}）：「{_text._clip(old_f.get('expr'), 50)}」→「{_text._clip(new_f.get('expr'), 50)}」")

    def by_name(items):
        return {str(x.get('name') or ''): x for x in items or [] if isinstance(x, dict)}
    old_tools, new_tools = (by_name(old.get('tools')), by_name(new.get('tools')))
    for name in sorted(set(new_tools) - set(old_tools)):
        changes.append(f'新增工具「{name}」')
    for name in sorted(set(old_tools) - set(new_tools)):
        removed_capability = True
        changes.append(f'删除工具「{name}」')
    for name in sorted(set(old_tools) & set(new_tools)):
        if str(old_tools[name].get('code') or '').strip() != str(new_tools[name].get('code') or '').strip():
            changes.append(f'修改工具「{name}」的实现')
    old_skills = by_name(old.get('skills'))
    new_skills = by_name(new.get('skills'))
    for name in sorted(set(new_skills) - set(old_skills)):
        changes.append(f'新增技能「{name}」')
    for name in sorted(set(old_skills) - set(new_skills)):
        removed_capability = True
        changes.append(f'删除技能「{name}」')
    for name in sorted(set(old_skills) & set(new_skills)):
        a, b = (old_skills[name], new_skills[name])
        if str(a.get('description') or '') != str(b.get('description') or '') or str(a.get('instructions') or '').strip() != str(b.get('instructions') or '').strip():
            changes.append(f'修改技能「{name}」的说明或操作指令')
    return (changes, removed_capability)

def _gate_risk_text(gates: dict) -> str:
    failed = [g for g, r in (gates or {}).items() if (r or {}).get('status') == 'fail']
    skipped = [g for g, r in (gates or {}).items() if (r or {}).get('status') == 'skipped']
    if failed:
        return f"以下门禁未通过：{'、'.join(failed)}"
    if skipped:
        return f"以下门禁被跳过，需要人工复核：{'、'.join(skipped)}"
    return '五道门均已通过'

def build_approval_summary(spec: dict, gaps: list[str], gates: dict, old: dict | None=None, update_of: str='') -> str:
    """生成面向审批人的中文摘要（v0.51.0，不调用模型）。"""
    name = str(spec.get('name') or update_of or '未命名')
    description = _text._clip(spec.get('description'), 120)
    lines: list[str] = []
    removed_capability = False
    if old is not None or update_of:
        changes, removed_capability = _describe_spec_changes(old, spec) if old is not None else ([], False)
        lines.append(f'这是一份对领域包「{name}」的更新草稿。')
        if description:
            lines.append(f'更新后的用途说明：{description}')
        if old is None:
            lines.append('目标包当前不可读取，无法生成逐项差异，请先确认目标包状态。')
        elif changes:
            lines.append('主要变化：')
            lines.extend((f'- {x}' for x in changes[:14]))
            if len(changes) > 14:
                lines.append(f'- 另有 {len(changes) - 14} 项变化未逐条列出')
        else:
            lines.append('未检测到实质内容变化。')
    else:
        lines.append(f'这是一个新建领域包「{name}」。')
        if description:
            lines.append(f'用途：{description}')
        thresholds = _threshold_rows(spec)
        env = spec.get('env') or {}
        if thresholds:
            lines.append('规则阈值：')
            for row in thresholds[:8]:
                m, t = (row['model'], row['threshold'])
                label = str(t.get('name') or '未命名阈值')
                if t.get('status') == 'provided' and t.get('env'):
                    value = env.get(str(t.get('env')), '')
                    lines.append(f"- {label}：由 {t.get('env')} 配置，当前值 {_text._clip(value, 40) or '（空）'}")
                elif t.get('status') == 'legacy':
                    value = env.get(str(t.get('env') or ''), '')
                    lines.append(f"- {label}：既有配置项，当前值 {_text._clip(value, 40) or '（空）'}（迁移未记录判定表达式）")
                elif t.get('status') == 'derived':
                    lines.append(f"- {label}：按表达式 {_text._clip(t.get('expr'), 60)} 计算")
                else:
                    lines.append(f'- {label}：文档未给出，待人工补充')
            if len(thresholds) > 8:
                lines.append(f'- 另有 {len(thresholds) - 8} 项阈值')
        tools = [str(t.get('name')) for t in spec.get('tools') or [] if isinstance(t, dict)]
        skills = [str(s.get('name')) for s in spec.get('skills') or [] if isinstance(s, dict)]
        if tools:
            lines.append('提供工具：' + '、'.join((f'「{n}」' for n in tools)))
        if skills:
            lines.append('提供技能：' + '、'.join((f'「{n}」' for n in skills)))
    lines.append('门禁与风险：')
    lines.append(f'- {_gate_risk_text(gates)}')
    gap_items = _gaps._gap_items_from_texts(gaps)
    blocking_gaps = [g for g in gap_items if g['severity'] == 'blocking']
    advisory_gaps = [g for g in gap_items if g['severity'] != 'blocking']
    if blocking_gaps:
        lines.append(f'- 阻断级缺口 {len(blocking_gaps)} 项，处理前不能落包：' + '；'.join((_text._clip(g['text'], 90) for g in blocking_gaps[:5])))
    if advisory_gaps:
        lines.append(f'- 提示级缺口 {len(advisory_gaps)} 项，需审批人逐项知悉：' + '；'.join((_text._clip(g['text'], 90) for g in advisory_gaps[:5])))
        if len(advisory_gaps) > 5:
            lines.append(f'- 另有 {len(advisory_gaps) - 5} 项提示级缺口未展开')
    if removed_capability:
        lines.append('- 本变更包含删除规则参数或能力，需确认不会影响现有业务。')
    failed = any(((r or {}).get('status') == 'fail' for r in (gates or {}).values()))
    skipped = any(((r or {}).get('status') == 'skipped' for r in (gates or {}).values()))
    if blocking_gaps:
        decision = '不建议直接批准；阻断级缺口处理前不能落包。'
    elif failed:
        decision = '不建议直接批准；请先处理未通过门禁。'
    elif advisory_gaps:
        decision = '建议先确认缺口处理方式，再决定是否批准。'
    elif removed_capability:
        decision = '建议重点核对被删除或移除的内容后批准。'
    elif skipped:
        decision = '有门禁被跳过，建议人工复核后再批准。'
    else:
        decision = '未发现高风险信号，可按常规流程批准。'
    lines.append(f'审批建议：{decision}')
    return '\n'.join(lines)

def _base_spec_for(draft: dict) -> dict | None:
    target = str(draft.get('update_of') or '').strip()
    if not target:
        return None
    try:
        return packs.read_pack_as_spec(target)
    except (ValueError, OSError):
        return None

def _refresh_draft_change(draft: dict, old: dict | None=None) -> None:
    """更新草稿的 diff 与审批摘要；创建草稿只刷新摘要。"""
    spec = draft.get('spec') or {}
    _gaps._ensure_gap_items(draft)
    if draft.get('update_of'):
        if old is None:
            old = _base_spec_for(draft)
        if old is not None:
            draft['diff'] = diff_pack_specs(old, spec)
        else:
            draft['diff'] = ''
        summary_old = old
    else:
        summary_old = None
    draft['approval_summary'] = build_approval_summary(spec, draft.get('gaps') or [], draft.get('gates') or {}, old=summary_old, update_of=str(draft.get('update_of') or ''))
