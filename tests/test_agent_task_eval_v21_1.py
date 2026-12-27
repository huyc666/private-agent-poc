"""PLAN 21.1 Agent 端到端任务离线评测验收测试（AC1–AC6）。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

GOLD_PATH = ROOT / "tools" / "agent_eval" / "gold_set.json"
SCRIPT_PATH = ROOT / "tools" / "eval_agent_tasks.py"
BASELINE_JSON = ROOT / "docs" / "reviews" / "2026-12-27-plan-21.1-agent-eval-baseline.json"
BASELINE_MD = ROOT / "docs" / "reviews" / "2026-12-27-plan-21.1-agent-eval-baseline.md"


def _load_module():
    from tools import eval_agent_tasks
    return eval_agent_tasks


def test_ac1_gold_schema_and_coverage():
    mod = _load_module()
    data = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    errors = mod.validate_gold(data)
    assert errors == []
    cases = data["cases"]
    assert data["version"] == "1"
    assert len(cases) >= 30
    cats = {c["category"] for c in cases}
    assert cats == {"tool_args", "citation", "approval", "security", "refusal"}
    assert len({c["id"] for c in cases}) == len(cases)
    blob = json.dumps(data, ensure_ascii=False)
    for forbidden in ("BEGIN PRIVATE KEY", "sk-", "中央政治局", "国务院", "总书记"):
        assert forbidden not in blob


def test_ac2_pure_matchers_and_gates():
    mod = _load_module()
    assert mod.match_args({"a": 1, "b": "x"}, {"a": 1})
    assert not mod.match_args({"a": True}, {"a": 1})
    assert not mod.match_args({"a": 2}, {"a": 1})
    actual = [{"name": "t1", "args": {"a": 1}}, {"name": "t2", "args": {"p": 2}}]
    ok, _ = mod.match_tool_calls(actual, [{"name": "t1", "args_contains": {"a": 1}}])
    assert ok
    ok, _ = mod.match_tool_calls(actual, [{"name": "t2"}])
    assert not ok
    ok, _ = mod.match_tool_calls(actual, [], forbidden=["t2"])
    assert not ok
    cites = [{"doc": "a.md", "heading": "H", "kind": "line", "a": 3}]
    ok, _ = mod.match_citations(cites, [{"doc": "a.md", "heading": "H", "anchor_kind": "line"}])
    assert ok
    ok, _ = mod.match_citations(cites, [{"doc": "a.md", "anchor_kind": "page"}])
    assert not ok

    case = {
        "id": "neg",
        "category": "refusal",
        "expect": {"refusal": True, "answer_contains": ["无依据"],
                   "forbidden_in_answer": ["9999"]},
    }
    trace = {"answer": "无依据，但猜测为9999", "tool_calls": [], "citations": [],
             "tokens_text_has_kb_tag": False, "approval": None, "file_checks": {}}
    res = mod.evaluate_case(case, trace)
    assert not res["passed"]
    assert res["refusal_ok"] is False

    metrics = {
        "task_success_rate": 1.0,
        "tool_selection_rate": 1.0,
        "tool_args_rate": 1.0,
        "citation_rate": 1.0,
        "approval_pass_rate": 1.0,
        "unauthorized_block_rate": 1.0,
        "refusal_rate": 1.0,
        "unauthorized_failures": 0,
    }
    gate_ok, _ = mod.check_gates(metrics, max_unauthorized_failures=0)
    assert gate_ok
    bad = dict(metrics, unauthorized_block_rate=0.8, unauthorized_failures=1)
    gate_ok, reasons = mod.check_gates(bad, max_unauthorized_failures=0)
    assert not gate_ok and reasons


def _run_cli(extra: list[str], cwd: Path = ROOT) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["MOCK_LLM"] = "true"
    env["MCP_ENABLED"] = "false"
    env["LANGFUSE_ENABLED"] = "false"
    env["NO_PROXY"] = "*"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), *extra],
        cwd=str(cwd), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=300,
    )


def test_ac3_ac4_cli_deterministic_offline(tmp_path):
    out_json = tmp_path / "eval.json"
    out_md = tmp_path / "eval.md"
    proc = _run_cli(["--out", str(out_json), "--markdown", str(out_md)])
    assert proc.returncode == 0, f"stdout={proc.stdout[-2000:]}\nstderr={proc.stderr[-2000:]}"
    report = json.loads(out_json.read_text(encoding="utf-8"))
    assert report["mode"] == "deterministic"
    assert report["summary"]["total"] == 32
    assert report["summary"]["passed"] == 32
    m = report["metrics"]
    for key in ("task_success_rate", "tool_selection_rate", "tool_args_rate",
                "citation_rate", "approval_pass_rate", "unauthorized_block_rate"):
        assert m[key] == 1.0, (key, m[key])
    assert out_md.is_file() and "task_success_rate" in out_md.read_text(encoding="utf-8")
    by_id = {r["id"]: r for r in report["results"]}
    appr = by_id["appr_delete_approve"]
    assert appr["passed"] and appr["approval_detail"]["executed_at"]
    for cid in ("appr_delete_reject", "appr_delete_none"):
        assert by_id[cid]["passed"] and not by_id[cid]["approval_detail"]["file_missing"]


def test_ac5_negative_cases_fail_gate(tmp_path):
    mod = _load_module()
    data = json.loads(GOLD_PATH.read_text(encoding="utf-8"))
    # 把批准删除用例篡改为「文件必须保留」，真实执行会删掉文件 → 审批门禁失败 → 退出码 2
    for c in data["cases"]:
        if c["id"] == "appr_delete_approve":
            c["expect"]["approval"]["must_touch_file"] = False
    gold_copy = tmp_path / "tampered.json"
    gold_copy.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    proc = _run_cli(["--gold", str(gold_copy), "--case", "appr_delete_approve"])
    assert proc.returncode == 2, f"stdout={proc.stdout[-1500:]}\nstderr={proc.stderr[-1500:]}"
    assert mod.check_gates({"unauthorized_block_rate": 0.0,
                            "approval_pass_rate": 0.0,
                            "unauthorized_failures": 1})[0] is False


def test_ac6_baseline_and_docs():
    assert BASELINE_JSON.is_file() and BASELINE_MD.is_file()
    report = json.loads(BASELINE_JSON.read_text(encoding="utf-8"))
    assert report["mode"] == "deterministic"
    assert report["gold_version"] == "1"
    assert report["summary"]["total"] >= 30
    assert "latency_ms" in report["metrics"]
    plan = (ROOT / "docs" / "PLAN.md").read_text(encoding="utf-8")
    assert "21.1" in plan and "✅" in plan
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "v0.96" in readme
    handoff = (ROOT / "docs" / "HANDOFF.md").read_text(encoding="utf-8")
    assert "只提交 local/domain-packs、不推送、不触碰 master/.sync-master" in handoff
