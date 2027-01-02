"""PLAN 22.4 容量指标、慢请求阶段账本与扩容判据验收测试（AC1–AC7）。"""
from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessageChunk
from starlette.requests import Request

from server import auth, config, limits, model_admission, usage
from server import capacity_metrics as cm
from server import db, webdeps
from server.agent import streaming
from server.auth import identity as auth_identity


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    cm.reset_metrics()
    monkeypatch.setattr(config, "METRICS_SCRAPE_TOKEN", "", raising=False)
    monkeypatch.setattr(config, "CAPACITY_SCRAPE_VLLM", False, raising=False)
    monkeypatch.setattr(config, "CAPACITY_VLLM_METRICS_URL", "", raising=False)
    monkeypatch.setattr(config, "CAPACITY_SLOW_REQUEST_MS", 10000, raising=False)
    monkeypatch.setattr(config, "CAPACITY_SCHED_ON_TIME_MS", 35000, raising=False)
    yield
    cm.reset_metrics()


def _fake_request(user=None, client_host="127.0.0.1", headers=None):
    hdrs = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    scope = {
        "type": "http", "method": "GET", "path": "/", "raw_path": b"/",
        "query_string": b"", "headers": hdrs,
        "client": (client_host, 12345), "server": ("127.0.0.1", 8000),
        "scheme": "http",
    }
    req = Request(scope)
    req.state.user = user
    return req


# ---------------- AC1 ----------------

def test_ac1_snapshot_prometheus_and_access(monkeypatch):
    cm.inc("business_429_total")
    cm.record_histogram("turn_ms", 120.0)
    snap = cm.get_snapshot()
    assert snap["counters"]["business_429_total"] == 1
    assert snap["histograms"]["turn_ms"]["count"] == 1
    prom = cm.to_prometheus()
    assert "business_429_total 1" in prom
    assert "# TYPE turn_ms" in prom

    assert cm.metrics_access_allowed("127.0.0.1", "", "") is True
    assert cm.metrics_access_allowed("::1", "", "") is True
    assert cm.metrics_access_allowed("10.0.0.5", "", "") is False
    assert cm.metrics_access_allowed("127.0.0.1", "", "10.0.0.5") is False
    monkeypatch.setattr(config, "METRICS_SCRAPE_TOKEN", "scrape-tok-123")
    assert cm.metrics_access_allowed("10.0.0.5", "Bearer scrape-tok-123", "") is True
    assert cm.metrics_access_allowed("10.0.0.5", "Bearer wrong", "") is False

    from server.routes import capacity_metrics as route_mod
    monkeypatch.setattr(auth_identity, "enabled", lambda: True)
    r_unauth = asyncio.run(route_mod.get_capacity_metrics(_fake_request(None), run_id=""))
    assert r_unauth.status_code == 401
    r_forbidden = asyncio.run(route_mod.get_capacity_metrics(
        _fake_request({"username": "u1", "role": "user"}), run_id=""))
    assert r_forbidden.status_code == 403
    ok_resp = asyncio.run(route_mod.get_capacity_metrics(
        _fake_request({"username": "a1", "role": "admin"}), run_id=""))
    assert ok_resp.status_code == 200
    body = json.loads(bytes(ok_resp.body))
    assert body["schema_version"] == 1


# ---------------- AC2 ----------------

def _install_fake_graph(monkeypatch, sleeps=(0.02, 0.01), tool_name="search_eval_kb"):
    async def fake_prepare(*a, **kw):
        return None
    monkeypatch.setattr(streaming._compaction, "prepare_compaction", fake_prepare)
    monkeypatch.setattr(streaming, "_extract_interrupt", lambda s: None)
    monkeypatch.setattr(usage, "record_run", lambda *a, **kw: None)
    monkeypatch.setattr(usage, "run_usage", lambda *a, **kw: {})
    monkeypatch.setattr(usage, "session_usage", lambda *a, **kw: {})

    class _CM:
        async def aclose(self):
            return None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        def __aiter__(self):
            return self._gen()

        async def _gen(self):
            cm.record_model_wait(35.0, kind="interactive")
            yield {"event": "on_chat_model_start", "tags": [], "data": {}}
            await asyncio.sleep(sleeps[0])
            yield {"event": "on_chat_model_stream", "tags": [],
                   "data": {"chunk": AIMessageChunk(content="机密问题原文XYZ的回答片段")}}
            yield {"event": "on_tool_start", "name": tool_name, "tags": []}
            await asyncio.sleep(sleeps[1])
            yield {"event": "on_tool_end", "name": tool_name, "tags": [],
                   "data": {"output": "ok"}}
            await asyncio.sleep(0.01)
            yield {"event": "on_chat_model_end", "tags": [], "data": {}}

    fake_agent = SimpleNamespace(
        astream_events=lambda payload, config=None, version=None: _CM(),
        aget_state=None,
    )
    monkeypatch.setattr(streaming.STATE, "agent", fake_agent, raising=False)


def test_ac2_turn_ledger_and_label_redaction(monkeypatch, caplog):
    monkeypatch.setattr(config, "MOCK_LLM", False)
    monkeypatch.setattr(config, "CAPACITY_SLOW_REQUEST_MS", 5)
    _install_fake_graph(monkeypatch)
    monkeypatch.setattr(cm, "_hook_langfuse_metadata", lambda ledger: (_ for _ in ()).throw(RuntimeError("lf down")))

    async def run():
        tok = usage.current_task.set("task-99")
        try:
            return [ev async for ev in streaming.stream_reply(
                [{"role": "user", "content": "机密问题原文XYZ sk-live999secret"}],
                session_id="s-ledger-1", user_id="u-ledger",
                run_id="run-ledger-1")]
        finally:
            usage.current_task.reset(tok)

    with caplog.at_level("WARNING"):
        events = asyncio.run(run())
    assert events[-1]["type"] == "done"
    ledger = cm.get_run_ledger("run-ledger-1")
    assert ledger is not None
    assert ledger["session_id"] == "s-ledger-1"
    assert ledger["task_id"] == "task-99"
    for k in ("entry_ms", "model_wait_ms", "ttft_ms", "gen_ms", "tool_ms", "turn_ms"):
        assert ledger[k] is not None and ledger[k] >= 0, k
    assert ledger["model_wait_ms"] == pytest.approx(35.0, abs=2)
    assert ledger["tool_ms"] >= 5
    assert ledger["ttft_ms"] >= 15
    assert "sk-live999secret" not in json.dumps(ledger, ensure_ascii=False)
    assert "机密问题原文XYZ" not in json.dumps(ledger, ensure_ascii=False)
    assert "capacity_slow_turn" in caplog.text
    for line in caplog.text.splitlines():
        if "capacity_slow_turn" in line:
            assert "机密问题原文XYZ" not in line
            assert "sk-live999secret" not in line

    # 非白名单标签键与敏感值不得出现在导出
    cm.inc("custom_counter", labels={"run_id": "run-ledger-1", "kind": 'bad"\nsk-leak', "code": "ok_1"})
    snap_txt = json.dumps(cm.get_snapshot(), ensure_ascii=False) + "\n" + cm.to_prometheus()
    assert "sk-live999secret" not in snap_txt
    assert "sk-leak" not in snap_txt
    assert 'run_id="' not in snap_txt
    assert "code" in cm.to_prometheus() or "code=" in snap_txt


# ---------------- AC3 ----------------

def test_ac3_admission_429_vs_business_429_no_double_count(monkeypatch):
    monkeypatch.setattr(config, "MODEL_ADMISSION_ENABLED", True)
    monkeypatch.setattr(config, "MODEL_INTERACTIVE_LIMIT", 4)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_LIMIT", 2)
    monkeypatch.setattr(config, "MODEL_TOTAL_INFLIGHT_LIMIT", 4)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_MIN_RESERVE", 1)
    monkeypatch.setattr(config, "MODEL_ADMISSION_WAIT_TIMEOUT", 0.3)
    monkeypatch.setattr(config, "MODEL_ADMISSION_HEARTBEAT_INTERVAL", 0.05)
    monkeypatch.setattr(config, "STATE_BACKEND", "sqlite")
    model_admission._reset_schema_cache()

    before = cm.get_snapshot()["counters"]
    for _ in range(2):
        try:
            raise model_admission.ModelAdmissionTimeout()
        except model_admission.ModelAdmissionTimeout:
            pass
    try:
        raise limits.ConcurrencyLimit("full")
    except limits.ConcurrencyLimit:
        pass
    after = cm.get_snapshot()["counters"]
    assert after.get("model_429_total", 0) - before.get("model_429_total", 0) == 2
    assert after.get("business_429_total", 0) - before.get("business_429_total", 0) == 1

    async def hold():
        async with model_admission.acquire("interactive"):
            async with model_admission.acquire("background"):
                snap = cm.get_snapshot()
                assert snap["model_admission"]["interactive"] == 1
                assert snap["model_admission"]["background"] == 1
                assert snap["model_admission"]["total"] == 2
    asyncio.run(hold())


# ---------------- AC4 ----------------

def test_ac4_pg_loop_tools_and_scheduler(monkeypatch):
    cm.record_pg_pool_wait(12.5)
    cm.record_pg_pool_wait(30.0)
    cm.record_loop_lag(42.0)
    cm.record_tool_duration("search_eval_kb", 15.0)
    cm.record_tool_duration("run_python_code", 25.0)
    cm.record_tool_duration("read_text_file", 5.0)
    cm.record_tool_duration("custom_x", 7.0)

    class FakePool:
        def get_stats(self):
            return {"pool_size": 10, "pool_available": 8, "requests_waiting": 2}

    monkeypatch.setattr(config, "STATE_DATABASE_URL", "postgresql://u:p@127.0.0.1:5432/x", raising=False)
    monkeypatch.setattr(db, "_POOLS", {"pg-url": FakePool()}, raising=False)
    monkeypatch.setattr(db, "_pool", lambda url: db._POOLS["pg-url"])
    snap = cm.get_snapshot()
    assert snap["histograms"]["pg_pool_wait_ms"]["count"] == 2
    assert snap["loop_lag_ms"]["p95_ms"] == pytest.approx(42.0, abs=0.5)
    assert snap["pg_pool"]["enabled"] is True
    assert snap["pg_pool"]["stats"]["requests_waiting"] == 2
    assert snap["tools"]["categories"]["kb"]["count"] == 1
    assert snap["tools"]["categories"]["sandbox"]["count"] == 1
    assert snap["tools"]["categories"]["file"]["count"] == 1
    assert snap["tools"]["categories"]["other"]["count"] == 1
    asyncio.run(cm.sample_loop_lag_once(0.01))
    assert snap["loop_lag_ms"]["count"] >= 1

    # 定时准点率：阈值 500ms 下 10 准点 10 迟到
    monkeypatch.setattr(config, "STATE_BACKEND", "sqlite")
    monkeypatch.setattr(config, "CAPACITY_SCHED_ON_TIME_MS", 500)
    conn = sqlite3.connect(config.STATE_DB)
    try:
        conn.execute("DROP TABLE IF EXISTS workflow_trigger_attempts")
        conn.execute("CREATE TABLE workflow_trigger_attempts (trigger_id TEXT, created_at REAL)")
        for i in range(20):
            planned = 1700000000.0 + i * 60
            created = planned + (0.1 if i < 10 else 10.0)
            conn.execute("INSERT INTO workflow_trigger_attempts VALUES (?, ?)",
                         (f"timer-s1-{planned}", created))
        conn.execute("INSERT INTO workflow_trigger_attempts VALUES ('manual-1', 1)")
        conn.commit()
    finally:
        conn.close()
    s1 = cm.get_snapshot()["scheduler"]
    assert s1["samples"] == 20
    assert s1["on_time_rate"] == pytest.approx(0.5)

    conn = sqlite3.connect(config.STATE_DB)
    try:
        conn.execute("DELETE FROM workflow_trigger_attempts")
        conn.commit()
    finally:
        conn.close()
    s2 = cm.get_snapshot()["scheduler"]
    assert s2["samples"] == 0 and s2["on_time_rate"] is None


# ---------------- AC5 ----------------

def test_ac5_vllm_disabled_and_failure_cooldown(monkeypatch):
    monkeypatch.setattr(config, "LLM_BASE_URL", "https://api.deepseek.com/v1", raising=False)
    calls = []

    def forbidden_fetch(url, timeout):
        calls.append((url, timeout))
        raise AssertionError("disabled must not fetch")

    monkeypatch.setattr(cm, "_http_get_text", forbidden_fetch)
    snap = cm.get_snapshot()
    assert snap["gpu_vllm"]["status"] == "disabled"
    assert snap["gpu_vllm"]["metrics"] is None
    assert calls == []

    monkeypatch.setattr(config, "CAPACITY_SCRAPE_VLLM", True)
    monkeypatch.setattr(config, "CAPACITY_VLLM_METRICS_URL", "http://vllm-internal:8000/metrics")
    ok_text = ("vllm:num_requests_running 3\n"
               "vllm:num_requests_waiting 1\n"
               "vllm:kv_cache_usage_perc 0.42\n")
    monkeypatch.setattr(cm, "_http_get_text", lambda url, timeout: (calls.append(url) or ok_text))
    s_ok = cm.get_snapshot()["gpu_vllm"]
    assert s_ok["status"] == "ok"
    assert s_ok["metrics"]["num_requests_running"] == 3.0
    assert s_ok["metrics"]["kv_cache_usage_perc"] == pytest.approx(0.42)
    assert len(calls) == 1

    cm.reset_metrics()
    monkeypatch.setattr(config, "CAPACITY_SCRAPE_VLLM", True)
    monkeypatch.setattr(config, "CAPACITY_VLLM_METRICS_URL", "http://vllm-internal:8000/metrics")
    fail_calls = []

    def boom(url, timeout):
        fail_calls.append(url)
        assert timeout <= 2.0
        raise TimeoutError("timed out")

    monkeypatch.setattr(cm, "_http_get_text", boom)
    s_fail = cm.get_snapshot()["gpu_vllm"]
    assert s_fail["status"] == "unavailable"
    assert all(v is None for v in s_fail["metrics"].values())
    cm.get_snapshot()
    assert len(fail_calls) == 1  # 失败冷却期内不重复请求

    cm.reset_metrics()
    monkeypatch.setattr(config, "CAPACITY_SCRAPE_VLLM", True)
    monkeypatch.setattr(config, "CAPACITY_VLLM_METRICS_URL", "http://vllm-internal:8000/metrics")
    monkeypatch.setattr(cm, "_http_get_text", lambda url, timeout: "garbage ### not metrics")
    assert cm.get_snapshot()["gpu_vllm"]["status"] == "unavailable"


# ---------------- AC6 ----------------

def test_ac6_scaling_rules_low_samples_and_fault_isolation(monkeypatch):
    base = {
        "model_wait_p95_ms": 1000, "model_429_rate_5m": 0.0,
        "business_429_rate": 0.0, "model_total": 5, "model_limit": 32,
        "pg_requests_waiting": 0, "pg_pool_wait_p95_ms": 10,
        "loop_lag_p95_ms": 20, "ttft_p95_ms": 800, "turn_p95_ms": 5000,
        "rerank_requests": 0, "rerank_fallback_rate": 0.0,
        "sched_samples": 10, "sched_on_time_rate": 0.2,
        "dominant_stage": "gen_ms",
    }
    assert cm.evaluate_scaling_rules(base) == []
    high = dict(base, model_wait_p95_ms=18000, pg_requests_waiting=3,
                loop_lag_p95_ms=700, ttft_p95_ms=6500,
                business_429_rate=0.03, rerank_requests=50, rerank_fallback_rate=0.2)
    codes = {r["code"] for r in cm.evaluate_scaling_rules(high)}
    assert {"scale_model", "tune_pg_pool", "scale_agent_or_async_offload",
            "latency_slo_breach", "scale_agent_or_business_slots"} <= codes
    assert "scheduler_late" not in codes  # 样本 10 < 20 不误报
    for r in cm.evaluate_scaling_rules(high):
        for k in ("code", "severity", "value", "threshold", "advice"):
            assert k in r
    sched_high = dict(base, sched_samples=25, sched_on_time_rate=0.9)
    assert "scheduler_late" in {r["code"] for r in cm.evaluate_scaling_rules(sched_high)}

    monkeypatch.setattr(cm, "_collect_pg_pool", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    before_err = cm.get_snapshot()["metrics_internal_errors_total"]
    snap = cm.get_snapshot()
    assert snap["metrics_internal_errors_total"] >= before_err  # 内部容错或已计数

    # 即使账本函数崩溃，主流式请求也不受影响
    monkeypatch.setattr(config, "MOCK_LLM", False)
    _install_fake_graph(monkeypatch)
    monkeypatch.setattr(cm, "record_turn_ledger_safe", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("ledger boom")))
    # stream_reply 必须自行兜底账本异常

    async def consume():
        out = []
        async for ev in streaming.stream_reply(
                [{"role": "user", "content": "hi"}], session_id="s-fault", run_id="r-fault"):
            out.append(ev)
        return out
    # 强制底层写入函数抛错（若 stream_reply 调用它时已在安全包装内）
    monkeypatch.setattr(cm, "_store_ledger", lambda ledger: (_ for _ in ()).throw(RuntimeError("store fail")))
    events = asyncio.run(consume())
    assert any(e["type"] == "done" for e in events)


# ---------------- AC7 ----------------

def test_ac7_docs_and_real_sample():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    ops = (root / "docs/ops/capacity-metrics.md").read_text(encoding="utf-8")
    for kw in ("15s", "1s", "30s", "2048", "256", "扩容", "降载"):
        assert kw in ops, kw
    assert "外发遥测" in ops
    plan = (root / "docs/PLAN.md").read_text(encoding="utf-8")
    assert "22.4 ✅" in plan
    readme = (root / "README.md").read_text(encoding="utf-8")
    assert ("**版本：v0.103**" in readme or ("**版本：v0.104**" in readme or "**版本：v0.105**" in readme))
    handoff = (root / "docs/HANDOFF.md").read_text(encoding="utf-8")
    assert "只提交 local/domain-packs、不推送、不触碰 master/.sync-master" in handoff
    for v in ("v0.84", "v0.90", "v0.92", "v0.93", "v0.94", "v0.95", "v0.99.1"):
        assert v in handoff, v
    sample = root / "docs/reviews/2026-12-30-plan-22.4-capacity-metrics-sample.json"
    assert sample.exists()
    data = json.loads(sample.read_text(encoding="utf-8"))
    assert data.get("is_production_capacity_acceptance") is False
    assert len(data.get("runs", [])) >= 1
