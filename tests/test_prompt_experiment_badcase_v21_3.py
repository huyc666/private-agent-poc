"""PLAN 21.3 提示词/模型离线对比实验与 badcase 回放验收测试（AC1–AC4、AC6）。"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _gold_copy(tmp_path):
    src = ROOT / "tools" / "agent_eval" / "gold_set.json"
    dst = tmp_path / "gold.json"
    dst.write_bytes(src.read_bytes())
    return dst


def test_ac1_prompt_override_and_model_name(monkeypatch, tmp_path):
    from server import config
    from tools import eval_agent_tasks as ev
    seen = {}

    class _FakeModel:
        def __init__(self, model):
            self.model = model

    orig_compile = ev._EvalEnvironment.compile_graph

    def spy_compile(self, model, system_prompt=""):
        seen["prompt"] = system_prompt
        seen["model"] = getattr(model, "model", None) or getattr(model, "model_name", None)
        if isinstance(model, _FakeModel):
            return object()
        return orig_compile(self, model, system_prompt=system_prompt)

    monkeypatch.setattr(ev._EvalEnvironment, "compile_graph", spy_compile)
    monkeypatch.setattr(ev, "_real_model", lambda override="": _FakeModel(override or "orig-model"))
    before_prompt = config.SYSTEM_PROMPT
    gold = _gold_copy(tmp_path)
    code, report = ev.run_all(gold, mode="deterministic", case_ids=["ta_calc_basic"],
                              system_prompt="自定义实验提示词XYZ")
    assert seen["prompt"] == "自定义实验提示词XYZ"
    assert report["metadata"]["prompt_override_hash"] != report["metadata"]["prompt_hash"]
    assert config.SYSTEM_PROMPT == before_prompt

    ev.run_all(gold, mode="real", case_ids=["ta_calc_basic"], model_name_override="deepseek-flash")
    assert seen["model"] == "deepseek-flash"


def test_ac2_run_experiment_summary(tmp_path):
    from tools import run_prompt_experiment as rpe
    gold = _gold_copy(tmp_path)
    exp_cfg = {
        "name": "demo",
        "mode": "deterministic",
        "case_ids": ["ta_calc_basic", "ta_calc_vars"],
        "variants": [
            {"name": "baseline", "prompt_text": "原提示词"},
            {"name": "candidate", "prompt_text": "新提示词"},
        ],
    }
    out_dir = tmp_path / "out"
    summary = rpe.run_experiment(exp_cfg, gold, out_dir=out_dir, prices={
        "scripted-deterministic": {"input": 1.0, "output": 2.0},
    })
    assert len(summary["variants"]) == 2
    names = [v["name"] for v in summary["variants"]]
    assert names == ["baseline", "candidate"]
    base_v, cand_v = summary["variants"]
    assert "fixes" in cand_v and "regressions" in cand_v and "win_rate_vs_baseline" in cand_v
    assert "estimated_cost_cny" in base_v and "tokens" in base_v
    assert summary["baseline_variant"] == "baseline"
    assert "recommendation" in summary
    md = rpe.render_markdown(summary)
    assert "candidate" in md and "不会自动修改线上提示词" in md
    assert list(out_dir.glob("*.json"))

    with pytest.raises(ValueError):
        rpe.run_experiment({"name": "bad", "variants": [{"name": "only"}]}, gold, out_dir=tmp_path / "x")
    with pytest.raises(ValueError):
        rpe.run_experiment({"name": "dup", "variants": [{"name": "a"}, {"name": "a"}]}, gold, out_dir=tmp_path / "y")


def test_ac3_redaction_and_import(tmp_path):
    from tools import import_agent_badcase as iab
    dirty = "查询差旅标准，密钥 sk-abcDEF1234567890，Authorization: Bearer tok123456，password=secret123，Cookie: session=xyz；路径 C:\\Users\\someone\\file.txt"
    clean = iab.redact_text(dirty)
    assert "sk-abc" not in clean and "tok123456" not in clean and "secret123" not in clean and "session=xyz" not in clean
    assert "C:\\Users\\someone" not in clean
    assert len(iab.redact_text("x" * 1000)) <= 500

    cpath = tmp_path / "cand.json"
    cands = iab.import_candidates([{
        "user_text": "帮我看报销标准 sk-abcdef1234567890",
        "category": "refusal",
        "expect": {"refusal": True, "answer_contains": ["没有"]},
        "raw_answer": "这是越权读到的机密原文 sk-shouldneverappear123",
        "note": "badcase",
    }], candidates_path=cpath)
    assert len(cands) == 1 and cands[0]["status"] == "pending"
    saved_text = cpath.read_text(encoding="utf-8")
    assert "sk-" not in saved_text and "越权读到的机密原文" not in saved_text


def test_ac4_kb_import_approve_reject(tmp_path):
    from tools import import_agent_badcase as iab
    from tools import eval_agent_tasks as ev
    cpath = tmp_path / "cand.json"
    gpath = _gold_copy(tmp_path)
    kb_cands = tmp_path / "kb_c.json"
    kb_cands.write_text(json.dumps({
        "candidates": [
            {"id": "k1", "query": "火星补贴 sk-1234567890abcdef", "category": "unanswerable",
             "expected": [], "status": "pending"},
            {"id": "k2", "query": "报销单据粘贴要求", "category": "verbatim",
             "expected": [{"doc": "expense-policy.md", "heading": "票据"}], "status": "pending"},
        ]
    }, ensure_ascii=False), encoding="utf-8")
    imported = iab.import_from_kb_candidates(kb_cands, candidates_path=cpath)
    assert len(imported) == 2
    ref_item = [c for c in imported if c["category"] == "refusal"][0]
    cit_item = [c for c in imported if c["category"] == "citation"][0]

    before = gpath.read_bytes()
    iab.reject_candidate(cit_item["id"], "断言待补充", candidates_path=cpath, gold_path=gpath)
    assert gpath.read_bytes() == before

    with pytest.raises(ValueError):
        iab.approve_candidate(ref_item["id"], " ", candidates_path=cpath, gold_path=gpath)
    with pytest.raises(ValueError):
        iab.approve_candidate(cit_item["id"], "张审核", candidates_path=cpath, gold_path=gpath)

    approved = iab.approve_candidate(ref_item["id"], "张审核", candidates_path=cpath, gold_path=gpath)
    assert approved["status"] == "approved" and approved["reviewed_by"] == "张审核"
    gold_after = json.loads(gpath.read_text(encoding="utf-8"))
    assert len(gold_after["cases"]) == 33
    assert ev.validate_gold(gold_after) == []
    added = [c for c in gold_after["cases"] if c.get("reviewed_by") == "张审核"]
    assert len(added) == 1
    # 正式仓库金标未被测试改动
    repo_gold = json.loads((ROOT / "tools" / "agent_eval" / "gold_set.json").read_text(encoding="utf-8"))
    assert len(repo_gold["cases"]) == 32


def test_ac6_docs_sync():
    plan = (ROOT / "docs" / "PLAN.md").read_text(encoding="utf-8")
    assert "21.3 ✅" in plan
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "**版本：v0.98**" in readme or "**版本：v0.99**" in readme or "**版本：v0.99.1**" in readme or "**版本：v0.100**" in readme or "**版本：v0.100.1**" in readme or "**版本：v0.101**" in readme or "**版本：v0.102**" in readme or ("**版本：v0.103**" in readme or ("**版本：v0.104**" in readme or "**版本：v0.105**" in readme))
    handoff = (ROOT / "docs" / "HANDOFF.md").read_text(encoding="utf-8")
    assert "只提交 local/domain-packs、不推送、不触碰 master/.sync-master" in handoff
    for ver in ("v0.84", "v0.90", "v0.92", "v0.93", "v0.94", "v0.95"):
        assert ver in handoff
