"""v0.59.0：上下文压缩摘要跨副本持久化。"""
import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from server import agent, config, context_summary, db, sessions
from server.state import STATE

from langchain_core.messages import HumanMessage


@pytest.fixture(autouse=True)
def _restore_agent_state():
    saved = (STATE.agent, STATE.llm, dict(agent._compact_cache))
    yield
    STATE.agent, STATE.llm = saved[0], saved[1]
    agent._compact_cache.clear()
    agent._compact_cache.update(saved[2])


class _FakeAgent:
    def __init__(self, msgs):
        self.msgs = msgs

    async def aget_state(self, config):
        return SimpleNamespace(values={"messages": self.msgs})


class _FakeLLM:
    def __init__(self, reply="新摘要"):
        self.reply = reply
        self.calls = 0

    async def ainvoke(self, prompt, **kw):
        self.calls += 1
        return SimpleNamespace(content=self.reply)


def _patch_ctx(monkeypatch, max_tokens=200, ratio=0.6, recent=30,
               hysteresis=200):
    monkeypatch.setattr(config, "CONTEXT_MAX_TOKENS", max_tokens)
    monkeypatch.setattr(config, "CONTEXT_COMPACT_RATIO", ratio)
    monkeypatch.setattr(config, "CONTEXT_RECENT_TOKENS", recent)
    monkeypatch.setattr(config, "CONTEXT_SUMMARY_HYSTERESIS_TOKENS", hysteresis)


def test_context_summary_roundtrip_and_delete():
    assert context_summary.save("s-1", "目标与决策", 8) is True
    got = context_summary.get("s-1")
    assert got["summary"] == "目标与决策"
    assert got["count"] == 8
    assert got["version"] == context_summary.SUMMARY_VERSION
    assert context_summary.delete("s-1") == 1
    assert context_summary.get("s-1") is None


def test_context_summary_rejects_stale_generation_and_tombstone():
    assert context_summary.save("s-2", "第一版", 3, 0) is True
    assert context_summary.save("s-2", "旧代际", 4, 1) is False
    with sqlite3.connect(config.STATE_DB) as conn:
        conn.execute(
            "INSERT INTO session_meta"
            " (session_id, owner_id, created, deleted, generation)"
            " VALUES (?,?,?,NULL,1)", ("s-2", "alice", 1.0))
    assert context_summary.get("s-2") is None
    assert context_summary.save("s-2", "新代际", 4, 1) is True
    assert context_summary.get("s-2")["summary"] == "新代际"
    sessions.mark_deleted("s-2")
    assert context_summary.get("s-2") is None
    assert context_summary.save("s-2", "删除后", 5, 1) is False


def test_prepare_compaction_loads_persisted_summary(monkeypatch):
    _patch_ctx(monkeypatch)
    sid = "s-replica"
    msgs = [HumanMessage("数" * 40) for _ in range(6)]
    assert context_summary.save(sid, "另一副本的摘要", 5) is True
    agent._compact_cache.pop(sid, None)
    llm = _FakeLLM("不该重摘")
    STATE.agent = _FakeAgent(msgs)
    STATE.llm = llm
    try:
        asyncio.run(agent.prepare_compaction(sid))
    finally:
        STATE.agent = None
        STATE.llm = None
    assert agent._compact_cache[sid] == {"summary": "另一副本的摘要", "count": 5}
    assert llm.calls == 0


def test_prepare_compaction_write_through_to_db(monkeypatch):
    _patch_ctx(monkeypatch, hysteresis=100)
    sid = "s-write"
    STATE.agent = _FakeAgent([HumanMessage("数" * 40) for _ in range(6)])
    STATE.llm = _FakeLLM("写穿摘要")
    try:
        asyncio.run(agent.prepare_compaction(sid, 0))
    finally:
        STATE.agent = None
        STATE.llm = None
    assert context_summary.get(sid)["summary"] == "写穿摘要"
    assert context_summary.get(sid)["count"] == 5


def test_postgres_ddl_includes_context_summaries():
    assert "context_summaries" in db.PG_TABLES
    assert "CREATE TABLE IF NOT EXISTS context_summaries" in db.PG_DDL
