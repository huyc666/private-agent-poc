"""spec 后处理：公式/布尔表达式规整、阈值回填、导入修复。"""
import ast
import re
from .. import packs
from . import text as _text
_BOOL_CONST_RE = re.compile('(?<![A-Za-z0-9_])(?:True|False|true|false)(?![A-Za-z0-9_])')
_PERCENT_RE = re.compile('(?<![\\d.])(\\d+(?:\\.\\d+)?)\\s*%')

def _strip_boolean_exprs(spec: dict) -> tuple[list[str], set[int]]:
    """布尔常量不能进公式：清空 expr 并降级 missing，返回 gap 与被降级对象。"""
    gaps: list[str] = []
    stripped: set[int] = set()
    for m in spec.get('models') or []:
        if not isinstance(m, dict):
            continue
        removed = 0
        for key in ('thresholds', 'formulas'):
            for item in m.get(key) or []:
                if not isinstance(item, dict):
                    continue
                expr = str(item.get('expr') or '')
                if not expr or not _BOOL_CONST_RE.search(expr):
                    continue
                item['expr'] = None
                if key == 'thresholds':
                    item['env'] = None
                    item['op'] = None
                item['status'] = 'missing'
                stripped.add(id(item))
                removed += 1
        if removed:
            gaps.append(f"{m.get('id') or '模型'}: {removed} 条表达式含布尔常量，已降级 missing（布尔判断应移入工具代码或阈值比较式）")
    return (gaps, stripped)

def _threshold_number(value) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(str(value).strip().replace(',', ''))
    except (TypeError, ValueError):
        return None

def _num_close(a: float, b: float) -> bool:
    return abs(a - b) <= max(1e-09, abs(b) * 1e-06)

def _sentence_quote(text: str, start: int, end: int) -> str:
    """取百分比所在整句（。；分隔），保证 source_quote 逐字摘自文档。"""
    left = 0
    right = len(text)
    for mark in ('。', '；', ';'):
        idx = text.rfind(mark, 0, start)
        if idx >= 0:
            left = max(left, idx + 1)
        idx = text.find(mark, end)
        if idx >= 0:
            right = min(right, idx)
    return text[left:right].strip(' \t\r\n:：')

def _threshold_covered(models: list[dict], pct: float, token: str) -> bool:
    frac = pct / 100.0
    for m in models:
        for t in m.get('thresholds') or []:
            if not isinstance(t, dict):
                continue
            number = _threshold_number(t.get('value'))
            if number is None:
                continue
            quote = _text._norm_ws(str(t.get('source_quote') or ''))
            if token in quote and (_num_close(number, pct) or _num_close(number, frac)):
                return True
    return False

def _pct_env_key(token: str, used: set[str]) -> str:
    base = 'PCT_' + re.sub('[^0-9A-Za-z]+', '_', token).strip('_').upper()
    key = base
    suffix = 2
    while key in used:
        key = f'{base}_{suffix}'
        suffix += 1
    return key

def _backfill_percent_thresholds(spec: dict, doc_norm: str, provided_envs: dict[str, str], base_env: dict, spec_env: dict) -> list[str]:
    """文档中的百分比标准若只出现在工具代码里，回灌到 models.thresholds。"""
    gaps: list[str] = []
    models = [m for m in spec.get('models') or [] if isinstance(m, dict)]
    if not doc_norm:
        return gaps
    if not models:
        if _PERCENT_RE.search(doc_norm):
            gaps.append('文档含百分比标准，但草稿没有规则模型可承载')
        return gaps
    seen: set[str] = set()
    for match in _PERCENT_RE.finditer(doc_norm):
        token = f'{match.group(1)}%'
        if token in seen:
            continue
        seen.add(token)
        pct = float(match.group(1))
        if _threshold_covered(models, pct, token):
            continue
        quote = _sentence_quote(doc_norm, match.start(), match.end())
        if not quote:
            quote = token
        frac = pct / 100.0
        number = packs._threshold_number(frac)
        target = None
        for m in models:
            blob = ' '.join((str(f.get('expr') or '') for f in m.get('formulas') or [] if isinstance(f, dict)))
            if token in blob or (number and str(number) in blob):
                target = m
                break
        target = target or models[0]
        used = set(provided_envs) | set(base_env) | set(spec_env)
        env_key = _pct_env_key(token, used)
        provided_envs[env_key] = str(number)
        target.setdefault('thresholds', []).append({'name': f'费率标准{token}', 'env': env_key, 'value': number, 'expr': number, 'op': '==', 'status': 'provided', 'source_quote': quote})
    return gaps

def _ensure_import(code: str, module: str) -> str:
    """代码使用 module.* 但未导入时补一行 import；只用于标准库白名单。"""
    if not code.strip():
        return code
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return code
    imported: set[str] = set()
    used = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update((alias.name.split('.')[0] for alias in node.names))
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or '').split('.')[0])
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and (node.value.id == module):
            used = True
    if not used or module in imported:
        return code
    insert_at = 0
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            insert_at = node.end_lineno or insert_at
        elif isinstance(node, ast.ImportFrom) and node.module == '__future__':
            insert_at = node.end_lineno or insert_at
        else:
            break
    lines = code.split('\n')
    lines.insert(insert_at, f'import {module}')
    return '\n'.join(lines)

def _ensure_tool_imports(spec: dict) -> None:
    for tool in spec.get('tools') or []:
        if isinstance(tool, dict):
            tool['code'] = _ensure_import(str(tool.get('code') or ''), 'os')
_DEFERRED_STANDARD_RE = re.compile('自行(?:确定|制定|规定)|不作统一规定|另行(?:规定|确定|制定)|由[^。；;！？!?\\n]{0,24}(?:确定|制定|规定)')

def _tool_syntax_issues(spec: dict) -> list[str]:
    """只收集 SyntaxError，供 G3 语法修复回灌；导入白名单问题不在此列。"""
    issues = []
    for tool in spec.get('tools') or []:
        if not isinstance(tool, dict):
            continue
        code = str(tool.get('code') or '')
        try:
            ast.parse(code)
        except SyntaxError as e:
            issues.append(f"{tool.get('name')}: SyntaxError: {e.msg} (line {e.lineno})")
    return issues

def _deferred_standard_gaps(spec: dict, doc_norm: str) -> list[str]:
    """文档声明「自行确定/另行规定」的标准，若草稿未建阈值则补 gap。"""
    gaps: list[str] = []
    if not doc_norm:
        return gaps
    quotes = []
    for model in spec.get('models') or []:
        if not isinstance(model, dict):
            continue
        for threshold in model.get('thresholds') or []:
            if not isinstance(threshold, dict):
                continue
            if threshold.get('status') not in ('missing', 'legacy'):
                continue
            quote = _text._norm_ws(str(threshold.get('source_quote') or ''))
            if quote:
                quotes.append(quote)
    for sentence in re.split('(?<=[。；;！？!?])', doc_norm):
        if not sentence or not _DEFERRED_STANDARD_RE.search(sentence):
            continue
        if any((q in sentence or sentence in q for q in quotes)):
            continue
        gaps.append('文档存在未量化标准（需人工补充）：' + sentence[:160])
    return gaps

def _postprocess_spec(spec: dict, doc_norm: str, base_spec: dict | None=None, backfill_percent: bool=True) -> tuple[dict, list[str]]:
    """阈值三态硬规则后处理（spec §2.4）。返回 (spec, gaps)。"""
    gaps: list[str] = []
    provided_envs: dict[str, str] = {}
    legacy_envs: dict[str, str] = {}
    base_env = (base_spec or {}).get('env') or {}
    spec_env = spec.get('env') if isinstance(spec.get('env'), dict) else {}
    models = spec.get('models') or []
    if isinstance(models, dict):
        models = [models]
        spec['models'] = models
    _text._normalize_spec_math(spec)
    bool_gaps, bool_stripped = _strip_boolean_exprs(spec)
    gaps.extend(bool_gaps)
    models = spec.get('models') or []
    for m in models:
        if not isinstance(m, dict):
            continue
        for t in m.get('thresholds') or []:
            if not isinstance(t, dict):
                continue
            status = t.get('status')
            if status == 'legacy':
                key = str(t.get('env') or '').strip()
                raw = spec_env.get(key)
                if raw is None or not str(raw).strip():
                    raw = base_env.get(key)
                number = packs._threshold_number(t.get('value')) or packs._threshold_number(raw)
                if not key or (key not in spec_env and key not in base_env):
                    t['status'] = 'missing'
                    t['env'] = None
                    gaps.append(f"{m.get('id')}.{t.get('name')}: legacy 缺 env，降级为 missing")
                else:
                    t['expr'] = None
                    t['op'] = None
                    if number is not None:
                        t['value'] = number
                    legacy_envs[key] = str(raw or number or '')
            elif status == 'provided':
                env_key = str(t.get('env') or '').strip()
                quote = str(t.get('source_quote') or '')
                if not t.get('expr') or not t.get('op'):
                    t['status'] = 'missing'
                    t['env'] = None
                    gaps.append(f"{m.get('id')}.{t.get('name')}: provided 缺 expr/op，降级为 missing")
                elif _text._norm_ws(quote) not in doc_norm:
                    t['status'] = 'missing'
                    t['env'] = None
                    gaps.append(f"{m.get('id')}.{t.get('name')}: source_quote 未在文档中命中，降级为 missing")
                elif not env_key:
                    t['status'] = 'derived'
                    t['env'] = None
                    number = packs._infer_threshold_value(t)
                    if number is not None:
                        t['value'] = number
                else:
                    number = packs._infer_threshold_value(t)
                    if number is None:
                        t['status'] = 'missing'
                        t['env'] = None
                        gaps.append(f"{m.get('id')}.{t.get('name')}: provided 缺少具体数值，降级为 missing")
                    else:
                        t['value'] = number
                        t['env'] = env_key
                        provided_envs[env_key] = str(number)
            else:
                t['env'] = None
                if status not in ('derived', 'missing'):
                    t['status'] = 'missing'
                if t['status'] == 'missing' and id(t) not in bool_stripped:
                    gaps.append(f"{m.get('id')}.{t.get('name')}: 文档未给出阈值")
        for f in m.get('formulas') or []:
            if isinstance(f, dict) and f.get('status') == 'missing' and (id(f) not in bool_stripped):
                gaps.append(f"{m.get('id')}.公式 {f.get('name')}: 文档未给出")
    if backfill_percent:
        gaps.extend(_backfill_percent_thresholds(spec, doc_norm, provided_envs, base_env, spec_env))
    gaps.extend(_deferred_standard_gaps(spec, doc_norm))
    spec['env'] = {**legacy_envs, **provided_envs}
    return (spec, gaps)
