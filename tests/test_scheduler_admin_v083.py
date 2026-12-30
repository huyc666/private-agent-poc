"""P17.2 调度管理可见性（v0.83）：管理端点 + 连续失败计数 + 失败审计
+ 控制台调度页签 + 文档/PLAN/README 断言。

对应 docs/PLAN.md 17.2：GET /api/admin/schedules（列表 + 最近尝试 + 连续
失败计数）、GET /api/admin/schedules/{id}/attempts、控制台「调度」页签
（admin-only，19 页签）、failed/abandoned 终态写审计「调度执行失败」。
"""
import re
import sqlite3
from pathlib import Path

from server import audit, auth, config, orchestration as orch, usage
from server import schedulers

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "web" / "console.html"
MAIN_JS = ROOT / "web" / "assets" / "console" / "main.js"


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
    out = schedulers.create_schedule(name, interval_seconds=60,
                                     params={"topic": "周报"}, now=1000.0)
    assert out["status"] == "ok", out.get("error")
    return out["schedule_id"]


def _add_attempt(schedule_id, trigger_id, *, result="triggered", outcome="",
                 created_at=1000.0, finished_at=None, reason="",
                 run_id="", owner_id="", creator="carol"):
    conn = sqlite3.connect(config.STATE_DB)
    try:
        conn.execute(
            "INSERT INTO workflow_trigger_attempts (attempt_id, schedule_id,"
            " trigger_id, trigger_source, definition_name, creator, result,"
            " reason, outcome, finished_at, run_id, owner_id, payload_json,"
            " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            ("wft-" + trigger_id, schedule_id, trigger_id, "scheduled",
             "sched-demo", creator, result, reason, outcome, finished_at,
             run_id, owner_id, "{}", created_at))
        conn.commit()
    finally:
        conn.close()


def _admin_client(client_factory):
    key = auth.add_user("root", role="admin")
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {key}"})
    return c


def test_admin_schedules_guard_roles(client_factory):
    key = auth.add_user("u1", role="user")
    user = client_factory()
    user.headers.update({"Authorization": f"Bearer {key}"})
    assert user.get("/api/admin/schedules").status_code == 403
    assert user.get(
        "/api/admin/schedules/sch-x/attempts").status_code == 403
    anon = client_factory()
    assert anon.get("/api/admin/schedules").status_code == 401


def test_admin_schedules_counts_and_last_attempt(client_factory, monkeypatch):
    sid = _register_timer()
    # 旧 → 新：completed, failed, skipped(非 triggered), failed, abandoned, ''(在途)
    _add_attempt(sid, "t1", outcome="completed", created_at=1001.0,
                 finished_at=1002.0)
    _add_attempt(sid, "t2", outcome="failed", created_at=1002.0,
                 finished_at=1004.0, reason="执行异常（RuntimeError）：boom",
                 run_id="wfr-aaa")
    _add_attempt(sid, "t3", result="skipped", outcome="skipped",
                 created_at=1003.0, reason="运行中互斥")
    _add_attempt(sid, "t4", outcome="failed", created_at=1004.0,
                 finished_at=1005.0, reason="执行失败（实例状态：failed）",
                 run_id="wfr-bbb")
    _add_attempt(sid, "t5", outcome="abandoned", created_at=1005.0,
                 finished_at=1007.5, reason="实例失联，执行结果未知",
                 run_id="wfr-ccc", owner_id="inst-dead")
    _add_attempt(sid, "t6", outcome="", created_at=1006.0)
    c = _admin_client(client_factory)
    data = c.get("/api/admin/schedules").json()
    rows = [r for r in data["schedules"] if r["schedule_id"] == sid]
    assert len(rows) == 1
    row = rows[0]
    assert row["consecutive_failures"] == 3
    assert row["attempt_count"] == 6
    assert row["fail_count"] == 3
    assert row["last_attempt"]["trigger_id"] == "t6"
    assert len(row["recent_attempts"]) == 5
    assert row["definition_name"] == "sched-demo"
    assert row["creator"] == "carol"
    assert row["interval_seconds"] == 60
    assert row["next_run_text"]
    assert row["params_summary"] == "topic=周报"


def test_admin_schedules_streak_resets_on_completed(client_factory):
    sid = _register_timer()
    _add_attempt(sid, "a1", outcome="failed", created_at=1001.0,
                 finished_at=1002.0)
    _add_attempt(sid, "a2", outcome="completed", created_at=1002.0,
                 finished_at=1003.0)
    _add_attempt(sid, "a3", outcome="failed", created_at=1003.0,
                 finished_at=1004.0)
    c = _admin_client(client_factory)
    row = [r for r in c.get("/api/admin/schedules").json()["schedules"]
           if r["schedule_id"] == sid][0]
    assert row["consecutive_failures"] == 1
    assert row["fail_count"] == 2


def test_admin_attempts_detail_and_404(client_factory):
    sid = _register_timer()
    _add_attempt(sid, "d1", outcome="failed", created_at=1001.0,
                 finished_at=1002.5, reason="执行失败（实例状态：failed）",
                 run_id="wfr-xyz", owner_id="inst-1")
    c = _admin_client(client_factory)
    data = c.get(f"/api/admin/schedules/{sid}/attempts?limit=10").json()
    assert data["schedule_id"] == sid
    assert data["total"] == 1
    assert data["consecutive_failures"] == 1
    assert data["schedule"]["definition_name"] == "sched-demo"
    a = data["attempts"][0]
    assert a["outcome"] == "failed"
    assert a["run_id"] == "wfr-xyz"
    assert a["owner_id"] == "inst-1"
    assert a["duration_ms"] == 1500
    assert a["reason"] == "执行失败（实例状态：failed）"
    miss = c.get("/api/admin/schedules/does-not-exist/attempts")
    assert miss.status_code == 404
    assert miss.json()["error"] == "调度不存在"


def test_finish_attempt_writes_audit_on_failed_and_abandoned():
    sid = _register_timer()
    _add_attempt(sid, "f1", created_at=1001.0)
    _add_attempt(sid, "f2", created_at=1002.0)
    _add_attempt(sid, "c1", created_at=1003.0)
    schedulers._finish_attempt(sid, "f1", "failed", "执行异常（Boom）：x",
                               run_id="wfr-1")
    schedulers._finish_attempt(sid, "f2", "abandoned", "实例失联，执行结果未知",
                               run_id="wfr-2")
    schedulers._finish_attempt(sid, "c1", "completed", run_id="wfr-3")
    logs = audit.query(action="调度执行失败")
    assert len(logs) == 2
    by_target = {r["target"]: r for r in logs}
    assert by_target[sid]["actor"] == "carol"
    assert "failed" in by_target[sid]["detail"]
    assert "run_id=wfr-1" in by_target[sid]["detail"]
    assert "执行异常（Boom）" in by_target[sid]["detail"]
    details = " ".join(r["detail"] for r in logs)
    assert "abandoned" in details and "run_id=wfr-2" in details
    # 重复回写（已终结）不重复审计
    schedulers._finish_attempt(sid, "f1", "failed", "again", run_id="wfr-1")
    assert len(audit.query(action="调度执行失败")) == 2


def test_recover_orphaned_runs_audits_abandoned():
    sid = _register_timer()
    _add_attempt(sid, "o1", created_at=1001.0, owner_id="inst-dead",
                 run_id="wfr-orphan")
    out = schedulers.recover_orphaned_runs(now=2000.0, dead={"inst-dead"},
                                           grace=100.0)
    assert out["attempts"] == 1
    logs = audit.query(action="调度执行失败")
    assert len(logs) == 1
    assert logs[0]["target"] == sid
    assert "abandoned" in logs[0]["detail"]
    assert "run_id=wfr-orphan" in logs[0]["detail"]
    assert "实例失联" in logs[0]["detail"]


def test_console_schedule_tab_and_wiring():
    html = CONSOLE.read_text(encoding="utf-8")
    js = MAIN_JS.read_text(encoding="utf-8")
    tabs = re.findall(r'data-view="(view-[a-z-]+)"', html)
    assert len(tabs) >= 19
    assert "view-schedules" in tabs
    assert ('<span class="ctab" data-view="view-schedules" data-admin-only="1"'
            in html)
    assert 'id="view-schedules"' in html
    for elem in ("scheduleRows", "scheduleEmpty", "scheduleRefresh",
                 "scheduleCount", "scheduleAttemptRows",
                 "scheduleAttemptTitle", "scheduleAttemptCard"):
        assert f'id="{elem}"' in html, elem
    assert 'value="调度执行失败"' in html
    for needle in ("/api/admin/schedules", "function loadSchedules(",
                   "function renderSchedules(",
                   "function loadSchedAttempts(",
                   "function renderSchedAttempts(",
                   "view === 'view-schedules'"):
        assert needle in js, needle
    assert "'调度执行失败'" in js


def test_docs_and_plan_p172():
    guide = (ROOT / "docs" / "CONSOLE_GUIDE.md").read_text(encoding="utf-8")
    assert ("全部 19 个" in guide or "全部 20 个" in guide)
    assert "调度" in guide and "GET /api/admin/schedules" in guide
    ops = (ROOT / "docs" / "SCHEDULER_OPS.md").read_text(encoding="utf-8")
    assert "/api/admin/schedules" in ops
    assert "调度执行失败" in ops
    plan = (ROOT / "docs" / "PLAN.md").read_text(encoding="utf-8")
    assert "| 17.2 | **68** ✅ |" in plan
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "**版本：v0." in readme
