"""pack_draft（v0.48.0）：阈值三态后处理 / 五道门 / 受限求值器 / 草稿生命周期。"""
import hashlib
import asyncio
import json
import time

import pytest

from server import config, pack_draft, packs, usage
from server.pack_draft import gates as pack_draft_gates
from server.auth import identity as auth_identity
from server.pack_draft import editing as pack_draft_editing
from server.pack_draft import console as pack_draft_console

DOC = "预警阈值：余额覆盖率低于 120% 触发预警。复核比例由人工确定。"


def _spec(**over):
    spec = {
        "name": "debt-demo",
        "description": "演示",
        "prompt": "p",
        "env": {},
        "tools": [{"name": "t1", "code":
                   'import os\ndef t1() -> str:\n    """d"""\n'
                   '    return os.environ.get("X", "0")\n'}],
        "skills": [],
        "models": [{"id": "m1", "purpose": "p", "thresholds": [
            {"name": "cov", "env": "COV_MIN", "expr": "cov < COV_MIN",
             "op": "<", "status": "provided",
             "source_quote": "余额覆盖率低于 120% 触发预警"},
            {"name": "ratio", "env": "SHOULD_DROP", "expr": "ratio",
             "op": ">", "status": "derived", "source_quote": "复核比例由人工确定"},
            {"name": "ghost", "env": "GHOST", "expr": "x > GHOST",
             "op": ">", "status": "provided",
             "source_quote": "文档里根本没有这句话"},
        ], "formulas": []}],
    }
    spec.update(over)
    return spec


# ---------------------------------------------------------------- 三态后处理

def test_postprocess_three_states():
    spec, gaps = pack_draft._postprocess_spec(_spec(), pack_draft._norm_ws(DOC))
    ths = spec["models"][0]["thresholds"]
    assert ths[0]["status"] == "provided" and ths[0]["env"] == "COV_MIN"
    # derived 幻觉 env 被丢弃
    assert ths[1]["env"] is None
    # quote 未命中 → 降级 missing
    assert ths[2]["status"] == "missing" and ths[2]["env"] is None
    # env 键集合 == provided 的 env 集合
    assert set(spec["env"]) == {"COV_MIN"}
    assert spec["env"]["COV_MIN"] == "120"
    assert ths[0]["value"] == "120"
    assert any("ghost" in g for g in gaps)


def test_postprocess_provided_without_env_becomes_derived():
    spec = _spec()
    ths = spec["models"][0]["thresholds"]
    ths[0]["env"] = None
    out, gaps = pack_draft._postprocess_spec(
        spec, pack_draft._norm_ws(DOC))
    assert ths[0]["status"] == "derived" and ths[0]["env"] is None
    assert not any("cov" in g for g in gaps)
    assert out["env"] == {}


def test_postprocess_provided_missing_expr_still_gap():
    spec = _spec()
    ths = spec["models"][0]["thresholds"]
    ths[0]["expr"] = ""
    _, gaps = pack_draft._postprocess_spec(
        spec, pack_draft._norm_ws(DOC))
    assert ths[0]["status"] == "missing"
    assert any("缺 expr/op" in g for g in gaps)


def test_approval_summary_lists_threshold_changes():
    old = _spec()
    new = json.loads(json.dumps(old, ensure_ascii=False))
    threshold = new["models"][0]["thresholds"][0]
    threshold["expr"] = "cov < COV_MAX"
    threshold["env"] = "COV_MAX"
    summary = pack_draft.build_approval_summary(
        new, [], {"G1": {"status": "pass"}, "G2": {"status": "pass"},
                  "G3": {"status": "pass"}, "G4": {"status": "pass"},
                  "G5": {"status": "pass"}}, old=old,
        update_of="debt-demo")
    assert "这是一份对领域包「debt-demo」的更新草稿" in summary
    assert "调整阈值「cov」" in summary
    assert "表达式" in summary and "环境变量" in summary
    assert "审批建议：未发现高风险信号" in summary


def test_approval_summary_env_deletion_without_threshold_label():
    old = _spec()
    old["env"] = {"COV_MIN": "120", "EXTRA": ""}
    new = json.loads(json.dumps(old, ensure_ascii=False))
    new["env"] = {"COV_MIN": "120"}
    summary = pack_draft.build_approval_summary(
        new, [], {"G1": {"status": "pass"}, "G2": {"status": "pass"},
                  "G3": {"status": "pass"}, "G4": {"status": "pass"},
                  "G5": {"status": "pass"}}, old=old,
        update_of="debt-demo")
    assert "移除规则参数「EXTRA」（原值 空）" in summary
    assert "「EXTRA」（EXTRA" not in summary


def test_approval_summary_deduplicates_threshold_env_change():
    old = _spec()
    old["env"] = {"COV_MIN": "120"}
    old["models"][0]["thresholds"][0]["value"] = "120"
    new = json.loads(json.dumps(old, ensure_ascii=False))
    new["env"] = {"COV_MIN": "150"}
    new["models"][0]["thresholds"][0]["value"] = "150"
    summary = pack_draft.build_approval_summary(
        new, [], {"G1": {"status": "pass"}, "G2": {"status": "pass"},
                  "G3": {"status": "pass"}, "G4": {"status": "pass"},
                  "G5": {"status": "pass"}}, old=old,
        update_of="debt-demo")
    assert summary.count("调整阈值「cov」") == 1
    assert "调整「COV_MIN」" not in summary


def test_generation_prompt_self_contained_rule():
    assert "常量比较阈值" in pack_draft._GEN_SYSTEM
    assert "prompt 必须自包含" in pack_draft._GEN_SYSTEM
    assert "ASCII 数学符号" in pack_draft._GEN_SYSTEM
    assert "env/value/expr/op" in pack_draft._GEN_SYSTEM


def test_preview_text_shows_threshold_value():
    spec, _ = pack_draft._postprocess_spec(
        _spec(), pack_draft._norm_ws(DOC))
    text = pack_draft.preview_text({
        "draft_id": "pkd-0000000000000000",
        "name": "debt-demo",
        "description": "演示",
        "spec": spec,
        "gates": {},
        "gaps": [],
        "source": {},
    })
    assert "| 数值 |" in text
    assert "| 120 | COV_MIN |" in text


def test_normalize_formula_symbols():
    assert pack_draft._normalize_formula(
        "a × b − c ÷ 2 ≤ 10") == "a * b - c / 2 <= 10"
    assert pack_draft._normalize_formula("x ≥ 1 且 y ≠ 2") == "x >= 1 且 y != 2"
    assert pack_draft._eval_formula("a × b − c ÷ 2 ≥ 0") is True


def test_postprocess_normalizes_formula_and_op():
    spec = _spec()
    model = spec["models"][0]
    model["thresholds"][1]["expr"] = "ratio × 2 ≤ 10"
    model["thresholds"][1]["op"] = "≤"
    model["formulas"] = [{"name": "f1", "expr": "x × 2 − 1 ≥ 0",
                          "status": "derived",
                          "source_quote": "复核比例由人工确定"}]
    out, _ = pack_draft._postprocess_spec(
        spec, pack_draft._norm_ws(DOC))
    assert out["models"][0]["thresholds"][1]["expr"] == "ratio * 2 <= 10"
    assert out["models"][0]["thresholds"][1]["op"] == "<="
    assert out["models"][0]["formulas"][0]["expr"] == "x * 2 - 1 >= 0"
    assert pack_draft.gate_formula(out)["status"] == "pass"


# ---------------------------------------------------------------- 五道门

def test_gate_structure():
    ok = pack_draft.gate_structure(_spec())
    assert ok["status"] == "pass", ok
    bad = pack_draft.gate_structure(_spec(name="Bad_Name"))
    assert bad["status"] == "fail"
    many = _spec(tools=[{"name": f"t{i}", "code": "x=1"} for i in range(4)])
    assert pack_draft.gate_structure(many)["status"] == "fail"


def test_gate_traceability():
    doc_norm = pack_draft._norm_ws(DOC)
    # 与真实流水线同序：先跑三态后处理（伪造引用的 provided 会降级 missing）
    spec, _ = pack_draft._postprocess_spec(_spec(), doc_norm)
    assert pack_draft.gate_traceability(spec, doc_norm)["status"] == "pass"
    spec = _spec()
    spec["models"][0]["thresholds"][0]["source_quote"] = "不存在的引用"
    assert pack_draft.gate_traceability(spec, doc_norm)["status"] == "fail"


def test_gate_code():
    assert pack_draft.gate_code(_spec())["status"] == "pass"
    bad = _spec(tools=[{"name": "t", "code": "import subprocess\n"}])
    r = pack_draft.gate_code(bad)
    assert r["status"] == "fail" and "subprocess" in r["issues"][0]


def test_gate_sandbox_skipped_when_down(monkeypatch):
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    r = pack_draft.gate_sandbox(_spec())
    assert r["status"] == "skipped"


def test_gate_formula():
    assert pack_draft.gate_formula(_spec())["status"] == "pass"
    bad = _spec()
    bad["models"][0]["formulas"] = [
        {"name": "f", "expr": "__import__('os')", "status": "derived",
         "source_quote": "x"}]
    r = pack_draft.gate_formula(bad)
    assert r["status"] == "fail"


def test_eval_formula_whitelist():
    assert pack_draft._eval_formula("max(a, b) * 2 >= round(c)") is True
    with pytest.raises(ValueError):
        pack_draft._eval_formula("open('x')")
    with pytest.raises(ValueError):
        pack_draft._eval_formula("a.b")
    with pytest.raises(ValueError):
        pack_draft._eval_formula("[x for x in y]")


# ---------------------------------------------------------------- 草稿生命周期

@pytest.fixture
def drafts_dir(tmp_path, monkeypatch):
    d = tmp_path / "pack_drafts"
    monkeypatch.setattr(config, "PACK_DRAFTS_DIR", d)
    pdir = tmp_path / "packs"
    pdir.mkdir()
    monkeypatch.setattr(packs.config, "PACKS_DIR", pdir)
    packs.invalidate_scan_cache()
    ident = usage.Identity(username="alice", role="admin",
                           department="it", auth_source="open")
    token = usage.current_identity.set(ident)
    yield d
    usage.current_identity.reset(token)
    packs.invalidate_scan_cache()


class _FakeLLM:
    def __init__(self, content):
        self.content = content

    async def ainvoke(self, messages, config=None):
        class R:
            pass
        r = R()
        r.content = self.content
        return r


class _SeqLLM:
    def __init__(self, contents):
        self.contents = list(contents)
        self.calls = 0

    async def ainvoke(self, messages, config=None):
        content = self.contents[min(self.calls, len(self.contents) - 1)]
        self.calls += 1

        class R:
            pass
        r = R()
        r.content = content
        return r


def _gen_payload():
    return json.dumps({
        "name": "debt-demo", "description": "演示包", "prompt": "角色",
        "permissions": [], "models": [{"id": "m1", "purpose": "p",
            "thresholds": [{"name": "cov", "env": "COV_MIN",
                            "expr": "cov < COV_MIN", "op": "<",
                            "status": "provided",
                            "source_quote": "余额覆盖率低于 120% 触发预警"}],
            "formulas": []}],
        "tools": [{"name": "check_cov", "code":
                   'import os\ndef check_cov() -> str:\n    """检查"""\n'
                   '    return os.environ.get("COV_MIN", "0")\n'}],
        "skills": [{"name": "cov-flow", "description": "流程",
                    "instructions": "步骤"}],
    }, ensure_ascii=False)


def test_generate_and_lifecycle(drafts_dir, monkeypatch):
    from server.state import STATE
    monkeypatch.setattr(STATE, "llm", _FakeLLM(_gen_payload()))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    # 生成
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    assert "已生成包草稿" in msg, msg
    draft_id = msg.split("draft_id: ")[1].split("）")[0]
    # 列表
    assert draft_id in pack_draft.list_pack_drafts()
    # 预览
    pv = pack_draft.preview_pack_draft(draft_id)
    assert "包草稿预览" in pv and "G4 − 跳过" in pv
    # 确认（绕过审批门直接执行）
    monkeypatch.setattr(pack_draft.approval, "require_approval",
                        lambda tool, args, action, execute: execute())
    msg2 = pack_draft.confirm_pack_draft(
        draft_id, _advisory_ids(draft_id), "测试：已确认未量化标准")
    assert "已落包" in msg2, msg2
    assert (drafts_dir.parent / "packs" / "debt-demo" / "pack.yaml").is_file()
    # 已确认不可丢弃
    assert "不可丢弃" in pack_draft.discard_pack_draft(draft_id)


def test_usage_from_response_variants():
    class R:
        pass

    r = R()
    r.usage_metadata = {"input_tokens": 100, "output_tokens": 20,
                        "total_tokens": 120}
    r.response_metadata = {"model_name": "metered-model"}
    assert pack_draft._usage_from_response(r) == {
        "input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
        "model": "metered-model"}

    r2 = R()
    r2.usage_metadata = None
    r2.response_metadata = {
        "token_usage": {"prompt_tokens": 7, "completion_tokens": 3}}
    assert pack_draft._usage_from_response(r2) == {
        "input_tokens": 7, "output_tokens": 3, "total_tokens": 10,
        "model": ""}


def test_draft_records_generation_metrics(drafts_dir, monkeypatch):
    from server.state import STATE

    class _MeteredLLM(_FakeLLM):
        async def ainvoke(self, messages, config=None):
            resp = await super().ainvoke(messages, config=config)
            resp.usage_metadata = {
                "input_tokens": 321, "output_tokens": 45,
                "total_tokens": 366}
            resp.response_metadata = {"model_name": "metered-model"}
            return resp

    monkeypatch.setattr(STATE, "llm", _MeteredLLM(_gen_payload()))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    assert "生成指标：模型调用 1 次" in msg, msg
    draft_id = msg.split("draft_id: ")[1].split("）")[0]
    draft = pack_draft._load_draft(draft_id)
    metrics = draft["metrics"]
    assert metrics["calls"] == 1
    assert metrics["input_tokens"] == 321
    assert metrics["output_tokens"] == 45
    assert metrics["total_tokens"] == 366
    assert metrics["model"] == "metered-model"
    assert metrics["elapsed_ms"] >= 0 and metrics["llm_ms"] >= 0
    assert len(metrics["attempts"]) == 1
    assert "生成指标" in pack_draft.preview_pack_draft(draft_id)
    detail = pack_draft.draft_detail(draft_id, usage.Identity(
        username="alice", role="admin", department="it", auth_source="open"))
    assert detail["draft"]["metrics"]["total_tokens"] == 366
    rows = pack_draft.list_drafts_for(usage.Identity(
        username="alice", role="admin", department="it", auth_source="open"))
    assert rows[0]["metrics"]["total_tokens"] == 366


def test_discard_flow(drafts_dir, monkeypatch):
    from server.state import STATE
    monkeypatch.setattr(STATE, "llm", _FakeLLM(_gen_payload()))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    draft_id = msg.split("draft_id: ")[1].split("）")[0]
    assert "已放弃" in pack_draft.discard_pack_draft(draft_id)
    assert "doc_norm" not in (pack_draft._load_draft(draft_id).get("source") or {})
    assert "不可确认" in pack_draft.confirm_pack_draft(draft_id)


def test_owner_only(drafts_dir, monkeypatch):
    from server.state import STATE
    monkeypatch.setattr(STATE, "llm", _FakeLLM(_gen_payload()))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    draft_id = msg.split("draft_id: ")[1].split("）")[0]
    ident = usage.Identity(username="bob", role="user", department="x",
                           auth_source="open")
    token = usage.current_identity.set(ident)
    try:
        assert "无权" in pack_draft.discard_pack_draft(draft_id)
        assert "无权" in pack_draft.confirm_pack_draft(draft_id)
        assert "无权" in pack_draft.preview_pack_draft(draft_id)
    finally:
        usage.current_identity.reset(token)


def test_generate_mock_mode(drafts_dir, monkeypatch):
    from server.state import STATE
    monkeypatch.setattr(STATE, "llm", None)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    assert "Mock" in msg
    assert list(drafts_dir.glob("*.json")) == []


def test_generate_bad_json_no_draft(drafts_dir, monkeypatch):
    from server.state import STATE
    monkeypatch.setattr(STATE, "llm", _FakeLLM("这不是 JSON"))
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    assert "解析失败" in msg
    assert list(drafts_dir.glob("*.json")) == []


def test_generate_doc_too_long(drafts_dir, monkeypatch):
    from server.state import STATE
    monkeypatch.setattr(STATE, "llm", _FakeLLM(_gen_payload()))
    msg = asyncio.run(pack_draft.draft_pack_from_doc(
        doc_text="x" * (config.PACK_DRAFT_MAX_DOC_CHARS + 1)))
    assert "字符上限" in msg


def test_conversation_tools_registered():
    """对话工具面：5 个包草稿工具已装配（v0.48.0 阶段3）。"""
    from server import tools_admin
    names = {t.name for t in tools_admin.builtin_langchain_tools()}
    for n in ("draft_pack_from_doc", "list_pack_drafts", "preview_pack_draft",
              "confirm_pack_draft", "discard_pack_draft"):
        assert n in names


# ---------------------------------------------------------------- v0.48.1

def test_cleanup_expired_pending(drafts_dir):
    drafts_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    rows = {
        "pkd-0000000000000001.json": {"draft_id": "pkd-0000000000000001",
                                      "status": "pending",
                                      "created_ts": now - 31 * 86400},
        "pkd-0000000000000002.json": {"draft_id": "pkd-0000000000000002",
                                      "status": "pending",
                                      "created_ts": now - 86400},
        "pkd-0000000000000003.json": {"draft_id": "pkd-0000000000000003",
                                      "status": "confirmed",
                                      "created_ts": now - 90 * 86400},
    }
    for fn, row in rows.items():
        (drafts_dir / fn).write_text(json.dumps(row), encoding="utf-8")
    assert pack_draft.cleanup_expired_drafts(now=now) == 1
    assert not (drafts_dir / "pkd-0000000000000001.json").exists()
    assert (drafts_dir / "pkd-0000000000000002.json").exists()
    assert (drafts_dir / "pkd-0000000000000003.json").exists()


def test_resolve_doc_scoped(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    own = ws / "uploads" / config.user_scope("alice")
    other = ws / "uploads" / config.user_scope("bob")
    shared = ws / "uploads" / "shared"
    for d in (own, other, shared):
        d.mkdir(parents=True, exist_ok=True)
    (own / "doc.md").write_text("own", encoding="utf-8")
    (other / "secret.md").write_text("secret", encoding="utf-8")
    (shared / "doc.md").write_text("shared", encoding="utf-8")
    monkeypatch.setattr(config, "TOOL_WORKSPACE", ws)

    path, rel, err = pack_draft._resolve_doc("uploads/doc.md", "alice")
    assert err == "" and path == (own / "doc.md").resolve()
    assert rel == f"uploads/{config.user_scope('alice')}/doc.md"

    path, rel, err = pack_draft._resolve_doc("doc.md", "bob")
    assert err == "" and path == (shared / "doc.md").resolve()

    path, _, err = pack_draft._resolve_doc("secret.md", "alice")
    assert path is None and "不存在" in err


def test_draft_doc_norm_snapshot_and_file_fallback(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    shared = ws / "uploads" / "shared"
    shared.mkdir(parents=True)
    text = DOC
    (shared / "doc.md").write_text(text, encoding="utf-8")
    monkeypatch.setattr(config, "TOOL_WORKSPACE", ws)
    sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
    draft = {"created_by": "alice", "source": {
        "path": "uploads/shared/doc.md", "sha256": sha}}

    norm, why = pack_draft._draft_doc_norm(draft)
    assert why == "" and norm == pack_draft._norm_ws(text)

    draft["source"]["doc_norm"] = "snapshot"
    assert pack_draft._draft_doc_norm(draft) == ("snapshot", "")

    draft["source"].pop("doc_norm")
    draft["source"]["sha256"] = "changed"
    norm, why = pack_draft._draft_doc_norm(draft)
    assert norm == "" and "内容已变化" in why


def test_g4_failure_retries_once(drafts_dir, monkeypatch):
    from server.state import STATE
    orig = pack_draft.run_gates
    calls = {"llm": 0, "gate": 0}

    class _CountingLLM(_FakeLLM):
        async def ainvoke(self, messages, config=None):
            calls["llm"] += 1
            return await super().ainvoke(messages, config=config)

    def fake_gates(spec, doc_norm, legacy=False):
        calls["gate"] += 1
        gates = orig(spec, doc_norm)
        if calls["gate"] == 1:
            gates["G4"] = {"status": "fail",
                           "issues": ["工具 check_cov 必填参数无默认值"]}
        return gates

    monkeypatch.setattr(STATE, "llm", _CountingLLM(_gen_payload()))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    monkeypatch.setattr(pack_draft_gates, "run_gates", fake_gates)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    assert "已生成包草稿" in msg, msg
    assert calls["llm"] == 2 and calls["gate"] == 2
    draft_id = msg.split("draft_id: ")[1].split("）")[0]
    draft = pack_draft._load_draft(draft_id)
    assert draft["gates"]["G4"]["status"] == "skipped"


def test_g4_failure_twice_still_saved(drafts_dir, monkeypatch):
    from server.state import STATE
    orig = pack_draft.run_gates

    def fake_gates(spec, doc_norm, legacy=False):
        gates = orig(spec, doc_norm)
        gates["G4"] = {"status": "fail", "issues": ["仍然失败"]}
        return gates

    monkeypatch.setattr(STATE, "llm", _FakeLLM(_gen_payload()))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    monkeypatch.setattr(pack_draft_gates, "run_gates", fake_gates)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    assert "已生成包草稿" in msg, msg
    draft_id = msg.split("draft_id: ")[1].split("）")[0]
    assert pack_draft._load_draft(draft_id)["gates"]["G4"]["status"] == "fail"


def test_api_packs_endpoint(client_factory):
    from server import auth
    key = auth.add_user("packs-reader", role="user")
    assert key
    with client_factory() as c:
        r = c.get("/api/packs",
                  headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200, r.text
    rows = r.json()["packs"]
    assert isinstance(rows, list)
    for row in rows:
        assert {"name", "version", "status", "enabled"} <= set(row)


def test_console_renders_gates_and_gaps():
    html = (config.PROJECT_ROOT / "web" / "console.html").read_text(
        encoding="utf-8") + "\n" + (config.PROJECT_ROOT / "web" / "assets"
        / "console" / "main.js").read_text(encoding="utf-8") + "\n" + (
        config.PROJECT_ROOT / "web" / "assets" / "console" / "console.css").read_text(
        encoding="utf-8")
    assert "gates = d.gates" in html
    assert "缺口（${gaps.length}）" in html


# ---------------------------------------------------------------- 控制台通道

def _make_draft(monkeypatch):
    from server.state import STATE
    monkeypatch.setattr(STATE, "llm", _FakeLLM(_gen_payload()))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    return msg.split("draft_id: ")[1].split("）")[0]


def _advisory_ids(draft_id):
    draft = pack_draft._load_draft(draft_id)
    state = pack_draft.confirmation_state(draft)
    return [item["id"] for item in state["advisory_gaps"]]


def test_console_detail_and_list(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    owner = usage.Identity(username="alice", role="user", department="it",
                           auth_source="bearer")
    monkeypatch.setattr(auth_identity, "enabled", lambda: True)
    d = pack_draft.draft_detail(draft_id, owner)
    assert d["status"] == 200
    assert d["draft"]["can_discard"] is True
    assert d["draft"]["can_confirm"] is False
    assert "包草稿预览" in d["draft"]["preview"]
    assert "doc_norm" not in d["draft"]["source"]
    # 他人 user 不可见
    other = usage.Identity(username="bob", role="user", department="x",
                           auth_source="bearer")
    assert pack_draft.draft_detail(draft_id, other)["status"] == 404
    assert pack_draft.list_drafts_for(other) == []
    assert len(pack_draft.list_drafts_for(owner)) == 1
    admin = usage.Identity(username="root", role="admin", department="",
                           auth_source="bearer")
    assert len(pack_draft.list_drafts_for(admin)) == 1


def test_console_confirm_third_party(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    monkeypatch.setattr(auth_identity, "enabled", lambda: True)
    approver = usage.Identity(username="carol", role="approver",
                              department="", auth_source="bearer")
    r = pack_draft.confirm_pack_draft_console(
        draft_id, approver, _advisory_ids(draft_id), "测试代批")
    assert r["status"] == 200, r
    assert (drafts_dir.parent / "packs" / "debt-demo" / "pack.yaml").is_file()
    d = pack_draft.draft_detail(draft_id, approver)
    assert d["draft"]["status"] == "confirmed"
    assert d["draft"]["confirmed_by"] == "carol"
    assert "doc_norm" not in (pack_draft._load_draft(draft_id).get("source") or {})
    # 已确认不可再确认
    assert pack_draft.confirm_pack_draft_console(draft_id, approver)["status"] == 409


def test_console_confirm_no_self_approval(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    monkeypatch.setattr(auth_identity, "enabled", lambda: True)
    alice_admin = usage.Identity(username="alice", role="admin",
                                 department="it", auth_source="bearer")
    r = pack_draft.confirm_pack_draft_console(draft_id, alice_admin)
    assert r["status"] == 403 and "自审自批" in r["error"]
    plain = usage.Identity(username="dave", role="user", department="it",
                           auth_source="bearer")
    assert pack_draft.confirm_pack_draft_console(draft_id, plain)["status"] == 403
    assert not (drafts_dir.parent / "packs" / "debt-demo").exists()


def test_gap_items_classification_and_confirmation_state(
        drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    draft = pack_draft._load_draft(draft_id)
    assert draft["gap_items"]
    item = draft["gap_items"][0]
    assert item["severity"] == "advisory"
    assert item["kind"] == "deferred_standard"
    assert item["label"] == "未量化标准"
    assert item["id"].startswith("gap-")
    assert item["text"] in draft["gaps"]

    state = pack_draft.confirmation_state(draft)
    assert state["blocking_gaps"] == []
    assert state["requires_ack"] is True
    assert state["can_confirm"] is False
    assert len(state["unacknowledged_gaps"]) == len(state["advisory_gaps"])

    ack = [x["id"] for x in state["advisory_gaps"]]
    assert pack_draft._confirmation_error(state, ack, "已确认") == ""
    assert "必须填写理由" in pack_draft._confirmation_error(state, ack, "")


def test_preview_gap_type_uses_chinese_label(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    text = pack_draft.preview_pack_draft(draft_id)
    assert "· 未量化标准]" in text
    assert "deferred_standard" not in text


def test_gap_kind_label_falls_back_to_other():
    assert pack_draft._gap_kind_label({"kind": "not_a_kind"}) == "其他"
    assert pack_draft._gap_kind_label({}) == "其他"


def test_confirm_blocked_by_gate_failure(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    draft = pack_draft._load_draft(draft_id)
    draft["gates"]["G1"] = {"status": "fail", "issues": ["缺少工具说明"]}
    pack_draft._save_draft(draft)
    called = []
    monkeypatch.setattr(
        pack_draft.approval, "require_approval",
        lambda tool, args, action, execute: called.append(tool) or execute())
    out = pack_draft.confirm_pack_draft(
        draft_id, _advisory_ids(draft_id), "测试确认")
    assert "存在阻断项" in out and "G1 未通过" in out, out
    assert called == []
    assert pack_draft._load_draft(draft_id)["status"] == "pending"


def test_confirm_requires_advisory_ack_and_reason(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    ack = _advisory_ids(draft_id)
    assert ack
    monkeypatch.setattr(
        pack_draft.approval, "require_approval",
        lambda tool, args, action, execute: execute())

    no_ack = pack_draft.confirm_pack_draft(draft_id)
    assert "未确认" in no_ack and "逐项勾选" in no_ack, no_ack
    no_reason = pack_draft.confirm_pack_draft(draft_id, ack, "")
    assert "必须填写理由" in no_reason, no_reason

    ok = pack_draft.confirm_pack_draft(draft_id, ack, "已与业务确认")
    assert "已落包" in ok, ok
    saved = pack_draft._load_draft(draft_id)
    assert saved["status"] == "confirmed"
    assert saved["gap_ack"]["ids"] == sorted(ack)
    assert saved["gap_ack"]["reason"] == "已与业务确认"
    assert saved["gap_ack"]["by"] == "alice"


def test_console_confirm_gate_failure_409(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    draft = pack_draft._load_draft(draft_id)
    draft["gates"]["G3"] = {"status": "fail", "issues": ["SyntaxError: bad"]}
    pack_draft._save_draft(draft)
    monkeypatch.setattr(auth_identity, "enabled", lambda: True)
    approver = usage.Identity(username="carol", role="approver",
                              department="", auth_source="bearer")
    r = pack_draft.confirm_pack_draft_console(draft_id, approver)
    assert r["status"] == 409, r
    assert "阻断项" in r["error"]
    assert any("G3 未通过" in x for x in r["blocking"])
    assert pack_draft._load_draft(draft_id)["status"] == "pending"


def test_console_renders_gap_tabs_and_confirm_dialog():
    html = (config.PROJECT_ROOT / "web" / "console.html").read_text(
        encoding="utf-8") + "\n" + (config.PROJECT_ROOT / "web" / "assets"
        / "console" / "packs.js").read_text(encoding="utf-8") + "\n" + (
        config.PROJECT_ROOT / "web" / "assets" / "console" / "main.js").read_text(
        encoding="utf-8") + "\n" + (
        config.PROJECT_ROOT / "web" / "assets" / "console" / "console.css").read_text(
        encoding="utf-8")
    for marker in (
        "draft-tabs", "renderPackDraftGapList", "openPackDraftConfirmDialog",
        "acknowledged_gaps", "renderPackDraftThresholdTable",
        "renderPackDraftEnvTable", "confirm_blockers",
        "提示级缺口（", "确认理由", "PACK_GAP_KIND_LABELS",
        "packDraftGapKindLabel", "gap-type", "未量化标准",
    ):
        assert marker in html, marker
    list_start = html.index("function renderPackDrafts")
    list_end = html.index("async function showPackDraftDetail")
    list_body = html[list_start:list_end]
    assert "packDraftGapItems(d)" in list_body
    assert "packDraftGapKindLabel" in list_body
    label_start = html.index("function packDraftGapKindLabel")
    label_end = html.index("function packDraftGapBadge")
    label_body = html[label_start:label_end]
    assert "|| '其他'" in label_body


# ---------------------------------------------------------------- v0.49.0

def _base_update_spec():
    return {
        "name": "debt-demo",
        "version": "1.2.3",
        "description": "演示包",
        "prompt": "旧提示词",
        "permissions": ["read_data"],
        "env": {"COV_MIN": "100"},
        "requires_env": [],
        "models": [{"id": "m1", "purpose": "覆盖率预警", "thresholds": [{
            "name": "cov", "env": "COV_MIN", "expr": "cov < COV_MIN",
            "op": "<", "status": "provided",
            "source_quote": "余额覆盖率低于 120% 触发预警"}],
            "formulas": []}],
        "tools": [{"name": "check_cov", "code":
                   'def check_cov() -> str:\n    """旧"""\n'
                   '    return "old"\n'}],
        "skills": [{"name": "cov-flow", "description": "旧流程",
                    "instructions": "旧步骤"}],
    }


def _update_payload():
    payload = json.loads(_gen_payload())
    payload["description"] = "演示包"
    payload["prompt"] = "更新后的角色提示词"
    payload["tools"][0]["code"] = (
        'import os\n\ndef check_cov() -> str:\n    """新"""\n'
        '    return os.environ.get("COV_MIN", "0")\n')
    payload["skills"] = []
    return json.dumps(payload, ensure_ascii=False)


def _update_payload_without_models():
    payload = json.loads(_update_payload())
    payload["models"] = []
    return json.dumps(payload, ensure_ascii=False)


def test_diff_pack_specs():
    old = {"name": "x", "description": "旧", "prompt": "a\nb",
           "env": {"A": "1", "B": "2"},
           "models": [{"id": "m1", "thresholds": [
               {"name": "t", "expr": "x < A", "op": "<",
                "status": "provided", "env": "A"}]}],
           "tools": [{"name": "t", "code": "old"}],
           "skills": [{"name": "s", "description": "旧", "instructions": "x"}]}
    new = {"name": "x", "description": "新", "prompt": "a\nc",
           "env": {"A": "1", "C": "3"},
           "models": [{"id": "m1", "thresholds": [
               {"name": "t", "expr": "x < C", "op": "<",
                "status": "provided", "env": "C"}]}],
           "tools": [{"name": "t", "code": "new"},
                     {"name": "u", "code": "added"}],
           "skills": [{"name": "s", "description": "新", "instructions": "y"}]}
    text = pack_draft.diff_pack_specs(old, new)
    assert "描述：修改" in text
    assert "新增 `C`" in text and "删除 `B`" in text
    assert "修改 `t`" in text and "新增 `u`" in text
    assert "修改 `s`" in text
    assert "规则阈值" in text and "表达式" in text and "环境变量" in text
    assert "```diff" in text
    same = pack_draft.diff_pack_specs(old, old)
    assert "未检测到实质差异" in same
    stored = pack_draft.diff_pack_specs(
        {"name": "x", "models": []},
        {"name": "x", "models": [{"id": "m", "thresholds": [
            {"name": "t", "expr": "x < 1"}]}]})
    assert "旧包未保存规则模型" in stored


def test_update_draft_generation_confirm(drafts_dir, monkeypatch):
    from server.state import STATE
    assert "已落包" in packs.write_pack_from_spec(_base_update_spec())
    monkeypatch.setattr(STATE, "llm", _FakeLLM(_update_payload()))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(
        doc_text=DOC, target_pack="debt-demo"))
    assert "已生成包草稿" in msg and "更新既有包" in msg, msg
    draft_id = msg.split("draft_id: ")[1].split("）")[0]
    draft = pack_draft._load_draft(draft_id)
    assert draft["update_of"] == "debt-demo"
    assert draft["spec"]["version"] == "1.2.3"
    assert draft["spec"]["env"]["COV_MIN"] == "120"
    assert draft["spec"]["models"][0]["thresholds"][0]["value"] == "120"
    assert "### 更新差异" in draft["diff"]
    assert "[更新 debt-demo]" in pack_draft.list_pack_drafts()
    pv = pack_draft.preview_pack_draft(draft_id)
    assert "更新目标: packs/debt-demo" in pv and "更新差异" in pv
    monkeypatch.setattr(pack_draft.approval, "require_approval",
                        lambda tool, args, action, execute: execute())
    confirmed = pack_draft.confirm_pack_draft(
        draft_id, _advisory_ids(draft_id), "测试：更新确认")
    assert "已更新" in confirmed, confirmed
    pdir = drafts_dir.parent / "packs" / "debt-demo"
    assert "更新后的角色提示词" in (pdir / "prompt.md").read_text(
        encoding="utf-8")
    manifest = (pdir / "pack.yaml").read_text(encoding="utf-8")
    assert "version: 1.2.3" in manifest
    assert "COV_MIN: '120'" in manifest
    assert not (pdir / "skills").exists()
    assert not [p for p in (drafts_dir.parent / "packs").iterdir()
                if p.name.startswith((".tmp-", ".bak-"))]


def test_update_draft_retries_when_models_lost(drafts_dir, monkeypatch):
    from server.state import STATE
    assert "已落包" in packs.write_pack_from_spec(_base_update_spec())
    llm = _SeqLLM([_update_payload_without_models(), _update_payload()])
    monkeypatch.setattr(STATE, "llm", llm)
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(
        doc_text=DOC, target_pack="debt-demo"))
    assert "已生成包草稿" in msg, msg
    assert llm.calls == 2
    draft_id = msg.split("draft_id: ")[1].split("）")[0]
    draft = pack_draft._load_draft(draft_id)
    assert draft["spec"]["models"][0]["thresholds"][0]["env"] == "COV_MIN"
    assert not any("未保留既有规则模型" in g for g in draft["gaps"])


def test_update_draft_marks_lost_models_and_blocks_confirm(
        drafts_dir, monkeypatch):
    from server.state import STATE
    assert "已落包" in packs.write_pack_from_spec(_base_update_spec())
    monkeypatch.setattr(
        STATE, "llm", _SeqLLM([_update_payload_without_models(),
                               _update_payload_without_models()]))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(
        doc_text=DOC, target_pack="debt-demo"))
    assert "已生成包草稿" in msg, msg
    draft_id = msg.split("draft_id: ")[1].split("）")[0]
    draft = pack_draft._load_draft(draft_id)
    assert any("未保留既有规则模型" in g for g in draft["gaps"])

    monkeypatch.setattr(pack_draft.approval, "require_approval",
                        lambda tool, args, action, execute: execute())
    out = pack_draft.confirm_pack_draft(draft_id)
    assert "存在阻断项" in out and "未保留既有规则模型" in out, out
    assert pack_draft._load_draft(draft_id)["status"] == "pending"


def test_update_draft_missing_target(drafts_dir, monkeypatch):
    from server.state import STATE
    monkeypatch.setattr(STATE, "llm", _FakeLLM(_gen_payload()))
    msg = asyncio.run(pack_draft.draft_pack_from_doc(
        doc_text=DOC, target_pack="no-such-pack"))
    assert "不存在" in msg


def test_update_draft_with_doc_path_keeps_pack_name(
        drafts_dir, tmp_path, monkeypatch):
    from server.state import STATE
    assert "已落包" in packs.write_pack_from_spec(_base_update_spec())
    ws = tmp_path / "ws"
    shared = ws / "uploads" / "shared"
    shared.mkdir(parents=True)
    (shared / "upd.md").write_text(DOC, encoding="utf-8")
    monkeypatch.setattr(config, "TOOL_WORKSPACE", ws)
    monkeypatch.setattr(STATE, "llm", _FakeLLM(_update_payload()))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(
        doc_path="uploads/shared/upd.md", target_pack="debt-demo"))
    assert "已生成包草稿" in msg, msg
    draft_id = msg.split("draft_id: ")[1].split("）")[0]
    draft = pack_draft._load_draft(draft_id)
    assert draft["spec"]["name"] == "debt-demo"
    assert draft["update_of"] == "debt-demo"


def test_edit_pack_draft_owner_and_gates(drafts_dir, monkeypatch):
    from server.state import STATE
    monkeypatch.setattr(STATE, "llm", _FakeLLM(_gen_payload()))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    draft_id = _make_draft(monkeypatch)
    draft = pack_draft._load_draft(draft_id)
    spec = draft["spec"]
    spec["prompt"] = "编辑后的提示词"
    out = pack_draft.edit_pack_draft(draft_id, json.dumps(spec,
                                                            ensure_ascii=False))
    assert "已保存" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert saved["spec"]["prompt"] == "编辑后的提示词"
    assert saved["edited_by"] == "alice"
    assert saved["gates"]["G2"]["status"] == "pass"
    # 改模型：用源文档快照复检 G2；env 交叉校验进入 G1
    spec2 = saved["spec"]
    spec2["models"][0]["thresholds"][0]["env"] = "OTHER_KEY"
    out2 = pack_draft.edit_pack_draft(draft_id, spec2)
    assert "已保存" in out2 and "G1(✗)" in out2, out2
    saved2 = pack_draft._load_draft(draft_id)
    assert saved2["gates"]["G2"]["status"] == "pass"
    assert "未登记" in saved2["gates"]["G1"]["issues"][0]
    # 包名不可修改
    spec3 = dict(saved2["spec"], name="renamed")
    assert "包名不可修改" in pack_draft.edit_pack_draft(draft_id, spec3)
    # 非创建人
    bob = usage.Identity(username="bob", role="user", department="x",
                         auth_source="open")
    token = usage.current_identity.set(bob)
    try:
        assert "无权" in pack_draft.edit_pack_draft(draft_id, spec2)
    finally:
        usage.current_identity.reset(token)


def test_edit_pack_draft_normalizes_unicode_math(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    spec = pack_draft._load_draft(draft_id)["spec"]
    model = spec["models"][0]
    model["thresholds"][0]["expr"] = "cov × 2 ≤ 10"
    model["thresholds"][0]["op"] = "≤"
    out = pack_draft.edit_pack_draft(draft_id, spec)
    assert "已保存" in out, out
    saved = pack_draft._load_draft(draft_id)
    threshold = saved["spec"]["models"][0]["thresholds"][0]
    assert threshold["expr"] == "cov * 2 <= 10"
    assert threshold["op"] == "<="
    assert saved["gates"]["G5"]["status"] == "pass"


def test_edit_pack_draft_fields_and_summary(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    out = pack_draft.edit_pack_draft_fields(draft_id, [
        {"path": "models/0/thresholds/0/expr", "value": "cov < 150"},
        {"path": "env/COV_MIN", "value": "150"},
    ])
    assert "已保存：2 项字段修改" in out, out
    saved = pack_draft._load_draft(draft_id)
    threshold = saved["spec"]["models"][0]["thresholds"][0]
    assert threshold["expr"] == "cov < 150"
    assert saved["spec"]["env"]["COV_MIN"] == "150"
    assert saved["edited_by"] == "alice"
    # 模型被手工修改，G2 用草稿快照重新核对原文档
    assert saved["gates"]["G2"]["status"] == "pass"
    summary = saved["approval_summary"]
    assert "这是一个新建领域包「debt-demo」" in summary
    assert "规则阈值" in summary and "COV_MIN" in summary
    assert "审批建议：" in summary
    assert "### 审批摘要" in pack_draft.preview_text(saved)


def test_edit_pack_draft_fields_add_and_remove_threshold(
        drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    before = pack_draft._load_draft(draft_id)["spec"]["models"][0]["thresholds"]
    out = pack_draft.edit_pack_draft_fields(draft_id, [{
        "op": "add", "path": "models/0/thresholds",
        "value": {"name": "ratio_guard", "env": None,
                  "expr": "ratio > 0", "op": ">", "status": "derived",
                  "source_quote": "复核比例由人工确定"},
    }])
    assert "已保存：1 项结构调整" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert len(saved["spec"]["models"][0]["thresholds"]) == len(before) + 1
    assert saved["spec"]["models"][0]["thresholds"][-1]["name"] == "ratio_guard"
    assert saved["gates"]["G2"]["status"] == "pass"
    assert saved["gates"]["G5"]["status"] == "pass"

    out = pack_draft.edit_pack_draft_fields(draft_id, [{
        "op": "remove", "path": "models/0/thresholds/1"}])
    assert "已保存：1 项结构调整" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert len(saved["spec"]["models"][0]["thresholds"]) == len(before)
    assert all(t["name"] != "ratio_guard"
               for t in saved["spec"]["models"][0]["thresholds"])


def test_edit_pack_draft_fields_add_and_remove_model(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    out = pack_draft.edit_pack_draft_fields(draft_id, [{
        "op": "add", "path": "models",
        "value": {"id": "m2", "purpose": "新增模型",
                  "thresholds": [], "formulas": []},
    }])
    assert "已保存：1 项结构调整" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert [m["id"] for m in saved["spec"]["models"]] == ["m1", "m2"]
    assert saved["gates"]["G2"]["status"] == "pass"

    out = pack_draft.edit_pack_draft_fields(draft_id, [{
        "op": "remove", "path": "models/0"}])
    assert "已保存：1 项结构调整" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert [m["id"] for m in saved["spec"]["models"]] == ["m2"]


def test_edit_pack_draft_fields_add_tools_skills_and_env_sets(
        drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    code = ('def new_guard(value=0.0) -> str:\n'
            '    """Return guard result."""\n'
            '    return str(value)\n')
    out = pack_draft.edit_pack_draft_fields(draft_id, [
        {"op": "add", "path": "tools",
         "value": {"name": "new_guard", "code": code}},
        {"op": "add", "path": "skills",
         "value": {"name": "new-flow", "description": "新流程",
                   "instructions": "先核对再执行"}},
        {"op": "add", "path": "permissions", "value": "write_data"},
        {"op": "add", "path": "requires_env", "value": "EXTRA_FLAG"},
        {"op": "add", "path": "requires_modules", "value": "json"},
    ])
    assert "已保存：5 项结构调整" in out, out
    saved = pack_draft._load_draft(draft_id)
    spec = saved["spec"]
    assert [t["name"] for t in spec["tools"]][-1] == "new_guard"
    assert spec["skills"][-1]["name"] == "new-flow"
    assert "write_data" in spec["permissions"]
    assert "EXTRA_FLAG" in spec["requires_env"]
    assert "json" in spec["requires_modules"]
    assert saved["gates"]["G1"]["status"] == "pass"
    assert saved["gates"]["G3"]["status"] == "pass"
    assert saved["gates"]["G4"]["status"] == "skipped"

    out = pack_draft.edit_pack_draft_fields(draft_id, [
        {"op": "add", "path": "tools",
         "value": {"name": "extra_guard", "code": code}},
        {"op": "add", "path": "skills",
         "value": {"name": "third-flow", "description": "超限",
                   "instructions": "不应保存"}},
    ])
    assert "技能数不能超过 2 个" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert [t["name"] for t in saved["spec"]["tools"]] == [
        "check_cov", "new_guard"]
    assert [s["name"] for s in saved["spec"]["skills"]] == [
        "cov-flow", "new-flow"]

    out = pack_draft.edit_pack_draft_fields(draft_id, [
        {"op": "remove", "path": "tools/1"},
        {"op": "remove", "path": "skills/1"},
    ])
    assert "已保存：2 项结构调整" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert [s["name"] for s in saved["spec"]["skills"]] == ["cov-flow"]
    assert [t["name"] for t in saved["spec"]["tools"]] == ["check_cov"]


def test_edit_pack_draft_fields_rejects_bad_structure_edits(
        drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    assert "已存在同名条目" in pack_draft.edit_pack_draft_fields(
        draft_id, [{"op": "add", "path": "models",
                    "value": {"id": "m1", "thresholds": []}}])
    assert "工具名只允许" in pack_draft.edit_pack_draft_fields(
        draft_id, [{"op": "add", "path": "tools",
                    "value": {"name": "Bad-Name", "code": "x"}}])
    assert "只能追加对象" in pack_draft.edit_pack_draft_fields(
        draft_id, [{"op": "add", "path": "tools", "value": "x"}])
    assert "删除路径必须指向数组下标" in pack_draft.edit_pack_draft_fields(
        draft_id, [{"op": "remove", "path": "models/0/thresholds"}])
    assert "结构调整只支持" in pack_draft.edit_pack_draft_fields(
        draft_id, [{"op": "add", "path": "foo", "value": {}}])
    assert "不支持的编辑操作" in pack_draft.edit_pack_draft_fields(
        draft_id, [{"op": "rename", "path": "models", "value": {}}])


def test_edit_pack_draft_fields_rechecks_g2(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    bad = pack_draft.edit_pack_draft_fields(
        draft_id, [{"path": "models/0/thresholds/0/source_quote",
                    "value": "文档里没有这句话"}])
    assert "已保存" in bad, bad
    saved = pack_draft._load_draft(draft_id)
    assert saved["gates"]["G2"]["status"] == "fail"
    assert any("未命中" in i for i in saved["gates"]["G2"]["issues"])

    good = pack_draft.edit_pack_draft_fields(
        draft_id, [{"path": "models/0/thresholds/0/source_quote",
                    "value": "余额覆盖率低于 120% 触发预警"}])
    assert "已保存" in good, good
    saved = pack_draft._load_draft(draft_id)
    assert saved["gates"]["G2"]["status"] == "pass"


def test_edit_pack_draft_recomputes_gaps_after_quote_fix(
        drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    bad = pack_draft.edit_pack_draft_fields(
        draft_id, [{"path": "models/0/thresholds/0/source_quote",
                    "value": "文档里没有这句话"}])
    assert "缺口已重算" in bad, bad
    saved = pack_draft._load_draft(draft_id)
    assert any("source_quote 未在文档中命中" in g for g in saved["gaps"])
    assert any("G2 溯源未通过" in g for g in saved["gaps"])
    assert "source_quote" in saved["approval_summary"]

    good = pack_draft.edit_pack_draft_fields(
        draft_id, [{"path": "models/0/thresholds/0/source_quote",
                    "value": "余额覆盖率低于 120% 触发预警"}])
    assert "已保存" in good, good
    saved = pack_draft._load_draft(draft_id)
    assert not any("source_quote 未在文档中命中" in g for g in saved["gaps"])
    assert not any("G2 溯源未通过" in g for g in saved["gaps"])
    assert "source_quote 未在文档中命中" not in saved["approval_summary"]
    assert "G2 溯源未通过" not in saved["approval_summary"]
    assert saved["gates"]["G2"]["status"] == "pass"


def test_edit_pack_draft_recomputes_missing_threshold_gap(
        drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    before = pack_draft._load_draft(draft_id)["spec"]["models"][0]["thresholds"]
    out = pack_draft.edit_pack_draft_fields(draft_id, [{
        "op": "add", "path": "models/0/thresholds",
        "value": {"name": "manual_standard", "env": None,
                  "expr": None, "op": None, "status": "missing",
                  "source_quote": ""},
    }])
    assert "已保存" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert any("manual_standard: 文档未给出阈值" in g
               for g in saved["gaps"])

    out = pack_draft.edit_pack_draft_fields(draft_id, [{
        "op": "remove", "path": f"models/0/thresholds/{len(before)}"}])
    assert "已保存" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert not any("manual_standard" in g for g in saved["gaps"])


def test_edit_pack_draft_recomputes_deferred_standard_gap(
        drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    initial = pack_draft._load_draft(draft_id)
    assert any("文档存在未量化标准" in g for g in initial["gaps"])

    out = pack_draft.edit_pack_draft_fields(draft_id, [{
        "op": "add", "path": "models/0/thresholds",
        "value": {"name": "manual_ratio", "env": None,
                  "expr": None, "op": None, "status": "missing",
                  "source_quote": "复核比例由人工确定"},
    }])
    assert "已保存" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert not any("文档存在未量化标准" in g for g in saved["gaps"])
    assert any("manual_ratio: 文档未给出阈值" in g for g in saved["gaps"])


def test_edit_pack_draft_without_snapshot_keeps_gaps(
        drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    draft = pack_draft._load_draft(draft_id)
    old_gaps = list(draft["gaps"])
    draft["source"].pop("doc_norm", None)
    draft["source"]["path"] = "（对话粘贴）"
    pack_draft._save_draft(draft)

    out = pack_draft.edit_pack_draft_fields(
        draft_id, [{"path": "prompt", "value": "新提示词"}])
    assert "缺口未重算" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert saved["gaps"] == old_gaps


def test_edit_pack_draft_fields_g2_skipped_without_snapshot(
        drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    draft = pack_draft._load_draft(draft_id)
    draft["source"].pop("doc_norm", None)
    draft["source"]["path"] = "（对话粘贴）"
    pack_draft._save_draft(draft)

    out = pack_draft.edit_pack_draft_fields(
        draft_id, [{"path": "models/0/thresholds/0/expr", "value": "cov < 150"}])
    assert "已保存" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert saved["gates"]["G2"]["status"] == "skipped"
    assert any("快照" in i for i in saved["gates"]["G2"]["issues"])


def test_edit_pack_draft_fields_rejects_bad_paths(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    assert "包名不可修改" in pack_draft.edit_pack_draft_fields(
        draft_id, [{"path": "name", "value": "renamed"}])
    assert "数组下标越界" in pack_draft.edit_pack_draft_fields(
        draft_id, [{"path": "models/9/thresholds/0/expr", "value": "x"}])
    assert "不允许编辑字段" in pack_draft.edit_pack_draft_fields(
        draft_id, [{"path": "secrets/token", "value": "x"}])
    assert "字段不存在" in pack_draft.edit_pack_draft_fields(
        draft_id, [{"path": "models/0/unknown", "value": "x"}])
    assert "环境变量名非法" in pack_draft.edit_pack_draft_fields(
        draft_id, [{"path": "env/BAD-NAME", "value": "1"}])

    out = pack_draft.edit_pack_draft_fields(
        draft_id, [{"path": "env/COV_MIN", "value": None}])
    assert "已保存" in out, out
    assert "COV_MIN" not in pack_draft._load_draft(draft_id)["spec"]["env"]


def test_edit_pack_draft_fields_owner_only(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    bob = usage.Identity(username="bob", role="user", department="x",
                         auth_source="open")
    token = usage.current_identity.set(bob)
    try:
        out = pack_draft.edit_pack_draft_fields(
            draft_id, [{"path": "prompt", "value": "x"}])
    finally:
        usage.current_identity.reset(token)
    assert "无权" in out


def test_update_draft_field_edit_refreshes_summary(drafts_dir, monkeypatch):
    from server.state import STATE
    assert "已落包" in packs.write_pack_from_spec(_base_update_spec())
    monkeypatch.setattr(STATE, "llm", _FakeLLM(_update_payload()))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(
        doc_text=DOC, target_pack="debt-demo"))
    draft_id = msg.split("draft_id: ")[1].split("）")[0]

    out = pack_draft.edit_pack_draft_fields(
        draft_id, [{"path": "env/COV_MIN", "value": "150"}])
    assert "已保存" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert saved["spec"]["env"]["COV_MIN"] == "150"
    assert "这是一份对领域包「debt-demo」的更新草稿" in \
        saved["approval_summary"]
    assert "数值上调" in saved["approval_summary"]
    assert "COV_MIN" in saved["diff"] and "150" in saved["diff"]
    assert "### 审批摘要" in pack_draft.preview_text(saved)


def test_update_draft_struct_remove_model_blocks_confirm(
        drafts_dir, monkeypatch):
    from server.state import STATE
    assert "已落包" in packs.write_pack_from_spec(_base_update_spec())
    monkeypatch.setattr(STATE, "llm", _FakeLLM(_update_payload()))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(
        doc_text=DOC, target_pack="debt-demo"))
    draft_id = msg.split("draft_id: ")[1].split("）")[0]

    out = pack_draft.edit_pack_draft_fields(
        draft_id, [{"op": "remove", "path": "models/0"}])
    assert "已保存：1 项结构调整" in out, out
    saved = pack_draft._load_draft(draft_id)
    assert saved["spec"]["models"] == []
    assert any("未保留既有规则模型" in g for g in saved["gaps"])
    # 结构编辑允许先删，但落包层拒绝静默清空旧规则模型
    monkeypatch.setattr(pack_draft.approval, "require_approval",
                        lambda tool, args, action, execute: execute())
    blocked = pack_draft.confirm_pack_draft(draft_id)
    assert "存在阻断项" in blocked and "未保留既有规则模型" in blocked, blocked
    assert pack_draft._load_draft(draft_id)["status"] == "pending"


def test_confirm_pack_draft_passes_natural_language_summary(
        drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    captured = {}

    def fake_approval(tool, args, action, execute):
        captured.update(tool=tool, args=args, action=action)
        return execute()

    monkeypatch.setattr(pack_draft.approval, "require_approval", fake_approval)
    out = pack_draft.confirm_pack_draft(
        draft_id, _advisory_ids(draft_id), "测试：确认摘要")
    assert "已落包" in out, out
    assert captured["tool"] == "create_pack"
    summary = captured["args"]["summary"]
    assert captured["args"]["acknowledged_gaps"]
    assert captured["args"]["gap_reason"] == "测试：确认摘要"
    assert "debt-demo" in summary
    assert "规则阈值" in summary and "审批建议" in summary


def test_console_edit_detail_and_update_fields(drafts_dir, monkeypatch):
    draft_id = _make_draft(monkeypatch)
    monkeypatch.setattr(auth_identity, "enabled", lambda: True)
    owner = usage.Identity(username="alice", role="user", department="it",
                           auth_source="bearer")
    d = pack_draft.draft_detail(draft_id, owner)
    assert d["status"] == 200
    assert d["draft"]["can_edit"] is True
    assert d["draft"]["spec"]["name"] == "debt-demo"
    approver = usage.Identity(username="carol", role="approver",
                              department="", auth_source="bearer")
    assert pack_draft.draft_detail(draft_id, approver)["draft"]["can_edit"] is False


def test_conversation_edit_tool_registered():
    from server import tools_admin
    names = {t.name for t in tools_admin.builtin_langchain_tools()}
    assert "edit_pack_draft" in names


def test_console_renders_pack_draft_editor():
    html = (config.PROJECT_ROOT / "web" / "console.html").read_text(
        encoding="utf-8") + "\n" + (config.PROJECT_ROOT / "web" / "assets"
        / "console" / "main.js").read_text(encoding="utf-8") + "\n" + (
        config.PROJECT_ROOT / "web" / "assets" / "console" / "console.css").read_text(
        encoding="utf-8")
    assert "packDraftSaveSpec" in html
    assert "d.update_of" in html
    assert "packUpdateGenerate" in html
    assert "/api/pack-drafts/update" in html


def test_console_renders_field_editor_and_approval_summary():
    html = (config.PROJECT_ROOT / "web" / "console.html").read_text(
        encoding="utf-8") + "\n" + (config.PROJECT_ROOT / "web" / "assets"
        / "console" / "main.js").read_text(encoding="utf-8") + "\n" + (
        config.PROJECT_ROOT / "web" / "assets" / "console" / "console.css").read_text(
        encoding="utf-8")
    assert "packDraftSaveFields" in html
    assert "renderPackDraftFieldEditor" in html
    assert "approval-summary" in html
    assert "/fields" in html
    assert "保存字段修改并复检" in html
    assert "renderPackDraftStructEditor" in html
    assert "packDraftStructApply" in html
    assert "结构编辑（增删模型 / 阈值 / 公式 / 工具 / 技能）" in html
    assert "生成耗时" in html
    assert "packDraftDuration" in html
    assert "生成指标：" in html


def test_fields_route_maps_edit_failure(monkeypatch):
    from types import SimpleNamespace
    from server.routes import pack_drafts as routes
    monkeypatch.setattr(
        pack_draft_editing, "edit_pack_draft_fields",
        lambda draft_id, edits: "编辑失败：数组下标越界")

    async def _json():
        return {"edits": [{"path": "models/9/expr", "value": "x"}]}

    req = SimpleNamespace(
        json=_json,
        state=SimpleNamespace(
            user={"username": "alice", "role": "admin"},
            auth_via="bearer"))
    resp = asyncio.run(routes.pack_draft_edit_fields(
        req, "pkd-0123456789abcdef"))
    assert resp.status_code == 400
    assert "数组下标越界" in resp.body.decode("utf-8")


def test_console_confirm_route_reloads_graph(monkeypatch):
    from types import SimpleNamespace
    from server.routes import pack_drafts as routes
    from server import tools_admin
    calls = []
    monkeypatch.setattr(auth_identity, "enabled", lambda: True)
    monkeypatch.setattr(
        pack_draft_console, "confirm_pack_draft_console",
        lambda draft_id, ident, ack, reason: {"status": 200, "message": "ok"})
    monkeypatch.setattr(
        tools_admin, "_reload_graph", lambda: calls.append("reload"))
    req = SimpleNamespace(
        state=SimpleNamespace(
            user={"username": "carol", "role": "approver"},
            auth_via="bearer"))
    resp = asyncio.run(routes.pack_draft_confirm(
        req, "pkd-0123456789abcdef"))
    assert resp.status_code == 200
    assert calls == ["reload"]


# ---------------------------------------------------------------- v0.57.0 加固

def test_boolean_constant_exprs_downgraded_with_single_gap():
    spec = _spec()
    model = spec["models"][0]
    model["thresholds"].append({
        "name": "payment_blocked", "env": None,
        "expr": "payment_allowed == False", "op": "==",
        "status": "derived", "source_quote": "复核比例由人工确定"})
    model["formulas"] = [
        {"name": "payment_allowed", "expr": "True", "status": "derived",
         "source_quote": "复核比例由人工确定"},
        {"name": "ratio_value", "expr": "a / b", "status": "derived",
         "source_quote": "复核比例由人工确定"},
    ]
    out, gaps = pack_draft._postprocess_spec(spec, pack_draft._norm_ws(DOC))
    threshold = out["models"][0]["thresholds"][3]
    formulas = out["models"][0]["formulas"]
    assert threshold["expr"] is None and threshold["status"] == "missing"
    assert threshold["env"] is None
    assert formulas[0]["expr"] is None and formulas[0]["status"] == "missing"
    assert formulas[1]["expr"] == "a / b" and formulas[1]["status"] == "derived"
    assert pack_draft.gate_formula(out)["status"] == "pass"
    bool_gaps = [g for g in gaps if "布尔常量" in g]
    assert len(bool_gaps) == 1 and "2 条" in bool_gaps[0]
    # 布尔降级不再重复报「文档未给出」
    assert sum("payment_blocked" in g for g in gaps) == 0
    assert sum("公式 payment_allowed" in g for g in gaps) == 0


def test_percent_threshold_backfilled_from_doc_once():
    doc = "服务费率按合同金额的 0.05% 收取，单笔最低 100 元。"
    doc_norm = pack_draft._norm_ws(doc)
    spec = {
        "name": "fee-demo", "description": "d", "prompt": "p", "env": {},
        "models": [{
            "id": "fee", "purpose": "p", "thresholds": [],
            "formulas": [{
                "name": "fee_amount", "expr": "amount * 0.0005",
                "status": "derived",
                "source_quote": "服务费率按合同金额的 0.05% 收取"}],
        }],
        "tools": [], "skills": [],
    }
    out, gaps = pack_draft._postprocess_spec(spec, doc_norm)
    thresholds = out["models"][0]["thresholds"]
    assert len(thresholds) == 1
    assert thresholds[0]["value"] == "0.0005"
    assert thresholds[0]["status"] == "provided"
    assert thresholds[0]["env"] == "PCT_0_05"
    assert out["env"] == {"PCT_0_05": "0.0005"}
    assert "0.05%" in thresholds[0]["source_quote"]
    assert "0.05%" not in (" ".join(gaps))
    assert pack_draft.gate_traceability(out, doc_norm)["status"] == "pass"
    again, _ = pack_draft._postprocess_spec(out, doc_norm)
    assert len(again["models"][0]["thresholds"]) == 1


def test_ensure_import_adds_os_after_docstring_and_future():
    code = 'def f() -> str:\n    """d"""\n    return os.environ.get("X", "0")\n'
    fixed = pack_draft._ensure_import(code, "os")
    assert fixed.startswith("import os\n")
    assert fixed.count("import os") == 1
    assert pack_draft._ensure_import(fixed, "os") == fixed

    with_future = ('"""doc"""\nfrom __future__ import annotations\n'
                   'def g():\n    return os.getenv("X")\n')
    lines = pack_draft._ensure_import(with_future, "os").splitlines()
    assert lines[0] == '"""doc"""'
    assert lines[1].startswith("from __future__")
    assert lines[2] == "import os"

    imported = "import os\nx = os.environ\n"
    assert pack_draft._ensure_import(imported, "os") == imported
    assert pack_draft._ensure_import("x = 1\n", "os").strip() == "x = 1"


def test_postprocess_deferred_standard_adds_gap():
    doc = ("一线城市住宿费标准为每人每晚不超过 600 元。"
           "二线城市住宿标准由各单位根据当地情况自行确定，本规范不作统一规定。")
    spec = {
        "name": "travel-demo", "description": "d", "prompt": "p",
        "env": {}, "tools": [], "skills": [],
        "models": [{"id": "travel", "purpose": "p", "thresholds": [
            {"name": "tier1_hotel", "env": "TIER1", "value": "600",
             "expr": "600", "op": "<=", "status": "provided",
             "source_quote": "一线城市住宿费标准为每人每晚不超过 600 元"},
        ], "formulas": []}],
    }
    _, gaps = pack_draft._postprocess_spec(spec, pack_draft._norm_ws(doc))
    deferred = [g for g in gaps if "文档存在未量化标准" in g]
    assert len(deferred) == 1 and "二线城市" in deferred[0]


def test_postprocess_deferred_standard_not_duplicated_by_missing_threshold():
    quote = "二线城市住宿标准由各单位根据当地情况自行确定，本规范不作统一规定"
    doc = "一线城市 600 元。" + quote + "。"
    spec = {
        "name": "travel-demo", "description": "d", "prompt": "p",
        "env": {}, "tools": [], "skills": [],
        "models": [{"id": "travel", "purpose": "p", "thresholds": [
            {"name": "tier2_hotel", "env": None, "expr": None, "op": None,
             "status": "missing", "source_quote": quote},
        ], "formulas": []}],
    }
    _, gaps = pack_draft._postprocess_spec(spec, pack_draft._norm_ws(doc))
    assert any("文档未给出阈值" in g for g in gaps)
    assert not any("文档存在未量化标准" in g for g in gaps)


def test_postprocess_deferred_standard_survives_broad_provided_quote():
    doc = ("一线城市住宿费标准为每人每晚不超过 600 元。"
           "二线城市住宿标准由各单位根据当地情况自行确定，本规范不作统一规定。")
    spec = {
        "name": "travel-demo", "description": "d", "prompt": "p",
        "env": {}, "tools": [], "skills": [],
        "models": [{"id": "travel", "purpose": "p", "thresholds": [
            {"name": "tier1_hotel", "env": "TIER1", "value": "600",
             "expr": "600", "op": "<=", "status": "provided",
             "source_quote": doc},
        ], "formulas": []}],
    }
    _, gaps = pack_draft._postprocess_spec(spec, pack_draft._norm_ws(doc))
    assert any("文档存在未量化标准" in g for g in gaps)


def test_generation_retries_code_syntax_error(drafts_dir, monkeypatch):
    from server.state import STATE
    bad = json.loads(_gen_payload())
    bad["tools"][0]["code"] = 'def check_cov(:\n    """检查"""\n'
    llm = _SeqLLM([json.dumps(bad, ensure_ascii=False), _gen_payload()])
    monkeypatch.setattr(STATE, "llm", llm)
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    assert "已生成包草稿" in msg, msg
    assert llm.calls == 2
    draft = pack_draft._load_draft(msg.split("draft_id: ")[1].split("）")[0])
    assert draft["gates"]["G3"]["status"] == "pass"
    assert not any("语法错误" in g for g in draft["gaps"])


def test_generation_code_syntax_error_twice_records_gap(drafts_dir, monkeypatch):
    from server.state import STATE
    bad = json.loads(_gen_payload())
    bad["tools"][0]["code"] = 'def check_cov(:\n    """检查"""\n'
    llm = _SeqLLM([json.dumps(bad, ensure_ascii=False)])
    monkeypatch.setattr(STATE, "llm", llm)
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    assert "已生成包草稿" in msg, msg
    assert llm.calls == 2
    draft = pack_draft._load_draft(msg.split("draft_id: ")[1].split("）")[0])
    assert draft["gates"]["G3"]["status"] == "fail"
    assert any("工具代码语法错误" in g for g in draft["gaps"])


def test_parse_spec_output_tries_all_code_blocks():
    payload = {"name": "demo", "models": []}
    output = ("先说明一下：\n```json\n{\"broken\": \n```\n"
              "修正版：\n```json\n" + json.dumps(payload) + "\n```")
    parsed, err = pack_draft._parse_spec_output(output)
    assert parsed == payload and err == ""
    assert pack_draft._parse_spec_output("完全不是 JSON")[0] is None


def test_generation_bad_json_gets_extra_retry(drafts_dir, monkeypatch):
    from server.state import STATE
    llm = _SeqLLM(["这不是 JSON", "还是不是", _gen_payload()])
    monkeypatch.setattr(STATE, "llm", llm)
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    assert "已生成包草稿" in msg, msg
    assert llm.calls == 3
    draft = pack_draft._load_draft(msg.split("draft_id: ")[1].split("）")[0])
    assert draft["metrics"]["calls"] == 3
    assert len(draft["metrics"]["attempts"]) == 3


def test_generation_bad_json_three_times_no_draft(drafts_dir, monkeypatch):
    from server.state import STATE
    llm = _SeqLLM(["x", "y", "z"])
    monkeypatch.setattr(STATE, "llm", llm)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    assert "解析失败" in msg
    assert llm.calls == 3
    assert list(drafts_dir.glob("*.json")) == []


def test_generation_repairs_missing_os_import(drafts_dir, monkeypatch):
    from server.state import STATE
    payload = json.loads(_gen_payload())
    payload["tools"][0]["code"] = (
        'def check_cov() -> str:\n    """检查"""\n'
        '    return os.environ.get("COV_MIN", "0")\n')
    monkeypatch.setattr(
        STATE, "llm", _FakeLLM(json.dumps(payload, ensure_ascii=False)))
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    assert "已生成包草稿" in msg, msg
    draft = pack_draft._load_draft(msg.split("draft_id: ")[1].split("）")[0])
    code = draft["spec"]["tools"][0]["code"]
    assert code.startswith("import os\n")
    assert draft["gates"]["G3"]["status"] == "pass"


def _bad_g2_payload():
    payload = json.loads(_gen_payload())
    payload["models"][0]["formulas"] = [{
        "name": "overspend_amount", "expr": "budget - spent",
        "status": "derived", "source_quote": "预算超支金额的计算方式"}]
    return json.dumps(payload, ensure_ascii=False)


def test_generation_g2_failure_retries_once(drafts_dir, monkeypatch):
    from server.state import STATE
    good = json.loads(_gen_payload())
    good["models"][0]["formulas"] = [{
        "name": "overspend_amount", "expr": "budget - spent",
        "status": "derived", "source_quote": "复核比例由人工确定"}]
    llm = _SeqLLM([_bad_g2_payload(),
                   json.dumps(good, ensure_ascii=False)])
    monkeypatch.setattr(STATE, "llm", llm)
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    assert "已生成包草稿" in msg, msg
    assert llm.calls == 2
    draft = pack_draft._load_draft(msg.split("draft_id: ")[1].split("）")[0])
    assert draft["gates"]["G2"]["status"] == "pass"
    assert not any("G2" in g for g in draft["gaps"])


def test_generation_g2_failure_twice_records_gap_keeps_quote(
        drafts_dir, monkeypatch):
    from server.state import STATE
    bad = _bad_g2_payload()
    llm = _SeqLLM([bad, bad])
    monkeypatch.setattr(STATE, "llm", llm)
    monkeypatch.setattr(pack_draft.custom_tools, "_sandbox_up", lambda: False)
    msg = asyncio.run(pack_draft.draft_pack_from_doc(doc_text=DOC))
    assert "已生成包草稿" in msg, msg
    assert llm.calls == 2
    draft = pack_draft._load_draft(msg.split("draft_id: ")[1].split("）")[0])
    assert draft["gates"]["G2"]["status"] == "fail"
    assert any("G2 溯源回灌后仍未通过" in g for g in draft["gaps"])
    formula = draft["spec"]["models"][0]["formulas"][0]
    assert formula["source_quote"] == "预算超支金额的计算方式"
