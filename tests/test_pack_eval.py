import json
from pathlib import Path

from server import pack_eval


def _spec(thresholds):
    return {"models": [{"id": "m1", "thresholds": thresholds}]}


def _provided(value, env, quote):
    return {"status": "provided", "value": value, "env": env,
            "source_quote": quote}


def test_load_repo_corpus():
    root = Path(__file__).parent.parent / "evals" / "pack_drafts" / "corpus"
    cases = pack_eval.load_corpus(root)
    ids = {case["id"] for case in cases}
    assert {"reception", "travel", "contract", "procurement",
            "expense-deadline"} <= ids
    for case in cases:
        assert case["doc"].strip()
        assert isinstance(case["expect"], dict)


def test_score_thresholds_value_and_quote():
    spec = _spec([
        _provided("180", "MEAL", "工作餐人均标准为 180 元。"),
        _provided(2, "RATIO", "陪同人数不得超过来访客户人数的 2 倍。"),
        _provided(400, "GIFT", "纪念品单份标准为 400 元。"),
    ])
    score = pack_eval.score_thresholds(spec, [
        {"value": 180, "quote": "180 元"},
        {"value": 2, "quote": "2 倍"},
    ])
    assert score["expected"] == 2
    assert score["matched"] == 2
    assert score["accuracy"] == 1.0
    assert len(score["extra"]) == 1
    assert score["extra"][0]["value"] == 400


def test_score_thresholds_quote_mismatch_is_missing():
    spec = _spec([_provided(500, "HOTEL", "住宿标准为 500 元。")])
    score = pack_eval.score_thresholds(
        spec, [{"value": 600, "quote": "600 元"}])
    assert score["matched"] == 0
    assert score["accuracy"] == 0.0
    assert score["missing"][0]["value"] == 600
    assert score["missing"][0]["quote"] == "600元"
    assert score["missing"][0]["status"] == "provided"


def test_score_thresholds_distinguishes_percent_units():
    spec = _spec([
        _provided(0.05, "QUALITY", "质保金为合同金额的 5%。"),
        _provided(0.05, "LATE", "逾期违约金按 0.05% 计算。"),
    ])
    score = pack_eval.score_thresholds(spec, [
        {"value": 0.05, "quote": "5%"},
        {"value": 0.0005, "quote": "0.05%"},
    ])
    assert score["matched"] == 1
    assert score["accuracy"] == 0.5
    assert score["missing"][0]["value"] == 0.0005


def test_score_thresholds_matches_derived_pool():
    spec = _spec([
        _provided(5000, "BUDGET", "预算 5000 元"),
        {"status": "derived", "value": 0, "env": None,
         "source_quote": "结果大于 0 视为超支。"},
    ])
    score = pack_eval.score_thresholds(spec, [
        {"value": 5000, "quote": "5000 元"},
        {"value": 0, "quote": "大于 0", "status": "derived"},
    ])
    assert score["matched"] == 2
    assert score["accuracy"] == 1.0
    assert score["extra"] == []


def test_score_thresholds_accepts_equivalent_percent_forms():
    spec = _spec([
        _provided(30, "PREPAY", "预付款不得超过合同金额的 30%。"),
    ])
    score = pack_eval.score_thresholds(spec, [
        {"value": 0.3, "values": [0.3, 30], "quote": "30%"},
    ])
    assert score["matched"] == 1
    assert score["accuracy"] == 1.0


def test_score_thresholds_quote_respects_number_boundaries():
    spec = _spec([
        _provided(0.05, "DAILY_RATE_PCT",
                  "逾期违约金 = 逾期金额 × 0.05% × 逾期天数。"),
        _provided(5, "WARRANTY_PCT", "质保金为合同金额的 5%，质保期满后支付。"),
    ])
    score = pack_eval.score_thresholds(spec, [
        {"value": 0.05, "values": [0.05, 5], "quote": "5%"},
        {"value": 0.0005, "values": [0.0005, 0.05], "quote": "0.05%"},
    ])
    assert score["matched"] == 2, score["missing"]
    assert score["accuracy"] == 1.0


def test_score_thresholds_accepts_alternative_quotes():
    spec = _spec([
        _provided(2, "RATIO", "陪同比例 = 陪同人数 ÷ 来访人数，比例超过 2 的视为不合规。"),
    ])
    score = pack_eval.score_thresholds(spec, [
        {"value": 2, "quotes": ["2 倍", "比例超过 2"]},
    ])
    assert score["matched"] == 1


def test_score_thresholds_can_match_code_constant():
    spec = {"models": [], "tools": [
        {"name": "check_ratio", "code": "def check(ratio):\n    return ratio > 2.0\n"},
    ]}
    score = pack_eval.score_thresholds(spec, [
        {"value": 2, "quotes": ["2 倍"], "allow_code": True},
    ])
    assert score["matched"] == 1
    assert score["matched_rows"][0]["status"] == "code"


def test_evaluate_case_flags_gap_and_gate_failure():
    draft = {
        "name": "demo",
        "spec": _spec([_provided(180, "MEAL", "180 元")]),
        "gates": {
            "G1": {"status": "pass", "issues": []},
            "G2": {"status": "pass", "issues": []},
            "G3": {"status": "pass", "issues": []},
            "G4": {"status": "fail", "issues": ["工具缺少默认值"]},
            "G5": {"status": "pass", "issues": []},
        },
        "gaps": ["第一个缺口", "第二个缺口"],
    }
    record = pack_eval.evaluate_case(
        draft, {"thresholds": [{"value": 180, "quote": "180 元"}],
                "gaps": {"min": 0, "max": 1}})
    assert record["threshold_accuracy"] == 1.0
    assert record["gates_all_pass"] is False
    assert record["gates_hard_fail"] is True
    assert record["gaps_ok"] is False
    assert record["passed"] is False


def test_evaluate_case_passes():
    draft = {
        "name": "demo",
        "spec": _spec([_provided(180, "MEAL", "180 元")]),
        "gates": {key: {"status": "pass", "issues": []}
                  for key in pack_eval.GATE_KEYS},
        "gaps": [],
    }
    record = pack_eval.evaluate_case(
        draft, {"thresholds": [{"value": 180, "quote": "180 元"}],
                "gaps": {"min": 0, "max": 1}})
    assert record["passed"] is True
    assert record["gates_hard_fail"] is False


def test_render_markdown_lists_failures():
    case = {
        "id": "travel",
        "gates": {key: "pass" for key in pack_eval.GATE_KEYS},
        "gate_issues": {},
        "gaps": [],
        "gaps_ok": True,
        "threshold_expected": 2,
        "threshold_matched": 1,
        "threshold_accuracy": 0.5,
        "threshold_missing": [{"value": 600, "quote": "600 元"}],
        "threshold_extra": [],
        "tools": 1,
        "skills": 0,
        "elapsed_s": 12.5,
        "llm_calls": 1,
        "total_tokens": 3000,
        "passed": False,
    }
    report = pack_eval.build_report({"model": "demo"}, [case])
    markdown = pack_eval.render_markdown(report)
    assert "travel" in markdown
    assert "未通过明细" in markdown
    assert "缺少阈值 600" in markdown
    assert report["summary"]["threshold_accuracy"] == 0.5


def test_load_corpus_rejects_bad_expect(tmp_path):
    case_dir = tmp_path / "bad"
    case_dir.mkdir()
    (case_dir / "doc.md").write_text("x", encoding="utf-8")
    (case_dir / "expect.json").write_text(
        json.dumps({"thresholds": "oops"}), encoding="utf-8")
    try:
        pack_eval.load_corpus(tmp_path)
    except ValueError as exc:
        assert "thresholds" in str(exc)
    else:
        raise AssertionError("expected ValueError")
