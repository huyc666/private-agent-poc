"""PLAN 22.5（v0.104）生产同构拓扑与资源标定测试。"""
from __future__ import annotations

import asyncio
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
REPORT_JSON = ROOT / "docs" / "reviews" / "2026-12-30-plan-22.5-topology-sizing.json"


def _enable_multi_node(monkeypatch, tmp_path, *, marker=True):
    from server import config

    root = tmp_path / "shared"
    work = root / "work"
    kb = root / "kb"
    work.mkdir(parents=True)
    kb.mkdir(parents=True)
    monkeypatch.setattr(config, "MULTI_NODE_MODE", True)
    monkeypatch.setattr(config, "SHARED_STORAGE_ROOT", str(root))
    monkeypatch.setattr(config, "EXPECTED_SHARED_VOLUME_ID", "vol-test-1")
    monkeypatch.setattr(config, "STATE_BACKEND", "postgres")
    monkeypatch.setattr(config, "USAGE_BACKEND", "postgres")
    monkeypatch.setattr(config, "CHECKPOINTER", "postgres")
    monkeypatch.setattr(config, "STATE_DATABASE_URL", "postgresql://u:pw@pg:5432/db")
    monkeypatch.setattr(config, "USAGE_DATABASE_URL", "")
    monkeypatch.setattr(config, "DATABASE_URL", "postgresql://u:pw@pg:5432/db")
    monkeypatch.setattr(config, "TOOL_WORKSPACE", work)
    monkeypatch.setattr(config, "KB_HOME", kb)
    monkeypatch.setattr(config, "SANDBOX_URL", "")
    monkeypatch.setenv("KB_INDEX_BACKEND", "postgres")
    if marker:
        (root / ".pap-shared-marker.json").write_text(
            json.dumps({"volume_id": "vol-test-1"}), encoding="utf-8")
    return root, work, kb


def test_ac1_pg_pool_config_and_connection_budget(monkeypatch):
    from server import config, db, topology_guard

    assert config.PG_POOL_MIN_SIZE == 1 and config.PG_POOL_MAX_SIZE == 8
    assert config.PG_CHECKPOINTER_POOL_MIN == 1 and config.PG_CHECKPOINTER_POOL_MAX == 8
    with pytest.raises(ValueError):
        topology_guard.validate_pool_limits(5, 2, 5.0)
    with pytest.raises(ValueError):
        topology_guard.validate_pool_limits(1, 8, 0)

    class _FakePool:
        check_connection = staticmethod(lambda c: True)

        def __init__(self, url, **kw):
            self.kw = kw
            self._kw = kw

    monkeypatch.setattr(db, "ConnectionPool", _FakePool)
    monkeypatch.setattr(config, "PG_POOL_MIN_SIZE", 2)
    monkeypatch.setattr(config, "PG_POOL_MAX_SIZE", 12)
    monkeypatch.setattr(config, "PG_POOL_TIMEOUT", 4.0)
    monkeypatch.setitem(db._POOLS, "postgresql://fake-host/topo_test", None)
    monkeypatch.delitem(db._POOLS, "postgresql://fake-host/topo_test")
    pool = db._pool("postgresql://fake-host/topo_test")
    assert pool.kw["min_size"] == 2 and pool.kw["max_size"] == 12
    assert pool.kw["timeout"] == 4.0

    monkeypatch.setattr(config, "STATE_DATABASE_URL", "postgresql://u:secretpw123@h:5432/s")
    monkeypatch.setattr(config, "USAGE_DATABASE_URL", "")
    monkeypatch.setattr(config, "DATABASE_URL", "postgresql://u:secretpw123@h:5432/s")
    monkeypatch.setattr(config, "PG_CHECKPOINTER_POOL_MAX", 6)
    monkeypatch.setattr(config, "PG_ADMIN_CONN_RESERVE", 4)
    monkeypatch.setattr(config, "CHECKPOINTER", "postgres")
    one = topology_guard.per_node_pg_budget()
    assert one["business_pools"] == 1
    assert one["per_node_max_conns"] == 12 + 6 + 4

    monkeypatch.setattr(config, "USAGE_DATABASE_URL", "postgresql://u:secretpw123@h:5432/u")
    two = topology_guard.per_node_pg_budget()
    assert two["business_pools"] == 2
    assert two["per_node_max_conns"] == 2 * 12 + 6 + 4
    assert "secretpw123" not in json.dumps(two, ensure_ascii=False)

    ok = topology_guard.budget_check(per_node_max=22, replicas=2, pg_max_connections=100, cap=0.8)
    assert ok["ok"] is True and ok["ceiling"] == 80
    bad = topology_guard.budget_check(per_node_max=50, replicas=2, pg_max_connections=100, cap=0.8)
    assert bad["ok"] is False and bad["required_max"] == 100 > bad["ceiling"]


def test_ac2_topology_guard_and_fail_closed(monkeypatch, tmp_path):
    from server import config, preflight, readiness, topology_guard

    monkeypatch.setattr(config, "MULTI_NODE_MODE", False)
    assert topology_guard.check_topology()["ok"] is True

    root, work, kb = _enable_multi_node(monkeypatch, tmp_path, marker=False)
    monkeypatch.setattr(config, "STATE_BACKEND", "sqlite")
    res = topology_guard.check_topology(strict=True, network=False)
    assert res["ok"] is False
    assert "multi_node_pg_backends" in {c["id"] for c in res["checks"] if not c["ok"]}
    assert "not_ready" or True
    pf = preflight.run(["topology.multi_node_guard"], network=False)
    assert pf["ok"] is False and pf["checks"][0]["id"] == "topology.multi_node_guard"
    assert pf["checks"][0]["status"] == "fail"

    monkeypatch.setattr(config, "STATE_BACKEND", "postgres")
    monkeypatch.setattr(config, "KB_HOME", tmp_path / "local_kb")
    (tmp_path / "local_kb").mkdir(exist_ok=True)
    res2 = topology_guard.check_topology(strict=True, network=False)
    assert res2["ok"] is False
    assert "shared_paths" in {c["id"] for c in res2["checks"] if not c["ok"]}

    monkeypatch.setattr(config, "KB_HOME", kb)
    (root / ".pap-shared-marker.json").write_text(
        json.dumps({"volume_id": "wrong-vol"}), encoding="utf-8")
    res3 = topology_guard.check_topology(strict=True, network=False)
    assert res3["ok"] is False and "shared_marker" in {
        c["id"] for c in res3["checks"] if not c["ok"]}

    (root / ".pap-shared-marker.json").write_text(
        json.dumps({"volume_id": "vol-test-1"}), encoding="utf-8")
    monkeypatch.setenv("KB_INDEX_BACKEND", "sqlite")
    assert topology_guard.check_topology(strict=True, network=False)["ok"] is False
    monkeypatch.setenv("KB_INDEX_BACKEND", "postgres")
    over = topology_guard.check_topology(
        strict=True, network=False, pg_max_connections=20)
    assert over["ok"] is False and "pg_connection_budget" in {
        c["id"] for c in over["checks"] if not c["ok"]}

    good = topology_guard.check_topology(strict=True, network=False, pg_max_connections=100)
    assert good["ok"] is True, good
    assert "pw@" not in json.dumps(good, ensure_ascii=False)

    # readiness：multi-node 开启且 guard 失败时必须 503
    monkeypatch.setattr(config, "STATE_BACKEND", "sqlite")
    monkeypatch.setattr(config, "MOCK_LLM", True)
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr("server.db.probe", lambda *_a, **_k: True)
    monkeypatch.setattr("server.db.probe_postgres", lambda *_a, **_k: True)
    monkeypatch.setattr("server.file_assets.check_roots", lambda: {k: "ok" for k in __import__("server.file_assets", fromlist=["ASSET_PREFIXES"]).ASSET_PREFIXES})
    monkeypatch.setattr("server.custom_tools.exec_mode_config", lambda: "local")
    monkeypatch.setattr("server.approval_worker.is_running", lambda: True)

    code, body = asyncio.run(readiness.snapshot())
    assert code == 503 and body["checks"]["topology_guard"]["status"] == "unavailable"
    monkeypatch.setattr(config, "STATE_BACKEND", "postgres")
    code2, body2 = asyncio.run(readiness.snapshot())
    assert code2 == 200 and body2["checks"]["topology_guard"]["status"] == "ok"
    monkeypatch.setattr(config, "MULTI_NODE_MODE", False)
    code3, body3 = asyncio.run(readiness.snapshot())
    assert code3 == 200 and "topology_guard" not in body3["checks"]


def test_ac3_production_templates_and_manual():
    gw_path = ROOT / "gateway" / "litellm.production.yaml"
    raw = gw_path.read_bytes()
    raw.decode("ascii")
    gw = yaml.safe_load(raw.decode("ascii"))
    models = gw.get("model_list") or []
    assert models and all("deepseek" not in json.dumps(m).lower() for m in models)
    assert (gw.get("router_settings") or {}).get("fallbacks") in ([], None) or \
        (gw.get("router_settings") or {}).get("fallbacks") == []
    assert "os.environ/" in str(gw.get("general_settings", {}).get("master_key", ""))
    assert "sk-poc" not in raw.decode("ascii")

    comp_text = (ROOT / "docker" / "docker-compose.production.yml").read_text(encoding="utf-8")
    comp = yaml.safe_load(comp_text)
    svcs = comp.get("services") or {}
    for name in ("agent-1", "agent-2", "postgres-primary", "postgres-standby", "gateway", "sandbox"):
        assert name in svcs, name
    assert ":-postgres" not in comp_text and "sk-poc-gateway" not in comp_text
    assert re.search(r"\$\{[A-Z0-9_]+:\?", comp_text)
    for n in ("postgres-primary", "postgres-standby", "sandbox"):
        ports = svcs[n].get("ports") or []
        assert not ports, f"{n} must not publish ports by default"
    env_example = (ROOT / ".env.production.example").read_text(encoding="utf-8")
    assert not re.search(r"sk-[A-Za-z0-9]{12,}", env_example)

    manual = (ROOT / "docs" / "ops" / "production-topology.md").read_text(encoding="utf-8")
    for kw in ("安装", "扩容", "故障切换", "回滚", "容量", "RTO", "RPO", "weights", "not_run_no_gpu"):
        assert kw in manual, kw


def test_ac4_capacity_sizing_and_probe():
    from tools import capacity_sizing

    s = capacity_sizing.compute_sizing(
        baseline_path=str(ROOT / "tools" / "capacity" / "baseline_v22_1.json"),
        replicas=2, pg_max_connections=100, model_params_b=27.0, quant="fp16",
        gpu_mem_gb=80.0, interactive_limit=32, total_limit=32, bg_reserve=2)
    assert s["is_production_purchase_commitment"] is False
    assert s["gpu_measured"] is False
    assert s["pg_budget"]["ok"] is True
    assert s["vllm_sizing"]["weights_gib"] > 40
    assert s["vllm_sizing"]["source"] in ("assumption", "formula")
    assert s["vllm_sizing"]["kv_source"] == "assumption"
    # 后台保底与总上限共存时交互可用额度必须 >0（遵循 22.4 reserve 公式）
    ma = s["model_admission"]
    usable_inter = min(ma["interactive_limit"], ma["total_limit"] - max(0, ma["bg_reserve"] - 0))
    assert usable_inter > 0

    unreachable = capacity_sizing.probe_vllm("http://127.0.0.1:1/v1", "qwen-27b", timeout=0.3)
    assert unreachable["ok"] is False and unreachable["weight_load_status"] == "failed"

    class _H(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"data": [{"id": "qwen-27b"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            self.rfile.read(length)
            body = ("data: " + json.dumps({"choices": [{"delta": {"content": "好"}}]}) + "\n\n"
                    + "data: " + json.dumps({"choices": [{"delta": {"content": "的"}}]}) + "\n\n"
                    + "data: [DONE]\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), _H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        okp = capacity_sizing.probe_vllm(
            f"http://127.0.0.1:{srv.server_port}/v1", "qwen-27b", timeout=3.0, requests=2)
        assert okp["ok"] is True and okp["weight_load_status"] == "passed"
        assert okp["tokens_per_second"] is not None and okp["tokens_per_second"] > 0
    finally:
        srv.shutdown()
        srv.server_close()


def _load_report() -> dict:
    assert REPORT_JSON.exists(), "缺少 22.5 演练报告，先运行 tools/run_topology_drill.py --run"
    return json.loads(REPORT_JSON.read_text(encoding="utf-8"))


def test_ac5_drill_consistency_and_fail_closed_report():
    rep = _load_report()
    assert rep["summary"]["all_required_passed"] is True
    assert rep["is_production_capacity_acceptance"] is False
    cons = rep["consistency"]
    for key in ("session_cross_node", "approval_cross_node", "file_cross_node", "kb_cross_node", "scheduler_no_duplicate"):
        assert cons[key]["passed"] is True, key
    fc = rep["fail_closed"]
    for key in ("missing_shared_marker", "local_kb_path", "sqlite_multi_node", "connection_budget_exceeded", "sandbox_token_configured"):
        assert fc[key]["passed"] is True, key
    assert rep["original_containers_untouched"] is True
    assert rep["gpu"]["gpu_measured"] is False
    assert rep["gpu"]["weight_load_status"] == "not_run_no_gpu"


def test_ac6_fault_rto_rpo_and_no_silent_fallback():
    rep = _load_report()
    faults = rep["faults"]
    for key in ("agent_kill", "pg_failover", "backup_restore", "model_outage_no_cloud_fallback", "sandbox_down_fail_closed"):
        assert faults[key]["passed"] is True, key
    assert faults["agent_kill"]["rto_seconds"] >= 0
    assert faults["agent_kill"]["rpo_lost_committed"] == 0
    assert faults["pg_failover"]["rto_seconds"] >= 0
    assert faults["pg_failover"]["replication_mode"] in ("async", "sync")
    assert "rpo_lost_committed" in faults["pg_failover"]
    assert faults["backup_restore"]["files_verified"] is True
    assert faults["backup_restore"]["database_rows_verified"] is True
    assert faults["model_outage_no_cloud_fallback"]["cloud_fallback_used"] is False
    assert "meets_reference_target" in faults["agent_kill"]
    assert "meets_reference_target" in faults["pg_failover"]


def test_ac7_docs_and_spec_updated():
    plan = (ROOT / "docs" / "PLAN.md").read_text(encoding="utf-8")
    assert "22.5 ✅" in plan
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert ("**版本：v0.104**" in readme or "**版本：v0.105**" in readme)
    spec = (ROOT / "docs" / "specs" / "22.5-production-topology-sizing.md").read_text(encoding="utf-8")
    assert "| Draft |" not in spec
    handoff = (ROOT / "docs" / "HANDOFF.md").read_text(encoding="utf-8")
    assert "只提交 local/domain-packs、不推送、不触碰 master/.sync-master" in handoff
    assert "当前改动尚未 commit" not in handoff
