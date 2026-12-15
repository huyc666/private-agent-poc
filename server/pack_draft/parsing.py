"""源文档与模型输出解析：文档读取、JSON 抽取、调用与用量。"""
import hashlib
import json
import re
import time
from pathlib import Path
from .. import config, usage
from ..state import STATE
from . import text as _text

def _resolve_doc(doc_path: str, username: str='') -> tuple[Path | None, str, str]:
    """按字面 → 本人域 → shared 解析文档，只允许本人域或 shared 的上传。"""
    rel = (doc_path or '').strip().lstrip('/\\')
    if not rel:
        return (None, '', 'doc_path 为空')
    rel_path = Path(rel)
    name = rel_path.name
    candidates = [rel]
    if rel.startswith('uploads/'):
        rest = rel[len('uploads/'):]
        if rest and '/' not in rest.replace('\\', '/'):
            scope = config.user_scope(username) if username else 'shared'
            candidates += [f'uploads/{scope}/{rest}', f'uploads/shared/{rest}']
    elif '/' not in rel.replace('\\', '/'):
        scope = config.user_scope(username) if username else 'shared'
        candidates += [f'uploads/{scope}/{name}', f'uploads/shared/{name}']
    uploads_root = (config.TOOL_WORKSPACE / 'uploads').resolve()
    own_scope = (uploads_root / config.user_scope(username)).resolve() if username else None
    shared_scope = (uploads_root / 'shared').resolve()
    seen: set[str] = set()
    for cand in candidates:
        if cand in seen:
            continue
        seen.add(cand)
        target = (config.TOOL_WORKSPACE / cand).resolve()
        try:
            if not target.is_relative_to(config.TOOL_WORKSPACE):
                continue
            if target.is_relative_to(uploads_root):
                allowed = target.is_relative_to(shared_scope) or (own_scope is not None and target.is_relative_to(own_scope))
                if not allowed:
                    continue
        except (ValueError, OSError):
            continue
        if target.is_file():
            return (target, cand, '')
    return (None, '', f'文档不存在: {rel}')

def _draft_doc_norm(draft: dict) -> tuple[str, str]:
    """取草稿源文档的规范化文本；新草稿存快照，旧草稿尝试重读源文件。"""
    src = draft.get('source') or {}
    snapshot = str(src.get('doc_norm') or '')
    if snapshot:
        return (snapshot, '')
    rel = str(src.get('path') or '').strip()
    if not rel or rel.startswith('（'):
        return ('', '草稿缺少源文档快照，G2 无法复检；请重新生成草稿')
    doc_file, _, err = _resolve_doc(rel, str(draft.get('created_by') or ''))
    if doc_file is None:
        return ('', f'源文档不可读（{err}），G2 无法复检')
    try:
        raw = doc_file.read_bytes()
    except OSError:
        return ('', '源文档不可读，G2 无法复检')
    expected = str(src.get('sha256') or '')
    if expected and hashlib.sha256(raw).hexdigest() != expected:
        return ('', '源文档内容已变化，G2 无法复检；请重新生成草稿')
    return (_text._norm_ws(raw.decode('utf-8', errors='replace')), '')

def _strip_json_block(output: str) -> str:
    m = re.search('```(?:json)?\\s*(.*?)```', output or '', re.S)
    body = m.group(1) if m else output or ''
    return body.strip()

def _json_candidates(output: str) -> list[str]:
    """收集候选 JSON 文本：所有代码块、全文、首个 { 到末个 }。"""
    text = output or ''
    bodies = [m.group(1) for m in re.finditer('```(?:json)?\\s*(.*?)```', text, re.S)]
    bodies.append(text)
    start, end = (text.find('{'), text.rfind('}'))
    if 0 <= start < end:
        bodies.append(text[start:end + 1])
    seen: set[str] = set()
    out: list[str] = []
    for body in bodies:
        body = body.strip()
        if body and body not in seen:
            seen.add(body)
            out.append(body)
    return out

def _parse_spec_output(output: str) -> tuple[dict | None, str]:
    """依次尝试多个候选片段；返回 (spec, 最后错误)。"""
    last_err = '未找到 JSON 对象'
    for body in _json_candidates(output):
        try:
            spec = json.loads(body)
        except (json.JSONDecodeError, ValueError) as e:
            last_err = f'{type(e).__name__}'
            continue
        if isinstance(spec, dict):
            return (spec, '')
        last_err = '输出不是 JSON 对象'
    return (None, last_err)

def _metric_int(value) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError, OverflowError):
        return 0

def _usage_from_response(resp) -> dict:
    """从 LangChain 响应提取 token 与模型名；不同供应商字段不统一。"""
    usage_meta = getattr(resp, 'usage_metadata', None)
    usage = usage_meta if isinstance(usage_meta, dict) else {}
    response_meta = getattr(resp, 'response_metadata', None)
    response_meta = response_meta if isinstance(response_meta, dict) else {}
    if not usage:
        for key in ('token_usage', 'usage'):
            candidate = response_meta.get(key)
            if isinstance(candidate, dict):
                usage = candidate
                break
    input_tokens = _metric_int(usage.get('input_tokens', usage.get('prompt_tokens')))
    output_tokens = _metric_int(usage.get('output_tokens', usage.get('completion_tokens')))
    total_tokens = _metric_int(usage.get('total_tokens'))
    if not total_tokens:
        total_tokens = input_tokens + output_tokens
    model = str(response_meta.get('model_name') or response_meta.get('model') or '')
    return {'input_tokens': input_tokens, 'output_tokens': output_tokens, 'total_tokens': total_tokens, 'model': model}

async def _invoke_llm(messages: list, metrics: dict | None=None) -> str:
    llm = STATE.llm
    if llm is None:
        raise RuntimeError('mock')
    started = time.perf_counter()
    resp = await llm.ainvoke(messages, config={'tags': ['pack_draft']})
    elapsed_ms = int((time.perf_counter() - started) * 1000)
    content = getattr(resp, 'content', resp)
    if metrics is not None:
        usage_info = _usage_from_response(resp)
        metrics['calls'] += 1
        metrics['llm_ms'] += elapsed_ms
        metrics['input_tokens'] += usage_info['input_tokens']
        metrics['output_tokens'] += usage_info['output_tokens']
        metrics['total_tokens'] += usage_info['total_tokens']
        if usage_info['model']:
            metrics['model'] = usage_info['model']
        metrics['attempts'].append({'elapsed_ms': elapsed_ms, 'input_tokens': usage_info['input_tokens'], 'output_tokens': usage_info['output_tokens'], 'total_tokens': usage_info['total_tokens']})
    return content if isinstance(content, str) else str(content or '')
