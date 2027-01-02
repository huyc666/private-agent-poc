from pathlib import Path
import re

from html.parser import HTMLParser


ROOT = Path(__file__).resolve().parents[1]


class Elements(HTMLParser):
    def __init__(self):
        super().__init__()
        self.by_id = {}
        self.elements = []

    def handle_starttag(self, tag, attrs):
        element = dict(attrs)
        self.elements.append(element)
        if element.get("id"):
            self.by_id[element["id"]] = element


def page(name):
    raw = (ROOT / "web" / name).read_text(encoding="utf-8")
    source = raw
    if name.endswith(".html"):
        for href in re.findall(r'(?:href|src)="/assets/([^"]+)"', raw):
            source += "\n" + (ROOT / "web" / "assets" / href).read_text(encoding="utf-8")
    elements = Elements()
    elements.feed(raw)
    return source, elements


def test_chat_controls_have_accessible_names():
    _, soup = page("index.html")
    for element_id in ("panelBtn", "tabSessions", "tabFlows",
                       "tabApprovals", "tabUsage", "userBadge"):
        element = soup.by_id[element_id]
        assert element.get("tabindex") == "0"
        assert element.get("aria-label")
    assert soup.by_id["panelClose"].get("aria-label")


def test_console_tabs_and_table_scroll_are_accessible():
    _, soup = page("console.html")
    for tab in (element for element in soup.elements if "ctab" in element.get("class", "").split()):
        assert tab.get("tabindex") == "0"
        assert tab.get("role") == "button"
        assert tab.get("aria-label")
    for wrapper in (element for element in soup.elements if "table-wrap" in element.get("class", "").split()):
        assert wrapper.get("tabindex") == "0"
        assert wrapper.get("aria-label")


def test_console_tabs_wrap_as_whole_pills_without_breaking_labels():
    css = (ROOT / "web" / "assets" / "console" / "console.css").read_text(encoding="utf-8")
    assert ".ctabs { display: flex; flex-wrap: wrap;" in css
    assert ".ctab { white-space: nowrap;" in css
    assert ".ctabs { flex-wrap: nowrap; gap: 6px; overflow-x: auto;" in css


def test_console_nav_groups_tabs_into_categories():
    html = (ROOT / "web" / "console.html").read_text(encoding="utf-8")
    css = (ROOT / "web" / "assets" / "console" / "console.css").read_text(encoding="utf-8")
    main_js = (ROOT / "web" / "assets" / "console" / "main.js").read_text(encoding="utf-8")
    nav = html[html.index('<nav class="cnav"'):html.index("</nav>")]
    groups = re.findall(r'class="cgroup[^"]*" data-group="([a-z]+)"', nav)
    assert groups == ["knowledge", "packs", "flow", "insights", "system"]
    panels = dict(re.findall(
        r'<div class="ctabs" data-group="([a-z]+)"[^>]*>(.*?)</div>', nav, re.S))
    views = {g: re.findall(r'data-view="(view-[a-z-]+)"', body)
             for g, body in panels.items()}
    assert views == {
        "knowledge": ["view-kb", "view-uploads", "view-outputs"],
        "packs": ["view-packs", "view-pack-drafts", "view-market"],
        "flow": ["view-approvals", "view-instances", "view-drafts", "view-schedules"],
        "insights": ["view-sessions", "view-usage", "view-memories"],
        "system": ["view-users", "view-audit", "view-connectors", "view-sandbox",
                   "view-logs", "view-preflight", "view-capacity"],
    }
    assert sum(len(v) for v in views.values()) == 20
    # 分类条 + 二级页签条；窄屏在各自容器内横向滚动，不撑出页面级横向滚动
    assert ".cnav { display: flex; flex-direction: column;" in css
    assert ".cgroups { display: flex; flex-wrap: wrap;" in css
    assert ".cgroup.active { color: var(--accent); font-weight: 600;" in css
    assert ".cnav [hidden] { display: none !important; }" in css
    assert "    .cgroups { flex-wrap: nowrap; overflow-x: auto; align-self: stretch;" in css
    # 切换页签同步分类激活态且只显示当前分类；切换分类记住上次停留的页签
    assert "const groupLastView = {};" in main_js
    assert "const panel = activeTab ? activeTab.closest('.ctabs') : null;" in main_js
    assert ("document.querySelectorAll('.cnav .ctabs').forEach(p => "
            "{ p.hidden = p.dataset.group !== group; });") in main_js
    assert "g.hidden = !anyVisible;" in main_js
    assert ("const remembered = tabs.find(t => t.dataset.view === "
            "groupLastView[g.dataset.group] && t.style.display !== 'none');") in main_js


def test_console_mobile_narrow_layout_avoids_page_level_horizontal_scroll():
    css = (ROOT / "web" / "assets" / "console" / "console.css").read_text(encoding="utf-8")
    assert ".toolbar { display: flex; align-items: center; flex-wrap: wrap;" in css
    assert "transition: all .15s; white-space: nowrap; }" in css
    assert ".toolbar .btn { flex: none; white-space: nowrap; }" in css
    assert "#sessionClaimBox { flex: 1 1 100%; }" in css
    assert "#sessionClaimBox input { flex: 1 1 auto; width: auto; min-width: 0; }" in css
    assert "#sessionCount { flex: 1 1 100%; margin-left: 0; }" in css
    assert "#view-kb .toolbar > input[type=\"file\"] { flex: 1 1 100%; width: 100%; min-width: 0; }" in css
    assert "html, body { overflow-x: hidden; overflow-x: clip; }" in css


def test_console_list_actions_scroll_revealed_detail_into_view():
    api_js = (ROOT / "web" / "assets" / "console" / "api.js").read_text(encoding="utf-8")
    main_js = (ROOT / "web" / "assets" / "console" / "main.js").read_text(encoding="utf-8")
    capacity_js = (ROOT / "web" / "assets" / "console" / "capacity.js").read_text(encoding="utf-8")
    # 共用 revealInView：滚到吸顶 header 下方（不能把详情标题压在 header 底下），已完整可见时不滚
    assert "export function revealInView(el) {" in api_js
    assert "const safeTop = (header ? header.getBoundingClientRect().height : 0) + 12;" in api_js
    assert "if (r.top >= safeTop && r.bottom <= window.innerHeight) return;" in api_js
    assert "window.scrollTo({ top: Math.max(0, r.top + window.scrollY - safeTop), behavior: 'smooth' });" in api_js
    # 包草稿「查看」、调度「尝试记录」、知识库「文档」、会话、流程实例、流程草稿都在列表下方/他处渲染详情，需要滚入视野
    assert "import { $, esc, toast, fmtTime, api, revealInView } from './api.js';" in main_js
    assert "select('overview');\n  revealInView(box);" in main_js
    assert "if (reveal) revealInView($('scheduleAttemptCard'));" in main_js
    assert "loadSchedAttempts(btn.dataset.schedAttempts, true)" in main_js
    assert ("const docsCard = $('kbDocTitle').closest('.card');\n"
            "    if (docsCard) revealInView(docsCard);") in main_js
    assert "revealInView($('sessionDetail'));" in main_js
    assert "card.appendChild(list);\n  box.appendChild(card);\n  revealInView(box);" in main_js
    assert "if (actions.children.length) box.appendChild(actions);\n  revealInView(box);" in main_js
    # 容量观测 run 详情位于最近 run 表格上方，点击行/查询后同样需要滚入视野
    assert "import { $, esc, api, revealInView } from './api.js';" in capacity_js
    assert "function revealRunDetail()" in capacity_js
    assert "revealInView($('capacityRunDetail'));" in capacity_js
    assert "revealInView($('capacityError'));" in capacity_js
    # 除页签横向滚入外，纵向详情跳转统一走 revealInView，不再各自 scrollIntoView
    tab_scroll = main_js.replace("if (activeTab && activeTab.scrollIntoView) {", "").replace(
        "activeTab.scrollIntoView({ block: 'nearest', inline: 'nearest' });", "")
    assert "scrollIntoView" not in tab_scroll


def test_console_modals_share_tidy_card_styles_and_role_chips():
    css = (ROOT / "web" / "assets" / "console" / "console.css").read_text(encoding="utf-8")
    html = (ROOT / "web" / "console.html").read_text(encoding="utf-8")
    main_js = (ROOT / "web" / "assets" / "console" / "main.js").read_text(encoding="utf-8")
    # 弹窗统一外观：毛玻璃遮罩、标题分隔线、圆角输入控件、非空错误提示条
    assert ".modal-mask.open { display: flex; animation: modalFade .16s ease-out; }" in css
    assert ".modal.modal-wide { width: 900px; }" in css
    assert "padding-bottom: 14px; margin-bottom: 16px; border-bottom: 1px solid var(--border); }" in css
    assert (".modal .btns .btn { min-height: 38px; padding: 8px 18px; font-size: 13.5px; "
            "font-weight: 500; border-radius: 10px; }") in css
    assert (".modal .err:not(:empty) { margin-top: 10px; padding: 8px 11px; line-height: 1.6; "
            "background: var(--danger-bg);") in css
    # 表单控件样式只作用于整行输入控件，不能把角色复选框拉成整行宽
    assert ".field > label { display: block;" in css
    assert ".field label {" not in css
    assert (".field input:not([type=\"checkbox\"]), .field select { width: 100%; min-height: 40px; "
            "border: 1.5px solid var(--border);") in css
    assert ".check-chips { display: flex; flex-wrap: wrap; gap: 8px; }" in css
    assert ".check-chip:has(input:checked)" in css
    roles = html[html.index('id="kbScopeRoles"'):html.index('id="kbScopeDepts"')]
    assert 'class="check-chips"' in roles
    assert roles.count('class="check-chip"') == 3
    for value in ("user", "approver", "admin"):
        assert f'<input type="checkbox" value="{value}">' in roles
    assert 'style="margin-right:12px"' not in html
    # 分块明细弹窗：按设计以宽弹窗展示 + 卡片化分块（同时修复未定义变量 --line 导致的边框丢失）
    assert '<div class="modal modal-wide">' in html
    assert 'id="kbChunkBody" class="chunk-body"' in html
    assert ".chunk-body { max-height: 52vh;" in css
    assert "box.className = 'chunk-card';" in main_js
    assert "var(--line)" not in main_js


def test_console_cards_keep_content_off_borders_with_spacing():
    css = (ROOT / "web" / "assets" / "console" / "console.css").read_text(encoding="utf-8")
    html = (ROOT / "web" / "console.html").read_text(encoding="utf-8")
    # 知识库 / 容量观测 / 包草稿卡片之间留出间距；带标题或工具栏的卡片加内边距，不再压在边框上
    assert "#view-kb .card, #view-capacity .card, #view-pack-drafts .card { margin-bottom: 14px; }" in css
    assert ("#view-kb .card:has(> h3), #view-kb .card:has(> .toolbar),\n"
            "  #view-capacity .card:has(> h3), #view-capacity .card:has(> .toolbar) { padding: 14px 16px; }") in css
    # 内边距卡片的表格横向铺到卡片边缘；窄屏内边距同步收窄，纯表格卡保持贴边
    assert ("#view-kb .card:has(> h3) > .table-wrap, #view-capacity .card:has(> h3) > .table-wrap {\n"
            "    margin-left: -16px; margin-right: -16px; }") in css
    assert ("#view-kb .card:has(> h3), #view-kb .card:has(> .toolbar),\n"
            "    #view-capacity .card:has(> h3), #view-capacity .card:has(> .toolbar) { padding: 12px; }") in css
    assert "#scheduleAttemptCard { padding: 14px 16px; margin-top: 14px; }" in css
    assert "#kbRoleHint { padding: 12px 16px; }" in css
    # 知识库工具栏两个占位提示原先被裁切：新库名与检索输入框给足宽度
    assert "#kbNewName { width: 240px; max-width: 100%; }" in css
    assert "#kbSearchQ { flex: 1 1 260px; min-width: 200px; }" in css
    assert 'id="kbNewName" placeholder="新库名（小写字母/数字/-/_）"' in html
    assert 'id="kbSearchQ" placeholder="输入业务问题，如「年假有几天」"' in html


def test_chat_styles_include_mobile_layout_and_focused_scroll_regions():
    css, _ = page("index.html")
    assert "@media (max-width: 640px)" in css
    assert "#panel { visibility: hidden;" in css
    assert "#chat:focus-visible, #panel .panel-body:focus-visible" in css


def test_buttons_center_labels_without_changing_menu_alignment():
    css, _ = page("tokens.css")
    assert "button { display: inline-flex; align-items: center; justify-content: center;" in css
    assert '[role="button"] { display: inline-flex; align-items: center; justify-content: center;' in css
    css, _ = page("index.html")
    assert ".w-try { justify-content: flex-start;" in css


def test_composer_controls_share_height_and_bottom_alignment():
    css, _ = page("index.html")
    assert "#composer { display: flex; gap: 10px;" in css
    assert "align-items: flex-end; }" in css
    assert "#input { flex: 1;" in css and "min-height: 48px;" in css
    assert "#attach { background: #fff;" in css and "height: 48px; flex: none;" in css


def test_panel_close_is_a_consistent_icon_button():
    css, soup = page("index.html")
    assert "#panel .close { margin-left: auto; flex: none; width: 36px; height: 36px; padding: 0;" in css
    assert "#panel .close:hover { color: var(--accent); background: var(--accent-bg); border-color: var(--border); }" in css
    close = soup.by_id["panelClose"]
    assert close.get("type") == "button"
    assert close.get("aria-label")


def test_task_item_opens_card_in_current_chat_without_switching_session():
    source, _ = page("index.html")
    assert "function showTaskInChat(t)" in source
    assert "item.onclick = () => showTaskInChat(t);" in source
    assert "switchSession(t.session_id)" not in source


def test_task_card_shows_attachment_preview_and_download():
    source, _ = page("index.html")
    assert "label.textContent = '申请材料';" in source
    assert "for (const f of files)" in source
    assert "pre.className = 'task-card-file-text';" in source
    assert "renderFileLinks(body, request);" in source
    assert "e.preventDefault(); downloadFile(url);" in source


def test_flow_tab_lists_instances_and_renders_node_statuses():
    source, soup = page("index.html")
    assert soup.by_id["tabFlows"].get("aria-label")
    assert "panelTab = 'flows'" in source
    assert "/api/workflow-tasks/instances" in source
    assert "function addFlowCard(flow)" in source
    assert "function showFlowInChat(instanceId)" in source
    assert "item.onclick = () => showFlowInChat(f.instance_id);" in source
    assert "flowBtn.textContent = '查看流程图';" in source
    assert "flow-status-${status}" in source
    assert "step.actor" in source and "step.decision" in source


def test_console_kb_index_missing_explains_problem_and_next_step():
    css = (ROOT / "web" / "assets" / "console" / "console.css").read_text(encoding="utf-8")
    html = (ROOT / "web" / "console.html").read_text(encoding="utf-8")
    main_js = (ROOT / "web" / "assets" / "console" / "main.js").read_text(encoding="utf-8")
    guide_js = (ROOT / "web" / "assets" / "console" / "kb-guide.js").read_text(encoding="utf-8")
    # 分块弹窗只保留一个关闭入口：标题 ✕ 与底部「关闭」，不再给两个效果相同的按钮
    assert html.count('data-close="kbChunkMask"') == 2
    assert ">知道了<" not in html
    assert '<button class="btn primary" id="kbChunkOk" data-close="kbChunkMask">关闭</button>' in html
    # 未建索引/索引损坏时，页面直接讲清问题与下一步，并可一键重建后自动显示分块；
    # 引导逻辑放在 kb-guide.js，main.js 只接一处 kbGuide，保住 24.3 的体积预算
    assert "import { createKbGuide } from './kb-guide.js';" in main_js
    assert "const kbGuide = createKbGuide({" in main_js
    assert "const issue = kbGuide.issueOf(data.error);" in main_js
    assert "if (issue) { kbGuide.showGuide(doc, issue); return; }" in main_js
    assert "kbIndexHint" in main_js
    assert "还没有建立索引" in main_js
    assert "textContent =\n        `${issue.title}：${issue.what}" in main_js
    for marker in ("export function createKbGuide(", "function issueOf(", "function how(kb)",
                   "function showGuide(doc, issue)", "立即重建索引", "kbChunkRebuild",
                   "正在重建索引…", "重新尝试重建索引", "还没有建立索引",
                   "索引读不出来", "怎么做：", "里还没有可入库的文档", "loadKb();", "reload(doc);"):
        assert marker in guide_js, marker
    for marker in (".chunk-card.chunk-guide", ".chunk-guide-title", ".chunk-guide-text",
                   ".chunk-guide-act", "#kbIndexHint"):
        assert marker in css, marker


def test_chat_notification_close_works_from_es_module():
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    main_js = (ROOT / "web" / "assets" / "chat" / "main.js").read_text(encoding="utf-8")
    # chat/main.js 以 ES Module 加载：模板里的内联 onclick 解析不到模块作用域函数
    # （Uncaught ReferenceError: markNotificationRead is not defined），关闭按钮改为事件绑定
    assert '<script type="module" src="/assets/chat/main.js"></script>' in html
    assert 'onclick="markNotificationRead' not in main_js
    assert 'data-notif-read=' in main_js
    assert "closeBtn.addEventListener('click', () => markNotificationRead(latest.id));" in main_js


def test_console_claim_only_offered_for_anonymous_sessions():
    main_js = (ROOT / "web" / "assets" / "console" / "main.js").read_text(encoding="utf-8")
    # 「认领」只适用于归属为 anonymous 的未认领会话：已归属账号的会话
    # （含他人创建的会话、管理员只读查看过的会话）不显示认领按钮，
    # 手工输入会话 ID 认领时 409 明确给出当前属主并说明查看不改变归属。
    assert "(isAdmin && s.user_id === 'anonymous' ? `<button class=\"btn sm\" data-session-claim=" in main_js
    assert "仅 anonymous 未认领会话可认领" in main_js
    assert "管理员查看不会改变归属" in main_js
    assert "该会话已归属其他账号，无法重复认领" not in main_js
