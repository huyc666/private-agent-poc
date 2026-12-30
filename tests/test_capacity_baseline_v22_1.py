"""PLAN 22.1 容量基线收口验收测试（v0.100.1）。"""
from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import capacity_baseline as cb  # noqa: E402


def test_ac1_slo_and_counters_contract():
    assert cb.SLO["ttft_p95_ms"] == 5000
    assert cb.SLO["first_event_p95_ms"] == 1000
    assert cb.SLO["queue_p95_ms"] == 15000
    assert cb.SLO["turn_p95_ms"] == 30000
    assert cb.SLO["p1_success_rate_min"] == 0.999
    assert cb.SLO["p2_success_rate_min"] == 0.995

    c = cb.COUNTERS
    assert set(c) == {"registered_users", "active_connections", "business_executions", "model_inflight"}
    assert c["registered_users"]["value"] == 1000
    assert c["business_executions"]["limit"] == 100
    assert c["model_inflight"]["interactive_limit"] == 32
    assert c["model_inflight"]["background_limit"] == 8
    assert list(c["active_connections"]["target_range"]) == [100, 300]
    units = [c[k]["unit"] for k in c]
    assert len(set(units)) == 4

    a = cb.LOAD_ASSUMPTIONS
    assert a["is_assumption"] is True
    assert a["input_tokens_mean"] == 1000 and a["input_tokens_p95"] == 4000
    assert a["output_tokens_mean"] == 512 and a["output_tokens_p95"] == 1500
    assert a["tool_session_ratio"] == 0.40 and a["kb_ratio"] == 0.20 and a["sandbox_ratio"] == 0.10


def test_ac2_real_trace_stats_and_disclaimer():
    rep = cb.build_baseline(repo_root=ROOT, write_files=False)
    tr = rep["measured_traces"]
    comb = tr["combined"]
    assert comb["case_count"] == 64
    assert comb["is_assumption"] is False
    for metric in ("prompt_tokens", "output_tokens", "latency_ms"):
        m = comb[metric]
        assert m["mean"] > 0 and m["p50"] > 0
        assert m["p95"] >= m["p50"]
    share = comb["tool_call_share"]
    assert abs(sum(share.values()) - 1.0) < 1e-6
    assert share["kb"] > share["sandbox"] > 0
    assert comb["session_with_tool_rate"] > 0.5
    assert rep["source_disclaimer"] and "开发机" in rep["source_disclaimer"]
    assert "vLLM" in rep["source_disclaimer"]
    assert share["sandbox"] != rep["load_assumptions"]["sandbox_ratio"]


def test_ac3_build_and_validate_metadata(tmp_path):
    cj, rj, rm = tmp_path / "contract.json", tmp_path / "report.json", tmp_path / "report.md"
    rep = cb.build_baseline(repo_root=ROOT, contract_path=cj, report_json=rj, report_md=rm, write_files=True)
    assert cj.exists() and rj.exists() and rm.exists()
    m = rep["metadata"]
    assert m["schema_version"] == cb.SCHEMA_VERSION and m["load_version"] == cb.LOAD_VERSION
    assert re.match(r"^[0-9a-f]{12,40}(-dirty)?$", m["git_commit"])
    assert isinstance(m["git_dirty"], bool)
    assert m["model_name"] == "deepseek-flash"
    assert m["model_precision"] is None and m["model_precision_note"]
    assert m["context_window_tokens"] == 32768
    assert m["vllm_version"] is None and m["vllm_version_note"]
    assert m["hardware"] and m["topology"].get("production_target")
    for k in ("prompt_hash", "tools_hash", "kb_snapshot_hash"):
        assert re.match(r"^[0-9a-f]{16}$", m[k])
    ok, _ = cb.validate_baseline(rep)
    assert ok

    bad = copy.deepcopy(rep)
    bad["metadata"].pop("model_name")
    ok2, msg2 = cb.validate_baseline(bad)
    assert not ok2 and msg2

    bad3 = copy.deepcopy(rep)
    bad3["counters"].pop("model_inflight")
    ok3, msg3 = cb.validate_baseline(bad3)
    assert not ok3 and msg3


def _run_cli(*args):
    return subprocess.run([sys.executable, str(ROOT / "tools/capacity_baseline.py"), *map(str, args)],
                          capture_output=True, text=True, encoding="utf-8")


def test_ac4_cli_check_rejects_tampering(tmp_path):
    base_j = tmp_path / "base.json"
    cb.build_baseline(repo_root=ROOT, contract_path=tmp_path / "c.json",
                      report_json=base_j, report_md=tmp_path / "base.md", write_files=True)
    assert _run_cli("--check", base_j, "--baseline", base_j).returncode == 0

    orig = json.loads(base_j.read_text(encoding="utf-8"))

    relaxed = copy.deepcopy(orig)
    relaxed["slo"]["turn_p95_ms"] = 60000
    p1 = tmp_path / "relaxed.json"
    p1.write_text(json.dumps(relaxed, ensure_ascii=False), encoding="utf-8")
    assert _run_cli("--check", p1, "--baseline", base_j).returncode == 1

    wrong_load = copy.deepcopy(orig)
    wrong_load["metadata"]["load_version"] = "other-load"
    p2 = tmp_path / "wrong_load.json"
    p2.write_text(json.dumps(wrong_load, ensure_ascii=False), encoding="utf-8")
    assert _run_cli("--check", p2, "--baseline", base_j).returncode == 1

    missing_slo = copy.deepcopy(orig)
    missing_slo["slo"].pop("ttft_p95_ms")
    p3 = tmp_path / "missing_slo.json"
    p3.write_text(json.dumps(missing_slo, ensure_ascii=False), encoding="utf-8")
    assert _run_cli("--check", p3, "--baseline", base_j).returncode == 1

    assert _run_cli("--check", tmp_path / "not_exists.json", "--baseline", base_j).returncode == 2


def test_ac5_docs_and_handoff_consistent():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert ("**版本：v0.100.1**" in readme or "**版本：v0.101**" in readme or "**版本：v0.102**" in readme or ("**版本：v0.103**" in readme or ("**版本：v0.104**" in readme or "**版本：v0.105**" in readme))) and "PLAN 22.1" in readme
    plan = (ROOT / "docs/PLAN.md").read_text(encoding="utf-8")
    line = next(l for l in plan.splitlines() if l.startswith("| 22.1"))
    assert "22.1 ✅" in line
    handoff = (ROOT / "docs/HANDOFF.md").read_text(encoding="utf-8")
    assert "只提交 local/domain-packs、不推送、不触碰 master/.sync-master" in handoff
    for v in ("v0.84", "v0.90", "v0.92", "19.4", "v0.93", "v0.94", "v0.95", "v0.99.1"):
        assert v in handoff
    assert "05718d5" in handoff and "d5beaef" in handoff
    assert "当前改动尚未 commit" not in handoff
