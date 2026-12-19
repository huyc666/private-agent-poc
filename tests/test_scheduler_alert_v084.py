"""PLAN 17.3 调度失败外发告警（v0.84）验收用例。

spec: docs/specs/17.3-scheduler-alerts.md（v3.1，四轮独立评审末轮通过）。
红测试先行：本文件先在无实现时运行跑红（见 spec §6 红运行记录），随后实现转绿。
"""
import importlib
import inspect
import json
import logging
import os
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from server import audit, auth, config, db, orchestration as orch, usage
from server import schedulers
from server import instance

ROOT = Path(__file__).resolve().parents[1]

try:
    from server import scheduler_alerts
except Exception as _exc:  # 红态：模块尚未实现
    scheduler_alerts = None
    _IMPORT_ERROR = _exc
else:
    _IMPORT_ERROR = None

PAYLOAD_KEYS = {
    "event", "schedule_id", "definition_name", "creator", "owner_id",
    "outcome", "reason_code", "run_id", "consecutive_failures", "threshold",
    "window_seconds", "ts", "text",
}


def _alerts():
    assert scheduler_alerts is not None, (
        f"server.scheduler_alerts 尚未实现：{_IMPORT_ERROR!r}")
    return scheduler_alerts


@pytest.fixture(autouse=True)
def _alert_env(monkeypatch):
    """逐用例隔离告警配置（默认关闭）并复位「只告警一次」记忆。"""
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", "", raising=False)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 3, raising=False)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WINDOW_SECONDS", 3600,
                        raising=False)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 0.5,
                        raising=False)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_HEADERS", "", raising=False)
    if scheduler_alerts is not None and hasattr(scheduler_alerts,
                                                "_reset_warned"):
        scheduler_alerts._reset_warned()
    yield
    if scheduler_alerts is not None and hasattr(scheduler_alerts,
                                                "wait_idle"):
        scheduler_alerts.wait_idle(5.0)
    if scheduler_alerts is not None and hasattr(scheduler_alerts,
                                                "_reset_warned"):
        scheduler_alerts._reset_warned()


@contextmanager
def _cfg_env(**env):
    """临时设置环境变量并重载 config；退出时恢复并再次重载。"""
    saved = {k: os.environ.get(k) for k in env}
    try:
        for k, v in env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        importlib.reload(config)
        yield config
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        importlib.reload(config)


def _make_handler(state, delay):
    class _H(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(n) if n else b""
            state["requests"].append({
                "path": self.path,
                "headers": {k.lower(): v for k, v in self.headers.items()},
                "body": body,
            })
            state["event"].set()
            if delay:
                time.sleep(delay)
            try:
                code = state["status"]
                self.send_response(code)
                if code in (301, 302, 307, 308) and state.get("location"):
                    self.send_header("Location", state["location"])
                self.send_header("Content-Length", "0")
                self.end_headers()
            except Exception:
                pass
    return _H


@pytest.fixture
def stub():
    servers = []

    def _factory(status=200, delay=0.0, location=""):
        state = {"requests": [], "event": threading.Event(),
                 "status": status, "location": location}
        srv = ThreadingHTTPServer(("127.0.0.1", 0),
                                  _make_handler(state, delay))
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever,
                         kwargs={"poll_interval": 0.05},
                         daemon=True).start()
        servers.append(srv)
        url = f"http://127.0.0.1:{srv.server_address[1]}/hook"
        return url, state

    yield _factory
    for srv in servers:
        srv.shutdown()
        srv.server_close()


def _ensure_state():
    from server.schedulers import schema as _schema
    conn = _schema._connect()
    try:
        _schema._ensure_schema(conn)
        orch._wf_ensure_schema(conn)
        conn.commit()
    finally:
        conn.close()


def _raw():
    conn = sqlite3.connect(str(config.STATE_DB))
    conn.row_factory = sqlite3.Row
    return conn


def _add_schedule(sid, definition_name="sched-demo", creator="carol",
                  created_at=1000.0, **cols):
    _ensure_state()
    conn = _raw()
    try:
        keys = ["schedule_id", "definition_name", "creator", "created_at"]
        vals = [sid, definition_name, creator, created_at]
        for k, v in cols.items():
            keys.append(k)
            vals.append(v)
        conn.execute(
            f"INSERT INTO workflow_schedules ({', '.join(keys)})"
            f" VALUES ({', '.join('?' for _ in keys)})", vals)
        conn.commit()
    finally:
        conn.close()


def _set_schedule(sid, **cols):
    conn = _raw()
    try:
        conn.execute(
            f"UPDATE workflow_schedules SET "
            f"{', '.join(k + ' = ?' for k in cols)} WHERE schedule_id = ?",
            [*cols.values(), sid])
        conn.commit()
    finally:
        conn.close()


def _add_attempt(schedule_id, trigger_id, *, result="triggered",
                 outcome="failed", created_at=1000.0, finished_at=None,
                 reason="", run_id="", owner_id="", creator="carol",
                 definition_name="sched-demo"):
    _ensure_state()
    conn = _raw()
    try:
        try:
            conn.execute(
                "INSERT INTO workflow_trigger_attempts (attempt_id, schedule_id,"
                " trigger_id, trigger_source, definition_name, creator, result,"
                " reason, outcome, finished_at, run_id, owner_id, payload_json,"
                " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                ("wft-" + trigger_id, schedule_id, trigger_id, "scheduled",
                 definition_name, creator, result, reason, outcome, finished_at,
                 run_id, owner_id, "{}", created_at))
        except sqlite3.IntegrityError:
            # 跨 schedule 同名 trigger：attempt_id 派生为 wft-<schedule>-<trigger>
            conn.execute(
                "INSERT INTO workflow_trigger_attempts (attempt_id, schedule_id,"
                " trigger_id, trigger_source, definition_name, creator, result,"
                " reason, outcome, finished_at, run_id, owner_id, payload_json,"
                " created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (f"wft-{schedule_id}-{trigger_id}", schedule_id, trigger_id,
                 "scheduled", definition_name, creator, result, reason,
                 outcome, finished_at, run_id, owner_id, "{}", created_at))
        conn.commit()
    finally:
        conn.close()


def _row(sid):
    conn = sqlite3.connect(str(config.STATE_DB))
    conn.row_factory = sqlite3.Row
    try:
        try:
            r = conn.execute(
                "SELECT * FROM workflow_scheduler_alerts"
                " WHERE schedule_id = ?", (sid,)).fetchone()
        except sqlite3.OperationalError:
            return None
        return dict(r) if r is not None else None
    finally:
        conn.close()


def _set_row(sid, **cols):
    conn = sqlite3.connect(str(config.STATE_DB))
    try:
        conn.execute(
            f"UPDATE workflow_scheduler_alerts SET "
            f"{', '.join(k + ' = ?' for k in cols)} WHERE schedule_id = ?",
            [*cols.values(), sid])
        conn.commit()
    finally:
        conn.close()


def _table_exists():
    conn = sqlite3.connect(str(config.STATE_DB))
    try:
        return conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table'"
            " AND name='workflow_scheduler_alerts'").fetchone() is not None
    finally:
        conn.close()


def _warns(caplog):
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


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


def _closed_port():
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# ============================ AC1 ============================

def test_ac1_config_defaults_and_bounds():
    _alerts()
    with _cfg_env(SCHEDULER_ALERT_WEBHOOK=None,
                  SCHEDULER_ALERT_THRESHOLD=None,
                  SCHEDULER_ALERT_WINDOW_SECONDS=None,
                  SCHEDULER_ALERT_TIMEOUT=None,
                  SCHEDULER_ALERT_HEADERS=None) as c:
        assert c.SCHEDULER_ALERT_WEBHOOK == ""
        assert c.SCHEDULER_ALERT_THRESHOLD == 3
        assert c.SCHEDULER_ALERT_WINDOW_SECONDS == 3600
        assert c.SCHEDULER_ALERT_TIMEOUT == 5.0
        assert c.SCHEDULER_ALERT_HEADERS == ""
    with _cfg_env(SCHEDULER_ALERT_WEBHOOK="  http://127.0.0.1:9/hook  ") as c:
        assert c.SCHEDULER_ALERT_WEBHOOK == "http://127.0.0.1:9/hook"
    for raw, want in (("0", 3), ("-1", 3), ("abc", 3), ("5", 5), ("1", 1)):
        with _cfg_env(SCHEDULER_ALERT_THRESHOLD=raw) as c:
            assert c.SCHEDULER_ALERT_THRESHOLD == want, raw
    for raw, want in (("0", 0), ("-1", 3600), ("abc", 3600), ("120", 120)):
        with _cfg_env(SCHEDULER_ALERT_WINDOW_SECONDS=raw) as c:
            assert c.SCHEDULER_ALERT_WINDOW_SECONDS == want, raw
    for raw, want in (("0.1", 5.0), ("nan", 5.0), ("inf", 5.0),
                      ("2.5", 2.5)):
        with _cfg_env(SCHEDULER_ALERT_TIMEOUT=raw) as c:
            assert c.SCHEDULER_ALERT_TIMEOUT == want, raw
    raw_headers = '{"Authorization": "Bearer x"}'
    with _cfg_env(SCHEDULER_ALERT_HEADERS=raw_headers) as c:
        assert c.SCHEDULER_ALERT_HEADERS == raw_headers
    assert os.environ.get("SCHEDULER_ALERT_WEBHOOK") == ""
    assert os.environ.get("SCHEDULER_ALERT_THRESHOLD") == "3"
    assert os.environ.get("SCHEDULER_ALERT_WINDOW_SECONDS") == "3600"
    assert os.environ.get("SCHEDULER_ALERT_TIMEOUT") == "5.0"
    assert os.environ.get("SCHEDULER_ALERT_HEADERS") == ""


def test_ac2_disabled_when_webhook_empty(caplog, monkeypatch):
    mod = _alerts()
    calls = []
    monkeypatch.setattr(mod, "_post", lambda *a, **k: calls.append(a) or (
        True, "status=200"))
    caplog.set_level(logging.WARNING)
    caplog.clear()
    sid = "sched-empty"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed")
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-1", creator="carol") is False
    assert calls == []
    assert not _table_exists()
    created = []

    class _NoThread:
        def __init__(self, *a, **k):
            created.append(1)
            raise AssertionError("webhook 为空不应创建线程")

    monkeypatch.setattr(threading, "Thread", _NoThread)
    assert mod.notify_failure(sid, outcome="failed", reason="执行异常（X）：y",
                              run_id="wfr-1", creator="carol") is False
    assert created == []
    assert calls == []
    assert not _table_exists()
    assert _warns(caplog) == []

# ============================ AC3 ============================

def test_ac3_threshold_triggers_once_with_payload(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 3)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    sid = "sched-1"
    _add_schedule(sid, definition_name="sched-demo", creator="carol")
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1", owner_id="inst-a")
    _add_attempt(sid, "t2", outcome="failed", created_at=1002.0,
                 run_id="wfr-2", owner_id="inst-b")
    assert mod.on_failure(sid, outcome="failed",
                          reason="执行异常（RuntimeError）：boom",
                          run_id="wfr-3", creator="carol") is False
    assert st["requests"] == []
    _add_attempt(sid, "t3", outcome="failed", created_at=1003.0,
                 run_id="wfr-3", owner_id="inst-c")
    assert mod.on_failure(sid, outcome="failed",
                          reason="执行异常（RuntimeError）：boom",
                          run_id="wfr-3", creator="carol") is True
    assert len(st["requests"]) == 1
    req = st["requests"][0]
    assert req["headers"]["content-type"] == "application/json"
    payload = json.loads(req["body"].decode("utf-8"))
    assert set(payload) == PAYLOAD_KEYS
    assert "reason" not in payload
    assert payload["event"] == "scheduler_failure"
    assert payload["schedule_id"] == sid
    assert payload["definition_name"] == "sched-demo"
    assert payload["creator"] == "carol"
    assert payload["owner_id"] == "inst-c"
    assert payload["outcome"] == "failed"
    assert payload["reason_code"] == "exception"
    assert payload["run_id"] == "wfr-3"
    assert payload["consecutive_failures"] == 3
    assert payload["threshold"] == 3
    assert payload["window_seconds"] == 3600
    assert isinstance(payload["ts"], (int, float)) and payload["ts"] > 0
    assert sid in payload["text"] and "sched-demo" in payload["text"]
    assert "3" in payload["text"] and "wfr-3" in payload["text"]
    row = _row(sid)
    assert row["last_alert_at"] > 0
    assert row["last_streak"] == 3
    assert row["last_outcome"] == "failed"
    assert row["last_run_id"] == "wfr-3"
    assert row["claim_token"] == ""
    assert row["claim_until"] == 0


def test_ac3_streak_matches_admin_view():
    mod = _alerts()
    sid = _register_timer()
    _add_attempt(sid, "t1", outcome="completed", created_at=1001.0)
    _add_attempt(sid, "t2", outcome="failed", created_at=1002.0,
                 run_id="wfr-a")
    _add_attempt(sid, "t3", result="skipped", outcome="skipped",
                 created_at=1003.0)
    _add_attempt(sid, "t4", outcome="failed", created_at=1004.0,
                 run_id="wfr-b")
    _add_attempt(sid, "t5", outcome="abandoned", created_at=1005.0,
                 run_id="wfr-c")
    _add_attempt(sid, "t6", outcome="", created_at=1006.0)
    view = [s for s in schedulers.admin_list_schedules()["schedules"]
            if s["schedule_id"] == sid][0]
    assert view["consecutive_failures"] == 3
    snap = mod.capture(sid, outcome="abandoned", reason="实例失联",
                       run_id="wfr-c", creator="carol")
    assert snap is not None and snap["streak"] == view["consecutive_failures"]
    _add_attempt(sid, "t7", outcome="completed", created_at=1007.0)
    view2 = [s for s in schedulers.admin_list_schedules()["schedules"]
             if s["schedule_id"] == sid][0]
    assert view2["consecutive_failures"] == 0
    snap2 = mod.capture(sid, outcome="failed", run_id="wfr-x",
                        creator="carol")
    assert snap2["streak"] == 0


def test_ac3_reason_code_whitelist_and_threshold_one(monkeypatch):
    mod = _alerts()
    sent = []
    monkeypatch.setattr(
        mod, "_post",
        lambda url, body, timeout, headers: sent.append(
            json.loads(body.decode("utf-8"))) or (True, "status=200"))
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK",
                        "http://127.0.0.1:9/hook")
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WINDOW_SECONDS", 0)
    cases = [
        ("执行异常（ValueError）：x", "failed", "exception"),
        ("执行失败（实例状态：failed）", "failed", "instance_status"),
        ("运行租约被接管，执行结果未知", "abandoned", "abandoned"),
        ("实例失联，执行结果未知", "abandoned", "abandoned"),
        ("莫名其妙的原因", "failed", "other"),
        ("", "failed", "other"),
    ]
    for i, (reason, outcome, want) in enumerate(cases):
        sid = f"sched-rc-{i}"
        _add_schedule(sid)
        _add_attempt(sid, "t1", outcome=outcome, created_at=1001.0,
                     run_id=f"wfr-{i}")
        assert mod.on_failure(sid, outcome=outcome, reason=reason,
                              run_id=f"wfr-{i}", creator="carol") is True
        assert sent[-1]["reason_code"] == want, (reason, outcome)
        assert "reason" not in sent[-1]
    sid = "sched-ok"
    _add_schedule(sid)
    for oc in ("completed", "cancelled", "skipped"):
        assert mod.on_failure(sid, outcome=oc, run_id="wfr-z",
                              creator="carol") is False
    assert len(sent) == len(cases)


def test_ac3_owner_id_from_streak_row_not_latest_attempt():
    mod = _alerts()
    sid = "sched-own-a"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1", owner_id="inst-a")
    _add_attempt(sid, "t2", outcome="", created_at=1002.0,
                 run_id="wfr-live", owner_id="inst-live")
    snap = mod.capture(sid, outcome="failed", reason="执行异常（X）：y",
                       run_id="wfr-1", creator="carol")
    assert snap["streak"] == 1
    assert snap["owner_id"] == "inst-a"
    assert snap["run_id"] == "wfr-1"
    snap0 = mod.capture(sid, outcome="failed", run_id="", creator="carol")
    assert snap0["owner_id"] == "inst-a" and snap0["run_id"] == "wfr-1"
    sid = "sched-own-b"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-old", owner_id="inst-old")
    _add_attempt(sid, "t2", outcome="failed", created_at=1002.0,
                 run_id="wfr-new", owner_id="inst-new")
    snap = mod.capture(sid, outcome="failed", run_id="wfr-old",
                       creator="carol")
    assert snap["streak"] == 2
    assert snap["run_id"] == "wfr-old"
    assert snap["owner_id"] == "inst-old"
    snap = mod.capture(sid, outcome="failed", run_id="wfr-ghost",
                       creator="carol")
    assert snap["run_id"] == "wfr-ghost" and snap["owner_id"] == ""


# ============================ AC4 ============================

def test_ac4_window_dedupes_and_resends_after_window(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    sid = "sched-win"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1")
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-1", creator="carol") is True
    first = _row(sid)["last_alert_at"]
    assert first > 0 and len(st["requests"]) == 1
    _add_attempt(sid, "t2", outcome="failed", created_at=1002.0,
                 run_id="wfr-2")
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-2", creator="carol") is False
    assert len(st["requests"]) == 1
    assert _row(sid)["last_alert_at"] == first
    _set_row(sid, last_alert_at=time.time() - 3600 - 1)
    _add_attempt(sid, "t3", outcome="failed", created_at=1003.0,
                 run_id="wfr-3")
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-3", creator="carol") is True
    assert len(st["requests"]) == 2
    row = _row(sid)
    assert row["last_alert_at"] > 0 and row["last_alert_at"] != first
    assert row["last_streak"] == 3
    assert row["last_run_id"] == "wfr-3"


def test_ac4_window_zero_no_dedupe(monkeypatch):
    mod = _alerts()
    sent = []
    monkeypatch.setattr(
        mod, "_post",
        lambda url, body, timeout, headers: sent.append(
            json.loads(body.decode("utf-8"))) or (True, "status=200"))
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK",
                        "http://127.0.0.1:9/hook")
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WINDOW_SECONDS", 0)
    sid = "sched-win0"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1")
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-1", creator="carol") is True
    _add_attempt(sid, "t2", outcome="failed", created_at=1002.0,
                 run_id="wfr-2")
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-2", creator="carol") is True
    assert len(sent) == 2
    assert sent[1]["window_seconds"] == 0
    assert sent[1]["consecutive_failures"] == 2


def test_ac4_other_schedule_unaffected(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    for sid in ("sched-a", "sched-b"):
        _add_schedule(sid)
        _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                     run_id=f"wfr-{sid}")
        assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                              run_id=f"wfr-{sid}", creator="carol") is True
    assert len(st["requests"]) == 2
    got = {json.loads(r["body"])["schedule_id"] for r in st["requests"]}
    assert got == {"sched-a", "sched-b"}


# ============================ AC5 ============================

def test_ac5_failed_send_releases_claim_and_retries(stub, monkeypatch,
                                                    caplog):
    mod = _alerts()
    url, st = stub(status=500)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    sid = "sched-500"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1")
    caplog.set_level(logging.WARNING)
    caplog.clear()
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-1", creator="carol") is False
    row = _row(sid)
    assert row["claim_token"] == "" and row["claim_until"] == 0
    assert row["last_alert_at"] == 0
    warns = " | ".join(r.getMessage() for r in _warns(caplog))
    assert "status=500" in warns
    assert url not in warns
    assert len(st["requests"]) == 1
    st["status"] = 200
    _add_attempt(sid, "t2", outcome="failed", created_at=1002.0,
                 run_id="wfr-2")
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-2", creator="carol") is True
    assert len(st["requests"]) == 2
    assert _row(sid)["last_alert_at"] > 0


def test_ac5_unreachable_webhook_only_warns(monkeypatch, caplog):
    mod = _alerts()
    url = f"http://127.0.0.1:{_closed_port()}/hook"
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 0.5)
    sid = "sched-unreach"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1")
    caplog.set_level(logging.WARNING)
    caplog.clear()
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-1", creator="carol") is False
    warns = " | ".join(r.getMessage() for r in _warns(caplog))
    assert any(t in warns for t in ("URLError", "ConnectionRefusedError",
                                    "ConnectionResetError", "OSError")), warns
    assert url not in warns
    row = _row(sid)
    assert row["claim_token"] == "" and row["claim_until"] == 0
    assert row["last_alert_at"] == 0


def test_ac5_release_is_token_cas():
    mod = _alerts()
    sid = "sched-cas"
    _add_schedule(sid)
    now = 5000.0
    assert mod._claim(sid, "A", now=now, lease=60.0,
                      window_seconds=3600) is True
    row = _row(sid)
    assert row["claim_token"] == "A"
    assert row["claim_until"] == pytest.approx(now + 60.0)
    assert mod._release(sid, "other") is False
    assert _row(sid)["claim_token"] == "A"
    assert mod._commit_success(sid, "wrong", now=now, streak=1,
                               outcome="failed", run_id="r") is False
    assert _row(sid)["last_alert_at"] == 0
    assert mod._release(sid, "A") is True
    assert _row(sid)["claim_token"] == "" and _row(sid)["claim_until"] == 0
    assert mod._claim(sid, "B", now=now, lease=60.0,
                      window_seconds=3600) is True
    assert mod._commit_success(sid, "B", now=now + 1.0, streak=2,
                               outcome="failed", run_id="r2") is True
    row = _row(sid)
    assert row["last_alert_at"] == pytest.approx(now + 1.0)
    assert row["last_streak"] == 2
    assert row["last_outcome"] == "failed"
    assert row["last_run_id"] == "r2"
    assert row["claim_token"] == "" and row["claim_until"] == 0
    assert mod._commit_success(sid, "B", now=now + 2.0, streak=9,
                               outcome="abandoned", run_id="r3") is False
    row = _row(sid)
    assert (row["last_streak"], row["last_outcome"], row["last_run_id"]) == (
        2, "failed", "r2")
    assert mod._claim(sid, "C", now=now + 3.0, lease=60.0,
                      window_seconds=3600) is False


# ============================ AC6 ============================

def test_ac6_claim_lease_blocks_concurrent_and_recovers_after_expiry(
        stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 0.5)
    assert mod.lease_seconds() == pytest.approx(
        config.SCHEDULER_ALERT_TIMEOUT + mod.LEASE_SLACK_SECONDS)
    assert mod.lease_seconds() > config.SCHEDULER_ALERT_TIMEOUT
    sid = "sched-lease"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1")
    now = time.time()
    assert mod._claim(sid, "X", now=now, lease=60.0,
                      window_seconds=3600) is True
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-1", creator="carol") is False
    assert st["requests"] == []
    _set_row(sid, claim_until=time.time() - 1.0)
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-1", creator="carol") is True
    assert len(st["requests"]) == 1
    row = _row(sid)
    assert row["claim_token"] == "" and row["claim_until"] == 0
    assert row["last_alert_at"] > 0


def test_ac6_success_commit_fields():
    mod = _alerts()
    sid = "sched-commit"
    _add_schedule(sid)
    now = 1234.5
    assert mod._claim(sid, "tok-1", now=now, lease=10.5,
                      window_seconds=3600) is True
    assert mod._commit_success(sid, "tok-1", now=now + 1.0, streak=4,
                               outcome="abandoned", run_id="wfr-z") is True
    row = _row(sid)
    assert row["last_alert_at"] == pytest.approx(now + 1.0)
    assert row["last_streak"] == 4
    assert row["last_outcome"] == "abandoned"
    assert row["last_run_id"] == "wfr-z"
    assert row["claim_token"] == ""
    assert row["claim_until"] == 0

# ============================ AC7 ============================

def test_ac7_payload_and_logs_never_leak_reason_or_url(monkeypatch, caplog):
    mod = _alerts()
    captured = []
    monkeypatch.setattr(
        mod, "_post",
        lambda url, body, timeout, headers: captured.append(body) or (
            True, "status=200"))
    secret_url = "http://127.0.0.1:9/hook/TOKEN-SECRET-123"
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", secret_url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WINDOW_SECONDS", 0)
    sid = "sched-leak"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1")
    reason = "执行异常（ValueError）：token=pak-secret-123 https://u:pw@x/y"
    caplog.set_level(logging.WARNING)
    caplog.clear()
    assert mod.on_failure(sid, outcome="failed", reason=reason,
                          run_id="wfr-1", creator="carol") is True
    assert len(captured) == 1
    body = captured[0].decode("utf-8")
    assert "pak-secret-123" not in body
    assert "u:pw" not in body
    assert "TOKEN-SECRET-123" not in body
    assert secret_url not in body
    assert reason not in body
    payload = json.loads(body)
    assert payload["reason_code"] == "exception"
    assert "reason" not in payload
    for r in _warns(caplog):
        msg = r.getMessage()
        assert "pak-secret-123" not in msg
        assert "TOKEN-SECRET-123" not in msg
    assert secret_url not in caplog.text


def test_ac7_invalid_url_refused_and_warns_once(monkeypatch, caplog):
    mod = _alerts()
    sent = []
    monkeypatch.setattr(
        mod, "_post",
        lambda *a, **k: sent.append(a) or (True, "status=200"))
    caplog.set_level(logging.WARNING)
    caplog.clear()
    bad_urls = ["ftp://x/hook", "http://", "http://[::1", "http://:80",
                "http://user@", "http://example.com:bad",
                "http://x/hook\x01"]
    for u in bad_urls:
        monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", u)
        monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
        assert mod.on_failure("sched-bad", outcome="failed",
                              reason="执行异常（X）：y", run_id="wfr-1",
                              creator="carol") is False, u
        assert mod.notify_failure("sched-bad", outcome="failed",
                                  reason="执行异常（X）：y", run_id="wfr-1",
                                  creator="carol") is False, u
        assert mod.capture("sched-bad", outcome="completed") is None, u
        assert not _table_exists(), u
    assert sent == []
    assert mod.capture("sched-bad", outcome="failed") is not None
    warns = _warns(caplog)
    assert len(warns) == 1
    msg = warns[0].getMessage()
    for u in bad_urls:
        assert u not in msg
    assert "url" in msg
    good_urls = ["http://127.0.0.1:9/hook", "https://example.com/x",
                 "http://[::1]:8080/x"]
    for u in good_urls:
        assert mod._valid_url(u) is True, u
    for u in bad_urls:
        assert mod._valid_url(u) is False, u
    assert mod._valid_url("") is False


def test_ac7_headers_parsed_and_invalid_ignored(stub, monkeypatch, caplog):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WINDOW_SECONDS", 0)
    monkeypatch.setattr(
        config, "SCHEDULER_ALERT_HEADERS",
        '{"Authorization": "Bearer abc", "X-Trace": "t1",'
        ' "Content-Type": "text/plain"}')
    assert mod._extra_headers() == {"Authorization": "Bearer abc",
                                    "X-Trace": "t1",
                                    "Content-Type": "text/plain"}
    sid = "sched-hdr"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1")
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-1", creator="carol") is True
    h = st["requests"][0]["headers"]
    assert h["authorization"] == "Bearer abc"
    assert h["x-trace"] == "t1"
    assert h["content-type"] == "application/json"
    caplog.set_level(logging.WARNING)
    for i, raw in enumerate(["not json", "[1, 2]", '{"X": 1}',
                             '{"X-Y": "a\\r\\nZ: 1"}',
                             '{"Bad Header": "v"}', '{"X": null}',
                             '{"X-Test\\n": "v"}']):
        caplog.clear()
        mod._reset_warned()
        monkeypatch.setattr(config, "SCHEDULER_ALERT_HEADERS", raw)
        assert mod._extra_headers() == {}, raw
        assert 1 <= len(_warns(caplog)) <= 2, raw
        for r in _warns(caplog):
            assert raw not in r.getMessage()
        # 同一非法值连续两次：第二次不再告警（只告警一次）
        caplog.clear()
        assert mod._extra_headers() == {}, raw
        assert _warns(caplog) == [], raw
        _add_attempt(sid, f"th{i}", outcome="failed", created_at=1002.0 + i,
                     run_id=f"wfr-h{i}")
        assert mod.on_failure(sid, outcome="failed",
                              reason="执行异常（X）：y", run_id=f"wfr-h{i}",
                              creator="carol") is True
    last = st["requests"][-1]["headers"]
    assert last["content-type"] == "application/json"
    assert "x" not in last


def test_ac7_redirects_not_followed(stub, monkeypatch):
    mod = _alerts()
    target_url, target = stub()
    for code in (301, 302, 307, 308):
        src_url, src = stub(status=code, location=target_url)
        monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", src_url)
        monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
        monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
        monkeypatch.setattr(config, "SCHEDULER_ALERT_WINDOW_SECONDS", 0)
        sid = f"sched-redir-{code}"
        _add_schedule(sid)
        _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                     run_id="wfr-1")
        assert mod.on_failure(sid, outcome="failed",
                              reason="执行异常（X）：y", run_id="wfr-1",
                              creator="carol") is False, code
        assert len(src["requests"]) == 1
        row = _row(sid)
        assert row["claim_token"] == "" and row["claim_until"] == 0
        assert row["last_alert_at"] == 0
    assert target["requests"] == []


def test_ac7_status_boundaries(stub, monkeypatch):
    mod = _alerts()
    for code, want in ((204, True), (299, True), (300, False),
                       (400, False), (500, False)):
        url, st = stub(status=code)
        monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
        monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
        monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
        monkeypatch.setattr(config, "SCHEDULER_ALERT_WINDOW_SECONDS", 0)
        sid = f"sched-code-{code}"
        _add_schedule(sid)
        _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                     run_id="wfr-1")
        assert mod.on_failure(sid, outcome="failed",
                              reason="执行异常（X）：y", run_id="wfr-1",
                              creator="carol") is want, code
        assert len(st["requests"]) == 1
        assert (_row(sid)["last_alert_at"] > 0) is want, code

# ============================ AC8 ============================

def test_ac8_finish_attempt_failed_fires_alert(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    sid = _register_timer()
    _add_attempt(sid, "t1", outcome="", created_at=1001.0)
    _add_attempt(sid, "t2", outcome="", created_at=1002.0)
    _add_attempt(sid, "t3", outcome="", created_at=1003.0)
    schedulers._finish_attempt(sid, "t3", "failed",
                               "执行异常（RuntimeError）：boom",
                               run_id="wfr-3")
    assert mod.wait_idle(5.0) is True
    assert len(st["requests"]) == 1
    payload = json.loads(st["requests"][0]["body"].decode("utf-8"))
    assert payload["schedule_id"] == sid
    assert payload["definition_name"] == "sched-demo"
    assert payload["run_id"] == "wfr-3"
    assert payload["outcome"] == "failed"
    assert payload["reason_code"] == "exception"
    assert payload["consecutive_failures"] == 1
    assert len(audit.query(action="调度执行失败")) >= 1


def test_ac8_non_failure_outcomes_do_not_alert(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 2)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    sid = _register_timer()
    _add_attempt(sid, "t1", outcome="", created_at=1001.0)
    schedulers._finish_attempt(sid, "t1", "completed")
    _add_attempt(sid, "t2", outcome="", created_at=1002.0)
    schedulers._finish_attempt(sid, "t2", "failed", "执行异常（X）：a",
                               run_id="wfr-2")
    _add_attempt(sid, "t3", outcome="", created_at=1003.0)
    schedulers._finish_attempt(sid, "t3", "cancelled")
    _add_attempt(sid, "t4", outcome="", created_at=1004.0)
    schedulers._finish_attempt(sid, "t4", "skipped", "运行中互斥")
    _add_attempt(sid, "t5", outcome="", created_at=1005.0)
    schedulers._finish_attempt(sid, "t5", "failed", "执行异常（X）：b",
                               run_id="wfr-5")
    assert mod.wait_idle(5.0) is True
    assert st["requests"] == []
    _add_attempt(sid, "t6", outcome="", created_at=1006.0)
    schedulers._finish_attempt(sid, "t6", "failed", "执行异常（X）：c",
                               run_id="wfr-6")
    assert mod.wait_idle(5.0) is True
    assert len(st["requests"]) == 1
    payload = json.loads(st["requests"][0]["body"].decode("utf-8"))
    assert payload["consecutive_failures"] == 2
    assert payload["run_id"] == "wfr-6"


def test_ac8_notify_never_blocks_caller(stub, monkeypatch):
    mod = _alerts()
    url, st = stub(delay=1.0)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 0.5)
    sid = "sched-slow"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1")
    t0 = time.monotonic()
    out = mod.notify_failure(sid, outcome="failed", reason="执行异常（X）：y",
                             run_id="wfr-1", creator="carol")
    elapsed = time.monotonic() - t0
    assert out is True
    assert elapsed < 0.5, elapsed
    assert st["event"].wait(3.0)
    assert mod.wait_idle(5.0) is True


def test_ac8_orphan_recovery_alerts_once(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    sid = "sched-orphan"
    _add_schedule(sid, definition_name="sched-demo", creator="carol")
    _add_attempt(sid, "t-orphan", outcome="", created_at=1001.0,
                 run_id="wfr-orphan", owner_id="inst-dead")
    res = schedulers.recover_orphaned_runs(now=2000.0, dead={"inst-dead"},
                                           grace=100.0)
    assert res["attempts"] == 1
    assert mod.wait_idle(5.0) is True
    rows = audit.query(action="调度执行失败")
    assert len(rows) == 1 and rows[0]["target"] == sid
    assert len(st["requests"]) == 1
    payload = json.loads(st["requests"][0]["body"].decode("utf-8"))
    assert payload["outcome"] == "abandoned"
    assert payload["reason_code"] == "abandoned"
    assert payload["run_id"] == "wfr-orphan"
    assert payload["owner_id"] == "inst-dead"
    res2 = schedulers.recover_orphaned_runs(now=2000.0, dead={"inst-dead"},
                                            grace=100.0)
    assert res2["attempts"] == 0
    assert mod.wait_idle(5.0) is True
    assert len(st["requests"]) == 1
    assert len(audit.query(action="调度执行失败")) == 1


def test_ac8_orphan_recovery_respects_active_lease(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    now = 9000.0
    sid = "sched-legacy-live"
    _add_schedule(sid, running_trigger_id="t-live", running_owner="",
                  running_since=now - 1)
    _add_attempt(sid, "t-live", outcome="", created_at=now - 7200,
                 run_id="wfr-live", owner_id="")
    res = schedulers.recover_orphaned_runs(now=now, grace=100.0)
    assert res["attempts"] == 0
    assert mod.wait_idle(5.0) is True
    assert st["requests"] == []
    assert audit.query(action="调度执行失败") == []
    conn = _raw()
    try:
        r = conn.execute(
            "SELECT outcome FROM workflow_trigger_attempts"
            " WHERE attempt_id = 'wft-t-live'").fetchone()
        assert r["outcome"] == ""
        s = conn.execute(
            "SELECT running_trigger_id, running_since FROM workflow_schedules"
            " WHERE schedule_id = ?", (sid,)).fetchone()
        assert s["running_trigger_id"] == "t-live"
        assert s["running_since"] == pytest.approx(now - 1)
    finally:
        conn.close()
    _set_schedule(sid, running_trigger_id="", running_since=None)
    res2 = schedulers.recover_orphaned_runs(now=now, grace=100.0)
    assert res2["attempts"] == 1
    assert mod.wait_idle(5.0) is True
    assert len(st["requests"]) == 1
    assert len(audit.query(action="调度执行失败")) == 1


def test_ac8_orphan_recovery_same_round_legacy_lease(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    now = 9000.0
    sid = "sched-legacy-stale"
    _add_schedule(sid, running_trigger_id="t-stale", running_owner="",
                  running_since=now - 7200)
    _add_attempt(sid, "t-stale", outcome="", created_at=now - 7200,
                 run_id="wfr-stale", owner_id="")
    res = schedulers.recover_orphaned_runs(now=now, grace=100.0)
    assert res["schedules"] == 1
    assert res["attempts"] == 1
    assert mod.wait_idle(5.0) is True
    conn = _raw()
    try:
        r = conn.execute(
            "SELECT outcome, reason FROM workflow_trigger_attempts"
            " WHERE attempt_id = 'wft-t-stale'").fetchone()
        assert r["outcome"] == "abandoned"
        assert "进程重启中断" in r["reason"]
        s = conn.execute(
            "SELECT running_trigger_id FROM workflow_schedules"
            " WHERE schedule_id = ?", (sid,)).fetchone()
        assert s["running_trigger_id"] == ""
    finally:
        conn.close()
    assert len(audit.query(action="调度执行失败")) == 1
    assert len(st["requests"]) == 1
    payload = json.loads(st["requests"][0]["body"].decode("utf-8"))
    assert payload["outcome"] == "abandoned"
    assert payload["run_id"] == "wfr-stale"


def test_ac8_takeover_alerts_once_and_old_finish_no_duplicate(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    monkeypatch.setattr(instance, "INSTANCE_ID", "node-new")
    sid = _register_timer()
    now = 5000.0
    stale = now - schedulers.RUN_LEASE_TTL - 100
    _set_schedule(sid, running_trigger_id="t-old", running_owner="node-old",
                  running_heartbeat=stale, running_since=stale)
    _add_attempt(sid, "t-old", outcome="", created_at=1001.0,
                 run_id="wfr-old", owner_id="node-old")
    assert schedulers._acquire_run(sid, "sched-demo", "t-new", now) is True
    assert mod.wait_idle(5.0) is True
    rows = audit.query(action="调度执行失败")
    assert len(rows) == 1
    assert "abandoned" in rows[0]["detail"] and "wfr-old" in rows[0]["detail"]
    assert len(st["requests"]) == 1
    payload = json.loads(st["requests"][0]["body"].decode("utf-8"))
    assert payload["outcome"] == "abandoned"
    assert payload["reason_code"] == "abandoned"
    assert payload["run_id"] == "wfr-old"
    assert payload["owner_id"] == "node-old"
    schedulers._finish_attempt(sid, "t-old", "abandoned",
                               "运行租约被接管，执行结果未知",
                               run_id="wfr-old")
    assert mod.wait_idle(5.0) is True
    assert len(audit.query(action="调度执行失败")) == 1
    assert len(st["requests"]) == 1


def test_ac8_takeover_rollback_no_callback(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    monkeypatch.setattr(instance, "INSTANCE_ID", "node-new")
    sid = _register_timer()
    now = 5000.0
    _set_schedule(sid, running_trigger_id="t-live", running_owner="node-x",
                  running_heartbeat=now - 1, running_since=now - 1)
    _add_attempt(sid, "t-live", outcome="", created_at=1001.0,
                 run_id="wfr-live", owner_id="node-x")
    assert schedulers._acquire_run(sid, "sched-demo", "t-new", now) is False
    assert mod.wait_idle(5.0) is True
    conn = _raw()
    try:
        r = conn.execute(
            "SELECT outcome FROM workflow_trigger_attempts"
            " WHERE attempt_id = 'wft-t-live'").fetchone()
        assert r["outcome"] == ""
        s = conn.execute(
            "SELECT running_trigger_id, running_owner FROM workflow_schedules"
            " WHERE schedule_id = ?", (sid,)).fetchone()
        assert (s["running_trigger_id"], s["running_owner"]) == (
            "t-live", "node-x")
    finally:
        conn.close()
    assert audit.query(action="调度执行失败") == []
    assert st["requests"] == []


def test_ac8_thread_creation_failure_isolated(stub, monkeypatch, caplog):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    sid = "sched-threadfail"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1")
    real_thread = threading.Thread

    class _Boom:
        def __init__(self, *a, **k):
            raise RuntimeError("no threads")

    caplog.set_level(logging.WARNING)
    caplog.clear()
    monkeypatch.setattr(threading, "Thread", _Boom)
    assert mod.notify_failure(sid, outcome="failed",
                              reason="执行异常（X）：y", run_id="wfr-1",
                              creator="carol") is False
    warns = " | ".join(r.getMessage() for r in _warns(caplog))
    assert "RuntimeError" in warns
    assert len(mod._THREADS) == 0
    row = _row(sid)
    assert row is None or (row["claim_token"] == "" and row["claim_until"] == 0)
    assert st["requests"] == []
    sid2 = "sched-threadfail-2"
    _add_schedule(sid2)
    _add_attempt(sid2, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-2")
    schedulers._audit_failure(sid2, "carol", "failed", "执行异常（X）：y",
                              "wfr-2")
    assert any(r["target"] == sid2 for r in
               audit.query(action="调度执行失败"))
    monkeypatch.setattr(threading, "Thread", real_thread)
    assert mod.notify_failure(sid, outcome="failed",
                              reason="执行异常（X）：y", run_id="wfr-1",
                              creator="carol") is True
    assert mod.wait_idle(5.0) is True
    assert len(st["requests"]) == 1


def test_ac8_fast_thread_completion_no_leak(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    # MAX_INFLIGHT=4：3 批 × 每批 4 个，批间 wait_idle；快速完成的线程不得泄漏登记或名额
    for batch in range(3):
        for j in range(4):
            i = batch * 4 + j
            sid = f"sched-fast-{i}"
            _add_schedule(sid)
            _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                         run_id=f"wfr-{i}")
            assert mod.notify_failure(sid, outcome="failed",
                                      reason="执行异常（X）：y",
                                      run_id=f"wfr-{i}", creator="carol") is True
        assert mod.wait_idle(5.0) is True
        assert len(mod._THREADS) == 0
    assert len(st["requests"]) == 12
    assert _row("sched-fast-0")["last_alert_at"] > 0
    assert mod._INFLIGHT.acquire(blocking=False) is True
    mod._INFLIGHT.release()

# ============================ AC9 ============================

def test_ac9_pg_and_migration_registration(tmp_path):
    mod = _alerts()
    from tools import migrate_db

    assert "workflow_scheduler_alerts" in db.PG_TABLES
    assert len(db.PG_TABLES) == 22
    assert "CREATE TABLE IF NOT EXISTS workflow_scheduler_alerts" in db.PG_DDL
    assert ("last_alert_at DOUBLE PRECISION NOT NULL DEFAULT 0"
            in db.PG_DDL)
    assert "workflow_scheduler_alerts" in migrate_db.STATE_TABLES
    assert "workflow_scheduler_alerts" in migrate_db.TABLE_SOURCES
    assert "workflow_scheduler_alerts" in migrate_db.OPTIONAL_TABLES
    assert "workflow_scheduler_alerts" not in migrate_db.TRANSIENT_TABLES
    src = inspect.getsource(mod._claim)
    assert "ON CONFLICT(schedule_id)" in src
    assert "excluded." in src
    translated = db.translate_sql(src, postgres=True)
    assert "?" not in translated
    assert "ON CONFLICT(schedule_id)" in translated
    assert "excluded." in translated
    assert "_SCHED_LOCK" not in inspect.getsource(mod._ensure_table)
    conn = sqlite3.connect(":memory:")
    try:
        mod._ensure_table(conn)
        mod._ensure_table(conn)
        cols = [(r[1], r[2]) for r in conn.execute(
            "PRAGMA table_info(workflow_scheduler_alerts)").fetchall()]
    finally:
        conn.close()
    assert cols == [("schedule_id", "TEXT"), ("last_alert_at", "REAL"),
                    ("last_streak", "INTEGER"), ("last_outcome", "TEXT"),
                    ("last_run_id", "TEXT"), ("claim_token", "TEXT"),
                    ("claim_until", "REAL")]
    pg_test_src = (ROOT / "tests" / "test_state_db_postgres.py").read_text(
        encoding="utf-8")
    assert "len(db.PG_TABLES) == 22" in pg_test_src
    assert "def test_ac9_pg_scheduler_alert_claim_roundtrip" in pg_test_src


def test_ac9_legacy_sqlite_source_without_alert_table_passes_source_check(
        tmp_path):
    from tools import migrate_db

    state = tmp_path / "state.db"
    usage_db = tmp_path / "usage.db"
    sc = sqlite3.connect(str(state))
    uc = sqlite3.connect(str(usage_db))
    try:
        for table, source in migrate_db.TABLE_SOURCES.items():
            if table == "workflow_scheduler_alerts":
                continue
            (sc if source == "state" else uc).execute(
                f"CREATE TABLE {table} (id TEXT)")
        sc.commit()
        uc.commit()
    finally:
        sc.close()
        uc.close()
    migrate_db._assert_sources({"state": state, "usage": usage_db})
    sc = sqlite3.connect(str(state))
    try:
        sc.execute("DROP TABLE messages")
        sc.commit()
    finally:
        sc.close()
    with pytest.raises(RuntimeError, match="messages"):
        migrate_db._assert_sources({"state": state, "usage": usage_db})


# ============================ AC10 ============================

def test_ac10_docs_and_env_example():
    ops = (ROOT / "docs" / "SCHEDULER_OPS.md").read_text(encoding="utf-8")
    for key in ("SCHEDULER_ALERT_WEBHOOK", "SCHEDULER_ALERT_THRESHOLD",
                "SCHEDULER_ALERT_WINDOW_SECONDS", "SCHEDULER_ALERT_TIMEOUT",
                "SCHEDULER_ALERT_HEADERS", "reason_code", "claim_until",
                "consecutive_failures", "去重", "排障"):
        assert key in ops, key
    fde = (ROOT / "docs" / "FDE_TROUBLESHOOTING.md").read_text(
        encoding="utf-8")
    assert "SCHEDULER_ALERT_WEBHOOK" in fde
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    for key in ("SCHEDULER_ALERT_WEBHOOK", "SCHEDULER_ALERT_THRESHOLD",
                "SCHEDULER_ALERT_WINDOW_SECONDS", "SCHEDULER_ALERT_TIMEOUT",
                "SCHEDULER_ALERT_HEADERS"):
        assert key in env_example, key
    plan = (ROOT / "docs" / "PLAN.md").read_text(encoding="utf-8")
    row = [ln for ln in plan.splitlines() if ln.startswith("| 17.3 ")]
    assert len(row) == 1 and "✅" in row[0]
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "**版本：v0.84**" in readme
    assert "**v0.84**" in readme
    handoff = (ROOT / "docs" / "HANDOFF.md").read_text(encoding="utf-8")
    assert "v0.84" in handoff


# ============================ GUARD ============================

def test_guard_on_failure_never_raises(monkeypatch, caplog):
    mod = _alerts()
    sid = "sched-guard1"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1")
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK",
                        "http://127.0.0.1:9/hook")
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)

    def _boom(*a, **k):
        raise RuntimeError("post exploded")

    monkeypatch.setattr(mod, "_post", _boom)
    caplog.set_level(logging.WARNING)
    caplog.clear()
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-1", creator="carol") is False
    assert any("RuntimeError" in r.getMessage() for r in _warns(caplog))

    def _conn_boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(mod._sched_schema, "_connect", _conn_boom)
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-1", creator="carol") is False
    assert mod.capture(sid, outcome="failed", run_id="wfr-1",
                       creator="carol") is None


def test_guard_notify_failure_never_raises(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    sid = "sched-guard2"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1")

    def _boom(*a, **k):
        raise RuntimeError("post exploded")

    monkeypatch.setattr(mod, "_post", _boom)
    assert mod.notify_failure(sid, outcome="failed",
                              reason="执行异常（X）：y", run_id="wfr-1",
                              creator="carol") is True
    assert mod.wait_idle(5.0) is True
    row = _row(sid)
    assert row["last_alert_at"] == 0
    assert row["claim_token"] == "" and row["claim_until"] == 0
    assert len(st["requests"]) == 0

    def _conn_boom(*a, **k):
        raise RuntimeError("db down")

    monkeypatch.setattr(mod._sched_schema, "_connect", _conn_boom)
    assert mod.notify_failure(sid, outcome="failed",
                              reason="执行异常（X）：y", run_id="wfr-1",
                              creator="carol") is False


def test_guard_audit_failure_survives_alert_exception(monkeypatch):
    mod = _alerts()

    def _boom(*a, **k):
        raise RuntimeError("alert exploded")

    monkeypatch.setattr(mod, "notify_failure", _boom)
    schedulers._audit_failure("sched-guard3", "carol", "failed",
                              "执行异常（X）：y", "wfr-1")
    hits = [r for r in audit.query(action="调度执行失败")
            if r["target"] == "sched-guard3"]
    assert len(hits) == 1
    assert "wfr-1" in hits[0]["detail"]


def test_guard_import_orders():
    orders = [
        "import server.schedulers.claims",
        "import server.scheduler_alerts",
        "import server.schedulers.claims; import server.scheduler_alerts",
        "import server.scheduler_alerts; import server.schedulers.claims",
        "from server import scheduler_alerts, schedulers",
    ]
    for stmt in orders:
        proc = subprocess.run([sys.executable, "-c", stmt], cwd=str(ROOT),
                              capture_output=True, text=True, timeout=120)
        assert proc.returncode == 0, (stmt, proc.stderr[-2000:])
# ============ 代码评审整改补充用例（P1-1 / P2-1 / P2-2 / P2-3 / P2-5） ============

def test_ac7_headers_trailing_newline_key_rejected(stub, monkeypatch, caplog):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    caplog.set_level(logging.WARNING)
    caplog.clear()
    for raw in ('{"X-Test\\n": "v"}', '{"X-Test\\r": "v"}'):
        mod._reset_warned()
        caplog.clear()
        monkeypatch.setattr(config, "SCHEDULER_ALERT_HEADERS", raw)
        assert mod._extra_headers() == {}, raw
        assert len(_warns(caplog)) == 1, raw
        for r in _warns(caplog):
            assert raw not in r.getMessage()
    sid = "sched-hdr-nl"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1")
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-1", creator="carol") is True
    assert mod.wait_idle(5.0) is True
    assert len(st["requests"]) == 1
    assert st["requests"][0]["headers"]["content-type"] == "application/json"


def test_ac7_content_type_duplicate_keys_forced_json(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    monkeypatch.setattr(
        config, "SCHEDULER_ALERT_HEADERS",
        '{"Content-Type": "text/plain", "content-type": "text/html",'
        ' "X-Trace": "t1"}')
    sid = "sched-hdr-dup"
    _add_schedule(sid)
    _add_attempt(sid, "t1", outcome="failed", created_at=1001.0,
                 run_id="wfr-1")
    assert mod.on_failure(sid, outcome="failed", reason="执行异常（X）：y",
                          run_id="wfr-1", creator="carol") is True
    assert mod.wait_idle(5.0) is True
    h = st["requests"][0]["headers"]
    assert h["content-type"] == "application/json"
    assert h["x-trace"] == "t1"


def test_ac3_attempt_id_tiebreak_desc(stub, monkeypatch):
    mod = _alerts()
    sid = "sched-tie"
    _add_schedule(sid)
    _add_attempt(sid, "t-a", outcome="completed", created_at=5000.0)
    _add_attempt(sid, "t-b", outcome="failed", created_at=5000.0,
                 run_id="wfr-b")
    conn = _raw()
    try:
        streak, owner_id, run_id = mod._streak(conn, sid, "wfr-b")
    finally:
        conn.close()
    assert streak == 1
    assert run_id == "wfr-b"
    lst = schedulers.admin_list_schedules()["schedules"]
    row = [x for x in lst if x["schedule_id"] == sid][0]
    assert row["consecutive_failures"] == streak


def test_ac8_finish_attempt_three_failures_single_alert(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 3)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    sid = _register_timer()
    _add_attempt(sid, "t1", outcome="", created_at=1001.0)
    _add_attempt(sid, "t2", outcome="", created_at=1002.0)
    _add_attempt(sid, "t3", outcome="", created_at=1003.0)
    schedulers._finish_attempt(sid, "t1", "failed",
                               "执行异常（RuntimeError）：boom",
                               run_id="wfr-1")
    assert mod.wait_idle(5.0) is True
    assert st["requests"] == []
    schedulers._finish_attempt(sid, "t2", "failed",
                               "执行异常（RuntimeError）：boom",
                               run_id="wfr-2")
    assert mod.wait_idle(5.0) is True
    assert st["requests"] == []
    schedulers._finish_attempt(sid, "t3", "failed",
                               "执行异常（RuntimeError）：boom",
                               run_id="wfr-3")
    assert mod.wait_idle(5.0) is True
    assert len(st["requests"]) == 1
    payload = json.loads(st["requests"][0]["body"].decode("utf-8"))
    assert payload["consecutive_failures"] == 3
    assert payload["run_id"] == "wfr-3"
    assert payload["owner_id"] == ""


def test_ac8_takeover_expired_and_active_coexist_rollback(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_TIMEOUT", 2.0)
    monkeypatch.setattr(instance, "INSTANCE_ID", "node-new")
    now = 5000.0
    sid_exp = "sched-exp"
    sid_act = "sched-act"
    _add_schedule(sid_exp, definition_name="sched-coexist")
    _add_schedule(sid_act, definition_name="sched-coexist")
    _set_schedule(sid_exp, running_trigger_id="t-exp",
                  running_owner="node-old",
                  running_heartbeat=now - 1000.0, running_since=now - 1000.0)
    _set_schedule(sid_act, running_trigger_id="t-act",
                  running_owner="node-x", running_heartbeat=now - 1,
                  running_since=now - 1)
    _add_attempt(sid_exp, "t-exp", outcome="", created_at=1001.0,
                 run_id="wfr-exp", owner_id="node-old")
    assert schedulers._acquire_run(sid_exp, "sched-coexist", "t-new", now) is False
    assert mod.wait_idle(5.0) is True
    conn = _raw()
    try:
        r = conn.execute(
            "SELECT outcome FROM workflow_trigger_attempts"
            " WHERE attempt_id = 'wft-t-exp'").fetchone()
        assert r["outcome"] == ""
        s = conn.execute(
            "SELECT running_trigger_id, running_owner, running_heartbeat"
            " FROM workflow_schedules WHERE schedule_id = ?",
            (sid_exp,)).fetchone()
        assert (s["running_trigger_id"], s["running_owner"]) == (
            "t-exp", "node-old")
        assert s["running_heartbeat"] == now - 1000.0
    finally:
        conn.close()
    assert audit.query(action="调度执行失败") == []
    assert st["requests"] == []


def test_ac8_takeover_missing_schedule_rollback(stub, monkeypatch):
    mod = _alerts()
    url, st = stub()
    monkeypatch.setattr(config, "SCHEDULER_ALERT_WEBHOOK", url)
    monkeypatch.setattr(config, "SCHEDULER_ALERT_THRESHOLD", 1)
    monkeypatch.setattr(instance, "INSTANCE_ID", "node-new")
    assert schedulers._acquire_run(
        "no-such-sched", "sched-no-def", "t-new", 5000.0) is False
    assert mod.wait_idle(5.0) is True
    assert audit.query(action="调度执行失败") == []
    assert st["requests"] == []