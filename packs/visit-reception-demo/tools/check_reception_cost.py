import json
import os


def _read_limit(env_name: str, fallback: float) -> float:
    """Read a numeric limit from an environment variable, falling back to the documented value.

    Args:
        env_name: Name of the environment variable holding the limit.
        fallback: Documented limit used when the variable is unset or not numeric.

    Returns:
        The limit as a float.
    """
    raw = os.getenv(env_name)
    if raw is None or raw.strip() == "":
        return fallback
    try:
        value = float(raw)
    except ValueError:
        return fallback
    if value <= 0:
        return fallback
    return value


def check_reception_cost(meal_total: float = -1.0, headcount: int = -1,
                         visitor_count: int = -1, companion_count: int = -1,
                         gift_cost: float = -1.0) -> str:
    """Check one visitor reception against the reception expense rules.

    Rules (from 访客接待费用管理规范):
        - 工作餐人均标准不超过 120 元
        - 单次接待陪同人数不超过来访人数的 1.5 倍
        - 单次接待礼品费用不超过 300 元
        - 超标金额 = 实际发生金额 - 人均标准 x 实际人数；大于 0 即超标

    Args:
        meal_total: 工作餐实际发生总额（元）；未提供时传默认值 -1 表示缺失。
        headcount: 实际就餐人数；必须为正整数。
        visitor_count: 来访人数；必须为正整数。
        companion_count: 陪同人数；0 表示无陪同，-1 表示缺失。
        gift_cost: 礼品费用（元）；0 表示无礼品，-1 表示缺失。

    Returns:
        JSON 字符串。status 为 need_more_info / ok / over_limit /
        invalid_input，并附带各项阈值、实测值与复核提示。
    """
    meal_limit = _read_limit("RECEPTION_MEAL_LIMIT", 120.0)
    ratio_limit = _read_limit("RECEPTION_COMPANION_RATIO", 1.5)
    gift_limit = _read_limit("RECEPTION_GIFT_LIMIT", 300.0)

    limits = {
        "meal_limit_per_person": meal_limit,
        "companion_ratio_limit": ratio_limit,
        "gift_limit": gift_limit,
        "over_amount_threshold": 0.0,
    }

    missing = []
    if meal_total < 0:
        missing.append("meal_total（工作餐实际发生总额，元）")
    if headcount <= 0:
        missing.append("headcount（实际就餐人数，正整数）")
    if visitor_count <= 0:
        missing.append("visitor_count（来访人数，正整数）")
    if companion_count < 0:
        missing.append("companion_count（陪同人数，无陪同请填 0）")
    if gift_cost < 0:
        missing.append("gift_cost（礼品费用，元；无礼品请填 0）")

    if missing:
        return json.dumps({
            "status": "need_more_info",
            "message": "缺少必要参数，无法判定是否超标，请补充后重试。",
            "missing": missing,
            "limits": limits,
            "rule_note": "阈值未做任何放宽：工作餐人均 120 元、陪同人数 1.5 倍、礼品 300 元。",
        }, ensure_ascii=False)

    if meal_total < 0 or gift_cost < 0 or companion_count < 0:
        return json.dumps({
            "status": "invalid_input",
            "message": "金额与人数不能为负数。",
            "limits": limits,
        }, ensure_ascii=False)

    actual_per_person = meal_total / headcount
    over_amount = meal_total - meal_limit * headcount
    companion_suggested_max = ratio_limit * visitor_count

    meal_over = over_amount > 0
    companion_over = companion_count > companion_suggested_max
    gift_over = gift_cost > gift_limit

    violations = []
    if meal_over:
        violations.append("工作餐人均超标")
    if companion_over:
        violations.append("陪同人数超比例")
    if gift_over:
        violations.append("礼品费用超标")

    need_review = bool(violations)

    if need_review:
        status = "over_limit"
        message = "存在超标项，需在报销单中注明事由，并由部门负责人与财务复核人双签后方可支付。"
    else:
        status = "ok"
        message = "未超标，可按常规流程报销。"

    return json.dumps({
        "status": status,
        "message": message,
        "limits": limits,
        "measurements": {
            "meal_total": round(meal_total, 2),
            "headcount": headcount,
            "actual_meal_per_person": round(actual_per_person, 2),
            "visitor_count": visitor_count,
            "companion_count": companion_count,
            "companion_suggested_max": round(companion_suggested_max, 2),
            "gift_cost": round(gift_cost, 2),
        },
        "checks": {
            "meal_over": meal_over,
            "companion_over": companion_over,
            "gift_over": gift_over,
        },
        "violations": violations,
        "over_amount": round(over_amount, 2),
        "need_department_head_review": need_review,
        "need_finance_reviewer_countersign": need_review,
    }, ensure_ascii=False)
