"""控制台 UI 补齐（v0.31.0 / v0.32.0 / v0.33.0 / v0.34.0）。

v0.31.0：连接器 / 沙箱 / 系统日志 / 生产自检（admin 专属）。
v0.32.0：用量报表 / 包市场 / 流程实例（通用页签，按角色裁剪数据）。
v0.33.0：会话记录 / 上传文件（通用页签，复用既有端点，后端零改动）。
v0.34.0：产出文件 / 流程草稿（通用页签，新增两个只读列表端点）。

只做静态结构断言：页签与视图存在、无障碍属性齐全、关键端点与函数已接线。
行为由后端既有用例覆盖，页面逻辑不在 pytest 里跑浏览器。
"""
from html.parser import HTMLParser
from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "web" / "console.html"

NEW_TABS = {
    "view-connectors": "连接器",
    "view-sandbox": "沙箱",
    "view-logs": "系统日志",
    "view-preflight": "生产自检",
    "view-capacity": "容量观测",
}

# v0.32.0：不设 data-admin-only，角色差异由后端与页面内隐藏块表达
PUBLIC_TABS = {
    "view-sessions": "会话记录",
    "view-usage": "用量报表",
    "view-uploads": "上传文件",
    "view-outputs": "产出文件",
    "view-market": "包市场",
    "view-instances": "流程实例",
    "view-drafts": "流程草稿",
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
    raw = CONSOLE.read_text(encoding="utf-8")
    source = raw
    for href in re.findall(r'(?:href|src)="/assets/([^"]+)"', raw):
        source += "\n" + (ROOT / "web" / "assets" / href).read_text(encoding="utf-8")
    parser = Elements()
    parser.feed(raw)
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


def test_public_tabs_are_visible_to_every_role():
    _, soup = _page()
    tabs = {e.get("data-view"): e
            for e in soup.elements if "ctab" in e.get("class", "").split()}
    for view, label in PUBLIC_TABS.items():
        tab = tabs[view]
        assert "data-admin-only" not in tab, f"{view} 不应仅限 admin"
        assert "data-roles" not in tab, f"{view} 应对所有角色可见"
        assert tab.get("aria-label") == label
        assert tab.get("tabindex") == "0"
        assert tab.get("role") == "button"
    # approver 需要显式放行审批页签：通用页签去掉 admin-only 后，
    # 「没有 admin-only 即对非 admin 可见」的旧推导不再适用。
    assert tabs["view-approvals"].get("data-roles") == "admin,approver"
    assert "data-admin-only" not in tabs["view-approvals"]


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


def test_v032_views_and_endpoints_are_wired():
    source, soup = _page()
    for view in PUBLIC_TABS:
        assert view in soup.by_id, f"缺少视图容器 {view}"
    for endpoint in ("/api/usage", "/api/usage/departments",
                     "/api/usage/departments.csv",
                     "/api/pack-market/index", "/api/pack-market/files/",
                     "/api/workflow-tasks/pending",
                     "/api/workflow-tasks/instances"):
        assert endpoint in source, f"未接线端点 {endpoint}"
    for fn in ("loadUsage", "renderUsage", "loadMarket", "renderMarket",
               "loadInstances", "renderInstances", "renderFlowCard",
               "showInstanceDetail", "completeTask"):
        assert f"function {fn}(" in source, f"缺少函数 {fn}"


def test_v032_usage_export_and_dept_block_are_role_aware():
    source, soup = _page()
    # 部门块与导出按钮默认存在，user 角色下由 403 响应隐藏（服务端是唯一判据）
    assert soup.by_id["usageDeptBlock"] is not None
    assert soup.by_id["usageExport"] is not None
    assert "$('usageDeptBlock').style.display = deptAllowed ? '' : 'none';" in source
    assert "$('usageExport').style.display = deptAllowed ? '' : 'none';" in source
    # 导出文件名取服务端 Content-Disposition，避免 toISOString() 的 UTC 跨日偏差
    assert "r.headers.get('Content-Disposition')" in source
    assert "a.download = name ||" in source


def test_v032_market_hides_download_when_digest_mismatch():
    source, _ = _page()
    assert "p.sha256_status === 'mismatch'" in source
    assert "校验失败，禁止下载" in source


def test_v032_flow_card_uses_text_content_not_inner_html():
    source, _ = _page()
    # 流程节点含用户可控文本（说明、处理人），必须走 textContent
    for marker in ("title.textContent = `${flow.definition_name",
                   "info.textContent = rows.join(' · ');",
                   "err.textContent = String(flow.error);"):
        assert marker in source
    assert "confirm(`确认对任务 ${taskId} 执行「${label}」？`)" in source


def test_switch_tab_lazy_loads_new_views():
    source, _ = _page()
    for view in list(NEW_TABS) + list(PUBLIC_TABS):
        assert f"view === '{view}'" in source


def test_v033_views_and_endpoints_are_wired():
    source, soup = _page()
    for view in ("view-sessions", "view-uploads"):
        assert view in soup.by_id, f"缺少视图容器 {view}"
    for endpoint in ("/api/sessions?limit=200", "/api/sessions/",
                     "/api/uploads"):
        assert endpoint in source, f"未接线端点 {endpoint}"
    for fn in ("loadSessions", "renderSessions", "showSessionDetail",
               "deleteSession", "renderSessionDetail",
               "loadUploads", "renderUploads", "deleteUpload"):
        assert f"function {fn}(" in source, f"缺少函数 {fn}"


def test_v033_session_delete_is_irreversible_and_audited():
    source, _ = _page()
    assert "confirm(" in source
    # 删除文案必须点明不可逆与覆盖范围（消息 / 模型上下文 / 挂起审批）
    assert "该操作无法恢复" in source
    assert "挂起中的审批" in source
    # 管理员查看他人会话会被记录：页头与 foot-note 都要写明
    assert source.count("会被记录") >= 2
    assert "admin_view_session" in source


def test_v033_uploads_have_no_download_affordance():
    source, _ = _page()
    # 平台没有 uploads 下载端点，页签不得出现下载入口
    assert "data-upload-dl" not in source
    assert "不提供上传件的 HTTP 下载" in source
    # 会话正文与引用来源必须走 textContent（用户可控内容）
    for marker in ("body.textContent = String(m.content || '');",
                   "item.textContent = '· ' + citeText(c);",
                   "title.textContent = `会话 ${sessionId}",
                   "meta.textContent = bits.join(' · ')"):
        assert marker in source, f"未走 textContent：{marker}"
    # 上传件删除路径逐段编码，保留 / 分隔符
    assert ".split('/').map(encodeURIComponent).join('/')" in source


def test_v034_views_and_endpoints_are_wired():
    source, soup = _page()
    for view in ("view-outputs", "view-drafts"):
        assert view in soup.by_id, f"缺少视图容器 {view}"
    for endpoint in ("/api/outputs", "/api/files/",
                     "/api/orchestration-drafts",
                     "/confirm", "/discard"):
        assert endpoint in source, f"未接线端点 {endpoint}"
    for fn in ("loadOutputs", "renderOutputs", "downloadOutput",
               "loadDrafts", "renderDrafts", "showDraftDetail",
               "renderDraftDetail", "confirmDraft", "discardDraft"):
        assert f"function {fn}(" in source, f"缺少函数 {fn}"


def test_v034_outputs_are_download_only():
    source, _ = _page()
    # 产出文件是交付物：不提供删除，也没有 DELETE 请求
    assert "不提供删除" in source
    assert "/api/outputs/" not in source
    # 下载走 Bearer fetch + blob（<a href> 带不上令牌），路径逐段编码
    assert "fetch('/api/files/' + outputPath(name), { headers: authHdr() })" in source
    assert ".split('/').map(encodeURIComponent).join('/')" in source


def test_v034_draft_detail_uses_text_content_and_server_permissions():
    source, _ = _page()
    # YAML / 工具名 / 错误列表均来自用户可控的文档解析结果，必须 textContent
    assert "pre.textContent = String(d.yaml);" in source
    assert "toolCell.textContent = tools.length ? tools.join('、') : '—';" in source
    assert "strip.textContent = `校验未通过" in source
    # 按钮可见性由服务端 can_confirm / can_discard 决定，前端不自行推断
    assert "if (d.can_confirm) {" in source
    assert "if (d.can_discard) {" in source
    # 两种处置都必须二次确认，且文案点明后果
    assert "pending 草稿丢弃后文件将被删除，无法恢复。" in source
    assert "确认后写入可用流程定义" in source
    # global 域草稿只展示不处置
    assert "global 草稿的确认与丢弃必须经审批" in source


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


def test_v036_console_pack_lifecycle_is_wired():
    """v0.36.0：包市场安装、包签名/删除、审批失败重试三条链路都要在页面上。"""
    source, _ = _page()
    for endpoint in ("/api/admin/pack-market/install",
                     "/api/approvals/",
                     "/retry",
                     "/sign",
                     "/delete"):
        assert endpoint in source, f"未接线端点 {endpoint}"
    for fn in ("renderPacks", "renderMarket", "renderApprovals"):
        assert f"function {fn}(" in source, f"缺少函数 {fn}"
    # 执行状态列与重试按钮
    assert "RESUME_TEXT" in source
    assert "data-retry" in source
    assert "审批" in source
    # 三个操作入口的二次确认都要点明后果
    assert "无法恢复。确认删除？" in source
    assert "确认安装？" in source
    assert "确认重试？" in source
