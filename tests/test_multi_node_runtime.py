"""v0.63 多节点调度/滚动升级安全：实例登记、领导者租约、运行租约、
owner-aware 恢复与审批 resume 心跳。"""
import sqlite3
import time

import pytest

from server import approval, config, instance, orchestration as orch, schedulers
from server.schedulers import schema as schedulers_schema


def _conn():
    conn = sqlite3.connect(config.STATE_DB)
    conn.row_factory = sqlite3.Row
    return conn


def test_instance_registration_heartbeat_and_stop(monkeypatch):
    monkeypatch.setattr(instance, "INSTANCE_ID", "node-a")
    assert instance.register() is True
    assert "node-a" in instance.live_ids(now=time.time())
    assert instance.heartbeat(now=time.time()) is True
    assert instance.stop(now=time.time()) is True
    assert "node-a" not in instance.live_ids(now=time.time())
    assert "node-a" in instance.dead_ids(now=time.time())


def test_cluster_lease_is_exclusive_and_recoverable(monkeypatch):
    now = 1000.0
    monkeypatch.setattr(instance, "INSTANCE_ID", "node-a")
    assert instance.acquire_lease("scheduler", "node-a", 60, now=now)
    assert not instance.acquire_lease("scheduler", "node-b", 60, now=now + 1)
    assert instance.renew_lease("scheduler", "node-a", 60, now=now + 10)
    assert not instance.renew_lease("scheduler", "node-b", 60, now=now + 10)
    assert instance.acquire_lease("scheduler", "node-b", 60, now=now + 80)
    assert not instance.renew_lease("scheduler", "node-a", 60, now=now + 81)


def _seed_schedule(sid, definition, *, owner="", trigger="", heartbeat=None,
                   running_since=None, next_run=0.0):
    conn = _conn()
    try:
        schedulers._ensure_schema(conn)
        conn.execute(
            "INSERT INTO workflow_schedules (schedule_id, definition_name,"
            " params_json, interval_seconds, status, creator, next_run,"
            " running_since, running_trigger_id, running_owner,"
            " running_heartbeat, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, definition, "{}", 60, "active", "carol", next_run,
             running_since, trigger, owner, heartbeat, 0.0))
        conn.commit()
    finally:
        conn.close()


def _seed_instance(iid, *, owner="", status="running", schedule_id="",
                   trigger_id="", started_at=None):
    conn = _conn()
    try:
        orch._wf_ensure_schema(conn)
        conn.execute(
            "INSERT INTO workflow_instances (instance_id, definition_name,"
            " definition_version, definition_hash, initiator, department,"
            " session_id, run_id, params_json, status, failed_step, error,"
            " started_at, outputs_json, summary, schedule_id, trigger_id,"
            " owner_id) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (iid, "sched-demo", "1", "h", "carol", "", "", "", "{}", status,
             "", "", started_at if started_at is not None else time.time(),
             "{}", "", schedule_id, trigger_id, owner))
        conn.commit()
    finally:
        conn.close()


def test_live_run_lease_blocks_new_trigger(monkeypatch):
    monkeypatch.setattr(instance, "INSTANCE_ID", "node-b")
    now = 5000.0
    _seed_schedule("s-a", "demo", owner="node-a", trigger="trg-a",
                   heartbeat=now - 10, running_since=now - 10)
    assert not schedulers._acquire_run("s-b", "demo", "trg-b", now)


def test_expired_run_lease_is_taken_over_and_old_owner_fenced(monkeypatch):
    monkeypatch.setattr(instance, "INSTANCE_ID", "node-b")
    now = 5000.0
    _seed_instance("wfi-old", owner="node-a", schedule_id="s-a",
                   trigger_id="trg-a")
    _seed_schedule("s-a", "demo", owner="node-a", trigger="trg-a",
                   heartbeat=now - schedulers.RUN_LEASE_TTL - 1,
                   running_since=now - 200)
    _seed_schedule("s-b", "demo", owner="", trigger="",
                   heartbeat=None, running_since=None)
    conn = _conn()
    try:
        schedulers._ensure_schema(conn)
        conn.execute(
            "INSERT INTO workflow_trigger_attempts (attempt_id, schedule_id,"
            " trigger_id, trigger_source, result, outcome, owner_id, created_at)"
            " VALUES ('a-old','s-a','trg-a','scheduled','triggered','',"
            "'node-a',?)", (now - 200,))
        conn.commit()
    finally:
        conn.close()
    assert schedulers._acquire_run("s-b", "demo", "trg-b", now)
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT status, error FROM workflow_instances"
            " WHERE instance_id='wfi-old'").fetchone()
        assert row["status"] == "failed"
        assert row["error"] == "运行租约被接管"
    finally:
        conn.close()

    assert orch.finish_instance_row(
        "wfi-old", status="completed", owner_id="node-a") is False
    assert orch.update_instance_step(
        "wfi-old", "step-1", status="completed", owner_id="node-a") is False
    schedulers._finish_attempt(
        "s-a", "trg-a", "completed", owner="node-a")
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT outcome FROM workflow_trigger_attempts"
            " WHERE attempt_id='a-old'").fetchone()
        assert row["outcome"] == "abandoned"
    finally:
        conn.close()


def test_heartbeat_db_failure_does_not_report_lost_lease(monkeypatch):
    monkeypatch.setattr(schedulers_schema, "_connect", lambda: (_ for _ in ()).throw(
        RuntimeError("db down")))
    assert schedulers._heartbeat_run("s-a", "trg-a", "node-a") is None


def test_cluster_cleanup_removes_old_dead_instances(monkeypatch):
    monkeypatch.setattr(instance, "INSTANCE_ID", "node-a")
    now = 10_000.0
    assert instance.register(now=now)
    conn = _conn()
    try:
        conn.execute(
            "INSERT INTO cluster_instances (instance_id, hostname, pid,"
            " started_at, heartbeat_at, stopped_at, version)"
            " VALUES ('dead-old','h',1,?,?,NULL,'0.63')",
            (now - instance.INSTANCE_RETENTION - 1,
             now - instance.INSTANCE_RETENTION - 1))
        conn.execute(
            "INSERT INTO cluster_instances (instance_id, hostname, pid,"
            " started_at, heartbeat_at, stopped_at, version)"
            " VALUES ('stopped-old','h',1,?,?,?, '0.63')",
            (now - 10, now - 10, now - instance.INSTANCE_RETENTION - 1))
        conn.commit()
    finally:
        conn.close()
    assert instance.cleanup_instances(now=now) == 2


def test_recovery_only_touches_dead_owners(monkeypatch):
    monkeypatch.setattr(instance, "INSTANCE_ID", "node-c")
    now = 8000.0
    _seed_instance("wfi-dead", owner="node-a")
    _seed_instance("wfi-live", owner="node-b")
    _seed_schedule("s-dead", "demo", owner="node-a", trigger="trg-a",
                   heartbeat=now - 1, running_since=now - 1)
    _seed_schedule("s-live", "demo2", owner="node-b", trigger="trg-b",
                   heartbeat=now - 1, running_since=now - 1)
    conn = _conn()
    try:
        schedulers._ensure_schema(conn)
        conn.execute(
            "INSERT INTO workflow_trigger_attempts (attempt_id, schedule_id,"
            " trigger_id, trigger_source, result, outcome, owner_id, created_at)"
            " VALUES ('a-dead','s-dead','trg-a','scheduled','triggered','',"
            "'node-a',?)", (now - 1,))
        conn.execute(
            "INSERT INTO workflow_trigger_attempts (attempt_id, schedule_id,"
            " trigger_id, trigger_source, result, outcome, owner_id, created_at)"
            " VALUES ('a-live','s-live','trg-b','scheduled','triggered','',"
            "'node-b',?)", (now - 1,))
        conn.commit()
    finally:
        conn.close()

    result = schedulers.recover_orphaned_runs(now=now, dead={"node-a"})
    assert result["instances"] == 1
    conn = _conn()
    try:
        rows = {r["instance_id"]: r for r in conn.execute(
            "SELECT instance_id, status FROM workflow_instances")}
        assert rows["wfi-dead"]["status"] == "failed"
        assert rows["wfi-live"]["status"] == "running"
        scheds = {r["schedule_id"]: r for r in conn.execute(
            "SELECT schedule_id, running_owner FROM workflow_schedules")}
        assert scheds["s-dead"]["running_owner"] == ""
        assert scheds["s-live"]["running_owner"] == "node-b"
        attempts = {r["attempt_id"]: r for r in conn.execute(
            "SELECT attempt_id, outcome FROM workflow_trigger_attempts")}
        assert attempts["a-dead"]["outcome"] == "abandoned"
        assert attempts["a-live"]["outcome"] == ""
    finally:
        conn.close()


def test_legacy_attempt_with_live_lease_is_not_abandoned(monkeypatch):
    monkeypatch.setattr(instance, "INSTANCE_ID", "node-c")
    now = 9000.0
    _seed_schedule("s-legacy", "demo", owner="", trigger="trg-live",
                   running_since=now - 1)
    conn = _conn()
    try:
        schedulers._ensure_schema(conn)
        conn.execute(
            "INSERT INTO workflow_trigger_attempts (attempt_id, schedule_id,"
            " trigger_id, trigger_source, result, outcome, owner_id, created_at)"
            " VALUES ('a-legacy','s-legacy','trg-live','scheduled','triggered',"
            "'','',?)", (now - 7200,))
        conn.commit()
    finally:
        conn.close()

    schedulers.recover_orphaned_runs(now=now, dead={"node-x"})
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT outcome FROM workflow_trigger_attempts"
            " WHERE attempt_id='a-legacy'").fetchone()
        assert row["outcome"] == ""
    finally:
        conn.close()


def test_legacy_attempt_without_lease_is_abandoned(monkeypatch):
    monkeypatch.setattr(instance, "INSTANCE_ID", "node-c")
    now = 9000.0
    conn = _conn()
    try:
        schedulers._ensure_schema(conn)
        conn.execute(
            "INSERT INTO workflow_trigger_attempts (attempt_id, schedule_id,"
            " trigger_id, trigger_source, result, outcome, owner_id, created_at)"
            " VALUES ('a-orphan','s-gone','trg-gone','scheduled','triggered',"
            "'','',?)", (now - 7200,))
        conn.commit()
    finally:
        conn.close()

    result = schedulers.recover_orphaned_runs(now=now, dead={"node-x"})
    assert result["attempts"] == 1
    conn = _conn()
    try:
        row = conn.execute(
            "SELECT outcome, reason FROM workflow_trigger_attempts"
            " WHERE attempt_id='a-orphan'").fetchone()
        assert row["outcome"] == "abandoned"
        assert row["reason"] == "进程重启中断，执行结果未知"
    finally:
        conn.close()


def test_approval_resume_heartbeat_and_owner_fence(monkeypatch):
    from server import usage

    monkeypatch.setattr(instance, "INSTANCE_ID", "node-a")
    monkeypatch.setattr(approval, "WORKER_ID", "node-a")
    tok_s = usage.current_session.set("s-approval")
    tok_u = usage.current_user.set("carol")
    try:
        aid = approval.create_approval("delete_workspace_file", {"path": "x"})
    finally:
        usage.current_user.reset(tok_u)
        usage.current_session.reset(tok_s)
    assert approval.resolve(aid, True, "boss", "approver") == "ok"
    assert approval.claim_for_resume(aid, now=1000.0)
    rec = approval._query_one(
        "SELECT worker_id, resume_heartbeat FROM approvals WHERE aid = ?",
        (aid,))
    assert rec["worker_id"] == "node-a"
    assert rec["resume_heartbeat"] == 1000.0
    assert approval.reset_stale_resuming(
        grace=300, now=1100.0, dead_workers={"node-b"}) == 0
    assert approval.reset_stale_resuming(
        grace=300, now=1000.0 + approval.APPROVAL_RESUME_LEASE_TTL + 1,
        dead_workers=set()) == 1
    assert approval.mark_resume_done(aid, worker_id="node-b") is False
