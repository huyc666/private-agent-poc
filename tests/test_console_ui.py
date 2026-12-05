"""控制台 UI 补齐（v0.31.0）：连接器 / 沙箱 / 系统日志 / 生产自检。

只做静态结构断言：页签与视图存在、无障碍属性齐全、关键端点与函数已接线。
行为由后端既有用例覆盖，页面逻辑不在 pytest 里跑浏览器。
"""
from html.parser import HTMLParser
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "web" / "console.html"

NEW_TABS = {
    "view-connectors": "连接器",
    "view-sandbox": "沙箱",
    "view-logs": "系统日志",
    "view-preflight": "生产自检",
}


class Elements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = []
        self.by_id = {}

    def handle_starttag(self, tag, attrs):
        element = dict(attrs)
        element["_tag"] = tag
        self.elements.append(element)
        if element.get("id"):
            self.by_id[element["id"]] = element


def _page():
    source = CONSOLE.read_text(encoding="utf-8")
    parser = Elements()
    parser.feed(source)
    return source, parser


def test_new_console_tabs_exist_and_are_admin_only():
    _, soup = _page()
    tabs = {e.get("data-view"): e
            for e in soup.elements if "ctab" in e.get("class", "").split()}
    for view, label in NEW_TABS.items():
        tab = tabs[view]
        assert tab.get("data-admin-only") == "1"
        assert tab.get("aria-label") == label
        assert tab.get("tabindex") == "0"
        assert tab.get("role") == "button"


def test_new_console_views_have_scrollable_table_regions():
    _, soup = _page()
    for view in NEW_TABS:
        assert view in soup.by_id, f"缺少视图容器 {view}"
    wrappers = [e for e in soup.elements
                if "table-wrap" in e.get("class", "").split()]
    assert len(wrappers) >= 5
    for wrapper in wrappers:
        assert wrapper.get("tabindex") == "0"
        assert wrapper.get("aria-label")


def test_console_scripts_wire_new_endpoints():
    source, _ = _page()
    for endpoint in ("/api/connectors", "/api/admin/sandbox/rebuild",
                     "/api/admin/logs", "/api/admin/preflight"):
        assert endpoint in source
    for fn in ("loadConnectors", "renderConnectors", "renderSandboxMode",
               "runSandboxRebuild", "loadLogs", "renderLogs",
               "runPreflight", "renderPreflight"):
        assert f"function {fn}(" in source


def test_switch_tab_lazy_loads_new_views():
    source, _ = _page()
    for view in NEW_TABS:
        assert f"view === '{view}'" in source


def test_sandbox_rebuild_requires_confirmation():
    source, _ = _page()
    assert "confirm('重建沙箱镜像会重新拉取 pip 依赖并重启 poc-sandbox 容器" in source
    assert "dry_run: !!dryRun" in source


def test_preflight_supports_skip_network_and_grouped_output():
    source, soup = _page()
    checkbox = soup.by_id["preflightSkipNetwork"]
    assert checkbox.get("type") == "checkbox"
    assert "skip_network: $('preflightSkipNetwork').checked" in source
    assert "PREFLIGHT_GROUP" in source


def test_log_view_preserves_traceback_linebreaks():
    source, _ = _page()
    assert "td.log-msg .log-text { white-space: pre-wrap;" in source
    assert "logParamTime('logSince')" in source
    assert "params.set('size', '50')" in source
