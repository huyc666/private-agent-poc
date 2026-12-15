"""预览 / 确认 / 放弃。"""
import time
from .. import approval, audit, packs, usage
from . import diff as _diff, gaps as _gaps, parsing as _parsing, store as _store, text as _text

def preview_text(draft: dict) -> str:
    spec = draft.get('spec') or {}
    gates = draft.get('gates') or {}
    lines = [f"## 包草稿预览「{draft.get('name')}」", f"- draft_id: {draft.get('draft_id')}", f"- 描述: {draft.get('description')}", f"- 来源: {draft.get('source', {}).get('path')} （{draft.get('source', {}).get('chars')} 字符，sha256 {str(draft.get('source', {}).get('sha256'))[:16]}…）", f"- 状态: {draft.get('status')}"]
    metrics = draft.get('metrics') or {}
    if metrics.get('calls'):
        lines.append(f"- 生成指标: 模型调用 {metrics.get('calls')} 次 / 耗时 {_parsing._metric_int(metrics.get('elapsed_ms')) / 1000:.1f}s / LLM {_parsing._metric_int(metrics.get('llm_ms')) / 1000:.1f}s / tokens {_parsing._metric_int(metrics.get('total_tokens'))}（入 {_parsing._metric_int(metrics.get('input_tokens'))} / 出 {_parsing._metric_int(metrics.get('output_tokens'))}）")
    if draft.get('update_of'):
        lines.append(f"- 更新目标: packs/{draft.get('update_of')}")
    summary = str(draft.get('approval_summary') or '').strip()
    if not summary:
        summary = _diff.build_approval_summary(spec, draft.get('gaps') or [], gates, old=_diff._base_spec_for(draft) if draft.get('update_of') else None, update_of=str(draft.get('update_of') or ''))
    if summary:
        lines.append('\n### 审批摘要\n' + summary)
    models = spec.get('models') or []
    env = spec.get('env') or {}
    lines.append(f"- 模型 {len(models)} / 阈值键 {len(env)} / 工具 {len(spec.get('tools') or [])} / 技能 {len(spec.get('skills') or [])}")
    lines.append('\n### 阈值表')
    lines.append('| 模型 | 参数 | 数值 | 环境变量 | 表达式 | 状态 |')
    lines.append('|---|---|---|---|---|---|')
    status_label = {'provided': '已提供', 'derived': '推导', 'missing': '缺失', 'legacy': '既有'}
    for m in models:
        if not isinstance(m, dict):
            continue
        for t in m.get('thresholds') or []:
            if isinstance(t, dict):
                lines.append(f"| {m.get('id')} | {t.get('name')} | {t.get('value') or '—'} | {t.get('env') or '—'} | `{str(t.get('expr') or '')[:40]}` | {status_label.get(t.get('status'), t.get('status'))} |")
    tools = spec.get('tools') or []
    if tools:
        lines.append('\n### 工具')
        for t in tools:
            code = str(t.get('code') or '')
            lines.append(f"- `{t.get('name')}`（{len(code)} 字符）")
    skills_ = spec.get('skills') or []
    if skills_:
        lines.append('\n### 技能')
        for s in skills_:
            lines.append(f"- `{s.get('name')}`：{s.get('description')}")
    prompt = str(spec.get('prompt') or '').strip()
    if prompt:
        lines.append(f'\n### 提示词摘要\n{prompt[:300]}')
    if draft.get('diff'):
        lines.append('\n' + str(draft.get('diff')))
    gap_items = _gaps._gap_items_from_texts(draft.get('gaps') or [])
    if gap_items:
        lines.append('\n### 缺口（阻断项必须先处理，提示项需审批人知悉）')
        for item in gap_items:
            lines.append(f"- [{_gaps._GAP_SEVERITY_LABEL.get(item['severity'], item['severity'])} · {_gaps._gap_kind_label(item)}] {item['id']} {item['text']}")
    state = _gaps.confirmation_state(draft)
    lines.append('\n### 确认条件')
    if state['blockers']:
        lines.append('- 当前不可落包：')
        lines.extend((f'  - {x}' for x in state['blockers'][:8]))
    elif state['unacknowledged_gaps']:
        lines.append(f"- 还有 {len(state['unacknowledged_gaps'])} 项提示级缺口未确认；确认时需逐项知悉并填写理由。")
    elif state['advisory_gaps']:
        lines.append('- 提示级缺口均已确认，可进入审批。')
    else:
        lines.append('- 无缺口，可直接进入审批。')
    lines.append('\n### 五道门')
    status_label = {'pass': '通过', 'fail': '未通过', 'skipped': '跳过'}
    for g, r in gates.items():
        mark = {'pass': '✓', 'fail': '✗', 'skipped': '−'}.get(r.get('status'), '?')
        lines.append(f"- {g} {mark} {status_label.get(r.get('status'), r.get('status'))}" + (f"：{'；'.join(r.get('issues') or [])[:200]}" if r.get('issues') else ''))
    return '\n'.join(lines)

def preview_pack_draft(draft_id: str) -> str:
    draft = _store._load_draft(draft_id)
    if draft is None:
        return f'草稿 {draft_id} 不存在'
    identity = usage.current_identity.get()
    username = getattr(identity, 'username', '') or 'anonymous'
    role = getattr(identity, 'role', '') or ''
    if draft.get('created_by') != username and role not in ('admin', 'approver'):
        return '无权查看：仅创建人或审批角色可见'
    return preview_text(draft)

def confirm_pack_draft(draft_id: str, acknowledged_gaps='', reason: str='') -> str:
    """确认落包：仅创建人可发起；先校验缺口，再走审批后原子落盘。

    acknowledged_gaps 为审批人/创建人已逐项知悉的提示级缺口 ID，逗号分隔
    或列表；存在提示级缺口时，reason 必填。阻断级缺口或门禁 fail 直接拒绝。
    """
    draft = _store._load_draft(draft_id)
    if draft is None:
        return f'草稿 {draft_id} 不存在'
    identity = usage.current_identity.get()
    username = getattr(identity, 'username', '') or 'anonymous'
    if draft.get('created_by') != username:
        return '无权操作：仅创建人可确认落包'
    if draft.get('status') != 'pending':
        return f"草稿状态为 {draft.get('status')}，不可确认"
    state = _gaps.confirmation_state(draft)
    err = _gaps._confirmation_error(state, acknowledged_gaps, reason)
    if err:
        return err
    spec = dict(draft.get('spec') or {})
    spec['draft_id'] = draft_id
    overwrite = bool(draft.get('update_of'))
    tool = 'update_pack' if overwrite else 'create_pack'
    action = '更新落包' if overwrite else '落包'
    summary = str(draft.get('approval_summary') or '').strip()
    if not summary:
        summary = _diff.build_approval_summary(spec, draft.get('gaps') or [], draft.get('gates') or {}, old=_diff._base_spec_for(draft) if overwrite else None, update_of=str(draft.get('update_of') or ''))

    def _do():
        _gaps._store_gap_ack(draft, acknowledged_gaps, reason, username)
        msg = packs.write_pack_from_spec(spec, overwrite=overwrite)
        if '已落包' in msg or '已更新' in msg:
            draft['status'] = 'confirmed'
            draft['confirmed_ts'] = time.time()
            draft['confirmed_by'] = username
            _store._drop_source_snapshot(draft)
            _store._save_draft(draft)
        return msg
    return approval.require_approval(tool, {'name': spec.get('name'), 'draft_id': draft_id, 'summary': _text._clip(summary, 700), 'acknowledged_gaps': sorted(_gaps._ack_ids(acknowledged_gaps) & {i['id'] for i in state['advisory_gaps']}), 'gap_reason': str(reason or '').strip()[:500]}, action, _do)

def discard_pack_draft(draft_id: str) -> str:
    draft = _store._load_draft(draft_id)
    if draft is None:
        return f'草稿 {draft_id} 不存在'
    identity = usage.current_identity.get()
    username = getattr(identity, 'username', '') or 'anonymous'
    if draft.get('created_by') != username:
        return '无权操作：仅创建人可丢弃'
    if draft.get('status') == 'discarded':
        return '草稿已是放弃状态'
    if draft.get('status') == 'confirmed':
        return '草稿已落包，不可丢弃（如需移除请走删除领域包流程）'
    draft['status'] = 'discarded'
    draft['discarded_ts'] = time.time()
    _store._drop_source_snapshot(draft)
    _store._save_draft(draft)
    audit.log(username, getattr(identity, 'role', '') or '', '放弃包草稿', draft_id, f"name={draft.get('name')}")
    return f"草稿 {draft_id}（{draft.get('name')}）已放弃"

def _env_consistency_issues(spec: dict) -> list[str]:
    """手工编辑后的三态/env 交叉校验（不重放文档，G2 另行处理）。"""
    issues = []
    env = spec.get('env') if isinstance(spec.get('env'), dict) else {}
    for m in spec.get('models') or []:
        if not isinstance(m, dict):
            continue
        for t in m.get('thresholds') or []:
            if not isinstance(t, dict):
                continue
            name = f"{m.get('id')}.{t.get('name')}"
            status = t.get('status')
            key = t.get('env')
            if status in ('provided', 'legacy'):
                if not key:
                    issues.append(f'{name}: {status} 缺 env')
                elif str(key) not in env:
                    issues.append(f'{name}: env `{key}` 未登记在 spec.env')
            elif key:
                issues.append(f'{name}: {status} 阈值不应带 env（须为 null）')
    return issues
