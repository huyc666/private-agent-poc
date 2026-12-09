# 共享公式求值器：G5 与生成包工具共用。
"""server.formula_eval 的安全求值边界与变量代入。"""
import pytest

from server import formula_eval, tools_builtin


def test_normalize_and_variables():
    assert formula_eval.normalize("a × 2 − 1") == "a * 2 - 1"
    assert formula_eval.evaluate(
        "amount - limit * headcount",
        {"amount": 2000, "limit": 150, "headcount": 10}) == 500


def test_comparison_and_boolean():
    assert formula_eval.evaluate("amount / headcount > limit",
                                 {"amount": 2000, "headcount": 10,
                                  "limit": 150}) is True
    assert formula_eval.evaluate("a > 1 and b <= 2",
                                 {"a": 2, "b": 2}) is True
    assert formula_eval.evaluate("not (a == b)", {"a": 1, "b": 2}) is True


def test_functions_and_numeric_strings():
    assert formula_eval.evaluate(
        "round(max(a, b) * 2.5, 1)", {"a": "2", "b": 3}) == 7.5
    assert formula_eval.evaluate("abs(-3) + 1") == 4


def test_name_default_and_unknown_variable():
    assert formula_eval.evaluate("a * 2", name_default=1.0) == 2.0
    with pytest.raises(ValueError, match="未定义变量"):
        formula_eval.evaluate("a + 1")


@pytest.mark.parametrize("expr", [
    "open('x')",
    "a.b",
    "[x for x in y]",
    "__import__('os')",
    "lambda: 1",
])
def test_rejects_unsafe_nodes(expr):
    with pytest.raises(ValueError):
        formula_eval.evaluate(expr, {"a": 1, "y": [1]})


def test_rejects_bool_variable_and_huge_power():
    with pytest.raises(ValueError, match="布尔"):
        formula_eval.evaluate("a + 1", {"a": True})
    with pytest.raises(ValueError, match="指数过大"):
        formula_eval.evaluate("2 ** 1000")


def test_calculate_formula_tool():
    assert tools_builtin.calculate_formula(
        "amount - limit * headcount",
        '{"amount": 2000, "limit": 150, "headcount": 10}') == "500"
    assert tools_builtin.calculate_formula("amount > limit",
                                           '{"amount": 200, "limit": 150}') == "true"
    assert "JSON" in tools_builtin.calculate_formula("1+1", "[]")
