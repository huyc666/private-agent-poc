"""文本归一化与截断小工具。"""
import re
from .. import formula_eval

def _norm_ws(text: str) -> str:
    return re.sub('\\s+', '', text or '')

def _normalize_formula(expr: str) -> str:
    """把文档/模型常见的 Unicode 数学符号归一化为 Python 可解析的 ASCII。"""
    return formula_eval.normalize(expr)

def _normalize_spec_math(spec: dict) -> None:
    """归一化 spec 中所有阈值/公式的 expr 与 op，就地修改。"""
    for m in spec.get('models') or []:
        if not isinstance(m, dict):
            continue
        for t in m.get('thresholds') or []:
            if not isinstance(t, dict):
                continue
            if t.get('expr'):
                t['expr'] = _normalize_formula(str(t['expr']))
            if t.get('op'):
                t['op'] = _normalize_formula(str(t['op']))
        for f in m.get('formulas') or []:
            if isinstance(f, dict) and f.get('expr'):
                f['expr'] = _normalize_formula(str(f['expr']))

def _clip(text, n: int=80) -> str:
    s = str(text or '').replace('\n', ' ').strip()
    return s if len(s) <= n else s[:n - 1] + '…'
