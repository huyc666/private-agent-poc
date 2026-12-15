"""五道门：结构、可追溯、代码、沙箱与公式校验。"""
import json
import re
from .. import config, custom_tools, formula_eval, packs
from . import text as _text

def gate_structure(spec: dict, legacy: bool=False) -> dict:
    """G1 结构：包名/计数/体积/env 键合法性。"""
    issues = []
    name = str(spec.get('name') or '')
    if not packs.NAME_PATTERN.match(name):
        issues.append(f'包名 {name!r} 非法')
    if not str(spec.get('description') or '').strip():
        issues.append('description 为空')
    tools = spec.get('tools') or []
    skills_ = spec.get('skills') or []
    env = spec.get('env') or {}
    if not legacy:
        if len(tools) > packs.SPEC_MAX_TOOLS:
            issues.append(f'工具数 {len(tools)} > {packs.SPEC_MAX_TOOLS}')
        if len(skills_) > packs.SPEC_MAX_SKILLS:
            issues.append(f'技能数 {len(skills_)} > {packs.SPEC_MAX_SKILLS}')
        if len(env) > packs.SPEC_MAX_ENV_KEYS:
            issues.append(f'env 键数 {len(env)} > {packs.SPEC_MAX_ENV_KEYS}')
    for k in env:
        if not re.match('^[A-Za-z_][A-Za-z0-9_]*$', str(k)):
            issues.append(f'env 变量名非法: {k}')
    for t in tools:
        code = str(t.get('code') or '')
        limit = custom_tools.LEGACY_MAX_CODE_BYTES if legacy else custom_tools.MAX_CODE_BYTES
        if len(code.encode('utf-8')) > limit:
            issues.append(f"工具 {t.get('name')} 超过 {limit // 1000}KB")
    total = len(json.dumps(spec, ensure_ascii=False).encode('utf-8'))
    if total > config.PACK_DRAFT_MAX_TOTAL_BYTES:
        issues.append(f'草稿 {total}B 超过 {config.PACK_DRAFT_MAX_TOTAL_BYTES}B')
    return {'status': 'pass' if not issues else 'fail', 'issues': issues}

def gate_traceability(spec: dict, doc_norm: str) -> dict:
    """G2 溯源：provided/derived 的 source_quote 必须在文档中真实命中。"""
    issues = []
    for m in spec.get('models') or []:
        if not isinstance(m, dict):
            continue
        for t in m.get('thresholds') or []:
            if not isinstance(t, dict):
                continue
            if t.get('status') in ('provided', 'derived'):
                quote = _text._norm_ws(str(t.get('source_quote') or ''))
                if not quote or quote not in doc_norm:
                    issues.append(f"{m.get('id')}.{t.get('name')}: source_quote 未命中")
        for f in m.get('formulas') or []:
            if isinstance(f, dict) and f.get('status') == 'derived':
                quote = _text._norm_ws(str(f.get('source_quote') or ''))
                if not quote or quote not in doc_norm:
                    issues.append(f"{m.get('id')}.公式 {f.get('name')}: 未命中")
    return {'status': 'pass' if not issues else 'fail', 'issues': issues}

def gate_code(spec: dict, legacy: bool=False) -> dict:
    """G3 代码：import 白名单 strict。"""
    issues = []
    for t in spec.get('tools') or []:
        errs = custom_tools.check_tool_imports(str(t.get('code') or ''), strict=not legacy)
        issues.extend((f"{t.get('name')}: {e}" for e in errs))
    return {'status': 'pass' if not issues else 'fail', 'issues': issues}

def gate_sandbox(spec: dict) -> dict:
    """G4 沙箱直跑：/run_tool 直传 code。沙箱不可达时 skipped。"""
    if not custom_tools._sandbox_up():
        return {'status': 'skipped', 'issues': ['沙箱不可达，未执行'], 'results': {}}
    issues = []
    results = {}
    env = spec.get('env') or {}
    env_sample = {str(k): str(v) for k, v in env.items() if str(v or '').strip()}
    if not env_sample:
        env_sample = {str(k): '100' for k in env}
    for t in spec.get('tools') or []:
        name = str(t.get('name') or '')
        r = custom_tools._sandbox_run_tool(name, {}, '', env_sample, str(t.get('code') or ''))
        results[name] = r[:200]
        if r.startswith('沙箱'):
            issues.append(f'{name}: {r[:120]}')
    return {'status': 'pass' if not issues else 'fail', 'issues': issues, 'results': results}

def _eval_formula(expr: str):
    """G5 数值冒烟：未提供的变量一律按 1.0 代入，复用共享求值器。"""
    return formula_eval.evaluate(expr, name_default=1.0)

def gate_formula(spec: dict) -> dict:
    """G5 公式复算：受限求值器数值代入跑通。"""
    issues = []
    for m in spec.get('models') or []:
        if not isinstance(m, dict):
            continue
        for t in m.get('thresholds') or []:
            if isinstance(t, dict) and t.get('expr'):
                try:
                    _eval_formula(str(t['expr']))
                except (ValueError, SyntaxError, ZeroDivisionError, TypeError, OverflowError) as e:
                    issues.append(f"{m.get('id')}.{t.get('name')}: {e}")
        for f in m.get('formulas') or []:
            if isinstance(f, dict) and f.get('expr'):
                try:
                    _eval_formula(str(f['expr']))
                except (ValueError, SyntaxError, ZeroDivisionError, TypeError, OverflowError) as e:
                    issues.append(f"{m.get('id')}.公式 {f.get('name')}: {e}")
    return {'status': 'pass' if not issues else 'fail', 'issues': issues}

def run_gates(spec: dict, doc_norm: str, legacy: bool=False) -> dict:
    return {'G1': gate_structure(spec, legacy), 'G2': gate_traceability(spec, doc_norm), 'G3': gate_code(spec, legacy), 'G4': {'status': 'skipped', 'issues': ['既有包工具需要业务输入，未做空参冒烟']} if legacy else gate_sandbox(spec), 'G5': gate_formula(spec)}
