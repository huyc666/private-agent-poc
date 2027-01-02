"""PLAN 22.3 全模型调用链接入与背压验收测试。"""
from __future__ import annotations

import asyncio
import contextlib
import os
import sqlite3
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_openai import ChatOpenAI

from server import config, limits, memories, model_admission
from server.agent import runtime as agent_runtime
from server.state import STATE
from server.agent import streaming as agent_streaming
from server.agent import state as agent_state


@pytest.fixture(autouse=True)
def _admission_setup(monkeypatch):
    monkeypatch.setattr(config, "MODEL_ADMISSION_ENABLED", True)
    monkeypatch.setattr(config, "MODEL_INTERACTIVE_LIMIT", 4)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_LIMIT", 2)
    monkeypatch.setattr(config, "MODEL_TOTAL_INFLIGHT_LIMIT", 4)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_MIN_RESERVE", 1)
    monkeypatch.setattr(config, "MODEL_ADMISSION_WAIT_TIMEOUT", 1.0)
    monkeypatch.setattr(config, "MODEL_ADMISSION_HEARTBEAT_INTERVAL", 0.2)
    monkeypatch.setattr(config, "STATE_BACKEND", "sqlite")
    model_admission._reset_schema_cache()
    yield
    model_admission._reset_schema_cache()


def _make_llm():
    cls = agent_runtime._ReasoningChatOpenAI
    return cls(model="test-flash", api_key="test-key",
               base_url="http://127.0.0.1:9/v1", temperature=0,
               max_retries=0, streaming=True)


def _rows_in_slots() -> list[str]:
    conn = sqlite3.connect(config.STATE_DB)
    try:
        return [r[0] for r in conn.execute("SELECT kind FROM model_admission_slots")]
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()


def _patch_network(monkeypatch, observer=None, delay: float = 0.02):
    async def fake_agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        if observer is not None:
            observer("generate", model_admission.active_counts(), _rows_in_slots())
        await asyncio.sleep(delay)
        return ChatResult(
            generations=[ChatGeneration(message=AIMessage(content="ok"))],
            llm_output={})

    async def fake_astream(self, messages, stop=None, run_manager=None, **kwargs):
        if observer is not None:
            observer("stream", model_admission.active_counts(), _rows_in_slots())
        yield ChatGenerationChunk(message=AIMessageChunk(content="你"))
        await asyncio.sleep(delay)
        yield ChatGenerationChunk(message=AIMessageChunk(content="好"))

    monkeypatch.setattr(ChatOpenAI, "_agenerate", fake_agenerate)
    monkeypatch.setattr(ChatOpenAI, "_astream", fake_astream)


def test_ac1_agenerate_astream_single_lease_and_passthrough(monkeypatch):
    seen = []
    _patch_network(monkeypatch, lambda kind, c, rows: seen.append((kind, c, rows)))
    llm = _make_llm()

    async def main():
        resp = await llm.ainvoke([HumanMessage(content="hi")])
        assert resp.content
        assert model_admission.active_counts()["total"] == 0
        chunks = [c async for c in llm._astream([HumanMessage(content="hi")])]
        assert chunks
        assert model_admission.active_counts()["total"] == 0
    asyncio.run(main())
    assert len(seen) == 2
    assert all(item[1]["total"] == 1 and item[2] == ["interactive"] for item in seen)

    def _deny(user):
        raise limits.QuotaExceeded("quota")
    monkeypatch.setattr(limits, "check_quota", _deny)
    with pytest.raises(limits.QuotaExceeded):
        asyncio.run(llm.ainvoke([HumanMessage(content="hi")]))
    assert model_admission.active_counts()["total"] == 0
    monkeypatch.setattr(limits, "check_quota", lambda u: None)
    monkeypatch.setattr(config, "MODEL_ADMISSION_ENABLED", True)

    nested_seen = []
    orig = ChatOpenAI._agenerate
    inner_flag = False

    async def nested_agenerate(self, messages, stop=None, run_manager=None, **kw):
        nonlocal inner_flag
        nested_seen.append(model_admission.active_counts()["total"])
        if not inner_flag:
            inner_flag = True
            await self.ainvoke([HumanMessage(content="nested")])
        return await orig(self, messages, stop=stop, run_manager=run_manager, **kw)

    monkeypatch.setattr(ChatOpenAI, "_agenerate", nested_agenerate)
    nonstream_llm = agent_runtime._ReasoningChatOpenAI(
        model="test-flash", api_key="test-key",
        base_url="http://127.0.0.1:9/v1", temperature=0,
        max_retries=0, streaming=False)
    asyncio.run(nonstream_llm.ainvoke([HumanMessage(content="outer")]))
    assert nested_seen and max(nested_seen) <= 1
    assert model_admission.active_counts()["total"] == 0

    monkeypatch.setattr(config, "MODEL_ADMISSION_ENABLED", False)
    _patch_network(monkeypatch)
    asyncio.run(llm.ainvoke([HumanMessage(content="hi")]))
    assert model_admission.active_counts()["total"] == 0


def test_ac2_all_paths_mapped_and_approval_hold_zero_lease(monkeypatch):
    from server.multi_agent import run_orchestration
    from server.orchestration import drafts as orch_drafts
    from server.orchestration import execution as orch_exec
    from server.pack_draft import parsing as pack_parsing
    from types import SimpleNamespace

    counts = []
    _patch_network(monkeypatch, lambda kind, c, rows: counts.append(c["total"]))
    llm = _make_llm()
    monkeypatch.setattr(STATE, "llm", llm)
    ctx = orch_exec._Context(
        identity=SimpleNamespace(username="u-test", role="user", dept=""),
        session_id="sess-223", generation=None, run_id="run-223")
    ctx.identity.department = ""

    async def main():
        from langchain_core.messages import SystemMessage
        await orch_drafts._invoke_draft_llm([SystemMessage(content="s")])
        await pack_parsing._invoke_llm([SystemMessage(content="s")])
        await orch_exec._run_direct(ctx, llm, [HumanMessage(content="t")])
        await orch_exec._GuardedLLM(llm, ctx).ainvoke([HumanMessage(content="t")])
        await run_orchestration("测试任务", llm, [])
        assert model_admission.active_counts()["total"] == 0
        await llm.ainvoke([HumanMessage(content="resume after approval")])
        assert model_admission.active_counts()["total"] == 0

    asyncio.run(main())
    assert len(counts) >= 7 and all(n == 1 for n in counts)


def test_ac3_background_kind_and_memory_judge_sync_lease(monkeypatch):
    from server.schedulers import runtime as sched_rt

    kinds = []
    orig_acquire = model_admission.acquire

    def _spy_acquire(kind, **kw):
        kinds.append(kind)
        return orig_acquire(kind, **kw)
    monkeypatch.setattr(model_admission, "acquire", _spy_acquire)

    captured_sync = []
    orig_sync = model_admission.acquire_sync

    def _spy_sync(kind="background", **kw):
        captured_sync.append(kind)
        return orig_sync(kind=kind, **kw)
    monkeypatch.setattr(model_admission, "acquire_sync", _spy_sync)

    _patch_network(monkeypatch, lambda mode, c, rows: None)
    llm = _make_llm()

    async def fake_execute(job):
        await llm.ainvoke([HumanMessage(content="sched job")])

    monkeypatch.setattr(sched_rt._executor, "execute_job", fake_execute)
    asyncio.run(sched_rt._run_gated({"schedule_id": "s1", "trigger_id": "t1"}))
    assert "background" in kinds

    seen_kinds = []

    def fake_invoke(self, prompt, **kw):
        seen_kinds.append(_rows_in_slots())
        return AIMessage(content='{"verdict": "distinct"}')
    monkeypatch.setattr(ChatOpenAI, "invoke", fake_invoke)
    verdict = memories.llm_judge_pair("项目用 PG", "项目数据库是 PostgreSQL")
    assert verdict == "distinct"
    assert captured_sync == ["background"]
    assert seen_kinds and seen_kinds[0] == ["background"]
    assert model_admission.active_counts()["total"] == 0

    class _TimeoutCM:
        def __enter__(self):
            raise model_admission.ModelAdmissionTimeout("busy")
        def __exit__(self, *a):
            return False
    monkeypatch.setattr(model_admission, "acquire_sync",
                        lambda **kw: _TimeoutCM())
    assert memories.llm_judge_pair("a", "b") == "uncertain"


def test_ac4_timeout_and_unavailable_error_mapping(monkeypatch):
    from server import inbound_chat
    from server.agent import streaming as stream_mod

    class _BoomAgent:
        def __init__(self, exc):
            self._exc = exc
        def astream_events(self, *a, **kw):
            exc = self._exc

            async def _gen():
                raise exc
                yield
            return _gen()

    monkeypatch.setattr(config, "MOCK_LLM", False)

    async def _collect(exc):
        monkeypatch.setattr(STATE, "agent", _BoomAgent(exc))
        out = []
        async for ev in stream_mod.stream_reply(
                [{"role": "user", "content": "hi"}],
                session_id="sess-adm-test", user_id="u1", run_id="r1"):
            out.append(ev)
        return out

    evs = asyncio.run(_collect(model_admission.ModelAdmissionTimeout("busy")))
    errs = [e for e in evs if e.get("type") == "error"]
    assert errs and errs[-1].get("code") == "model_admission_timeout"
    assert "模型" in errs[-1]["content"] and "busy" not in str(errs[-1])

    evs2 = asyncio.run(_collect(model_admission.ModelAdmissionUnavailable("pg down")))
    errs2 = [e for e in evs2 if e.get("type") == "error"]
    assert errs2 and errs2[-1].get("code") == "model_admission_unavailable"
    assert "pg down" not in str(errs2[-1])

    monkeypatch.setattr(inbound_chat.connectors, "get", lambda name: {
        "enabled": True, "inbound": {"enabled": True, "role": "user"}})
    monkeypatch.setattr(inbound_chat.connectors, "_scope_denied",
                        lambda *a, **kw: "")
    monkeypatch.setattr(inbound_chat.connectors, "send_callback",
                        lambda *a, **kw: None)
    monkeypatch.setattr(limits, "check_quota", lambda u: None)

    class _DummyLease:
        def __init__(self, *a, **kw):
            pass
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
    monkeypatch.setattr(limits, "SlotLease", _DummyLease)
    monkeypatch.setattr(inbound_chat.session_lock, "SessionLease", _DummyLease)

    class _NullAsyncLock:
        async def __aenter__(self):
            return self
        async def __aexit__(self, *a):
            return False
    monkeypatch.setattr(agent_state, "session_lock",
                        lambda sid: _NullAsyncLock())
    monkeypatch.setattr(inbound_chat.sessions, "register_session", lambda *a: "ok")
    monkeypatch.setattr(inbound_chat.sessions, "fence_value", lambda s: 1)
    monkeypatch.setattr(inbound_chat.sessions, "append_fenced", lambda *a: True)
    monkeypatch.setattr(inbound_chat.approval, "has_open_approval", lambda s: False)

    for code, expected_http in (("model_admission_timeout", 429),
                                ("model_admission_unavailable", 503)):
        async def fake_stream(*a, _code=code, **kw):
            yield {"type": "error", "code": _code, "content": "模型繁忙或不可用"}
        monkeypatch.setattr(agent_streaming, "stream_reply", fake_stream)
        res = asyncio.run(inbound_chat.deliver_inbound("conn1", "你好"))
        assert res["status"] == "error"
        assert res.get("code") == code
        assert res.get("http_status") == expected_http


def test_ac5_contention_cancellation_and_zero_leak(monkeypatch):
    peak = {"total": 0, "background": 0, "interactive": 0}

    async def slow_astream(self, messages, stop=None, run_manager=None, **kw):
        c = model_admission.active_counts()
        for k in peak:
            peak[k] = max(peak[k], c[k])
        yield ChatGenerationChunk(message=AIMessageChunk(content="a"))
        await asyncio.sleep(0.08)
        yield ChatGenerationChunk(message=AIMessageChunk(content="b"))

    monkeypatch.setattr(ChatOpenAI, "_astream", slow_astream)
    monkeypatch.setattr(config, "MODEL_INTERACTIVE_LIMIT", 4)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_LIMIT", 2)
    monkeypatch.setattr(config, "MODEL_TOTAL_INFLIGHT_LIMIT", 4)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_MIN_RESERVE", 1)
    monkeypatch.setattr(config, "MODEL_ADMISSION_WAIT_TIMEOUT", 10.0)
    llm = _make_llm()

    async def one(bg: bool):
        if bg:
            with model_admission.call_kind("background"):
                return await llm.ainvoke([HumanMessage(content="x")])
        return await llm.ainvoke([HumanMessage(content="x")])

    async def main():
        tasks = [asyncio.create_task(one(i % 4 == 0)) for i in range(16)]
        await asyncio.gather(*tasks)
        t = asyncio.create_task(one(False))
        await asyncio.sleep(0.03)
        t.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await t
        assert model_admission.active_counts() == {
            "interactive": 0, "background": 0, "total": 0}

    asyncio.run(main())
    assert peak["total"] <= 4 and peak["interactive"] <= 4
    assert peak["background"] <= 2 and peak["total"] > 1


def test_ac6_pg_live_wiring_contention(monkeypatch):
    pg_url = os.environ.get("PAP_TEST_PG_URL", "")
    if not pg_url:
        pytest.skip("未提供 PAP_TEST_PG_URL，跳过真实 PG 模型接线争用测试")
    from server import db
    monkeypatch.setattr(config, "STATE_BACKEND", "postgres")
    monkeypatch.setattr(config, "STATE_DATABASE_URL", pg_url, raising=False)
    monkeypatch.setattr(config, "DATABASE_URL", pg_url)
    monkeypatch.setattr(db, "DATABASE_URL", pg_url, raising=False)
    model_admission._reset_schema_cache()
    conn = db.connect("state")
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS model_admission_slots ("
            "lease_id TEXT PRIMARY KEY, kind TEXT NOT NULL, owner TEXT NOT NULL,"
            " session_id TEXT NOT NULL DEFAULT '', run_id TEXT NOT NULL DEFAULT '',"
            " created_at DOUBLE PRECISION NOT NULL, heartbeat_at DOUBLE PRECISION NOT NULL,"
            " expires_at DOUBLE PRECISION NOT NULL)")
        conn.commit()
    finally:
        conn.close()

    monkeypatch.setattr(config, "MODEL_INTERACTIVE_LIMIT", 4)
    monkeypatch.setattr(config, "MODEL_BACKGROUND_LIMIT", 2)
    monkeypatch.setattr(config, "MODEL_TOTAL_INFLIGHT_LIMIT", 4)
    monkeypatch.setattr(config, "MODEL_ADMISSION_WAIT_TIMEOUT", 10.0)

    async def slow_astream(self, messages, stop=None, run_manager=None, **kw):
        await asyncio.sleep(0.05)
        yield ChatGenerationChunk(message=AIMessageChunk(content="ok"))
    monkeypatch.setattr(ChatOpenAI, "_astream", slow_astream)
    llm = _make_llm()

    async def worker(bg):
        with model_admission.call_kind("background" if bg else "interactive"):
            await llm.ainvoke([HumanMessage(content="hi")])

    async def main():
        await asyncio.gather(*(worker(i % 3 == 0) for i in range(12)))
        assert model_admission.active_counts()["total"] == 0
    asyncio.run(main())


def test_ac6_docs_updated():
    root = Path(__file__).resolve().parent.parent
    readme_text = (root / "README.md").read_text(encoding="utf-8")
    assert ("**版本：v0.102**" in readme_text or "**版本：v0.103**" in readme_text or ("**版本：v0.104**" in readme_text or "**版本：v0.105**" in readme_text))
    assert "| 22.3 ✅" in (root / "docs/PLAN.md").read_text(encoding="utf-8")
    handoff = (root / "docs/HANDOFF.md").read_text(encoding="utf-8")
    assert "只提交 local/domain-packs、不推送、不触碰 master/.sync-master" in handoff
    for tag in ("v0.84", "v0.90", "v0.92", "v0.93", "v0.94", "v0.95"):
        assert tag in handoff
