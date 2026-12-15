"""缺口项与确认状态：分类、阻断判定、人工确认记录。"""
import hashlib
import re
import time
from . import store as _store
_GAP_SEVERITY_LABEL = {'blocking': '阻断', 'advisory': '提示'}
_GAP_KIND_LABEL = {'rules_lost': '规则模型丢失', 'g3_syntax': '工具代码语法错误', 'g2_traceability': '溯源未通过', 'source_quote': '原文依据未命中', 'deferred_standard': '未量化标准', 'percent_standard': '百分比标准', 'missing_threshold': '阈值缺失', 'other': '其他'}

def _classify_gap(text: str) -> tuple[str, str, str]:
    """把历史纯文本缺口归类为 (kind, severity, source)。

    v0.58.0 起缺口需要区分阻断/提示两级；旧草稿只有字符串，因此按措辞
    推断。技术性错误（语法、规则模型丢失、溯源失败）阻断落包，业务性
    缺失（阈值/原文/未量化标准）作为提示项，由审批人逐项知悉。
    """
    s = str(text or '')
    if '未保留既有规则模型' in s:
        return ('rules_lost', 'blocking', 'rules')
    if '工具代码语法错误' in s:
        return ('g3_syntax', 'blocking', 'G3')
    if 'G2 溯源' in s:
        return ('g2_traceability', 'blocking', 'G2')
    if 'source_quote' in s:
        return ('source_quote', 'advisory', 'postprocess')
    if '文档存在未量化标准' in s:
        return ('deferred_standard', 'advisory', 'postprocess')
    if '文档含百分比标准' in s:
        return ('percent_standard', 'advisory', 'postprocess')
    if '文档未给出' in s or '缺 expr/op' in s or '缺少具体数值' in s or ('legacy 缺 env' in s):
        return ('missing_threshold', 'advisory', 'postprocess')
    if '布尔常量' in s:
        return ('missing_threshold', 'advisory', 'postprocess')
    return ('other', 'advisory', '')

def _make_gap_item(text: str) -> dict:
    """文本缺口 → 结构化缺口项。

    `id` 只是「同一缺口重复加载后保持稳定」的标识（用于勾选与审批记录），
    不是安全指纹：v0.73 起由 sha1 改为 sha256 截断，仅取前 10 个十六进制
    字符以维持既有 `gap-xxxxxxxxxx` 格式。
    """
    text = str(text or '').strip()
    kind, severity, source = _classify_gap(text)
    digest = hashlib.sha256(f'{kind}|{text}'.encode('utf-8')).hexdigest()[:10]
    return {'id': f'gap-{digest}', 'text': text, 'kind': kind, 'severity': severity, 'source': source, 'label': _GAP_KIND_LABEL.get(kind, '其他')}

def _gap_kind_label(item: dict) -> str:
    """缺口类型的用户可见名称；内部 kind 保持英文，界面只显示中文。"""
    kind = str((item or {}).get('kind') or '')
    return _GAP_KIND_LABEL.get(kind, '其他')

def _gap_items_from_texts(gaps) -> list[dict]:
    """文本缺口 → 去重后的结构化缺口项（保持首次出现顺序）。"""
    items: list[dict] = []
    seen: set[str] = set()
    for raw in gaps or []:
        if isinstance(raw, dict):
            text = str(raw.get('text') or '').strip()
        else:
            text = str(raw or '').strip()
        if not text or text in seen:
            continue
        seen.add(text)
        items.append(_make_gap_item(text))
    return items

def _ensure_gap_items(draft: dict, persist: bool=False) -> list[dict]:
    """确保草稿同时带 gaps（字符串）与 gap_items（结构化）。

    旧草稿只在磁盘上有 gaps 字符串，读取时即时补 gap_items，不强制回写；
    生成/编辑/确认时再落盘。返回最新的 gap_items。
    """
    items = _gap_items_from_texts(draft.get('gaps') or [])
    draft['gaps'] = [item['text'] for item in items]
    draft['gap_items'] = items
    if persist:
        _store._save_draft(draft)
    return items

def _gate_blockers(gates: dict) -> list[str]:
    """门禁 fail 属于阻断项；skipped 只提示，不阻断。"""
    out: list[str] = []
    for key, result in (gates or {}).items():
        if not isinstance(result, dict) or result.get('status') != 'fail':
            continue
        issues = '；'.join((str(x)[:240] for x in (result.get('issues') or [])[:3]))
        out.append(f'{key} 未通过' + (f'：{issues}' if issues else ''))
    return out

def _ack_ids(value) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, str):
        raw = re.split('[\\s,，;；]+', value)
    elif isinstance(value, (list, tuple, set)):
        raw = [str(x) for x in value]
    else:
        raw = [str(value)]
    return {x.strip() for x in raw if x.strip()}

def confirmation_state(draft: dict) -> dict:
    """计算确认落包前置条件：阻断项、提示项、未确认项。"""
    items = _ensure_gap_items(draft)
    blocking_gaps = [i for i in items if i['severity'] == 'blocking']
    advisory_gaps = [i for i in items if i['severity'] != 'blocking']
    blockers = _gate_blockers(draft.get('gates') or {})
    blockers.extend((f"阻断级缺口：{i['text']}" for i in blocking_gaps))
    blockers = list(dict.fromkeys(blockers))
    ack = draft.get('gap_ack') if isinstance(draft.get('gap_ack'), dict) else {}
    acked = _ack_ids(ack.get('ids'))
    unacked = [i for i in advisory_gaps if i['id'] not in acked]
    return {'gap_items': items, 'blocking_gaps': blocking_gaps, 'advisory_gaps': advisory_gaps, 'blockers': blockers, 'acknowledged_ids': sorted(acked), 'unacknowledged_gaps': unacked, 'requires_ack': bool(advisory_gaps), 'can_confirm': not blockers and (not unacked)}

def _confirmation_error(state: dict, acknowledged, reason: str) -> str:
    if state['blockers']:
        return '确认失败：存在阻断项，不能落包。\n' + '\n'.join((f'- {x}' for x in state['blockers'][:8]))
    acked = _ack_ids(acknowledged)
    unacked = [i for i in state['advisory_gaps'] if i['id'] not in acked]
    if unacked:
        lines = [f"- {i['id']} {i['text']}" for i in unacked[:8]]
        return f'确认失败：还有 {len(unacked)} 项提示级缺口未确认，请逐项勾选已知悉。\n' + '\n'.join(lines)
    if state['advisory_gaps']:
        text = str(reason or '').strip()
        if len(text) < 2:
            return '确认失败：确认提示级缺口时必须填写理由（至少 2 个字）'
        if len(text) > 500:
            return '确认失败：确认理由不能超过 500 字'
    return ''

def _store_gap_ack(draft: dict, acknowledged, reason: str, username: str) -> None:
    state = confirmation_state(draft)
    if not state['advisory_gaps']:
        draft.pop('gap_ack', None)
        return
    acked = _ack_ids(acknowledged) & {i['id'] for i in state['advisory_gaps']}
    draft['gap_ack'] = {'ids': sorted(acked), 'reason': str(reason or '').strip(), 'by': username or 'anonymous', 'ts': time.time()}

def _rule_stats(spec: dict) -> tuple[int, int]:
    """返回 (模型数, 阈值数)，忽略非字典条目。"""
    models = [m for m in spec.get('models') or [] if isinstance(m, dict)]
    return (len(models), sum((len(m.get('thresholds') or []) for m in models)))

def _has_legacy_thresholds(spec: dict) -> bool:
    return any((isinstance(t, dict) and t.get('status') == 'legacy' for m in spec.get('models') or [] if isinstance(m, dict) for t in m.get('thresholds') or []))

def _gate_line(gates: dict) -> str:
    marks = {'pass': '✓', 'fail': '✗', 'skipped': '-'}
    return '、'.join((f"{g}({marks.get((r or {}).get('status'), '?')})" for g, r in gates.items()))
