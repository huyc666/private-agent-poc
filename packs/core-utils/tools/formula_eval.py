# 共享安全公式求值器：G5 公式门与生成包工具共用同一套解析/求值口径。
"""安全公式求值器（v0.50.0）。

只接受数值、变量、四则/整除/取模/幂、比较、and/or/not 与
abs/min/max/round，不使用 Python eval。G5 公式门用 ``name_default=1.0``
做数值冒烟；生成包工具用 ``evaluate(expr, variables)`` 执行真实计算。
"""
import ast
import operator

_FORMULA_SYMBOLS = str.maketrans({
    "×": "*", "✕": "*", "✖": "*", "＊": "*", "·": "*", "⋅": "*",
    "÷": "/", "／": "/",
    "−": "-", "–": "-", "—": "-", "－": "-", "﹣": "-",
    "＋": "+", "％": "%",
    "≤": "<=", "≦": "<=", "≥": ">=", "≧": ">=", "≠": "!=",
    "＜": "<", "＞": ">", "＝": "==",
    "（": "(", "）": ")", "，": ",",
})

_BIN_OPS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
}
_CALLS = {"abs": abs, "min": min, "max": max, "round": round}
_CMP_OPS = {
    ast.Lt: operator.lt,
    ast.LtE: operator.le,
    ast.Gt: operator.gt,
    ast.GtE: operator.ge,
    ast.Eq: operator.eq,
    ast.NotEq: operator.ne,
}


def normalize(expr: str) -> str:
    """把文档/模型常见的 Unicode 数学符号归一化为 ASCII。"""
    return str(expr or "").translate(_FORMULA_SYMBOLS).strip()


def _coerce(value, name: str):
    if isinstance(value, bool):
        raise ValueError(f"变量 {name} 不能是布尔值")
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            return float(value) if any(c in value for c in ".eE") else int(value)
        except ValueError:
            pass
    raise ValueError(f"变量 {name} 必须是数值")


def evaluate(expression: str, variables: dict | None = None,
             name_default=None):
    """安全求值。variables 中的变量按数值解析；name_default 非 None 时，
    未提供的变量统一代入该值（G5 冒烟用 1.0）。"""
    tree = ast.parse(normalize(expression), mode="eval")
    variables = variables or {}

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(
                    node.value, (int, float)):
                raise ValueError(f"非法常量 {node.value!r}")
            return node.value
        if isinstance(node, ast.Name):
            if node.id in variables:
                return _coerce(variables[node.id], node.id)
            if name_default is not None:
                return name_default
            raise ValueError(f"未定义变量 {node.id}")
        if isinstance(node, ast.BinOp):
            if isinstance(node.op, ast.Pow):
                left, right = ev(node.left), ev(node.right)
                if abs(right) > 64:
                    raise ValueError("幂指数过大")
                if abs(left) > 1_000_000:
                    raise ValueError("幂底数过大")
                return left ** right
            fn = _BIN_OPS.get(type(node.op))
            if fn is None:
                raise ValueError("非法运算符")
            return fn(ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp):
            v = ev(node.operand)
            if isinstance(node.op, ast.USub):
                return -v
            if isinstance(node.op, ast.UAdd):
                return +v
            if isinstance(node.op, ast.Not):
                return not v
            raise ValueError("非法一元运算")
        if isinstance(node, ast.Compare):
            left = ev(node.left)
            for op, comp in zip(node.ops, node.comparators):
                right = ev(comp)
                fn = _CMP_OPS.get(type(op))
                if fn is None:
                    raise ValueError("非法比较符")
                if not fn(left, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.BoolOp):
            if isinstance(node.op, ast.And):
                return all(ev(v) for v in node.values)
            if isinstance(node.op, ast.Or):
                return any(ev(v) for v in node.values)
            raise ValueError("非法布尔运算")
        if isinstance(node, ast.Call):
            if not isinstance(node.func, ast.Name) or \
                    node.func.id not in _CALLS:
                raise ValueError("仅允许 abs/min/max/round")
            if node.keywords:
                raise ValueError("不允许关键字参数")
            return _CALLS[node.func.id](*[ev(a) for a in node.args])
        raise ValueError(f"不允许的表达式节点 {type(node).__name__}")

    return ev(tree)
