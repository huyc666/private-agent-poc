"""PLAN 22.7 控制台容量与准入观测页验收测试（AC1–AC5；AC6 走回归实跑）。"""
from __future__ import annotations

import asyncio
import json
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from starlette.requests import Request

from server import auth, config
from server import capacity_metrics as cm
from server.auth import identity as auth_identity

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "web" / "console.html"
CAP_JS = ROOT / "web" / "assets" / "console" / "capacity.js"
MAIN_JS = ROOT / "web" / "assets" / "console" / "main.js"
PUBLIC_KEYS = (
    "run_id", "status", "entry_ms", "model_wait_ms", "ttft_ms",
    "gen_ms", "tool_ms", "turn_ms", "dominant_stage",
)


class _Parser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.by_id = {}
        self.tabs = {}
        self.stack = []
        self.all = []

    def handle_starttag(self, tag, attrs):
        el = dict(attrs)
        el["_tag"] = tag
        el["parent_ids"] = [eid for _, eid in self.stack if eid]
        self.all.append(el)
        if el.get("id"):
            self.by_id[el["id"]] = el
        if "ctab" in (el.get("class") or "").split() and el.get("data-view"):
            self.tabs[el["data-view"]] = el
        if tag not in ("input", "meta", "link", "br", "hr", "img"):
            self.stack.append((tag, el.get("id")))

    def handle_endtag(self, tag):
        if tag in ("input", "meta", "link", "br", "hr", "img"):
            return
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx][0] == tag:
                del self.stack[idx:]
                break


def _html():
    raw = CONSOLE.read_text(encoding="utf-8")
    parser = _Parser()
    parser.feed(raw)
    return raw, parser


def _cap_js():
    assert CAP_JS.exists(), "缺少独立前端模块 web/assets/console/capacity.js"
    return CAP_JS.read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    cm.reset_metrics()
    monkeypatch.setattr(config, "CAPACITY_SCRAPE_VLLM", False, raising=False)
    monkeypatch.setattr(config, "CAPACITY_VLLM_METRICS_URL", "", raising=False)
    yield
    cm.reset_metrics()


def test_ac1_tab_admin_only_and_api_guard(monkeypatch):
    from server.routes import capacity_metrics as route_mod

    _, parser = _html()
    tab = parser.tabs.get("view-capacity")
    assert tab is not None, "缺少 view-capacity 页签"
    assert tab.get("data-admin-only") == "1"
    assert tab.get("aria-label") == "容量观测"
    assert tab.get("tabindex") == "0"
    assert tab.get("role") == "button"
    assert "view-capacity" in parser.by_id
    wraps = [e for e in parser.all
             if "table-wrap" in (e.get("class") or "").split()
             and "view-capacity" in e.get("parent_ids", [])]
    assert wraps and all(w.get("tabindex") == "0" and w.get("aria-label") for w in wraps)

    from tests.test_console_ui import NEW_TABS
    assert NEW_TABS.get("view-capacity") == "容量观测"

    monkeypatch.setattr(auth_identity, "enabled", lambda: True)

    def _req(user):
        req = Request({"type": "http", "method": "GET", "path": "/", "raw_path": b"/",
                       "query_string": b"", "headers": [], "client": ("127.0.0.1", 1234),
                       "server": ("127.0.0.1", 8000), "scheme": "http"})
        req.state.user = user
        return req

    r403 = asyncio.run(route_mod.get_capacity_metrics(_req({"username": "u", "role": "user"})))
    assert r403.status_code == 403
    r200 = asyncio.run(route_mod.get_capacity_metrics(_req({"username": "a", "role": "admin"})))
    assert r200.status_code == 200
    assert "recent_runs" in json.loads(bytes(r200.body))


def test_ac2_recent_runs_whitelist_and_order():
    for i in range(55):
        cm._store_ledger({
            "run_id": f"run-{i:02d}", "status": "ok", "turn_ms": 100.0,
            "entry_ms": 1.0, "model_wait_ms": 2.0, "ttft_ms": 10.0, "gen_ms": 20.0, "tool_ms": 5.0,
            "session_id": "secret-session-xyz", "task_id": "secret-task-1",
            "prompt": "CONFIDENTIAL_PROMPT",
        })
    recent = cm.get_snapshot().get("recent_runs")
    assert isinstance(recent, list) and len(recent) == 50
    assert recent[0]["run_id"] == "run-54"
    assert recent[-1]["run_id"] == "run-05"
    for row in recent:
        assert set(row.keys()) == set(PUBLIC_KEYS)
    blob = json.dumps(recent, ensure_ascii=False)
    assert "secret-session" not in blob and "secret-task" not in blob and "CONFIDENTIAL" not in blob


def test_ac3_panels_query_and_safe_rendering():
    html, parser = _html()
    cap = _cap_js()
    main = MAIN_JS.read_text(encoding="utf-8")
    for el_id in ("capacityRefresh", "capacityAutoRefresh", "capacityAdmissionRows",
                  "capacityHealthRows", "capacityRecentRows", "capacityRuleRows",
                  "capacityRunIdInput", "capacityRunQuery", "capacityRunDetail",
                  "capacityGpuSummary", "capacityError", "capacityStatus"):
        assert el_id in parser.by_id, f"缺少元素 #{el_id}"
        assert "view-capacity" in parser.by_id[el_id].get("parent_ids", [])

    assert "/api/admin/capacity/metrics" in cap
    assert "?run_id=" in cap and "encodeURIComponent(" in cap
    for token in ("dominant_stage", "missing_reason", "entry_ms", "model_wait_ms",
                  "ttft_ms", "gen_ms", "tool_ms", "turn_ms"):
        assert token in cap
    assert "不会自动执行" in html and "不会自动修改线上配置" in html
    assert "未配置" in cap and "样本不足" in cap
    assert "esc(" in cap and "textContent" in cap
    for tpl in re.findall(r"`[^`]*`", cap):
        for expr in re.findall(r"\$\{([^}]+)\}", tpl):
            assert expr.strip().startswith("esc("), f"未转义的模板插值: {expr}"
    assert "./capacity.js" in main
    assert "enterCapacityView" in main and "leaveCapacityView" in main
    assert "capacity" not in (ROOT / "web" / "assets" / "chat" / "main.js").read_text(encoding="utf-8")


def test_ac4_refresh_lifecycle_and_error_banner():
    _, parser = _html()
    auto = parser.by_id["capacityAutoRefresh"]
    assert auto["_tag"] == "input" and auto.get("type") == "checkbox"
    assert "checked" not in auto, "自动刷新默认不得勾选"
    cap = _cap_js()
    assert "setInterval(" in cap and "clearInterval(" in cap and "5000" in cap
    assert "addEventListener('visibilitychange'" in cap or 'addEventListener("visibilitychange"' in cap
    assert "loadCapacitySnapshot(" in cap
    assert "capacityError" in cap and "不清零" not in cap
    err_idx = cap.find("capacityError")
    ret_idx = cap.find("return", err_idx)
    assert err_idx != -1 and ret_idx != -1 and ret_idx - err_idx < 600


def test_ac5_docs_version_and_plan_updated():
    guide = (ROOT / "docs" / "CONSOLE_GUIDE.md").read_text(encoding="utf-8")
    assert "全部 20 个" in guide and "容量观测" in guide
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "**版本：v0.105**" in readme
    plan = (ROOT / "docs" / "PLAN.md").read_text(encoding="utf-8")
    line = next(l for l in plan.splitlines() if l.startswith("| 22.7"))
    assert "22.7 ✅" in line and "22.7-capacity-observability-console.md" in line
    handoff = (ROOT / "docs" / "HANDOFF.md").read_text(encoding="utf-8")
    assert "只提交 local/domain-packs、不推送、不触碰 master/.sync-master" in handoff
    for token in ("v0.84", "v0.90", "v0.92", "19.4", "v0.93", "v0.94", "v0.95", "v0.99.1",
                  "05718d5", "d5beaef", "a63cf9f", "v0.105"):
        assert token in handoff, token
    assert "当前改动尚未 commit" not in handoff and "待补" not in handoff[-800:]
