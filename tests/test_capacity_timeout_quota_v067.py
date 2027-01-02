"""v0.67 容量、超时与配额治理（spec S1–S15）。

覆盖：消息长度上限、模型超时/重试与整轮墙钟、断连取消、API 限流、
跨节点并发槽、入口/在途滚动 24h 费用配额、preflight 与错误脱敏。
"""
import asyncio
import contextlib
import importlib
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

from server import agent, approval, approval_worker, config, db, preflight
from server import sessions, usage
from server.state import STATE
from server.agent import streaming as agent_streaming
from server.agent import runtime as agent_runtime
from server.agent import compaction as agent_compaction


def _limits():
    return importlib.import_module("server.limits")


def _state_rows(table: str) -> int:
    conn = sqlite3.connect(config.STATE_DB)
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
            (table,)).fetchone()
        if not exists:
            return 0
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


def _sse_events(text: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        if line.startswith("data: "):
            out.append(json.loads(line[6:]))
    return out


def _fake_stream(events=None, raises=None, block=False):
    async def _gen(*_a, **_kw):
        if raises is not None:
            raise raises
        for ev in events or []:
            yield ev
        if block:
            await asyncio.Event().wait()
    return _gen


def _seed_cost(user: str, cost: float, model: str = "m"):
    old = usage._PRICES
    usage._PRICES = {model: {"input": 1.0, "output": 1.0}}
    toks = int(cost * 1e6)
    t_u = usage.current_user.set(user)
    t_s = usage.current_session.set("s-seed")
    t_r = usage.current_run.set("r-seed")
    try:
        usage.record(model, {"prompt_tokens": toks, "completion_tokens": 0,
                             "total_tokens": toks})
    finally:
        usage.current_user.reset(t_u)
        usage.current_session.reset(t_s)
        usage.current_run.reset(t_r)
        usage._PRICES = old


@pytest.fixture(autouse=True)
def _restore_state():
    saved = (STATE.llm, STATE.agent, STATE.checkpointer, STATE.checkpointer_cm,
             STATE.tool_names, STATE.custom_sig, STATE.mcp_tool_list,
             dict(STATE.mcp_tools), dict(STATE.pack_tools))
    saved_sps = getattr(STATE, "system_prompt_static", None)
    yield
    (STATE.llm, STATE.agent, STATE.checkpointer, STATE.checkpointer_cm,
     STATE.tool_names, STATE.custom_sig, STATE.mcp_tool_list) = saved[:7]
    STATE.mcp_tools, STATE.pack_tools = saved[7], saved[8]
    if saved_sps is not None:
        STATE.system_prompt_static = saved_sps


@pytest.fixture
def open_client(client_factory, monkeypatch):
    from server import auth
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    monkeypatch.setattr(config, "MOCK_LLM", True)
    monkeypatch.setattr(config, "API_RATE_LIMIT_PER_MINUTE", 0)
    monkeypatch.setattr(config, "CHAT_GLOBAL_CONCURRENCY", 8)
    monkeypatch.setattr(config, "CHAT_USER_CONCURRENCY", 2)
    monkeypatch.setattr(config, "USER_COST_QUOTA_24H", 0.0)
    monkeypatch.setattr(config, "GLOBAL_COST_QUOTA_24H", 0.0)
    assert not auth.enabled()
    return client_factory()


# ------------------------------------------------------------------ S1/S2 长度

def test_s1_message_length_rejected_before_any_write(open_client, monkeypatch):
    monkeypatch.setattr(config, "CHAT_MAX_MESSAGE_CHARS", 5)
    called = False

    async def _boom(*_a, **_kw):
        nonlocal called
        called = True
        yield {"type": "done"}

    monkeypatch.setattr(agent_streaming, "stream_reply", _boom)
    r = open_client.post("/api/chat", json={"message": "123456", "user_id": "u1"})
    assert r.status_code == 413
    assert r.headers.get("cache-control") == "no-store"
    assert r.json() == {
        "error": "message_too_long",
        "message": "消息过长，请缩短后重试或使用文件上传",
        "max_chars": 5,
    }
    for table in ("messages", "session_meta"):
        assert _state_rows(table) == 0
    assert not called

    monkeypatch.setattr(agent_streaming, "stream_reply",
                        _fake_stream([{"type": "done"}]))
    ok = open_client.post("/api/chat", json={"message": "12345", "user_id": "u1"})
    assert ok.status_code == 200
    assert "done" in ok.text


def test_s2_length_counts_codepoints_not_bytes(open_client, monkeypatch):
    monkeypatch.setattr(config, "CHAT_MAX_MESSAGE_CHARS", 3)
    monkeypatch.setattr(agent_streaming, "stream_reply",
                        _fake_stream([{"type": "done"}]))
    assert open_client.post(
        "/api/chat", json={"message": "你好😀", "user_id": "u1"}).status_code == 200
    assert open_client.post(
        "/api/chat", json={"message": "你好😀!", "user_id": "u1"}).status_code == 413


# ------------------------------------------------------------------ S3 模型超时/重试

def test_s3_llm_timeout_and_retries_passed(monkeypatch):
    pytest.importorskip("langchain_openai")
    monkeypatch.setattr(config, "MOCK_LLM", False)
    monkeypatch.setattr(config, "LLM_REQUEST_TIMEOUT", 3.5)
    monkeypatch.setattr(config, "LLM_MAX_RETRIES", 1)
    asyncio.run(agent.build_agent())
    assert STATE.llm is not None
    assert getattr(STATE.llm, "request_timeout", None) == 3.5
    assert getattr(STATE.llm, "max_retries", None) == 1


def test_s3_timeout_error_is_fixed_sse(monkeypatch):
    monkeypatch.setattr(config, "MOCK_LLM", False)
    monkeypatch.setattr(config, "CHAT_TURN_TIMEOUT", 5.0)

    class _TimeoutAgent:
        async def astream_events(self, *_a, **_kw):
            raise TimeoutError("secret internal url http://10.0.0.1")
            yield  # pragma: no cover

    STATE.agent = _TimeoutAgent()
    out = asyncio.run(_collect(agent.stream_reply(
        [{"role": "user", "content": "hi"}], session_id="s-s3",
        user_id="u1", run_id="r-s3")))
    err = [e for e in out if e.get("type") == "error"][0]
    assert "secret" not in json.dumps(err, ensure_ascii=False)
    assert "10.0.0.1" not in json.dumps(err, ensure_ascii=False)
    assert err.get("code") == "model_timeout"


# ------------------------------------------------------------------ S4 整轮墙钟

def test_s4_turn_timeout_cancels_underlying_stream_and_records_timeout(monkeypatch):
    monkeypatch.setattr(config, "MOCK_LLM", False)
    monkeypatch.setattr(config, "CHAT_TURN_TIMEOUT", 0.05)
    monkeypatch.setattr(agent_runtime, "maybe_reload_custom_tools", lambda: None)

    async def _no_compaction(*_a, **_kw):
        return None

    monkeypatch.setattr(agent_compaction, "prepare_compaction", _no_compaction)
    cancelled = asyncio.Event()

    class _SlowAgent:
        async def astream_events(self, *_a, **_kw):
            try:
                await asyncio.sleep(30)
                yield {}
            except asyncio.CancelledError:
                cancelled.set()
                raise

    STATE.agent = _SlowAgent()
    start = time.monotonic()
    out = asyncio.run(_collect(agent.stream_reply(
        [{"role": "user", "content": "hi"}], session_id="s-s4",
        user_id="u1", run_id="r-s4")))
    assert time.monotonic() - start < 2.0
    assert cancelled.is_set(), "超时必须取消底层 astream_events"
    errs = [e for e in out if e.get("type") == "error"]
    assert errs and errs[-1]["code"] == "turn_timeout"
    assert errs[-1]["content"] == "本轮处理超过时间上限，已中止，请缩小问题范围后重试。"
    assert usage.run_usage("r-s4")["status"] == "timeout"


async def _collect(agen):
    out = []
    async with contextlib.aclosing(agen) as stream:
        async for ev in stream:
            out.append(ev)
    return out


# ------------------------------------------------------------------ S5 断连取消

def test_s5_disconnect_records_cancelled_and_releases_slots(client_factory, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    monkeypatch.setattr(config, "MOCK_LLM", True)
    monkeypatch.setattr(config, "API_RATE_LIMIT_PER_MINUTE", 0)
    monkeypatch.setattr(config, "CHAT_GLOBAL_CONCURRENCY", 8)
    monkeypatch.setattr(config, "CHAT_USER_CONCURRENCY", 2)
    monkeypatch.setattr(config, "USER_COST_QUOTA_24H", 0.0)
    monkeypatch.setattr(config, "GLOBAL_COST_QUOTA_24H", 0.0)
    cancelled = asyncio.Event()

    async def _blocking(*_a, **_kw):
        try:
            yield {"type": "token", "content": "x"}
            await asyncio.Event().wait()
        except (asyncio.CancelledError, GeneratorExit):
            cancelled.set()
            raise

    monkeypatch.setattr(agent_streaming, "stream_reply", _blocking)
    with client_factory() as api:
        with api.stream("POST", "/api/chat",
                        json={"message": "hi", "user_id": "u1"}) as resp:
            for line in resp.iter_lines():
                if "token" in line:
                    break
    deadline = time.time() + 3.0
    while time.time() < deadline and _limits().slot_counts():
        time.sleep(0.05)
    assert _limits().slot_counts() == {}
    assert _state_rows("session_locks") == 0
    assert cancelled.is_set()


# ------------------------------------------------------------------ S6–S8 限流

def test_s6_rate_limit_120_then_429_and_window_reset(monkeypatch):
    limits = _limits()
    monkeypatch.setattr(config, "API_RATE_LIMIT_PER_MINUTE", 120)
    for _ in range(120):
        ok, retry = limits.check_rate_limit("alice", "1.1.1.1", now=1000.0)
        assert ok is True and retry == 0
    ok, retry = limits.check_rate_limit("alice", "1.1.1.1", now=1000.5)
    assert ok is False and retry > 0
    ok, _ = limits.check_rate_limit("alice", "1.1.1.1", now=1060.0)
    assert ok is True


def test_s7_user_ip_isolation_probe_exempt_and_http_429(client_factory, monkeypatch):
    limits = _limits()
    monkeypatch.setattr(config, "API_RATE_LIMIT_PER_MINUTE", 2)
    for _ in range(2):
        assert limits.check_rate_limit("alice", "1.1.1.1", now=2000.0)[0]
    assert not limits.check_rate_limit("alice", "1.1.1.1", now=2000.0)[0]
    assert limits.check_rate_limit("bob", "1.1.1.1", now=2000.0)[0]
    for _ in range(2):
        assert limits.check_rate_limit(None, "1.1.1.1", now=2000.0)[0]
    assert not limits.check_rate_limit(None, "1.1.1.1", now=2000.0)[0]
    assert limits.check_rate_limit(None, "2.2.2.2", now=2000.0)[0]

    monkeypatch.setattr(config, "AUTH_ENABLED", False)
    monkeypatch.setattr(config, "MOCK_LLM", True)
    monkeypatch.setattr(config, "CHAT_MAX_MESSAGE_CHARS", 8000)
    monkeypatch.setattr(config, "USER_COST_QUOTA_24H", 0.0)
    monkeypatch.setattr(config, "GLOBAL_COST_QUOTA_24H", 0.0)
    monkeypatch.setattr(config, "CHAT_GLOBAL_CONCURRENCY", 8)
    monkeypatch.setattr(config, "CHAT_USER_CONCURRENCY", 2)
    monkeypatch.setattr(agent_streaming, "stream_reply", _fake_stream([{"type": "done"}]))
    with client_factory() as api:
        for _ in range(5):
            assert api.get("/api/liveness").status_code == 200
            assert api.get("/api/readiness").status_code in (200, 503)
        r1 = api.get("/api/health")
        r2 = api.get("/api/health")
        r3 = api.get("/api/health")
        assert r1.status_code == 200 and r2.status_code == 200
        assert r3.status_code == 429
        assert r3.json() == {"error": "rate_limited",
                             "message": "请求过于频繁，请稍后重试"}
        assert int(r3.headers["retry-after"]) >= 1


def test_s8_rate_limit_shared_in_state_db(monkeypatch):
    limits = _limits()
    monkeypatch.setattr(config, "API_RATE_LIMIT_PER_MINUTE", 3)
    for _ in range(3):
        assert limits.check_rate_limit("alice", "1.1.1.1", now=3000.0)[0]
    # 新连接/另一实例读同一 STATE_DB
    conn = sqlite3.connect(config.STATE_DB)
    row = conn.execute(
        "SELECT count FROM api_rate_limits WHERE bucket_key=?",
        ("user:alice",)).fetchone()
    conn.close()
    assert row is not None and row[0] == 3
    assert not limits.check_rate_limit("alice", "1.1.1.1", now=3000.2)[0]


def test_s6_rate_limit_db_down_fails_closed(monkeypatch):
    limits = _limits()
    monkeypatch.setattr(config, "API_RATE_LIMIT_PER_MINUTE", 10)

    def _down(*_a, **_kw):
        raise db.DatabaseUnavailable("state down secret /tmp/x")

    monkeypatch.setattr(limits, "_connect", _down)
    with pytest.raises(db.DatabaseUnavailable):
        limits.check_rate_limit("alice", "1.1.1.1", now=10.0)


# ------------------------------------------------------------------ S9/S10 并发槽

def test_s9_concurrency_global_and_per_user_limits(monkeypatch):
    limits = _limits()
    monkeypatch.setattr(config, "CHAT_GLOBAL_CONCURRENCY", 8)
    monkeypatch.setattr(config, "CHAT_USER_CONCURRENCY", 2)
    base = time.time()
    assert limits.acquire_slots("o1", "alice", now=base)
    assert limits.acquire_slots("o2", "alice", now=base)
    assert not limits.acquire_slots("o3", "alice", now=base)
    for i in range(4, 10):
        assert limits.acquire_slots(f"o{i}", f"u{i}", now=base)
    assert not limits.acquire_slots("o9", "bob", now=base)
    counts = limits.slot_counts()
    assert counts["global"] == 8 and counts["user:alice"] == 2


def test_s9_http_concurrency_429_and_worker_skips_without_claim(open_client, monkeypatch):
    limits = _limits()
    monkeypatch.setattr(config, "CHAT_GLOBAL_CONCURRENCY", 1)
    assert limits.acquire_slots("filler", "filler", now=time.time())
    called = False

    async def _boom(*_a, **_kw):
        nonlocal called
        called = True
        yield {"type": "done"}

    monkeypatch.setattr(agent_streaming, "stream_reply", _boom)
    r = open_client.post("/api/chat", json={"message": "hi", "user_id": "u1"})
    assert r.status_code == 429
    assert r.json() == {"error": "concurrency_limit",
                        "message": "当前请求过多，请稍后重试"}
    assert r.headers.get("retry-after") == "1"
    assert _state_rows("messages") == 0 and not called

    created = approval.create_approval("tool", {"x": 1})
    approval.resolve(created, True, "boss", "approver")
    res = asyncio.run(approval_worker.resume_once(created))
    assert res == "skipped"
    rec = [x for x in approval.list_recent(limit=50) if x["aid"] == created][0]
    assert not rec.get("resume_state"), "无槽位不得认领或标失败"


def test_s10_release_renew_ttl_expiry_and_lease_context(monkeypatch):
    limits = _limits()
    monkeypatch.setattr(config, "CHAT_GLOBAL_CONCURRENCY", 1)
    monkeypatch.setattr(config, "CHAT_USER_CONCURRENCY", 1)
    monkeypatch.setattr(limits, "SLOT_TTL", 10.0)
    base = time.time()
    assert limits.acquire_slots("o1", "alice", now=base)
    assert not limits.acquire_slots("o2", "bob", now=base + 5.0)
    assert limits.renew_slots("o1", now=base + 5.0)
    assert not limits.acquire_slots("o3", "bob", now=base + 14.0)
    assert limits.acquire_slots("o4", "bob", now=base + 16.0), "过期槽应自动回收"
    limits.release_slots("o4")
    assert limits.slot_counts() == {}

    monkeypatch.setattr(limits, "SLOT_HEARTBEAT_INTERVAL", 0.02)

    async def _run():
        async with limits.SlotLease("bob", "r-1"):
            await asyncio.sleep(0.05)
            return limits.slot_counts()

    limits.release_slots("o1")
    assert asyncio.run(_run()) == {"global": 1, "user:bob": 1}
    assert limits.slot_counts() == {}


def test_s10_chat_releases_slots_after_normal_and_error(open_client, monkeypatch):
    limits = _limits()
    monkeypatch.setattr(agent_streaming, "stream_reply",
                        _fake_stream([{"type": "done"}]))
    r = open_client.post("/api/chat", json={"message": "hi", "user_id": "u1"})
    assert r.status_code == 200
    assert limits.slot_counts() == {}
    monkeypatch.setattr(agent_streaming, "stream_reply",
                        _fake_stream(raises=RuntimeError("boom secret")))
    r2 = open_client.post("/api/chat", json={"message": "hi", "user_id": "u1"})
    assert r2.status_code == 200
    assert "boom secret" not in r2.text
    assert limits.slot_counts() == {}


# ------------------------------------------------------------------ S11/S12 费用配额

def test_s11_rolling_24h_cost_and_quota_entry(open_client, monkeypatch):
    monkeypatch.setattr(config, "USER_COST_QUOTA_24H", 1.0)
    monkeypatch.setattr(config, "GLOBAL_COST_QUOTA_24H", 0.0)
    _seed_cost("u1", 1.5)
    _seed_cost("u2", 0.5)
    now = time.time()
    assert usage.rolling_cost(now - 86400, user_id="u1") == pytest.approx(1.5, abs=1e-5)
    assert usage.rolling_cost(now - 86400, user_id="u2") == pytest.approx(0.5, abs=1e-5)
    assert usage.rolling_cost(now - 86400, user_id="u3") == 0.0
    limits = _limits()
    with pytest.raises(limits.QuotaExceeded):
        limits.check_quota("u1", now=now)
    limits.check_quota("u2", now=now)
    monkeypatch.setattr(agent_streaming, "stream_reply",
                        _fake_stream([{"type": "done"}]))
    r = open_client.post("/api/chat", json={"message": "hi", "user_id": "u1"})
    assert r.status_code == 429
    assert r.json() == {"error": "quota_exceeded",
                        "message": "费用配额已用尽，请联系管理员"}
    assert _state_rows("messages") == 0


def test_s11_global_quota_and_inflight_quota_sse(open_client, monkeypatch):
    monkeypatch.setattr(config, "GLOBAL_COST_QUOTA_24H", 1.0)
    _seed_cost("someone", 2.0)
    limits = _limits()
    with pytest.raises(limits.QuotaExceeded):
        limits.check_quota("new-user")
    monkeypatch.setattr(config, "MOCK_LLM", False)
    monkeypatch.setattr(config, "CHAT_TURN_TIMEOUT", 5.0)
    r = open_client.post("/api/chat", json={"message": "hi", "user_id": "new-user"})
    # 入口已经拦截；在途映射用 stream_reply 直接验证
    assert r.status_code == 429

    class _QuotaAgent:
        async def astream_events(self, *_a, **_kw):
            raise limits.QuotaExceeded("quota")
            yield {}

    monkeypatch.setattr(agent_runtime, "maybe_reload_custom_tools", lambda: None)

    async def _no_compaction(*_a, **_kw):
        return None

    monkeypatch.setattr(agent_compaction, "prepare_compaction", _no_compaction)
    STATE.agent = _QuotaAgent()
    out = asyncio.run(_collect(agent.stream_reply(
        [{"role": "user", "content": "hi"}], user_id="new-user", run_id="r-q")))
    err = [e for e in out if e.get("type") == "error"][-1]
    assert err["code"] == "quota_exceeded"
    assert "配额" in err["content"]


def test_s12_disabled_quota_does_not_query_usage(monkeypatch):
    limits = _limits()
    monkeypatch.setattr(config, "USER_COST_QUOTA_24H", 0.0)
    monkeypatch.setattr(config, "GLOBAL_COST_QUOTA_24H", 0.0)

    def _boom(*_a, **_kw):
        raise AssertionError("quota disabled must not query USAGE_DB")

    monkeypatch.setattr(usage, "rolling_cost", _boom)
    limits.check_quota("alice")


def test_s12_enabled_quota_db_down_fails_closed(open_client, monkeypatch):
    monkeypatch.setattr(config, "USER_COST_QUOTA_24H", 1.0)
    monkeypatch.setattr(usage, "rolling_cost",
                        lambda *_a, **_kw: (_ for _ in ()).throw(
                            db.DatabaseUnavailable("usage down secret")))
    limits = _limits()
    with pytest.raises(db.DatabaseUnavailable):
        limits.check_quota("u1")
    monkeypatch.setattr(agent_streaming, "stream_reply",
                        _fake_stream([{"type": "done"}]))
    r = open_client.post("/api/chat", json={"message": "hi", "user_id": "u1"})
    assert r.status_code == 503
    assert r.json() == {"error": "service_unavailable"}
    assert "secret" not in r.text


def test_s12_model_call_quota_check_before_llm(monkeypatch):
    pytest.importorskip("langchain_openai")
    from langchain_core.messages import HumanMessage
    monkeypatch.setattr(config, "MOCK_LLM", False)
    monkeypatch.setattr(config, "USER_COST_QUOTA_24H", 1.0)
    asyncio.run(agent.build_agent())
    limits = _limits()
    monkeypatch.setattr(limits, "check_quota",
                        lambda *_a, **_kw: (_ for _ in ()).throw(
                            limits.QuotaExceeded("quota")))

    async def _call():
        return await STATE.llm._agenerate([HumanMessage("hi")])

    with pytest.raises(limits.QuotaExceeded):
        asyncio.run(_call())


def test_s12_model_call_db_down_becomes_quota_exceeded(open_client, monkeypatch):
    pytest.importorskip("langchain_openai")
    from langchain_core.messages import HumanMessage
    monkeypatch.setattr(config, "MOCK_LLM", False)
    monkeypatch.setattr(config, "USER_COST_QUOTA_24H", 1.0)
    asyncio.run(agent.build_agent())
    monkeypatch.setattr(usage, "rolling_cost",
                        lambda *_a, **_kw: (_ for _ in ()).throw(
                            db.DatabaseUnavailable("usage down")))
    limits = _limits()

    async def _call():
        return await STATE.llm._agenerate([HumanMessage("hi")])

    with pytest.raises(limits.QuotaExceeded):
        asyncio.run(_call())


# ------------------------------------------------------------------ S13 preflight

def test_s13_preflight_capacity_model_prices(monkeypatch):
    assert "capacity.model_prices" in preflight.CHECK_IDS
    monkeypatch.setattr(config, "MODEL_NAME", "unpriced-model")
    monkeypatch.setattr(usage, "_PRICES", {})
    monkeypatch.setattr(config, "USER_COST_QUOTA_24H", 0.0)
    monkeypatch.setattr(config, "GLOBAL_COST_QUOTA_24H", 0.0)
    res = preflight.run(checks=["capacity.model_prices"], network=False)
    assert res["checks"][0]["status"] == "skip"

    monkeypatch.setattr(config, "USER_COST_QUOTA_24H", 10.0)
    res = preflight.run(checks=["capacity.model_prices"], network=False)
    assert res["checks"][0]["status"] == "fail"


# ------------------------------------------------------------------ S15 脱敏

def test_s15_errors_do_not_leak_internal_details(open_client, monkeypatch):
    monkeypatch.setattr(config, "CHAT_MAX_MESSAGE_CHARS", 1)
    r = open_client.post("/api/chat", json={"message": "太长secret", "user_id": "u1"})
    body = r.text
    for token in ("STATE_DB", "sqlite", "C:\\", "traceback", "secret"):
        assert token not in body
