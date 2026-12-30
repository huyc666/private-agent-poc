"""回归：_GuardedLLM 作为 Runnable 适配 create_react_agent（_run_react 真实链路）。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool

from server.orchestration import execution as orch_exec


class _BindableFake(FakeListChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


@tool
def _noop_tool(query: str) -> str:
    """测试占位工具。"""
    return f"result:{query}"


def _ctx():
    return orch_exec._Context(
        identity=SimpleNamespace(username="u-test", role="user", department=""),
        session_id="sess-guarded-fix", generation=None, run_id="run-guarded-fix")


def test_run_react_executes_graph_with_guarded_runnable(monkeypatch):
    ctx = _ctx()
    calls = []
    orig_guard = ctx.before_model_call

    def counting_guard():
        calls.append(1)
        orig_guard()

    monkeypatch.setattr(ctx, "before_model_call", counting_guard)
    llm = _BindableFake(responses=["最终答案"])
    out = asyncio.run(orch_exec._run_react(
        ctx, llm, [_noop_tool], [HumanMessage(content="你好")]))
    assert out == "最终答案"
    assert len(calls) >= 1 and ctx.calls == len(calls)


def test_guarded_llm_sync_invoke_runs_guard():
    ctx = _ctx()
    seen = []
    monkeypatch_ctx = ctx
    orig = monkeypatch_ctx.before_model_call
    monkeypatch_ctx.before_model_call = lambda: (seen.append(1), orig())[1]
    llm = _BindableFake(responses=["同步ok"])
    resp = orch_exec._GuardedLLM(llm, ctx).invoke([HumanMessage(content="hi")])
    assert resp.content == "同步ok" and seen == [1]
