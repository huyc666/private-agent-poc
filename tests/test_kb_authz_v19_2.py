"""统一成员权限与检索授权口径（v0.90 / PLAN 19.2）验收测试。

spec: docs/specs/19.2-kb-authz-unification.md（v1 定稿）。
红测试先行：本文件先在无实现时运行跑红（见 spec §6），随后实现转绿。
"""
import ast
import shutil
import sqlite3
import time
from pathlib import Path

import pytest

from server import (auth, config, custom_tools, db, kb_access, kb_admin,
                    kb_members, packs, usage)
from tools import build_kb
from server.auth import identity as auth_identity

ROOT = Path(__file__).resolve().parents[1]
KB_TOOL_DENIED = "无权访问该知识库，请联系管理员或知识库所有者。"

DOC_HR = "# 考勤制度\n\n迟到三次扣绩效。\n\n# 请假制度\n\n年假五天，需提前三个工作日申请。\n"
DOC_FIN = "# 报销制度\n\n差旅报销须在返回后十个工作日内提交。"
DOC_COMMON = "# 信息安全\n\n长期离岗设备须交回并登记。"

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


# ---------------------------------------------------------------- 辅助

def _index_kb(name: str, docs: dict[str, str]) -> Path:
    kb_dir = config.KB_HOME / name
    kb_dir.mkdir(parents=True, exist_ok=True)
    for doc, text in docs.items():
        (kb_dir / doc).write_text(text, encoding="utf-8")
    build_kb.build(kb_dir, embed_fn=lambda texts: [[1.0, 0.0] for _ in texts])
    return kb_dir


def _write_pack(name: str, extra: str, tools: dict[str, Path] | None = None) -> Path:
    """在隔离 PACKS_DIR 落一个包；tools: {相对文件名: 源文件} 复制进 tools/。"""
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
    """建一个【仅声明 KB、无 allowed_roles/allowed_departments】的包并加载工具。"""
    monkeypatch.setenv(KB_ENV[kb_name], str(config.KB_HOME / kb_name))
    fname = TOOL_SRC[kb_name].name
    _write_pack(name, f"knowledge_bases: [{kb_name}]\n",
                tools={fname: TOOL_SRC[kb_name]})
    tools = {t.name: t for t in packs.load_pack_tools()}
    return tools


def _add_member(kb: str, username: str, role: str = "viewer",
                status: str = "active") -> None:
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


# ---------------------------------------------------------------- AC1 removed 拒绝

def test_ac01_pack_tool_removed_denied(monkeypatch):
    _index_kb("hr", {"考勤制度.md": DOC_HR})
    tools = _kb_pack("kb-demo", "hr", monkeypatch)
    _add_member("hr", "bob", "viewer", "removed")
    _add_member("hr", "carol", "viewer", "active")
    tool = tools[TOOL_NAMES["hr"]]

    _as("bob", "user", "hr")
    out = tool.invoke({"query": "年假"})
    assert out == KB_TOOL_DENIED
    assert "年假五天" not in out

    _as("carol", "viewer", "hr")
    ok = tool.invoke({"query": "年假"})
    assert "年假五天" in ok and KB_TOOL_DENIED not in ok

    # 沙箱模式：守卫在主进程拦截，不发起 /run_tool 请求
    calls: list = []
    monkeypatch.setattr(config, "CUSTOM_TOOLS_EXEC", "sandbox")
    monkeypatch.setattr(config, "MOCK_LLM", False)
    monkeypatch.setattr(custom_tools, "_sandbox_up", lambda: True)
    monkeypatch.setattr(custom_tools, "_sandbox_run_tool",
                        lambda *a, **k: calls.append((a, k)) or "SANDBOX_RESULT")
    sb_tool = custom_tools.build_tool(
        TOOL_SRC["hr"], pack="kb-demo", env={}, allowed_roles=None,
        allowed_departments=None, knowledge_bases=["hr"])
    assert sb_tool is not None
    _as("bob", "user", "hr")
    out = sb_tool.invoke({"query": "年假"})
    assert out == KB_TOOL_DENIED and calls == []
    _as("carol", "viewer", "hr")
    assert sb_tool.invoke({"query": "年假"}) == "SANDBOX_RESULT"
    assert len(calls) == 1


def test_ac01b_preview_removed_denied():
    _index_kb("hr", {"考勤制度.md": DOC_HR})
    _add_member("hr", "bob", "viewer", "removed")
    with pytest.raises(kb_admin.KbAdminError) as ei:
        kb_admin.search_preview("hr", "年假", actor_username="bob",
                                actor_role="admin", actor_department="")
    assert "不存在或无权访问" in str(ei.value)


# ---------------------------------------------------------------- AC2 非成员拒绝

def test_ac02_pack_tool_nonmember_denied(monkeypatch):
    _index_kb("hr", {"考勤制度.md": DOC_HR})
    tools = _kb_pack("kb-demo", "hr", monkeypatch)
    _add_member("hr", "carol", "viewer", "active")
    tool = tools[TOOL_NAMES["hr"]]

    # 非成员，即使是 admin（成员管理库成员状态权威）
    _as("dave", "admin", "hr")
    assert tool.invoke({"query": "年假"}) == KB_TOOL_DENIED
    assert "年假五天" not in tool.invoke({"query": "年假"})

    # 未登录 / 匿名（认证开启）
    _as("", "user", "")
    assert tool.invoke({"query": "年假"}) == KB_TOOL_DENIED


def test_ac02b_preview_nonmember_denied_removed_admin_denied(client_factory):
    _index_kb("hr", {"考勤制度.md": DOC_HR})
    _write_pack("kb-demo", "knowledge_bases: [hr]\n")
    _add_member("hr", "carol", "viewer", "active")
    _add_member("hr", "root8", "viewer", "removed")
    # 普通非成员用户：管理端点守卫 403（不给任何召回数据）
    user = _client_with(client_factory, "dave", "user")
    r = user.get("/api/admin/kb/hr/search", params={"q": "年假"})
    assert r.status_code == 403
    # removed 成员即使是全局 admin 也 fail-closed 拒绝（404 统一文案）
    removed_admin = _client_with(client_factory, "root8", "admin")
    r = removed_admin.get("/api/admin/kb/hr/search", params={"q": "年假"})
    assert r.status_code == 404
    assert r.json() == {"error": "知识库不存在或无权访问"}
    # 全局 admin 非成员对已被包声明的库保留 18.2 既有预览全局视图（与 /api/kb/source
    # 的 kb_allowed 口径一致，test_kb_sharing_v086::test_ac15 约束）
    admin = _client_with(client_factory, "root9", "admin")
    r = admin.get("/api/admin/kb/hr/search", params={"q": "年假"})
    assert r.status_code == 200
    assert "年假五天" in r.text


# ---------------------------------------------------------------- AC3 active 放行

def test_ac03_active_members_allowed_all_roles(monkeypatch):
    _index_kb("hr", {"考勤制度.md": DOC_HR})
    tools = _kb_pack("kb-demo", "hr", monkeypatch)
    tool = tools[TOOL_NAMES["hr"]]
    for username, role in (("olga", "owner"), ("eddie", "editor"),
                           ("vera", "viewer")):
        _add_member("hr", username, role, "active")
        # 部门不符也不影响 active 成员（成员状态权威）
        _as(username, "user", "finance")
        out = tool.invoke({"query": "年假"})
        assert "年假五天" in out, (username, out)
        assert KB_TOOL_DENIED not in out


def test_ac03b_preview_active_member_allowed(client_factory):
    _index_kb("hr", {"考勤制度.md": DOC_HR})
    _write_pack("kb-demo", "knowledge_bases: [hr]\n")
    _add_member("hr", "root8", "viewer", "active")
    admin = _client_with(client_factory, "root8", "admin")
    r = admin.get("/api/admin/kb/hr/search", params={"q": "年假"})
    assert r.status_code == 200, r.text
    assert r.json()["fused"]
    assert any("年假五天" in f["snippet"] for f in r.json()["fused"])


# ---------------------------------------------------------------- AC4 未启用成员管理兼容

def test_ac04_unmanaged_pack_rbac_unchanged(monkeypatch):
    _index_kb("hr", {"考勤制度.md": DOC_HR})
    monkeypatch.setenv("KB_HR_DIR", str(config.KB_HOME / "hr"))
    _write_pack("kb-demo",
                "knowledge_bases: [hr]\nallowed_departments: [hr]\n",
                tools={TOOL_SRC["hr"].name: TOOL_SRC["hr"]})
    tool = {t.name: t for t in packs.load_pack_tools()}[TOOL_NAMES["hr"]]

    _as("frank", "user", "finance")
    out = tool.invoke({"query": "年假"})
    assert "部门" in out and "hr" in out and "年假五天" not in out

    _as("alice", "user", "hr")
    out = tool.invoke({"query": "年假"})
    assert "年假五天" in out

    _as("root1", "admin", "finance")
    assert "年假五天" in tool.invoke({"query": "年假"})

    monkeypatch.setattr(auth_identity, "enabled", lambda: False)
    usage.current_identity.set(None)
    usage.current_user.set("anonymous")
    assert "年假五天" in tool.invoke({"query": "年假"})

    # 无 RBAC 的 common 包未启用成员管理 → 放行
    _index_kb("common", {"安全.md": DOC_COMMON})
    monkeypatch.setenv("KB_COMMON_DIR", str(config.KB_HOME / "common"))
    _write_pack("core-knowledge", "knowledge_bases: [common]\n",
                tools={TOOL_SRC["common"].name: TOOL_SRC["common"]})
    ctool = {t.name: t for t in packs.load_pack_tools()}[TOOL_NAMES["common"]]
    usage.current_identity.set(None)
    _as("anyone", "user", "")
    assert "离岗设备" in ctool.invoke({"query": "离岗设备"})


def test_ac04b_unmanaged_preview_legacy(client_factory):
    _index_kb("hr", {"考勤制度.md": DOC_HR})
    # 未声明、无成员行的库：admin 预览 200（既有行为）
    admin = _client_with(client_factory, "root7", "admin")
    r = admin.get("/api/admin/kb/hr/search", params={"q": "年假"})
    assert r.status_code == 200, r.text
    assert r.json()["fused"]

    # 直调不传 actor：即使 managed 库也保持兼容（评测/容量脚本）
    _add_member("hr", "bob", "viewer", "removed")
    data = kb_admin.search_preview("hr", "年假", embed_fn=None)
    assert data["fused"]


# ---------------------------------------------------------------- AC5 跨用户/跨库隔离

def test_ac05_cross_user_cross_kb_isolation(monkeypatch):
    _index_kb("hr", {"考勤制度.md": DOC_HR})
    _index_kb("finance", {"报销制度.md": DOC_FIN})
    monkeypatch.setenv("KB_HR_DIR", str(config.KB_HOME / "hr"))
    monkeypatch.setenv("KB_FINANCE_DIR", str(config.KB_HOME / "finance"))
    _write_pack("kb-demo", "knowledge_bases: [hr]\n",
                tools={TOOL_SRC["hr"].name: TOOL_SRC["hr"]})
    _write_pack("kb-finance-demo", "knowledge_bases: [finance]\n",
                tools={TOOL_SRC["finance"].name: TOOL_SRC["finance"]})
    tools = {t.name: t for t in packs.load_pack_tools()}
    hr_tool = tools[TOOL_NAMES["hr"]]
    fin_tool = tools[TOOL_NAMES["finance"]]
    _add_member("hr", "alice", "viewer", "active")
    _add_member("hr", "bob", "viewer", "removed")
    _add_member("finance", "carol", "viewer", "active")

    for _round in range(2):
        _as("alice", "user", "hr")
        out = hr_tool.invoke({"query": "年假"})
        assert "年假五天" in out and "差旅报销" not in out

        _as("bob", "user", "hr")
        out = hr_tool.invoke({"query": "年假"})
        assert out == KB_TOOL_DENIED and "年假五天" not in out

        _as("carol", "user", "finance")
        out = fin_tool.invoke({"query": "差旅报销"})
        assert "差旅报销" in out and "年假五天" not in out
        # carol 对 hr 无成员行 → 拒绝
        assert hr_tool.invoke({"query": "年假"}) == KB_TOOL_DENIED
        # 同一已加载的 finance 工具在 bob 身份下：非成员 → 拒绝
        _as("bob", "user", "hr")
        assert fin_tool.invoke({"query": "差旅报销"}) == KB_TOOL_DENIED


# ---------------------------------------------------------------- AC6 守卫覆盖与文案

def test_ac06_guard_covers_all_kb_packs(monkeypatch):
    # common 包无 allowed_roles/allowed_departments，也必须被守卫包装
    _index_kb("common", {"安全.md": DOC_COMMON})
    tools = _kb_pack("core-knowledge", "common", monkeypatch)
    tool = tools[TOOL_NAMES["common"]]
    _add_member("common", "carl", "viewer", "removed")
    _add_member("common", "anna", "viewer", "active")
    _as("carl", "user", "")
    assert tool.invoke({"query": "离岗设备"}) == KB_TOOL_DENIED
    _as("anna", "user", "")
    assert "离岗设备" in tool.invoke({"query": "离岗设备"})


def test_ac06b_message_and_selfcontained():
    assert KB_TOOL_DENIED == kb_access.KB_TOOL_DENIED
    assert "hr" not in KB_TOOL_DENIED and "/" not in KB_TOOL_DENIED
    for src in TOOL_SRC.values():
        tree = ast.parse(src.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert all(not a.name.startswith("server")
                           for a in node.names), src
            if isinstance(node, ast.ImportFrom):
                assert not (node.module or "").startswith("server"), src


# ---------------------------------------------------------------- AC7 异常 fail-closed

def test_ac07_member_query_error_fail_closed(client_factory, monkeypatch):
    _index_kb("hr", {"考勤制度.md": DOC_HR})
    tools = _kb_pack("kb-demo", "hr", monkeypatch)
    tool = tools[TOOL_NAMES["hr"]]
    _add_member("hr", "carol", "viewer", "active")

    def boom(*a, **k):
        raise RuntimeError("state db locked")

    monkeypatch.setattr(kb_members, "has_members", boom)
    monkeypatch.setattr(kb_members, "membership_state", boom)
    assert kb_access.kb_recall_allowed("hr", "user", "hr", username="carol") is False
    _as("carol", "viewer", "hr")
    assert tool.invoke({"query": "年假"}) == KB_TOOL_DENIED
    # 预览：库目录存在性检查通过后成员校验异常同样拒绝
    admin = _client_with(client_factory, "root6", "admin")
    r = admin.get("/api/admin/kb/hr/search", params={"q": "年假"})
    assert r.status_code == 404
    assert r.json() == {"error": "知识库不存在或无权访问"}


# ---------------------------------------------------------------- AC8 多库包 ALL 语义

def test_ac08_multi_kb_pack_all_semantics(monkeypatch):
    _index_kb("hr", {"考勤制度.md": DOC_HR})
    _index_kb("finance", {"报销制度.md": DOC_FIN})
    monkeypatch.setenv("KB_HR_DIR", str(config.KB_HOME / "hr"))
    monkeypatch.setenv("KB_FINANCE_DIR", str(config.KB_HOME / "finance"))
    _write_pack("multi-kb", "knowledge_bases: [hr, finance]\n",
                tools={TOOL_SRC["hr"].name: TOOL_SRC["hr"]})
    tool = {t.name: t for t in packs.load_pack_tools()}[TOOL_NAMES["hr"]]
    _add_member("hr", "mia", "viewer", "active")
    _add_member("finance", "mia", "viewer", "removed")
    _add_member("finance", "noa", "viewer", "active")
    _add_member("hr", "noa", "viewer", "active")

    _as("mia", "user", "hr")
    assert tool.invoke({"query": "年假"}) == KB_TOOL_DENIED  # finance 拒绝 → 整体拒绝
    _as("noa", "user", "hr")
    assert "年假五天" in tool.invoke({"query": "年假"})


# ---------------------------------------------------------------- AC9 诊断明细

def test_ac09_access_report_member_section():
    _index_kb("hr", {"考勤制度.md": DOC_HR})
    _index_kb("fin", {"报销制度.md": DOC_FIN})
    _write_pack("kb-demo", "knowledge_bases: [hr]\n")
    _write_pack("kb-fin", "knowledge_bases: [fin]\n")
    _add_member("hr", "bob", "viewer", "removed")
    _add_member("hr", "amy", "editor", "active")

    report = kb_admin._access_report("hr", "admin", "", username="bob")
    assert report["member"] == {"managed": True, "state": "removed",
                                "role": "viewer"}
    report = kb_admin._access_report("hr", "user", "", username="amy")
    assert report["member"] == {"managed": True, "state": "active",
                                "role": "editor"}
    # 无成员行（未启用成员管理）
    report = kb_admin._access_report("fin", "user", "", username="zed")
    assert report["member"]["managed"] is False
    assert report["member"]["state"] is None
    # 开放模式返回结构逐字段不变
    assert kb_admin._access_report("hr", None, None) == {
        "mode": "open", "allowed": True, "packs": [],
        "reason": "开放模式（AUTH_ENABLED=false）：不做身份判定"}
    # 不传 username 时无 member 键
    assert "member" not in kb_admin._access_report("hr", "admin", "")


# ---------------------------------------------------------------- AC10 文档口径

def test_ac10_docs_synced():
    guide = (ROOT / "docs/KB_GUIDE.md").read_text(encoding="utf-8")
    assert "kb_recall_allowed" in guide
    assert "包内自包含检索工具不接入" not in guide
    plan = (ROOT / "docs/PLAN.md").read_text(encoding="utf-8")
    line = next(ln for ln in plan.splitlines() if ln.startswith("| 19.2 |"))
    assert "✅" in line and "19.2-kb-authz-unification.md" in line
    handoff = (ROOT / "docs/HANDOFF.md").read_text(encoding="utf-8")
    assert "只提交 local/domain-packs" in handoff
    assert "v0.90" in handoff
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "v0.90" in readme
