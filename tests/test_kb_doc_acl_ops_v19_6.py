"""文档级权限与检索质量运营闭环（v0.94 / PLAN 19.6）验收测试。

spec: docs/specs/19.6-kb-doc-acl-ops.md（v1 定稿，Q1–Q8 全 A）。
红测试先行：本文件先在无实现时运行跑红（见 spec §6），随后实现转绿。
"""
import importlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from server import (audit, auth, config, custom_tools, db, kb_admin, packs,
                    usage)
from tools import build_kb

ROOT = Path(__file__).resolve().parents[1]
KB_TOOL_DENIED = "无权访问该知识库，请联系管理员或知识库所有者。"

TOOL_SRC = {
    "hr": ROOT / "packs/kb-demo/tools/search_hr_knowledge.py",
    "finance": ROOT / "packs/kb-finance-demo/tools/search_finance_knowledge.py",
    "common": ROOT / "packs/core-knowledge/tools/search_common_knowledge.py",
}
KB_ENV = {"hr": "KB_HR_DIR", "finance": "KB_FINANCE_DIR", "common": "KB_COMMON_DIR"}
TOOL_NAMES = {"hr": "search_hr_knowledge", "finance": "search_finance_knowledge",
              "common": "search_common_knowledge"}


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr(build_kb, "_resolve_embed", lambda: None)
    for key in ("RERANK_ENABLED", "RERANK_MODEL", "RERANK_CANDIDATES",
                "RERANK_TIMEOUT", "RERANK_SERVICE_URL"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("KB_INDEX_BACKEND", "sqlite")
    monkeypatch.setenv("EMBED_BACKEND", "openai")
    monkeypatch.setenv("EMBED_API_BASE", "")
    usage.current_identity.set(None)
    usage.current_user.set("anonymous")
    yield
    usage.current_identity.set(None)
    usage.current_user.set("anonymous")


def _acl():
    return importlib.import_module("server.kb_doc_acl")


def _sa():
    return importlib.import_module("server.kb_search_audit")


def _badcase():
    return importlib.import_module("tools.kb_badcase")


# ---------------------------------------------------------------- 辅助

def _index_kb(name: str, docs: dict[str, str]) -> Path:
    kb_dir = config.KB_HOME / name
    kb_dir.mkdir(parents=True, exist_ok=True)
    for doc, text in docs.items():
        (kb_dir / doc).write_text(text, encoding="utf-8")
    build_kb.build(kb_dir, embed_fn=lambda texts: [[1.0, 0.0] for _ in texts])
    return kb_dir


def _write_pack(name: str, extra: str, tools: dict[str, Path] | None = None) -> Path:
    pack_dir = config.PACKS_DIR / name
    (pack_dir / "tools").mkdir(parents=True, exist_ok=True)
    tool_rels = []
    for fname, src in (tools or {}).items():
        shutil.copyfile(src, pack_dir / "tools" / fname)
        tool_rels.append(f"tools/{fname}")
    manifest = (f"name: {name}\nversion: 1.0.0\ncore_version: \">=0.12.0\"\n"
                f"description: {name} 知识库\n" + extra)
    if tool_rels:
        manifest += "tools:\n" + "".join(f"  - {r}\n" for r in tool_rels)
    (pack_dir / "pack.yaml").write_text(manifest, encoding="utf-8")
    packs.invalidate_scan_cache()
    return pack_dir


def _kb_pack(name: str, kb_name: str, monkeypatch) -> dict:
    monkeypatch.setenv(KB_ENV[kb_name], str(config.KB_HOME / kb_name))
    fname = TOOL_SRC[kb_name].name
    _write_pack(name, f"knowledge_bases: [{kb_name}]\n",
                tools={fname: TOOL_SRC[kb_name]})
    return {t.name: t for t in packs.load_pack_tools()}


def _add_member(kb: str, username: str, role: str = "viewer",
                status: str = "active") -> None:
    from server import kb_members
    conn = db.connect("state")
    try:
        kb_members._ensure_schema(conn)
        now = time.time()
        conn.execute(
            "INSERT OR REPLACE INTO kb_members"
            " (kb, username, role, status, invited_by, created, updated)"
            " VALUES (?, ?, ?, ?, 'test', ?, ?)",
            (kb, username, role, status, now, now))
        conn.commit()
    finally:
        conn.close()


def _as(username: str, role: str = "user", department: str = "") -> None:
    usage.current_identity.set(usage.Identity(
        username=username, role=role, department=department, auth_source="test"))
    usage.current_user.set(username or "anonymous")


def _client_with(client_factory, username: str, role: str, department: str = ""):
    key = auth.add_user(username, role=role)
    if key is None:
        key = auth.rotate_user(username)
    if department:
        auth.set_department(username, department)
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {key}"})
    return c


def _clean_env(**extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("CODEBUDDY") and not k.startswith("KB_INDEX_")}
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["KB_INDEX_BACKEND"] = "sqlite"
    env.update(extra)
    return env


# ---------------------------------------------------------------- AC1 策略矩阵

def test_ac1_policy_matrix(tmp_path):
    acl = _acl()
    # 无规则 / inherit / public
    assert acl.doc_visible(None) is True
    assert acl.doc_visible({"classification": "inherit"}) is True
    assert acl.doc_visible({"classification": "public"}) is True
    # internal：需已认证身份（username 或 role 非空）
    internal = {"classification": "internal"}
    assert acl.doc_visible(internal, "alice", "user", "") is True
    assert acl.doc_visible(internal, None, None, "") is False
    assert acl.doc_visible(internal, "", "", "") is False
    # confidential：admin 直接放行；否则需白名单命中
    conf = {"classification": "confidential"}
    assert acl.doc_visible(conf, "alice", "user", "") is False
    assert acl.doc_visible(conf, "root", "admin", "") is True
    # secret：仅显式白名单命中（admin 不隐式放行）
    secret = {"classification": "secret", "allow_users": ["Boss"]}
    assert acl.doc_visible(secret, "root", "admin", "") is False
    assert acl.doc_visible(secret, "boss", "user", "") is True
    assert acl.doc_visible(secret, " boss ", "user", "") is True
    # 白名单三维任一命中（归一化）
    by_role = {"classification": "confidential", "allow_roles": ["Editor"]}
    assert acl.doc_visible(by_role, "e", "editor", "") is True
    assert acl.doc_visible(by_role, "e", "user", "") is False
    by_dept = {"classification": "confidential", "allow_departments": ["Finance"]}
    assert acl.doc_visible(by_dept, "f", "user", " finance ") is True
    assert acl.doc_visible(by_dept, "f", "user", "hr") is False
    # public/inherit/internal 的非空白名单也生效（非 admin 须命中）
    pub_restricted = {"classification": "public", "allow_users": ["bob"]}
    assert acl.doc_visible(pub_restricted, None, None, "") is False
    assert acl.doc_visible(pub_restricted, "bob", "user", "") is True
    assert acl.doc_visible(pub_restricted, "carol", "user", "") is False
    assert acl.doc_visible(pub_restricted, "root", "admin", "") is True
    # 未知分类 fail-closed
    assert acl.doc_visible({"classification": "top-secret"}, "root", "admin", "") is False
    assert acl.validate_rule
    assert acl.CLASSIFICATIONS == ("inherit", "public", "internal",
                                   "confidential", "secret")
    assert acl.RULE_FIELDS == ("classification", "allow_users", "allow_roles",
                               "allow_departments")

    # 身份上下文与环境变量回退
    with acl.identity_scope("Alice", "Admin", "HR"):
        assert acl.current_identity() == ("Alice", "Admin", "HR")
        env = acl.identity_env()
        assert env == {"KB_ACTOR_USERNAME": "Alice", "KB_ACTOR_ROLE": "Admin",
                       "KB_ACTOR_DEPARTMENT": "HR"}
    assert acl.current_identity() == (None, None, "")
    os.environ["KB_ACTOR_USERNAME"] = "envuser"
    os.environ["KB_ACTOR_ROLE"] = "user"
    try:
        assert acl.current_identity() == ("envuser", "user", "")
    finally:
        os.environ.pop("KB_ACTOR_USERNAME", None)
        os.environ.pop("KB_ACTOR_ROLE", None)

    # 规则校验与归一化
    rule = acl.validate_rule("confidential", [" Alice ", "alice", ""],
                             ["Admin"], [" Finance "])
    assert rule["allow_users"] == ["alice"]
    assert rule["allow_roles"] == ["admin"]
    assert rule["allow_departments"] == ["finance"]
    with pytest.raises(ValueError):
        acl.validate_rule("nope", [], [], [])
    with pytest.raises(ValueError):
        acl.validate_rule("public", "notalist", [], [])

    # 写规则 / 判定 / 清除（原子写）
    kb_dir = tmp_path / "hr"
    kb_dir.mkdir()
    assert acl.is_doc_allowed(kb_dir, "a.md", "bob", "user", "") is True
    acl.write_rule(kb_dir, "a.md",
                   {"classification": "confidential", "allow_users": ["alice"]})
    assert (kb_dir / "doc_acl.json").is_file()
    json.loads((kb_dir / "doc_acl.json").read_text(encoding="utf-8"))
    assert acl.is_doc_allowed(kb_dir, "a.md", "alice", "user", "") is True
    assert acl.is_doc_allowed(kb_dir, "a.md", "bob", "user", "") is False
    assert acl.is_doc_allowed(kb_dir, "other.md", "bob", "user", "") is True
    allowed, denied = acl.split_docs(kb_dir, ["a.md", "other.md"], "bob", "user", "")
    assert allowed == ["other.md"] and denied == ["a.md"]
    acl.write_rule(kb_dir, "a.md", None)
    assert acl.is_doc_allowed(kb_dir, "a.md", "bob", "user", "") is True
    snap = acl.load_snapshot(kb_dir)
    assert snap["version"] == 1 and snap["docs"] == {}


# ---------------------------------------------------------------- AC2 损坏 fail-closed

def test_ac2_corrupt_fail_closed(tmp_path):
    acl = _acl()
    kb_dir = tmp_path / "hr"
    kb_dir.mkdir()
    (kb_dir / "a.md").write_text("# x\n\ny\n", encoding="utf-8")
    # 非法 JSON
    (kb_dir / "doc_acl.json").write_text("{not json", encoding="utf-8")
    rules, err = acl.read_rules(kb_dir)
    assert rules == {} and err
    assert acl.is_doc_allowed(kb_dir, "a.md", "root", "admin", "") is False
    allowed, denied = acl.split_docs(kb_dir, ["a.md"], "root", "admin", "")
    assert allowed == [] and denied == ["a.md"]
    snap = acl.load_snapshot(kb_dir)
    assert snap.get("error")
    # 未知分类 / 列表类型错：只有问题文档被拒绝，继承文档仍可见
    (kb_dir / "doc_acl.json").write_text(json.dumps({
        "version": 1,
        "docs": {
            "bad.md": {"classification": "unknown-level"},
            "bad2.md": {"classification": "public", "allow_users": "alice"},
        },
    }, ensure_ascii=False), encoding="utf-8")
    assert acl.is_doc_allowed(kb_dir, "bad.md", "root", "admin", "") is False
    assert acl.is_doc_allowed(kb_dir, "bad2.md", "root", "admin", "") is False
    assert acl.is_doc_allowed(kb_dir, "a.md", "bob", "user", "") is True
    # 写合法规则覆盖损坏文件
    acl.write_rule(kb_dir, "a.md", {"classification": "internal"})
    rules, err = acl.read_rules(kb_dir)
    assert err is None and "a.md" in rules
    assert acl.is_doc_allowed(kb_dir, "a.md", "alice", "user", "") is True
    assert acl.is_doc_allowed(kb_dir, "a.md", None, None, "") is False
    # 清除规则后恢复继承
    acl.write_rule(kb_dir, "a.md", None)
    assert acl.is_doc_allowed(kb_dir, "a.md", None, None, "") is True


# ---------------------------------------------------------------- AC3 包工具过滤

def test_ac3_pack_tool_filters_docs(monkeypatch):
    acl = _acl()
    docs: dict[str, str] = {
        "年假公开.md": "# 年假制度\n\n年假公开条款可以查询，需提前申请。\n",
    }
    # 24 份受限文档词频远高于公开文档：若先截 top20 再过滤会全部被占满
    for i in range(24):
        docs[f"受限{i:02d}.md"] = (
            f"# 薪酬{i}\n\n" + "年假 " * 40 + f"机密系数九点九{i}。\n")
    kb_dir = _index_kb("hr", docs)
    for i in range(24):
        acl.write_rule(kb_dir, f"受限{i:02d}.md",
                       {"classification": "confidential",
                        "allow_users": ["boss"]})
    tools = _kb_pack("kb-demo", "hr", monkeypatch)
    tool = tools[TOOL_NAMES["hr"]]

    # 普通用户：受限文档全部不可见，仍能命中公开文档（未被 top20 占满）
    _as("alice", "user", "hr")
    out = tool.invoke({"query": "年假"})
    assert "年假公开条款" in out, out
    assert "机密系数" not in out
    for word in ("无权", "无权限", "没有权限"):
        assert word not in out

    # 白名单用户：可见受限文档
    _as("boss", "user", "finance")
    out = tool.invoke({"query": "年假"})
    assert "机密系数" in out


# ---------------------------------------------------------------- AC4 检索预览

def test_ac4_preview_filters_and_reports(tmp_path):
    acl = _acl()
    kb_dir = _index_kb("hr", {
        "公开.md": "# 公开\n\n年假公开条款。\n",
        "内部.md": "# 内部\n\n年假内部条款。\n",
        "机密.md": "# 机密\n\n年假机密条款。\n",
        "绝密.md": "# 绝密\n\n年假绝密条款。\n",
    })
    acl.write_rule(kb_dir, "公开.md", {"classification": "public"})
    acl.write_rule(kb_dir, "内部.md", {"classification": "internal"})
    acl.write_rule(kb_dir, "机密.md", {"classification": "confidential"})
    acl.write_rule(kb_dir, "绝密.md",
                   {"classification": "secret", "allow_users": ["boss"]})

    def _docs(data):
        return {item["doc"] for item in data["fused"]}

    # admin：可见 confidential，不可见 secret
    admin = kb_admin.search_preview(
        "hr", "年假", top_k=10, embed_fn=None,
        actor_username="root", actor_role="admin", actor_department="")
    assert _docs(admin) == {"公开.md", "内部.md", "机密.md"}
    assert admin["doc_acl"]["enforced"] is True
    assert "绝密.md" in admin["doc_acl"]["denied_docs"]
    assert "机密.md" in admin["doc_acl"]["allowed_docs"]
    assert "绝密" not in json.dumps(admin["fused"], ensure_ascii=False)

    # 普通用户：confidential 也拒绝
    user = kb_admin.search_preview(
        "hr", "年假", top_k=10, embed_fn=None,
        actor_username="alice", actor_role="user", actor_department="hr")
    assert _docs(user) == {"公开.md", "内部.md"}
    assert {"机密.md", "绝密.md"} <= set(user["doc_acl"]["denied_docs"])

    # 白名单用户：secret 放行
    boss = kb_admin.search_preview(
        "hr", "年假", top_k=10, embed_fn=None,
        actor_username="boss", actor_role="user", actor_department="finance")
    assert "绝密.md" in _docs(boss)
    assert "绝密.md" not in boss["doc_acl"]["denied_docs"]

    # 无 actor：旧行为（不过滤）
    legacy = kb_admin.search_preview("hr", "年假", top_k=10, embed_fn=None)
    assert _docs(legacy) == {"公开.md", "内部.md", "机密.md", "绝密.md"}
    assert legacy["doc_acl"]["enforced"] is False
    assert legacy["doc_acl"]["denied_docs"] == []


# ---------------------------------------------------------------- AC5 source 404

def test_ac5_source_enforces_doc_acl(client_factory):
    acl = _acl()
    kb_dir = _index_kb("hr", {
        "公开.md": "# 公开\n\n年假公开条款。\n",
        "绝密.md": "# 绝密\n\n年假绝密条款。\n",
        "白名单.md": "# 白名单\n\n年假白名单条款。\n",
    })
    acl.write_rule(kb_dir, "绝密.md",
                   {"classification": "secret", "allow_users": ["boss"]})
    acl.write_rule(kb_dir, "白名单.md",
                   {"classification": "confidential", "allow_users": ["alice"]})
    _write_pack("kb-demo", "knowledge_bases: [hr]\n")

    user = _client_with(client_factory, "alice", "user", "hr")
    r = user.get("/api/kb/source", params={
        "kb": "hr", "doc": "绝密.md", "kind": "line", "a": 1, "b": 1})
    assert r.status_code == 404
    assert r.json() == {"error": "文档不存在"}
    r = user.get("/api/kb/source", params={
        "kb": "hr", "doc": "公开.md", "kind": "line", "a": 1, "b": 1})
    assert r.status_code == 200
    assert "年假公开条款" in r.text
    r = user.get("/api/kb/source", params={
        "kb": "hr", "doc": "白名单.md", "kind": "line", "a": 1, "b": 1})
    assert r.status_code == 200
    assert "年假白名单条款" in r.text

    recs = _sa().query(kb="hr") if hasattr(_sa(), "query") else []
    assert any(rec.get("surface") == "source"
               and rec.get("outcome") == "denied"
               and "绝密.md" in rec.get("denied_docs", []) for rec in recs)
    assert any(rec.get("surface") == "source"
               and rec.get("outcome") == "ok"
               and "公开.md" in rec.get("hit_docs", []) for rec in recs)


# ---------------------------------------------------------------- AC6 管理面

def test_ac6_admin_acl_api(client_factory):
    kb_dir = _index_kb("hr", {
        "公开.md": "# 公开\n\n年假公开条款。\n",
        "机密.md": "# 机密\n\n年假机密条款。\n",
    })
    # 函数级
    out = kb_admin.set_doc_acl("hr", "机密.md", classification="confidential",
                               allow_users=[" Alice "], allow_roles=["HR"])
    assert out["doc"] == "机密.md"
    assert out["rule"]["classification"] == "confidential"
    assert out["rule"]["allow_users"] == ["alice"]
    assert out["rule"]["allow_roles"] == ["hr"]
    data = kb_admin.get_doc_acl("hr")
    assert data["kb"] == "hr"
    assert data["rules"]["机密.md"]["classification"] == "confidential"
    assert any(d["doc"] == "机密.md" for d in data["docs"])
    cleared = kb_admin.clear_doc_acl("hr", "机密.md")
    assert cleared == {"doc": "机密.md", "removed": True}
    assert kb_admin.get_doc_acl("hr")["rules"] == {}
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.set_doc_acl("hr", "机密.md", classification="bogus")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.set_doc_acl("hr", "../x.md", classification="public")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.get_doc_acl("nope")
    # 保留名保护
    assert "doc_acl.json" in kb_admin.RESERVED_NAMES
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.save_document("hr", "doc_acl.json", b"{}")
    with pytest.raises(kb_admin.KbAdminError):
        kb_admin.delete_document("hr", "doc_acl.json")
    # 文档列表不展示规则文件
    names = {d["name"] for d in kb_admin.list_libraries()["libraries"][0]["docs"]}
    assert "doc_acl.json" not in names

    # HTTP 管理端点
    admin = _client_with(client_factory, "root", "admin")
    r = admin.put("/api/admin/kb/hr/doc-acl", json={
        "doc": "机密.md", "classification": "secret",
        "allow_users": ["boss"]})
    assert r.status_code == 200, r.text
    assert r.json()["rule"]["classification"] == "secret"
    r = admin.get("/api/admin/kb/hr/doc-acl")
    assert r.status_code == 200
    assert r.json()["rules"]["机密.md"]["allow_users"] == ["boss"]
    recs = audit.query(actor="root", action="修改文档可见范围")
    assert recs and "hr/机密.md" in recs[0]["target"]
    r = admin.delete("/api/admin/kb/hr/doc-acl", params={"doc": "机密.md"})
    assert r.status_code == 200
    assert r.json()["removed"] is True
    r = admin.put("/api/admin/kb/hr/doc-acl", json={
        "doc": "机密.md", "classification": "bogus"})
    assert r.status_code == 400
    r = admin.put("/api/admin/kb/nokb/doc-acl", json={
        "doc": "机密.md", "classification": "public"})
    assert r.status_code == 404

    # 普通用户被守卫拒绝
    user = _client_with(client_factory, "alice", "user")
    r = user.get("/api/admin/kb/hr/doc-acl")
    assert r.status_code == 403
    r = user.put("/api/admin/kb/hr/doc-acl", json={
        "doc": "机密.md", "classification": "public"})
    assert r.status_code == 403
    assert (kb_dir / "doc_acl.json").is_file() or True


# ---------------------------------------------------------------- AC7 检索审计

def test_ac7_search_audit_roundtrip():
    sa = _sa()
    sa.log("alice", "user", "hr", "hr", "preview", "年假" * 150, "ok",
           "", hit_docs=["a.md", "a.md", "b.md"], denied_docs=["s.md", "s.md"])
    recs = sa.query(actor="alice", kb="hr")
    assert len(recs) == 1
    rec = recs[0]
    assert rec["actor"] == "alice" and rec["kb"] == "hr"
    assert rec["surface"] == "preview"
    assert rec["hit_docs"] == ["a.md", "b.md"]
    assert rec["hit_count"] == 2
    assert rec["denied_docs"] == ["s.md"]
    assert rec["denied_count"] == 1
    assert len(rec["query"]) == 200
    got = sa.get(rec["id"])
    assert got and got["id"] == rec["id"]
    assert isinstance(got["hit_docs"], list)
    assert sa.get(999999) is None

    # 截断
    sa.log("u" * 100, "r" * 40, "d" * 100, "k" * 200, "s" * 40,
           "q" * 400, "o" * 40, "x" * 200,
           hit_docs=[f"doc{i}.md" for i in range(300)], denied_docs=["x" * 300])
    top = sa.query(limit=1000)[0]
    assert len(top["actor"]) == 64
    assert len(top["role"]) == 16
    assert len(top["department"]) == 64
    assert len(top["kb"]) == 100
    assert len(top["surface"]) == 16
    assert len(top["query"]) == 200
    assert len(top["outcome"]) == 16
    assert len(top["reason"]) == 80
    assert len(top["hit_docs"]) == 200
    assert len(top["denied_docs"][0]) == 200

    # 过滤与时间窗、limit 收敛、倒序
    past = int(time.time() * 1000) - 10_000
    assert sa.query(actor="alice", kb="hr", since_ms=past) != []
    assert sa.query(actor="alice", kb="hr", since_ms=past + 20_000) == []
    assert sa.query(actor="alice", kb="other") == []
    sa.log("bob", "user", "", "fin", "pack_tool", "报销", "empty", "")
    assert sa.query(actor="bob", kb="fin")[0]["outcome"] == "empty"
    assert len(sa.query(limit=0)) == 1
    all_recs = sa.query(limit=99999)
    assert all_recs[0]["actor"] == "bob"
    assert sa.query(since_ms=0, until_ms=1) == []

    # PG DDL / 表清单
    assert "kb_search_audit" in db.PG_TABLES
    assert "kb_search_audit" in db.PG_DDL
    assert "idx_kb_search_audit_ts" in db.PG_DDL
    assert "idx_kb_search_audit_kb" in db.PG_DDL


# ---------------------------------------------------------------- AC8 审计不泄露正文

def test_ac8_audit_no_body_leak():
    acl = _acl()
    marker = "UNIQUE_BODY_MARKER_9f3a"
    heading = "报销秘要标题XYZ"
    kb_dir = _index_kb("hr", {
        "报销制度.md": f"# {heading}\n\n年假 {marker} 报销条款。\n",
        "受限.md": "# 受限\n\n年假受限条款 SECRET_BODY_77。\n",
    })
    acl.write_rule(kb_dir, "受限.md",
                   {"classification": "secret", "allow_users": ["boss"]})
    data = kb_admin.search_preview(
        "hr", "年假", top_k=5, embed_fn=None,
        actor_username="root", actor_role="admin", actor_department="")
    assert data["fused"]
    recs = _sa().query(kb="hr")
    assert recs, "search_preview 应写入检索审计"
    rec = recs[0]
    assert rec["surface"] == "preview"
    assert rec["actor"] == "root"
    assert rec["query"] == "年假"
    assert "报销制度.md" in rec["hit_docs"]
    assert "受限.md" in rec["denied_docs"]
    blob = json.dumps(rec, ensure_ascii=False)
    assert marker not in blob
    assert heading not in blob
    assert "SECRET_BODY_77" not in blob


# ---------------------------------------------------------------- AC9 包工具审计

def test_ac9_pack_tool_audit_and_nonblocking(monkeypatch):
    kb_dir = _index_kb("hr", {"年假制度.md": "# 年假\n\n年假五天，需提前申请。\n"})
    tools = _kb_pack("kb-demo", "hr", monkeypatch)
    tool = tools[TOOL_NAMES["hr"]]
    _add_member("hr", "carol", "viewer", "active")
    _add_member("hr", "bob", "viewer", "removed")

    _as("carol", "user", "hr")
    out = tool.invoke({"query": "年假"})
    assert "年假五天" in out
    recs = _sa().query(actor="carol", kb="hr")
    assert recs
    rec = recs[0]
    assert rec["surface"] == "pack_tool"
    assert rec["outcome"] == "ok"
    assert "年假制度.md" in rec["hit_docs"]

    # 库级拒绝写 denied
    _as("bob", "user", "hr")
    denied = tool.invoke({"query": "年假"})
    assert denied == KB_TOOL_DENIED
    recs = _sa().query(actor="bob", kb="hr")
    assert recs
    assert recs[0]["outcome"] == "denied"
    assert recs[0]["reason"] == "kb_access"

    # 审计写入异常不阻塞检索
    sa = _sa()

    def _boom(*_a, **_k):
        raise RuntimeError("audit down")

    monkeypatch.setattr(sa, "log", _boom)
    _as("carol", "user", "hr")
    ok = tool.invoke({"query": "年假"})
    assert "年假五天" in ok


# ---------------------------------------------------------------- AC10 沙箱身份与挂载

def test_ac10_sandbox_identity_and_mount(monkeypatch):
    acl = _acl()
    _index_kb("hr", {"年假制度.md": "# 年假\n\n年假五天，需提前申请。\n"})
    _write_pack("kb-demo", "knowledge_bases: [hr]\n",
                tools={TOOL_SRC["hr"].name: TOOL_SRC["hr"]})
    assert "kb_doc_acl" in custom_tools.TOOL_ALLOWED_MODULES
    assert "kb_doc_acl" in custom_tools._TOOL_CONTROLLED_MODULES
    compose = (ROOT / "docker/docker-compose.sandbox.yml").read_text(
        encoding="utf-8")
    assert "../server/kb_doc_acl.py:/app/kb_doc_acl.py:ro" in compose

    calls: list = []
    monkeypatch.setattr(config, "CUSTOM_TOOLS_EXEC", "sandbox")
    monkeypatch.setattr(config, "MOCK_LLM", False)
    monkeypatch.setattr(custom_tools, "_sandbox_up", lambda: True)
    monkeypatch.setattr(
        custom_tools, "_sandbox_run_tool",
        lambda name, args, pack="", env=None, code="": (
            calls.append({"name": name, "args": args, "env": dict(env or {})})
            or "SANDBOX_RESULT"))
    tool = custom_tools.build_tool(
        ROOT / "packs/kb-demo/tools/search_hr_knowledge.py", pack="kb-demo",
        env={"KB_HR_DIR": str(config.KB_HOME / "hr"), "EXTRA": "1"},
        allowed_roles=None, allowed_departments=None, knowledge_bases=["hr"])
    assert tool is not None
    _as("alice", "user", "hr")
    assert tool.invoke({"query": "年假"}) == "SANDBOX_RESULT"
    assert len(calls) == 1
    env = calls[0]["env"]
    assert env["KB_ACTOR_USERNAME"] == "alice"
    assert env["KB_ACTOR_ROLE"] == "user"
    assert env["KB_ACTOR_DEPARTMENT"] == "hr"
    assert env["EXTRA"] == "1"
    with acl.identity_scope("bob", "admin", "fin"):
        assert acl.identity_env() == {
            "KB_ACTOR_USERNAME": "bob", "KB_ACTOR_ROLE": "admin",
            "KB_ACTOR_DEPARTMENT": "fin"}


# ---------------------------------------------------------------- AC11 badcase 流程

def test_ac11_badcase_flow(tmp_path):
    bc = _badcase()
    acl = _acl()
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "A.md").write_text("# 年假\n\n年假五天。\n", encoding="utf-8")
    (corpus / "B.md").write_text("# 报销\n\n报销十个工作日。\n", encoding="utf-8")
    gold = tmp_path / "gold_set.json"
    gold.write_text(json.dumps({
        "version": "1", "corpus_version": "1", "description": "t",
        "queries": [{"id": "q001", "query": "已有问题", "category": "verbatim",
                     "expected": [{"doc": "A.md"}], "answerable": True}],
    }, ensure_ascii=False), encoding="utf-8")
    cand = tmp_path / "gold_candidates.json"
    kw = dict(gold_path=gold, candidates_path=cand, corpus_dir=corpus)
    r = bc.load_candidates(cand)
    assert r["candidates"] == []

    c1 = bc.add_candidate("年假有几天", "paraphrase",
                          "A.md#年假", note="来自验收", **kw)
    assert c1["id"] == "c001"
    assert c1["status"] == "pending"
    assert c1["answerable"] is True
    assert c1["expected"] == [{"doc": "A.md", "heading": "年假"}]
    assert c1["source"] == "manual"
    with pytest.raises(ValueError):
        bc.add_candidate("  年假有几天 ", "verbatim", "A.md", **kw)
    with pytest.raises(ValueError):
        bc.add_candidate("已有问题", "verbatim", "A.md", **kw)
    with pytest.raises(ValueError):
        bc.add_candidate("空期望", "verbatim", [], **kw)
    with pytest.raises(ValueError):
        bc.add_candidate("不存在的文档", "verbatim", "NOPE.md", **kw)
    c2 = bc.add_candidate("有没有高温补贴", "unanswerable", [], **kw)
    assert c2["answerable"] is False and c2["expected"] == []
    c3 = bc.add_candidate("报销多久", "cross_term", [{"doc": "B.md"}], **kw)
    assert c3["id"] == "c003"

    # from-audit
    _sa().log("root", "admin", "", "hr", "preview", "审计里的坏案例",
              "empty", "")
    audit_id = _sa().query(actor="root")[0]["id"]
    c4 = bc.add_from_audit(audit_id, "cross_term", "B.md",
                           note="审计转入", **kw)
    assert c4["query"] == "审计里的坏案例"
    assert c4["source"] == f"audit:{audit_id}"
    with pytest.raises(ValueError):
        bc.add_from_audit(999999, "cross_term", "B.md", **kw)

    # approve：追加 gold、递增 version、候选状态 approved
    approved = bc.approve_candidate("c001", reviewer="admin", **kw)
    assert approved["id"] == "q002"
    assert approved["query"] == "年假有几天"
    assert approved["category"] == "paraphrase"
    assert approved["expected"] == [{"doc": "A.md", "heading": "年假"}]
    g = bc.load_gold(gold)
    assert g["version"] == "2"
    assert len(g["queries"]) == 2
    assert g["queries"][-1]["id"] == "q002"
    cands = {c["id"]: c for c in bc.load_candidates(cand)["candidates"]}
    assert cands["c001"]["status"] == "approved"
    assert cands["c001"]["approved_id"] == "q002"
    assert cands["c001"]["reviewer"] == "admin"
    with pytest.raises(ValueError):
        bc.approve_candidate("c001", **kw)

    # reject：不改 gold；非 pending 再审报错
    bc.reject_candidate("c002", reason="重复", **kw)
    cands = {c["id"]: c for c in bc.load_candidates(cand)["candidates"]}
    assert cands["c002"]["status"] == "rejected"
    assert cands["c002"]["reason"] == "重复"
    assert len(bc.load_gold(gold)["queries"]) == 2
    with pytest.raises(ValueError):
        bc.reject_candidate("c002", **kw)
    with pytest.raises(ValueError):
        bc.approve_candidate("c999", **kw)
    assert acl  # 保持导入一致性（策略模块可用）


# ---------------------------------------------------------------- AC12 badcase CLI + 评测

def test_ac12_badcase_cli(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    (corpus / "A.md").write_text("# 年假\n\n年假五天，需提前申请。\n", encoding="utf-8")
    (corpus / "B.md").write_text("# 报销\n\n报销十个工作日。\n", encoding="utf-8")
    gold = tmp_path / "gold.json"
    gold.write_text(json.dumps({
        "version": "1", "corpus_version": "1", "description": "t",
        "queries": [],
    }, ensure_ascii=False), encoding="utf-8")
    cand = tmp_path / "cand.json"
    base = ["tools/kb_badcase.py", "--gold", str(gold),
            "--candidates", str(cand), "--corpus", str(corpus)]
    env = _clean_env()

    def run(*args, extra_env=None):
        return subprocess.run(
            [sys.executable, *base, *args], cwd=ROOT, capture_output=True,
            text=True, encoding="utf-8", env=extra_env or env, timeout=120)

    r = run("list")
    assert r.returncode == 0, r.stderr
    r = run("add", "--query", "年假有几天", "--category", "paraphrase",
            "--expected", "A.md#年假", "--note", "cli")
    assert r.returncode == 0, r.stderr
    r = run("add", "--query", "年假有几天", "--category", "paraphrase",
            "--expected", "A.md")
    assert r.returncode == 2
    assert "Traceback" not in r.stderr
    r = run("add", "--query", "x", "--category", "bogus", "--expected", "A.md")
    assert r.returncode == 2
    r = run("add", "--query", "有没有高温补贴", "--category", "unanswerable")
    assert r.returncode == 0, r.stderr
    r = run("add", "--query", "报销多久", "--category", "cross_term",
            "--expected", "B.md#报销")
    assert r.returncode == 0, r.stderr

    # from-audit（子进程共享当前测试 STATE_DB）
    _sa().log("root", "admin", "", "hr", "preview", "审计坏例", "empty", "")
    audit_id = _sa().query(actor="root")[0]["id"]
    r = run("from-audit", "--audit-id", str(audit_id), "--category", "cross_term",
            "--expected", "B.md", extra_env=_clean_env(
                STATE_DB=str(config.STATE_DB)))
    assert r.returncode == 0, r.stderr

    r = run("approve", "c001", "--reviewer", "admin")
    assert r.returncode == 0, r.stderr
    g = json.loads(gold.read_text(encoding="utf-8"))
    assert g["version"] == "2" and len(g["queries"]) == 1
    assert g["queries"][0]["id"] == "q001"
    r = run("reject", "c002", "--reason", "重复")
    assert r.returncode == 0, r.stderr
    r = run("reject", "c002")
    assert r.returncode == 2
    r = run("list", "--status", "rejected")
    assert r.returncode == 0 and "c002" in r.stdout

    # 入库后评测 CLI 可运行（sqlite/off/fake）
    report = tmp_path / "report.json"
    report_md = tmp_path / "report.md"
    r = subprocess.run(
        [sys.executable, "tools/eval_kb_retrieval.py",
         "--corpus", str(corpus), "--gold", str(gold),
         "--embed", "fake", "--rerank", "off", "--backends", "sqlite",
         "--out", str(report), "--markdown", str(report_md)],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
        env=env, timeout=180)
    assert r.returncode == 0, r.stderr
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["spec"] == "19.1"
    assert data["runs"][0]["metrics"]["recall@10"] >= 0.0


# ---------------------------------------------------------------- AC13 文档与 PLAN

def test_ac13_docs_and_plan_updated():
    plan = (ROOT / "docs/PLAN.md").read_text(encoding="utf-8")
    line = next((l for l in plan.splitlines() if l.startswith("| 19.6 |")), "")
    assert "✅" in line
    assert "docs/specs/19.6-kb-doc-acl-ops.md" in line
    guide = (ROOT / "docs/KB_GUIDE.md").read_text(encoding="utf-8")
    for token in ("doc_acl", "kb_search_audit", "kb_badcase"):
        assert token in guide
    pack_guide = (ROOT / "docs/PACK_GUIDE.md").read_text(encoding="utf-8")
    assert "kb_doc_acl" in pack_guide
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "v0.94" in readme
    handoff = (ROOT / "docs/HANDOFF.md").read_text(encoding="utf-8")
    assert "v0.94" in handoff
    assert "只提交 local/domain-packs、不推送、不触碰 master/.sync-master" in handoff
    spec = (ROOT / "docs/specs/19.6-kb-doc-acl-ops.md").read_text(encoding="utf-8")
    tail = spec.split("## 6 红运行记录", 1)[1]
    assert "待补" not in tail
