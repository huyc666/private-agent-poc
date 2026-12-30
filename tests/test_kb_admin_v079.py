"""知识库管理面（v0.79，PLAN P14）测试。

覆盖：build_kb 统计返回值与 meta、库盘点、建库、文档上传/删除与过期判定、
pack.yaml 文本级授权改写（保留注释 + 强制签名重签 + 失败回滚）、
管理端点鉴权与审计、控制台「知识库」页签、preflight kb.index 检查项。
"""
import asyncio
from pathlib import Path

import pytest
import yaml

from server import audit, auth, config, kb_admin, packsign, packs, preflight
from tools import build_kb

ROOT = Path(__file__).resolve().parents[1]
CONSOLE = ROOT / "web" / "console.html"
MAIN_JS = ROOT / "web" / "assets" / "console" / "main.js"


@pytest.fixture(autouse=True)
def _no_embed(monkeypatch):
    """默认不加载 fastembed 模型：重建走纯 BM25（确定性、零网络）。"""
    monkeypatch.setattr(build_kb, "_resolve_embed", lambda: None)


def _make_kb(name: str, docs: dict[str, str] | None = None) -> Path:
    kb_dir = config.KB_HOME / name
    kb_dir.mkdir(parents=True, exist_ok=True)
    for doc, text in (docs or {}).items():
        (kb_dir / doc).write_text(text, encoding="utf-8")
    return kb_dir


def _write_pack(name: str, extra: str, *, tools: list[str] | None = None) -> Path:
    pack_dir = config.PACKS_DIR / name
    (pack_dir / "tools").mkdir(parents=True, exist_ok=True)
    for tool in tools or []:
        (pack_dir / "tools" / tool).write_text("def run():\n    return 'ok'\n",
                                                encoding="utf-8")
    lines = [f"name: {name}", "version: 1.0.0", 'core_version: ">=0.12.0"',
             "# 注释必须保留"]
    manifest = "\n".join(lines) + "\n" + extra
    if tools:
        manifest += "tools:\n" + "".join(f"  - tools/{t}\n" for t in tools)
    (pack_dir / "pack.yaml").write_text(manifest, encoding="utf-8")
    packs.invalidate_scan_cache()
    return pack_dir


def _hr_pack(name: str = "kb-demo") -> Path:
    return _write_pack(
        name,
        "knowledge_bases: [hr]\n"
        "allowed_roles: [user, approver]\n"
        "allowed_departments: [hr]\n",
        tools=["search_hr_knowledge.py"],
    )


# ---------------------------------------------------------------- build_kb

def test_build_returns_stats_and_meta():
    kb_dir = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n\n# 请假\n\n年假五天。\n"})
    stats = build_kb.build(kb_dir)
    assert stats["skipped"] is False
    assert stats["docs"] == 1
    assert stats["chunks"] >= 1
    assert stats["terms"] > 0
    assert stats["has_vec"] is False
    assert stats["failed"] == []
    meta = kb_admin._read_meta(kb_dir / "kb.db")
    assert meta["n_docs"] == 1
    assert meta["built_at"] and meta["built_at"] > 0
    assert meta["has_vec"] is False


def test_build_returns_skipped_without_docs():
    kb_dir = _make_kb("empty")
    stats = build_kb.build(kb_dir)
    assert stats["skipped"] is True and stats["docs"] == 0
    assert not (kb_dir / "kb.db").exists()


# ---------------------------------------------------------------- 盘点

def test_list_libraries_reports_index_meta_and_packs():
    _hr_pack()
    kb_dir = _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    build_kb.build(kb_dir)
    _make_kb("orphan", {"b.md": "孤立库文档\n"})
    data = kb_admin.list_libraries()
    libs = {x["name"]: x for x in data["libraries"]}
    hr = libs["hr"]
    assert hr["status"] == "ok"
    assert hr["doc_count"] == 1
    assert hr["index"]["exists"] is True
    assert hr["index"]["stale"] is False
    assert hr["index"]["meta"]["n_chunks"] >= 1
    assert [p["name"] for p in hr["packs"]] == ["kb-demo"]
    assert hr["active_packs"] == ["kb-demo"]
    assert hr["orphan"] is False
    orphan = libs["orphan"]
    assert orphan["orphan"] is True
    assert orphan["status"] == "unindexed"
    scopes = {p["name"]: p for p in data["scope_packs"]}
    assert scopes["kb-demo"]["allowed_departments"] == ["hr"]


def test_declared_missing_library_is_listed():
    _hr_pack()
    data = kb_admin.list_libraries()
    assert data["declared_missing"] == ["hr"]


# ---------------------------------------------------------------- 建库 / 文档

def test_create_library_validates_name_and_duplicates():
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.create_library("Bad Name")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.create_library("../escape")
    msg = kb_admin.create_library("finance")
    assert "已创建" in msg
    assert (config.KB_HOME / "finance").is_dir()
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.create_library("finance")


def test_safe_doc_name_rejects_bad_names():
    assert kb_admin.safe_doc_name("制度.md") == "制度.md"
    for bad in ("", "..", ".hidden.md", "a.exe", "kb.db", "con.md"):
        with pytest.raises(kb_admin.KbAdminError):
            kb_admin.safe_doc_name(bad)
    # 路径被剥到纯文件名
    assert kb_admin.safe_doc_name("dir/制度.md") == "制度.md"


def test_save_document_marks_index_stale_and_rebuild_clears_it():
    _make_kb("hr")
    saved = kb_admin.save_document("hr", "考勤.md", "# 考勤\n\n迟到三次扣绩效。\n".encode("utf-8"))
    assert saved == "考勤.md"
    assert (config.KB_HOME / "hr" / "考勤.md").is_file()
    kb_admin.rebuild_library("hr")
    assert kb_admin.index_state(config.KB_HOME / "hr")["stale"] is False
    import time
    time.sleep(0.01)
    kb_admin.save_document("hr", "请假.md", "# 请假\n\n年假五天。\n".encode("utf-8"))
    state = kb_admin.index_state(config.KB_HOME / "hr")
    assert state["stale"] is True
    assert state["stale_docs"] == ["请假.md"]
    kb_admin.rebuild_library("hr")
    assert kb_admin.index_state(config.KB_HOME / "hr")["stale"] is False


def test_save_and_delete_document_errors():
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.save_document("nope", "a.md", b"x")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.save_document("hr", "a.md", b"x")
    _make_kb("hr", {"a.md": "内容\n"})
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.save_document("hr", "a.exe", b"x")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.save_document("hr", "a.md", b"")
    assert kb_admin.delete_document("hr", "a.md") == "a.md"
    assert not (config.KB_HOME / "hr" / "a.md").exists()
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.delete_document("hr", "a.md")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.delete_document("hr", "kb.db")


def test_rebuild_missing_library_raises():
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.rebuild_library("nope")


# ---------------------------------------------------------------- pack.yaml 授权改写

def test_set_yaml_list_preserves_comments_and_other_keys():
    text = (
        "name: demo\n"
        "# 头部注释\n"
        "knowledge_bases: [hr]\n"
        "allowed_roles: [user, approver]\n"
        "allowed_departments:\n"
        "  - hr\n"
        "  - finance\n"
        "\n"
        "# 权限说明\n"
        "permissions: [\"读取知识库\"]\n"
    )
    out = kb_admin.set_yaml_list(text, "allowed_departments", ["hr", "财务部"])
    assert "# 头部注释" in out
    assert "# 权限说明" in out
    data = yaml.safe_load(out)
    assert data["allowed_departments"] == ["hr", "财务部"]
    assert data["knowledge_bases"] == ["hr"]
    assert data["permissions"] == ["读取知识库"]
    # 空列表 = 删除该键（不限制）
    out2 = kb_admin.set_yaml_list(out, "allowed_roles", [])
    data2 = yaml.safe_load(out2)
    assert "allowed_roles" not in data2
    # 缺失键追加到末尾
    out3 = kb_admin.set_yaml_list(out2, "allowed_roles", ["admin"])
    assert yaml.safe_load(out3)["allowed_roles"] == ["admin"]


def test_update_pack_scope_rewrites_and_keeps_comments():
    _hr_pack()
    status, msg = kb_admin.update_pack_scope(
        "kb-demo", allowed_roles=["admin"], allowed_departments=["hr", "财务部"])
    assert status == "ok", msg
    manifest = (config.PACKS_DIR / "kb-demo" / "pack.yaml").read_text(encoding="utf-8")
    assert "# 注释必须保留" in manifest
    data = yaml.safe_load(manifest)
    assert data["allowed_roles"] == ["admin"]
    assert data["allowed_departments"] == ["hr", "财务部"]
    assert data["knowledge_bases"] == ["hr"]
    after = {p["name"]: p for p in packs.list_packs()}["kb-demo"]
    assert after["status"] == "ok"
    assert after["allowed_roles"] == ["admin"]


def test_update_pack_scope_empty_list_removes_key():
    _hr_pack()
    status, _ = kb_admin.update_pack_scope("kb-demo", allowed_roles=[])
    assert status == "ok"
    data = yaml.safe_load((config.PACKS_DIR / "kb-demo" / "pack.yaml").read_text(encoding="utf-8"))
    assert "allowed_roles" not in data
    assert data["allowed_departments"] == ["hr"]


def test_update_pack_scope_resigns_when_enforced(monkeypatch):
    monkeypatch.setattr(config, "PACK_SIGNING_KEY", "k" * 32)
    assert packsign.is_enforced()
    pack_dir = _hr_pack()
    packsign.sign_pack_files(pack_dir)
    before = packsign.read_signature(pack_dir)
    status, msg = kb_admin.update_pack_scope("kb-demo", allowed_departments=["finance"])
    assert status == "ok", msg
    assert "已自动重签" in msg
    after = packsign.read_signature(pack_dir)
    assert after and after != before
    assert packsign.verify(pack_dir, after) is True
    info = {p["name"]: p for p in packs.list_packs()}["kb-demo"]
    assert info["status"] == "ok" and info["trust"] == "signed"


def test_update_pack_scope_validation_and_guards():
    _hr_pack()
    assert kb_admin.update_pack_scope("nope", allowed_roles=["user"])[0] == "not_found"
    _write_pack("core-x", "platform: true\nknowledge_bases: [common]\n")
    assert kb_admin.update_pack_scope("core-x", allowed_roles=["user"])[0] == "refused"
    assert kb_admin.update_pack_scope("kb-demo", allowed_roles=["root"])[0] == "invalid"
    assert kb_admin.update_pack_scope("kb-demo", knowledge_bases=["missing"])[0] == "invalid"
    assert kb_admin.update_pack_scope("kb-demo")[0] == "invalid"


def test_update_pack_scope_rolls_back_on_conflict():
    """两包声明同一库且同名工具 → store 判整包 error → 授权回滚到原文。"""
    _hr_pack("pack-a")
    _make_kb("hr")
    _write_pack("pack-b", "allowed_departments: [hr]\n",
                tools=["search_hr_knowledge.py"])
    manifest = config.PACKS_DIR / "pack-b" / "pack.yaml"
    before = manifest.read_text(encoding="utf-8")
    assert {p["name"]: p for p in packs.list_packs()}["pack-b"]["status"] == "ok"
    status, msg = kb_admin.update_pack_scope("pack-b", knowledge_bases=["hr"])
    assert status == "error"
    assert "授权未生效" in msg
    assert manifest.read_text(encoding="utf-8") == before
    assert {p["name"]: p for p in packs.list_packs()}["pack-b"]["status"] == "ok"


# ---------------------------------------------------------------- 端点

def _admin_client(client_factory):
    key = auth.add_user("kbroot", role="admin")
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {key}"})
    return c


def test_kb_endpoints_require_admin(client_factory):
    user_key = auth.add_user("plain", role="user")
    c = client_factory()
    assert c.get("/api/admin/kb").status_code == 401
    c.headers.update({"Authorization": f"Bearer {user_key}"})
    assert c.get("/api/admin/kb").status_code == 403
    assert c.post("/api/admin/kb", json={"name": "hr"}).status_code == 403
    assert c.post("/api/admin/kb/hr/rebuild").status_code == 403
    assert c.put("/api/admin/packs/kb-demo/scope", json={"allowed_roles": ["admin"]}).status_code == 403


def test_kb_endpoints_full_flow_and_audit(client_factory):
    _hr_pack()
    c = _admin_client(client_factory)

    # 盘点（空）
    r = c.get("/api/admin/kb")
    assert r.status_code == 200
    body = r.json()
    assert body["libraries"] == []
    assert body["declared_missing"] == ["hr"]

    # 建库
    r = c.post("/api/admin/kb", json={"name": "hr"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert c.post("/api/admin/kb", json={"name": "hr"}).status_code == 400
    assert c.post("/api/admin/kb", json={"name": "Bad Name"}).status_code == 400

    # 上传文档（自动重建）
    text = "# 考勤\n\n迟到三次扣绩效。\n\n# 请假\n\n年假五天。\n".encode("utf-8")
    r = c.post("/api/admin/kb/hr/docs?doc=制度.md", content=text,
               headers={"Content-Type": "application/octet-stream"})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["doc"] == "制度.md"
    assert data["rebuild"]["docs"] == 1 and data["rebuild"]["chunks"] >= 1
    assert (config.KB_HOME / "hr" / "kb.db").is_file()

    # 上传非法格式
    r = c.post("/api/admin/kb/hr/docs?doc=evil.exe", content=b"MZ")
    assert r.status_code == 400

    # 盘点反映索引
    r = c.get("/api/admin/kb")
    lib = r.json()["libraries"][0]
    assert lib["name"] == "hr" and lib["status"] == "ok"
    assert lib["index"]["meta"]["n_chunks"] >= 1
    assert lib["packs"][0]["name"] == "kb-demo"

    # 重建
    r = c.post("/api/admin/kb/hr/rebuild")
    assert r.status_code == 200 and r.json()["rebuild"]["docs"] == 1
    assert c.post("/api/admin/kb/nope/rebuild").status_code == 404

    # 删除文档并自动重建
    r = c.delete("/api/admin/kb/hr/docs/制度.md")
    assert r.status_code == 200, r.text
    assert not (config.KB_HOME / "hr" / "制度.md").exists()
    rebuild = r.json()["rebuild"]
    assert rebuild["skipped"] is False
    assert rebuild["docs"] == 0 and rebuild["chunks"] == 0
    assert rebuild["incremental"]["rewritten"] is True
    assert c.delete("/api/admin/kb/hr/docs/制度.md").status_code == 404

    # 授权编辑
    r = c.put("/api/admin/packs/kb-demo/scope",
              json={"knowledge_bases": ["hr"], "allowed_roles": ["admin"],
                    "allowed_departments": ["hr"]})
    assert r.status_code == 200, r.text
    assert c.put("/api/admin/packs/nope/scope", json={"allowed_roles": ["admin"]}).status_code == 404
    assert c.put("/api/admin/packs/kb-demo/scope", json={"allowed_roles": ["root"]}).status_code == 400

    actions = {row["action"] for row in audit.query(limit=100)}
    for expected in ("新建知识库", "知识库文档上传", "重建知识库索引",
                     "知识库文档删除", "修改包授权"):
        assert expected in actions, expected


# ---------------------------------------------------------------- preflight kb.index

def test_preflight_kb_index_registered():
    assert "kb.index" in preflight.CHECK_IDS


def test_preflight_kb_index_skip_when_no_kb_packs():
    result = preflight.run(checks=["kb.index"], network=False)
    item = result["checks"][0]
    assert item["status"] == "skip"


def test_preflight_kb_index_states():
    _hr_pack()
    # 目录缺失 → fail
    item = preflight.run(checks=["kb.index"], network=False)["checks"][0]
    assert item["status"] == "fail" and "hr" in item["detail"]
    # 有目录无索引 → fail
    _make_kb("hr", {"a.md": "# 考勤\n\n迟到三次扣绩效。\n"})
    item = preflight.run(checks=["kb.index"], network=False)["checks"][0]
    assert item["status"] == "fail" and "未建索引" in item["detail"]
    # 建索引 → pass
    build_kb.build(config.KB_HOME / "hr")
    item = preflight.run(checks=["kb.index"], network=False)["checks"][0]
    assert item["status"] == "pass", item
    # 文档晚于索引 → warn
    import time
    time.sleep(0.01)
    (config.KB_HOME / "hr" / "b.md").write_text("# 请假\n\n年假五天。\n", encoding="utf-8")
    item = preflight.run(checks=["kb.index"], network=False)["checks"][0]
    assert item["status"] == "warn" and "hr" in item["detail"]


# ---------------------------------------------------------------- 控制台

def test_console_has_kb_tab_and_view():
    html = CONSOLE.read_text(encoding="utf-8")
    # v0.81：页签对全角色可见，管理卡由 data-kb-admin 按角色隐藏，非 admin 只读
    assert 'data-view="view-kb" data-admin-only="1"' not in html
    assert 'data-view="view-kb" tabindex="0"' in html
    assert 'data-kb-admin="1"' in html and 'id="kbMineCard"' in html
    assert 'aria-label="知识库"' in html
    assert 'id="view-kb"' in html
    for element_id in ("kbRows", "kbDocRows", "kbPackRows", "kbRefresh", "kbCreateBtn",
                       "kbDocUpload", "kbRebuildBtn", "kbScopeMask", "kbScopeOk",
                       "kbNewName", "kbCount"):
        assert f'id="{element_id}"' in html, element_id
    assert html.count('class="table-wrap"') >= 8
    js = MAIN_JS.read_text(encoding="utf-8")
    for marker in ("/api/admin/kb", "/api/admin/packs/", "/scope",
                   "function loadKb(", "function renderKb(", "function renderKbPacks(",
                   "function renderKbDocs(", "function rebuildKb(", "function openKbScope(",
                   "view === 'view-kb'"):
        assert marker in js, marker


# ---------------------------------------------------------------- 文档

def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def test_docs_record_v079():
    guide = _read("docs/KB_GUIDE.md")
    for marker in ("/api/admin/kb", "/api/admin/packs/kb-demo/scope", "kb.index",
                   "allowed_departments", "kbScopeMask", "50MB"):
        assert marker in guide, marker
    console = _read("docs/CONSOLE_GUIDE.md")
    assert ("全部 19 个" in console or "全部 20 个" in console)
    assert "## 8. 知识库" in console
    assert "43 项" in console
    assert "8 个弹窗" in console
    assert "PUT /api/admin/packs/{name}/scope" in console
    fde = _read("docs/FDE_TROUBLESHOOTING.md")
    assert "preflight 43 项" in fde and "### 4.10 知识库" in fde and "`kb.index`" in fde
    plan = _read("docs/PLAN.md")
    assert "## P14 知识库管理面" in plan
    section = plan.split("## P14", 1)[1].split("## 关键依赖链", 1)[0]
    for item in ("14.1", "14.2", "14.3", "14.4", "14.5"):
        assert item in section, item
    assert section.count("✅") >= 5
    readme = _read("README.md")
    assert "**版本：v0." in readme
    assert "**v0.79**" in readme
    assert "docs/KB_GUIDE.md" in readme
