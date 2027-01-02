"""P17.1 调度失败留痕可诊断（v0.82）：异常日志上下文、尝试表 reason、
list_trigger_attempts 终态耗时与 run_id、SCHEDULER_OPS 文档。

对应 docs/PLAN.md P17.1：executor.execute_job() 异常分支补
schedule_id/definition_name/异常消息（截断）；_finish_attempt() 的 reason
带同信息；list_trigger_attempts() 输出补 outcome 与终态耗时。
"""
import asyncio
import logging
import sqlite3
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from server import audit, auth, config, orchestration as orch, state, usage
from server.orchestration import runners as orchestration_runners
from server.orchestration import instances as orchestration_instances

ROOT = Path(__file__).resolve().parents[1]


def _sched():
    from server import schedulers
    return schedulers


class _FakeLLM:
    async def ainvoke(self, messages, config=None):
        return AIMessage(content="步骤产出")


def _prepare_llm(monkeypatch):
    monkeypatch.setattr(state.STATE, "llm", _FakeLLM())


def _def_dict(name="sched-demo"):
    return {
        "name": name, "version": "1", "description": "调度测试定义",
        "params": [{"name": "topic", "type": "string", "description": "主题",
                    "required": True, "default": ""}],
        "task_template": "处理主题 {{topic}}",
        "roles": [{"id": "r", "prompt": "执行者", "tools": []}],
        "steps": [{"id": "s", "role": "r", "mode": "single"}],
    }


def _register_timer(username="carol", role="approver", name="sched-demo"):
    auth.add_user(username, role=role)
    orch.save_definition(_def_dict(name), scope=None)
    ident = usage.Identity(username=username, role=role,
                           department="", auth_source="bearer")
    usage.current_identity.set(ident)
    usage.current_user.set(username)
    out = _sched().create_schedule(name, interval_seconds=60,
                                   params={"topic": "周报"}, now=1000.0)
    assert out["status"] == "ok", out.get("error")
    return out["schedule_id"]


def _attempt_rows():
    conn = sqlite3.connect(config.STATE_DB)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM workflow_trigger_attempts ORDER BY created_at"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    return [dict(r) for r in rows]


def test_p171_exception_branch_logs_context_and_reason(monkeypatch, caplog):
    _register_timer()
    _prepare_llm(monkeypatch)
    S = _sched()
    job = S.process_due(1060.0)[0]

    async def boom(*a, **k):
        raise RuntimeError("编排爆炸\n第二行")

    monkeypatch.setattr(orchestration_runners, "run_triggered", boom)
    with caplog.at_level(logging.ERROR):
        out = asyncio.run(S.execute_job(job))
    assert "自动触发执行失败（RuntimeError）" in out

    msgs = [r.getMessage() for r in caplog.records
            if "自动触发执行失败" in r.getMessage()]
    assert msgs, caplog.text
    line = msgs[0]
    sched_id = job["schedule_id"]
    assert f"schedule={sched_id}" in line
    assert "definition=sched-demo" in line
    assert "RuntimeError" in line
    assert "编排爆炸" in line
    assert "\n" not in line  # 异常消息单行化

    rows = [r for r in _attempt_rows() if r["schedule_id"] == sched_id]
    assert len(rows) == 1
    row = rows[0]
    assert row["outcome"] == "failed"
    assert "RuntimeError" in row["reason"]
    assert "编排爆炸" in row["reason"]
    assert row["run_id"].startswith("wfr-")
    assert row["finished_at"]

    listing = S.list_trigger_attempts(limit=10)
    assert "终态：failed" in listing
    assert "耗时：" in listing
    assert f"run_id：{row['run_id']}" in listing
    assert "原因：执行异常（RuntimeError）：编排爆炸" in listing


def test_p171_exception_message_truncated_to_200(monkeypatch, caplog):
    _register_timer()
    _prepare_llm(monkeypatch)
    S = _sched()
    job = S.process_due(1060.0)[0]

    async def boom(*a, **k):
        raise ValueError("长" * 500)

    monkeypatch.setattr(orchestration_runners, "run_triggered", boom)
    with caplog.at_level(logging.ERROR):
        asyncio.run(S.execute_job(job))
    row = [r for r in _attempt_rows()
           if r["schedule_id"] == job["schedule_id"]][0]
    reason_tail = row["reason"].split("：", 1)[1]
    assert len(reason_tail) == 200
    rec = [r for r in caplog.records if "自动触发执行失败" in r.getMessage()][0]
    assert "长" * 201 not in rec.getMessage()


def test_p171_non_completed_status_branch_logs_and_reason(monkeypatch, caplog):
    _register_timer()
    _prepare_llm(monkeypatch)
    S = _sched()
    job = S.process_due(1060.0)[0]

    async def run(*a, **k):
        return "编排结束但失败"

    monkeypatch.setattr(orchestration_runners, "run_triggered", run)
    monkeypatch.setattr(orchestration_instances, "instance_status_for_run", lambda rid: "failed")
    with caplog.at_level(logging.WARNING):
        asyncio.run(S.execute_job(job))
    msgs = [r.getMessage() for r in caplog.records
            if "自动触发执行失败" in r.getMessage()]
    assert msgs
    assert f"schedule={job['schedule_id']}" in msgs[0]
    assert "definition=sched-demo" in msgs[0]
    row = [r for r in _attempt_rows()
           if r["schedule_id"] == job["schedule_id"]][0]
    assert row["outcome"] == "failed"
    assert row["reason"] == "执行失败（实例状态：failed）"


def test_p171_duration_formatting():
    from server.schedulers.store import _fmt_duration
    assert _fmt_duration(100.0, 100.5) == "500ms"
    assert _fmt_duration(100.0, 112.34) == "12.3s"
    assert _fmt_duration(100.0, None) == ""
    assert _fmt_duration(100.0, 99.0) == ""
    assert _fmt_duration("bad", 100.0) == ""


def test_p171_docs_and_plan():
    doc = (ROOT / "docs" / "SCHEDULER_OPS.md").read_text(encoding="utf-8")
    for needle in ("workflow_trigger_attempts", "自动触发执行失败 schedule=",
                   "list_trigger_attempts", "终态：failed", "耗时：",
                   "run_id", "ATTEMPT_CAPACITY = 100_000",
                   "SCHEDULER_MAX_CONCURRENT", "RUN_LEASE_TTL = 90.0"):
        assert needle in doc, needle
    plan = (ROOT / "docs" / "PLAN.md").read_text(encoding="utf-8")
    assert "| 17.1 | **67** ✅ |" in plan
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "**版本：v0." in readme
    assert "docs/SCHEDULER_OPS.md" in readme
    assert "**v0.82**" in readme
