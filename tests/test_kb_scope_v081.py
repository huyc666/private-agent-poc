"""知识库使用侧可见性与按包视角模拟（v0.81）测试。

覆盖：/api/kb/mine 的角色/部门过滤（与 kb_allowed 同链路）、模拟身份的
授权报告（多包 OR、角色拒绝、部门拒绝、开放模式）、/api/kb/source 的
kind=full 全文预览与 kind=raw 原文件下载、控制台知识库页的角色分视图。
"""
from pathlib import Path

import pytest

from server import auth, config, kb_admin, packs
from tools import build_kb

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "web" / "console.html"
MAIN_JS = ROOT / "web" / "assets" / "console" / "main.js"

DOC = (
    "# 考勤制度\n\n迟到三次扣绩效。\n\n"
    "# 请假制度\n\n年假五天，需提前三个工作日申请。\n\n"
    "# 报销制度\n\n差旅报销须在返回后十个工作日内提交。\n"
)


@pytest.fixture(autouse=True)
def _no_embed(monkeypatch):
    monkeypatch.setattr(build_kb, "_resolve_embed", lambda: None)


def _write_pack(name: str, extra: str, *, tools: list[str] | None = None) -> Path:
    pack_dir = config.PACKS_DIR / name
    (pack_dir / "tools").mkdir(parents=True, exist_ok=True)
    for tool in tools or []:
        (pack_dir / "tools" / tool).write_text("def run():\n    return 'ok'\n",
                                                encoding="utf-8")
    manifest = (f"name: {name}\nversion: 1.0.0\ncore_version: \">=0.12.0\"\n"
                f"description: {name} 知识库\n" + extra)
    if tools:
        manifest += "tools:\n" + "".join(f"  - tools/{t}\n" for t in tools)
    (pack_dir / "pack.yaml").write_text(manifest, encoding="utf-8")
    packs.invalidate_scan_cache()
    return pack_dir


def _indexed_kb(name: str = "hr") -> Path:
    kb_dir = config.KB_HOME / name
    kb_dir.mkdir(parents=True, exist_ok=True)
    (kb_dir / "制度.md").write_text(DOC, encoding="utf-8")
    build_kb.build(kb_dir)
    return kb_dir


def _client_with(client_factory, username: str, role: str,
                 department: str = "") -> object:
    key = auth.add_user(username, role=role)
    if department:
        auth.set_department(username, department)
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {key}"})
    return c


# ---------------------------------------------------------------- /api/kb/mine

def test_mine_filters_by_role(client_factory):
    _indexed_kb("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_roles: [approver]\n")
    user = _client_with(client_factory, "u1", "user")
    assert user.get("/api/kb/mine").json() == {"libraries": [], "count": 0}
    approver = _client_with(client_factory, "a1", "approver")
    data = approver.get("/api/kb/mine").json()
    assert data["count"] == 1
    lib = data["libraries"][0]
    assert lib["name"] == "hr" and lib["indexed"] is True
    assert lib["doc_count"] == 1 and lib["chunks"] > 0
    assert lib["packs"] == ["kb-demo"]
    assert lib["description"] == "kb-demo 知识库"


def test_mine_filters_by_department(client_factory):
    _indexed_kb("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_departments: [hr]\n")
    outsider = _client_with(client_factory, "u2", "user", department="finance")
    assert outsider.get("/api/kb/mine").json()["count"] == 0
    insider = _client_with(client_factory, "u3", "user", department="HR ")
    assert insider.get("/api/kb/mine").json()["count"] == 1   # strip + casefold
    nobody = _client_with(client_factory, "u4", "user")
    assert nobody.get("/api/kb/mine").json()["count"] == 0     # 无部门 fail-closed


def test_mine_admin_sees_all_and_requires_login(client_factory):
    _indexed_kb("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_roles: [approver]\n")
    admin = _client_with(client_factory, "root", "admin")
    assert admin.get("/api/kb/mine").json()["count"] == 1   # admin 跨角色跨部门
    assert client_factory().get("/api/kb/mine").status_code == 401


def test_mine_multi_pack_or(client_factory):
    """同一库挂两个包：任一包放行即可见（多包 OR，与 kb_allowed 同口径）。"""
    _indexed_kb("hr")
    _write_pack("pack-a", "knowledge_bases: [hr]\nallowed_roles: [approver]\n")
    _write_pack("pack-b", "knowledge_bases: [hr]\nallowed_roles: [user]\n")
    user = _client_with(client_factory, "u5", "user")
    data = user.get("/api/kb/mine").json()
    assert data["count"] == 1
    assert data["libraries"][0]["packs"] == ["pack-a", "pack-b"]


def test_mine_hides_undeclared_library(client_factory):
    _indexed_kb("orphan")
    admin = _client_with(client_factory, "root2", "admin")
    assert admin.get("/api/kb/mine").json()["count"] == 0   # 无包声明的孤立库


# ---------------------------------------------------------------- 模拟身份

def test_search_access_report_allows_and_denies():
    _indexed_kb("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_roles: [approver]\n"
                           "allowed_departments: [hr]\n")
    allowed = kb_admin.search_preview("hr", "年假", as_role="approver",
                                      as_department="hr")
    access = allowed["access"]
    assert access["mode"] == "acl" and access["allowed"] is True
    assert access["packs"][0]["pack"] == "kb-demo"
    assert access["packs"][0]["role_denied"] is None
    assert "kb-demo" in access["reason"]

    denied = kb_admin.search_preview("hr", "年假", as_role="user",
                                     as_department="hr")
    entry = denied["access"]["packs"][0]
    assert denied["access"]["allowed"] is False
    assert entry["role_denied"] and "approver" in entry["role_denied"]
    assert entry["allowed"] is False

    wrong_dept = kb_admin.search_preview("hr", "年假", as_role="approver",
                                         as_department="finance")
    entry = wrong_dept["access"]["packs"][0]
    assert wrong_dept["access"]["allowed"] is False
    assert entry["role_denied"] is None
    assert entry["denied"] and "hr" in entry["denied"]


def test_search_without_simulation_has_no_access_block():
    _indexed_kb("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\n")
    assert kb_admin.search_preview("hr", "年假")["access"] is None


def test_search_department_requires_role():
    _indexed_kb("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\n")
    with pytest.raises(kb_admin.KbAdminError, match="模拟身份需同时指定角色"):
        kb_admin.search_preview("hr", "年假", as_department="hr")


def test_search_access_open_mode():
    _indexed_kb("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_roles: [approver]\n")
    assert kb_admin.search_preview("hr", "年假", as_role=None)["access"] is None
    report = kb_admin._access_report("hr", None, None)
    assert report == {"mode": "open", "allowed": True, "packs": [],
                      "reason": "开放模式（AUTH_ENABLED=false）：不做身份判定"}


def test_search_access_undeclared_library():
    _indexed_kb("orphan")
    report = kb_admin._access_report("orphan", "admin", "")
    assert report["allowed"] is False
    assert "没有任何启用的领域包声明" in report["reason"]


def test_search_endpoint_accepts_simulation(client_factory):
    _indexed_kb("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_roles: [approver]\n")
    admin = _client_with(client_factory, "root3", "admin")
    r = admin.get("/api/admin/kb/hr/search",
                  params={"q": "年假", "as_role": "user"})
    assert r.status_code == 200
    assert r.json()["access"]["allowed"] is False
    r = admin.get("/api/admin/kb/hr/search",
                  params={"q": "年假", "as_department": "hr"})
    assert r.status_code == 400 and "模拟身份" in r.json()["error"]
    assert admin.get("/api/admin/kb/hr/search",
                     params={"q": "年假"}).json()["access"] is None


# ---------------------------------------------------------------- 全文预览 / 下载

def _admin_client(client_factory):
    return _client_with(client_factory, "kbroot", "admin")


def test_source_full_kind_renders_whole_document(client_factory):
    _indexed_kb("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\n")
    c = _admin_client(client_factory)
    r = c.get("/api/kb/source", params={"kb": "hr", "doc": "制度.md",
                                        "kind": "full"})
    assert r.status_code == 200 and "text/html" in r.headers["content-type"]
    for heading in ("考勤制度", "请假制度", "报销制度"):
        assert heading in r.text, heading
    assert "差旅报销" in r.text   # 默认 a=b=0 只到第 5 行，full 必须覆盖文末


def test_source_raw_kind_streams_original_file(client_factory):
    kb_dir = _indexed_kb("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\n")
    c = _admin_client(client_factory)
    r = c.get("/api/kb/source", params={"kb": "hr", "doc": "制度.md",
                                        "kind": "raw"})
    assert r.status_code == 200
    assert r.content == (kb_dir / "制度.md").read_bytes()
    # Starlette 对非 ASCII 文件名用 RFC 5987 编码（filename*=utf-8''...）
    disp = r.headers.get("content-disposition", "")
    assert disp.startswith("attachment") and "%E5%88%B6%E5%BA%A6.md" in disp


def test_source_full_and_raw_follow_rbac(client_factory):
    _indexed_kb("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\nallowed_roles: [approver]\n")
    user = _client_with(client_factory, "u9", "user")
    for kind in ("full", "raw"):
        r = user.get("/api/kb/source", params={"kb": "hr", "doc": "制度.md",
                                               "kind": kind})
        assert r.status_code == 404, kind     # 不区分「不存在」与「无权」


def test_source_raw_rejects_traversal(client_factory):
    _indexed_kb("hr")
    _write_pack("kb-demo", "knowledge_bases: [hr]\n")
    c = _admin_client(client_factory)
    for doc in ("../hr/制度.md", "a/制度.md", "a\\制度.md"):
        r = c.get("/api/kb/source", params={"kb": "hr", "doc": doc,
                                            "kind": "raw"})
        assert r.status_code == 404, doc


# ---------------------------------------------------------------- 控制台

def test_console_kb_tab_visible_to_all_roles():
    html = CONSOLE.read_text(encoding="utf-8")
    assert 'data-view="view-kb" data-admin-only="1"' not in html
    assert 'id="kbMineCard"' in html and 'id="kbMineRows"' in html
    assert html.count('data-kb-admin="1"') >= 5
    assert 'id="kbAsRole"' in html and 'id="kbAsDept"' in html
    assert 'id="kbAccessReport"' in html
    js = MAIN_JS.read_text(encoding="utf-8")
    for marker in ("function applyKbRoleView(", "function loadKbMine(",
                   "function renderKbAccess(", "/api/kb/mine",
                   "data-kbpreview", "data-kbraw", "function kbDownload(",
                   "as_role", "as_department"):
        assert marker in js, marker


def test_console_doc_actions_do_not_reuse_upload_download_hook():
    """test_console_ui 断言上传页不提供下载：知识库下载按钮不得复用该钩子。"""
    js = MAIN_JS.read_text(encoding="utf-8")
    assert "data-upload-dl" not in js


# ---------------------------------------------------------------- 文档

def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_docs_record_v081():
    guide = _read("docs/KB_GUIDE.md")
    for marker in ("/api/kb/mine", "kind=full", "kind=raw", "as_role",
                   "as_department", "v0.81"):
        assert marker in guide, marker
    console = _read("docs/CONSOLE_GUIDE.md")
    assert "8. 知识库" in console and "我可检索的知识库" in console
    plan = _read("docs/PLAN.md")
    assert "## P16 知识库使用侧可见性与授权模拟" in plan
    readme = _read("README.md")
    assert "**版本：v0." in readme and "v0.81" in readme
