"""控制台通道：草稿列表、详情与确认。"""
import time
from .. import audit, auth, packs
from . import diff as _diff, gaps as _gaps, review as _review, store as _store, text as _text

def confirm_pack_draft_console(draft_id: str, identity, acknowledged_gaps=None, reason: str='') -> dict:
    """控制台确认落包（v0.48.0 阶段4）：审批人/管理员代批通道。

    对话路径走 approval.require_approval 中断审批；控制台不在图上下文，
    无法中断恢复，故采用「审批人/管理员 + 非创建人本人」双条件作为人工审批
    （禁自审自批，与 /api/approve 决议口径一致），全程审计。开放模式
    （auth 未启用，本机开发）视为管理员直接放行。v0.58.0 起确认前校验
    缺口：阻断项直接拒绝，提示项须逐项知悉并填写理由。
    """
    draft = _store._load_draft(draft_id)
    if draft is None:
        return {'status': 404, 'error': 'draft_not_found'}
    if draft.get('status') != 'pending':
        return {'status': 409, 'error': f"草稿状态为 {draft.get('status')}，不可确认"}
    username = getattr(identity, 'username', '') or ''
    role = getattr(identity, 'role', '') or ''
    if auth.enabled():
        if role not in ('admin', 'approver'):
            return {'status': 403, 'error': '落包须由审批人/管理员确认（对话内走审批卡片）'}
        if draft.get('created_by') == username:
            return {'status': 403, 'error': '禁止自审自批：创建人请在对话中发起确认，由他人批准'}
    state = _gaps.confirmation_state(draft)
    if state['blockers']:
        return {'status': 409, 'error': '存在阻断项，不能落包', 'blocking': state['blockers'], 'gap_items': state['gap_items']}
    acked = _gaps._ack_ids(acknowledged_gaps)
    unacked = [i for i in state['advisory_gaps'] if i['id'] not in acked]
    if unacked:
        return {'status': 409, 'error': f'还有 {len(unacked)} 项提示级缺口未确认', 'unacknowledged': unacked, 'gap_items': state['gap_items']}
    if state['advisory_gaps']:
        text = str(reason or '').strip()
        if len(text) < 2:
            return {'status': 400, 'error': '确认提示级缺口时必须填写理由（至少 2 个字）', 'gap_items': state['gap_items']}
        if len(text) > 500:
            return {'status': 400, 'error': '确认理由不能超过 500 字', 'gap_items': state['gap_items']}
    spec = dict(draft.get('spec') or {})
    spec['draft_id'] = draft_id
    overwrite = bool(draft.get('update_of'))
    msg = packs.write_pack_from_spec(spec, overwrite=overwrite)
    if '已落包' not in msg and '已更新' not in msg:
        return {'status': 400, 'error': msg}
    _gaps._store_gap_ack(draft, acknowledged_gaps, reason, username)
    draft['status'] = 'confirmed'
    draft['confirmed_ts'] = time.time()
    draft['confirmed_by'] = username or 'anonymous'
    draft['confirmed_via'] = 'console'
    _store._drop_source_snapshot(draft)
    _store._save_draft(draft)
    audit.log(username or 'anonymous', role, '控制台审批更新落包' if overwrite else '控制台审批落包', draft_id, f"name={draft.get('name')} by={draft.get('created_by')} ack_gaps={len(_gaps._ack_ids(acknowledged_gaps))} reason={_text._clip(reason, 120)}")
    return {'status': 200, 'message': msg, 'gap_ack': draft.get('gap_ack')}

def draft_detail(draft_id: str, identity) -> dict:
    """控制台详情：创建人本人或审批角色可见；字段白名单 + Markdown 预览文本。"""
    draft = _store._load_draft(draft_id)
    if draft is None:
        return {'status': 404, 'error': 'draft_not_found'}
    username = getattr(identity, 'username', '') or ''
    role = getattr(identity, 'role', '') or ''
    is_owner = draft.get('created_by') == username
    is_approver = role in ('admin', 'approver')
    if auth.enabled() and (not (is_owner or is_approver)):
        return {'status': 404, 'error': 'draft_not_found'}
    src = draft.get('source') or {}
    state = _gaps.confirmation_state(draft)
    payload = {k: draft.get(k) for k in ('draft_id', 'name', 'description', 'status', 'created_ts', 'created_by', 'gaps', 'gap_items', 'gates', 'confirmed_by', 'confirmed_ts', 'confirmed_via', 'update_of', 'diff', 'approval_summary', 'edited_ts', 'edited_by', 'metrics', 'gap_ack')}
    payload['source'] = {k: src.get(k) for k in ('path', 'sha256', 'chars')}
    payload['spec'] = draft.get('spec') or {}
    if not str(payload.get('approval_summary') or '').strip():
        payload['approval_summary'] = _diff.build_approval_summary(payload['spec'], draft.get('gaps') or [], draft.get('gates') or {}, old=_diff._base_spec_for(draft) if draft.get('update_of') else None, update_of=str(draft.get('update_of') or ''))
    payload['preview'] = _review.preview_text(draft)
    payload['can_edit'] = bool(draft.get('status') == 'pending' and (not auth.enabled() or is_owner))
    payload['can_confirm'] = bool(draft.get('status') == 'pending' and (not auth.enabled() or (is_approver and (not is_owner))))
    payload['gap_items'] = state['gap_items']
    payload['blocking_gaps'] = state['blocking_gaps']
    payload['advisory_gaps'] = state['advisory_gaps']
    payload['unacknowledged_gaps'] = state['unacknowledged_gaps']
    payload['confirm_blockers'] = state['blockers']
    payload['requires_gap_ack'] = state['requires_ack']
    payload['can_confirm_now'] = bool(payload['can_confirm'] and state['can_confirm'])
    payload['can_discard'] = bool(draft.get('status') == 'pending' and (not auth.enabled() or is_owner))
    return {'status': 200, 'draft': payload}

def list_drafts_for(identity) -> list[dict]:
    """控制台清单：user 仅本人草稿；approver/admin 与开放模式看全部。"""
    username = getattr(identity, 'username', '') or ''
    role = getattr(identity, 'role', '') or ''
    all_drafts = _store.list_drafts()
    if not auth.enabled() or role in ('admin', 'approver'):
        return all_drafts
    return [d for d in all_drafts if d.get('created_by') == username]

def list_pack_drafts() -> str:
    drafts = _store.list_drafts()
    if not drafts:
        return '当前没有包草稿'
    lines = ['包草稿列表：']
    for d in drafts:
        items = _gaps._gap_items_from_texts(d.get('gaps') or [])
        blocking = sum((1 for x in items if x['severity'] == 'blocking'))
        lines.append(f"- {d['draft_id']}「{d.get('name')}」[{d.get('status')}] by {d.get('created_by')}" + (f" [更新 {d.get('update_of')}]" if d.get('update_of') else '') + (f' gaps={len(items)}' if items else '') + (f' blocking={blocking}' if blocking else ''))
    return '\n'.join(lines)
