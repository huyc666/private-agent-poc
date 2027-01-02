"""审批异步化一期（v0.35.0，spec approval-async）：认领互斥、后台 resume、
失败不重试、悬挂收尾、会话互斥判定。"""
import asyncio
import sqlite3
import time

from server import agent, approval, approval_worker, audit, config, notifications, sessions
from server.state import STATE
from server.agent import streaming as agent_streaming


def _create(session_id="", tool="delete_workspace_file", owner="alice"):
    """在指定会话/用户上下文里创建审批（session_id、user_id 写进记录）。"""
    from server import usage
    tok_s = usage.current_session.set(session_id)
    tok_u = usage.current_user.set(owner)
    try:
        return approval.create_approval(tool, {"path": "x.md"})
    finally:
        usage.current_user.reset(tok_u)
        usage.current_session.reset(tok_s)


def _approve(aid):
    assert approval.resolve(aid, True, "boss", "approver") == "ok"


def _rec(aid):
    return [r for r in approval.list_recent(limit=50) if r["aid"] == aid][0]


def _fake_stream(events=None, delay=0.0, raises=None):
    """替身 stream_reply：按脚本产出事件（不碰真实图/模型）。"""
    async def _gen(*_a, **_kw):
        if delay:
            await asyncio.sleep(delay)
        if raises is not None:
            raise raises
        for ev in events or []:
            yield ev
    return _gen


def _run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------ 认领与状态迁移

def test_claim_for_resume_is_atomic():
    aid = _create("s-claim")
    _approve(aid)
    assert approval.claim_for_resume(aid) is True
    assert approval.claim_for_resume(aid) is False, "并发认领只允许一次成功"
    assert _rec(aid)["resume_state"] == "resuming"


def test_claim_requires_approved_status():
    aid = _create("s-claim2")
    assert approval.claim_for_resume(aid) is False, "pending 不得被认领"


def test_mark_resume_done_sets_executed_at():
    aid = _create("s-done")
    _approve(aid)
    approval.claim_for_resume(aid)
    approval.mark_resume_done(aid)
    rec = _rec(aid)
    assert rec["resume_state"] == "done" and rec["executed_at"]


def test_mark_resume_failed_only_from_resuming():
    aid = _create("s-fail")
    _approve(aid)
    approval.mark_resume_failed(aid, "未认领")
    assert not _rec(aid)["resume_state"], "未认领的记录不得被标记失败"
    approval.claim_for_resume(aid)
    approval.mark_resume_failed(aid, "boom")
    assert _rec(aid)["resume_state"] == "failed"


def test_failed_record_not_requeued():
    aid = _create("s-requeue")
    _approve(aid)
    approval.claim_for_resume(aid)
    approval.mark_resume_failed(aid, "boom")
    assert approval.list_resumable() == [], "失败终态不得重新入队（不自动重试）"


def test_reset_stale_resuming_respects_grace():
    aid = _create("s-stale")
    _approve(aid)
    approval.claim_for_resume(aid)
    assert approval.reset_stale_resuming(grace=300) == 0, "刚认领的不误伤"
    conn = sqlite3.connect(config.STATE_DB)
    conn.execute("UPDATE approvals SET resume_heartbeat = ? WHERE aid = ?",
                 (time.time() - 1000, aid))
    conn.commit()
    conn.close()
    assert approval.reset_stale_resuming(grace=300) == 1
    assert _rec(aid)["resume_state"] == "failed"


def test_reset_stale_resuming_uses_claim_time_not_decision_time():
    """一小时前批准、刚刚才认领的长任务不能被误判为悬挂。"""
    aid = _create("s-long-approval")
    _approve(aid)
    conn = sqlite3.connect(config.STATE_DB)
    conn.execute("UPDATE approvals SET decided = ? WHERE aid = ?",
                 (time.time() - 3600, aid))
    conn.commit()
    conn.close()
    approval.claim_for_resume(aid)
    assert approval.reset_stale_resuming(grace=540) == 0
    assert _rec(aid)["resume_state"] == "resuming"


# ------------------------------------------------------------ 会话互斥判定

def test_has_open_approval_states():
    sid = "s-open"
    aid = _create(sid)
    assert approval.has_open_approval(sid) is True, "pending 阻塞会话"
    _approve(aid)
    assert approval.has_open_approval(sid) is True, "approved 未认领仍阻塞"
    approval.claim_for_resume(aid)
    assert approval.has_open_approval(sid) is True, "resuming 仍阻塞"
    approval.mark_resume_done(aid)
    assert approval.has_open_approval(sid) is False, "执行完成解除阻塞"
    assert approval.has_open_approval("s-none") is False


def test_has_open_approval_false_after_reject():
    sid = "s-rej"
    aid = _create(sid)
    approval.resolve(aid, False, "boss", "approver")
    assert approval.has_open_approval(sid) is False


# ------------------------------------------------------------ 后台 resume

def test_resume_once_success_writes_assistant_and_notifies(monkeypatch):
    sid = "s-w1"
    assert sessions.register_session(sid, "alice") == "ok"
    aid = _create(sid)
    _approve(aid)
    monkeypatch.setattr(agent_streaming, "stream_reply", _fake_stream(
        [{"type": "token", "content": "已删除 x.md"},
         {"type": "done", "usage": {}}]))

    assert _run(approval_worker.resume_once(aid)) == "done"
    rec = _rec(aid)
    assert rec["resume_state"] == "done" and rec["executed_at"]
    msgs = sessions.history(sid, limit=10)
    assert any(m["role"] == "assistant" and "已删除 x.md" in m["content"]
               for m in msgs), "后台执行结果必须落回原会话"
    notes = notifications.list_unread(sid, "alice")
    assert any("approval_done" in n["action"] for n in notes)
    assert audit.query(action="审批后台执行完成")


def test_resume_once_passes_resume_aid_and_fence(monkeypatch):
    """resume 必须以 resume_aid + 当前代际进图，否则推进的不是中断现场。"""
    sid = "s-w2"
    sessions.register_session(sid, "alice")
    aid = _create(sid)
    _approve(aid)
    seen = {}

    async def _gen(messages, **kw):
        seen.update(kw)
        yield {"type": "done", "usage": {}}

    monkeypatch.setattr(agent_streaming, "stream_reply", _gen)
    assert _run(approval_worker.resume_once(aid)) == "done"
    assert seen["resume_aid"] == aid
    assert seen["generation"] == sessions.fence_value(sid)
    assert seen["session_id"] == sid and seen["user_id"] == "alice"


def test_resume_once_error_event_marks_failed_without_retry(monkeypatch):
    sid = "s-w3"
    sessions.register_session(sid, "alice")
    aid = _create(sid)
    _approve(aid)
    monkeypatch.setattr(agent_streaming, "stream_reply", _fake_stream(
        [{"type": "error", "content": "模型调用失败"}]))

    assert _run(approval_worker.resume_once(aid)) == "failed"
    assert _rec(aid)["resume_state"] == "failed"
    assert approval.list_resumable() == []
    assert audit.query(action="审批后台执行失败")
    assert sessions.history(sid, limit=10) == [], "失败不得落半截回复"


def test_resume_once_timeout_marks_failed(monkeypatch):
    sid = "s-w4"
    sessions.register_session(sid, "alice")
    aid = _create(sid)
    _approve(aid)
    monkeypatch.setattr(config, "APPROVAL_RESUME_TIMEOUT", 0.05)
    monkeypatch.setattr(agent_streaming, "stream_reply", _fake_stream(delay=1.0))

    assert _run(approval_worker.resume_once(aid)) == "failed"
    assert _rec(aid)["resume_state"] == "failed"


def test_resume_once_takeover_does_not_report_done(monkeypatch):
    sid = "s-w-takeover"
    sessions.register_session(sid, "alice")
    aid = _create(sid)
    _approve(aid)

    async def _gen(*_a, **_kw):
        yield {"type": "token", "content": "已删除 x.md"}
        approval._execute(
            "UPDATE approvals SET worker_id = 'node-other' WHERE aid = ?", (aid,))
        yield {"type": "done", "usage": {}}

    monkeypatch.setattr(agent_streaming, "stream_reply", _gen)
    assert _run(approval_worker.resume_once(aid)) == "skipped"
    assert _rec(aid)["resume_state"] == "resuming"
    assert sessions.history(sid, limit=10) == []
    notes = notifications.list_unread(sid, "alice")
    assert not any("approval_done" in n["action"] for n in notes)


def test_resume_once_deleted_session_fails_closed(monkeypatch):
    sid = "s-w5"
    sessions.register_session(sid, "alice")
    aid = _create(sid)
    _approve(aid)
    sessions.mark_deleted(sid)
    monkeypatch.setattr(agent_streaming, "stream_reply", _fake_stream(
        [{"type": "token", "content": "不该出现"}]))

    assert _run(approval_worker.resume_once(aid)) == "failed"
    assert _rec(aid)["resume_state"] == "failed"
    assert sessions.history(sid, limit=10) == []


def test_resume_once_without_session_id_fails():
    aid = _create("")           # 无会话上下文创建的审批
    _approve(aid)
    assert _run(approval_worker.resume_once(aid)) == "failed"
    assert _rec(aid)["resume_state"] == "failed"


def test_resume_once_skips_already_claimed(monkeypatch):
    sid = "s-w6"
    sessions.register_session(sid, "alice")
    aid = _create(sid)
    _approve(aid)
    approval.claim_for_resume(aid)
    monkeypatch.setattr(agent_streaming, "stream_reply", _fake_stream(
        [{"type": "done", "usage": {}}]))
    assert _run(approval_worker.resume_once(aid)) == "skipped"


def test_second_approval_in_resume_does_not_fail(monkeypatch):
    """resume 轮再遇审批中断：新的 pending 已生成，本轮不算失败。"""
    sid = "s-w7"
    sessions.register_session(sid, "alice")
    aid = _create(sid)
    _approve(aid)
    monkeypatch.setattr(agent_streaming, "stream_reply", _fake_stream(
        [{"type": "approval_pending", "approval_id": "newaid",
          "tool": "create_pack"}]))
    assert _run(approval_worker.resume_once(aid)) == "done"
    assert _rec(aid)["resume_state"] == "done"
    # v0.36.0：二次挂起必须留痕（会话说明 + 通知 + 审计），否则用户以为做完了
    hist = sessions.history(sid)
    assert any("已挂起等待处理" in (m.get("content") or "") and "newaid" in
               (m.get("content") or "") for m in hist), hist
    notes = notifications.list_unread(sid, "alice")
    assert any(str(n.get("action") or "").startswith(
        "approval_resumed_pending:create_pack:") for n in notes), notes
    rows = audit.query(action="审批续跑再次挂起", limit=50)
    assert any(r["target"] == aid for r in rows), rows


def test_resume_once_restores_connector_inbound_role(monkeypatch):
    """连接器入站会话的 owner 不在 api_users 表里，resume 必须按连接器配置还原
    角色/部门，否则 inbound.role=approver 的连接器会在后台被降权成 user。"""
    from server import connectors
    seen = {}

    def _fake_get(name):
        return {"name": name,
                "inbound": {"enabled": True, "role": "approver",
                            "department": "采购部"}}

    monkeypatch.setattr(connectors, "get", _fake_get)
    sid = "s-conn-role"
    sessions.register_session(sid, "connector:im-notify:alice")
    aid = _create(sid, owner="connector:im-notify:alice")
    _approve(aid)

    async def _gen(messages, **kw):
        seen.update(kw)
        yield {"type": "done", "usage": {}}

    monkeypatch.setattr(agent_streaming, "stream_reply", _gen)
    assert _run(approval_worker.resume_once(aid)) == "done"
    assert seen["identity"].role == "approver"
    assert seen["identity"].department == "采购部"


def test_resolve_identity_scope_falls_back_for_unknown_user():
    role, department = approval_worker._resolve_identity_scope("ghost")
    assert (role, department) == ("user", ""), "未知用户 fail-closed"


# ------------------------------------------------------------ 批量扫描

def test_scan_once_handles_all_resumable(monkeypatch):
    aids = []
    for i in range(3):
        sid = f"s-scan{i}"
        sessions.register_session(sid, "alice")
        aid = _create(sid)
        _approve(aid)
        aids.append(aid)
    monkeypatch.setattr(agent_streaming, "stream_reply", _fake_stream(
        [{"type": "token", "content": "ok"}]))

    assert _run(approval_worker.scan_once()) == 3
    assert approval.list_resumable() == []
    assert all(_rec(a)["resume_state"] == "done" for a in aids)


def test_scan_once_survives_single_failure(monkeypatch):
    good = _create("s-sg")
    _approve(good)
    sessions.register_session("s-sg", "alice")
    bad = _create("")           # 无会话 → 必失败
    _approve(bad)
    monkeypatch.setattr(agent_streaming, "stream_reply", _fake_stream(
        [{"type": "done", "usage": {}}]))

    assert _run(approval_worker.scan_once()) == 2
    assert _rec(good)["resume_state"] == "done"
    assert _rec(bad)["resume_state"] == "failed"


# ------------------------------------------------------------ 生命周期

def test_start_stop_loop_idempotent():
    async def _scenario():
        task = approval_worker.start_loop()
        assert approval_worker.start_loop() is task, "重复启动返回同一任务"
        await approval_worker.stop_loop()
        assert task.done()
        await approval_worker.stop_loop()      # 幂等
    _run(_scenario())
