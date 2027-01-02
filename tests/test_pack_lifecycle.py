"""包生命周期补全（v0.36.0，spec pack-lifecycle）：失败重试、控制台安装/
签名/删除三个管理端点。

二次挂起留痕的行为断言在 tests/test_approval_worker.py 里（与既有 resume
用例同组），这里只覆盖新增的 requeue 与端点语义。
"""
import asyncio
import zipfile
from pathlib import Path

import pytest

from server import agent, approval, audit, auth, pack_market, packs
from server.agent import runtime as agent_runtime
from server.packs import scaffold as packs_scaffold
from server.packs import registry as packs_registry


def _create(session_id="", tool="delete_workspace_file", owner="alice"):
    """在指定会话/用户上下文里创建审批（session_id、user_id 写进记录）。"""
    from server import usage
    tok_s = usage.current_session.set(session_id)
    tok_u = usage.current_user.set(owner)
    try:
        return approval.create_approval(tool, {"path": "x.md"})
    finally:
        usage.current_user.reset(tok_u)
        usage.current_session.reset(tok_s)


def _approve(aid):
    assert approval.resolve(aid, True, "boss", "approver") == "ok"


def _rec(aid):
    return [r for r in approval.list_recent(limit=50) if r["aid"] == aid][0]


def _mark_failed(aid):
    """把一条已批准记录推进到「后台执行失败」。"""
    assert approval.claim_for_resume(aid) is True
    approval.mark_resume_failed(aid, "测试")
    assert _rec(aid)["resume_state"] == "failed"


@pytest.fixture
def admin_client(client_factory):
    key = auth.add_user("root", role="admin")
    assert key
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {key}"})
    return c


def _client(client_factory, username, role):
    key = auth.add_user(username, role=role)
    assert key
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {key}"})
    return c


# ------------------------------------------------------------ requeue_failed

def test_requeue_failed_resets_state_and_claim_time():
    aid = _create("s-req")
    _approve(aid)
    _mark_failed(aid)
    rec = _rec(aid)
    assert rec["resume_state"] == "failed"
    assert approval.requeue_failed(aid) is True
    rec = _rec(aid)
    assert rec["resume_state"] is None
    # resumed_at 必须一并清空，否则下一次认领会被悬挂收尾立刻判失败
    row = approval._query_one(
        "SELECT resumed_at FROM approvals WHERE aid = ?", (aid,))
    assert row["resumed_at"] is None
    assert approval.claim_for_resume(aid) is True


def test_requeue_failed_rejects_other_states():
    pending = _create("s-req-p")
    assert approval.requeue_failed(pending) is False

    rejected = _create("s-req-r")
    assert approval.resolve(rejected, False, "boss", "approver") == "ok"
    assert approval.requeue_failed(rejected) is False

    resuming = _create("s-req-g")
    _approve(resuming)
    assert approval.claim_for_resume(resuming) is True
    assert approval.requeue_failed(resuming) is False

    done = _create("s-req-d")
    _approve(done)
    assert approval.claim_for_resume(done) is True
    approval.mark_resume_done(done)
    assert _rec(done)["resume_state"] == "done"
    assert approval.requeue_failed(done) is False


# ---------------------------------------------------------------- retry 端点

def test_retry_endpoint_forbidden_for_user(client_factory):
    aid = _create("s-retry-u")
    _approve(aid)
    _mark_failed(aid)
    c = _client(client_factory, "alice", "user")
    assert c.post(f"/api/approvals/{aid}/retry").status_code == 403
    assert _rec(aid)["resume_state"] == "failed"


def test_retry_endpoint_not_retryable(client_factory):
    c = _client(client_factory, "dana", "approver")
    pending = _create("s-retry-p")
    r = c.post(f"/api/approvals/{pending}/retry")
    assert r.status_code == 404
    assert r.json()["error"] == "not_retryable"


def test_retry_endpoint_requeues_and_audits(admin_client, monkeypatch):
    aid = _create("s-retry-ok")
    _approve(aid)
    _mark_failed(aid)
    woke = []
    from server import approval_worker
    monkeypatch.setattr(approval_worker, "wake", lambda: woke.append(1))
    r = admin_client.post(f"/api/approvals/{aid}/retry")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert _rec(aid)["resume_state"] is None
    assert woke, "重试后应唤醒 worker"
    rows = audit.query(action="审批执行重试", limit=50)
    assert any(x["target"] == aid for x in rows)


# -------------------------------------------------------------- install 端点

def test_install_endpoint_forbidden_for_non_admin(client_factory):
    c = _client(client_factory, "alice", "user")
    r = c.post("/api/admin/pack-market/install",
               json={"name": "kb-demo", "version": "1.0.0"})
    assert r.status_code == 403


def test_install_endpoint_reports_failure(admin_client, monkeypatch):
    monkeypatch.setattr(pack_market, "execute_install_sync",
                        lambda name, version="": f"索引中未找到 {name}")
    r = admin_client.post("/api/admin/pack-market/install",
                          json={"name": "ghost", "version": ""})
    assert r.status_code == 400
    body = r.json()
    assert body["ok"] is False and "未找到" in body["message"]


def test_install_endpoint_success_reloads_and_audits(admin_client, monkeypatch):
    seen = {}

    def _fake_install(name, version=""):
        seen["args"] = (name, version)
        return f"安装成功 {name}@{version or '1.0.0'}，下一轮对话生效。"

    reloaded = []
    monkeypatch.setattr(pack_market, "execute_install_sync", _fake_install)
    monkeypatch.setattr(agent_runtime, "maybe_reload_custom_tools",
                        lambda: reloaded.append(1))
    r = admin_client.post("/api/admin/pack-market/install",
                          json={"name": "kb-demo", "version": "1.0.0"})
    assert r.status_code == 200 and r.json()["ok"] is True
    assert seen["args"] == ("kb-demo", "1.0.0")
    assert reloaded, "安装成功后必须热重载图"
    rows = audit.query(action="包市场安装", limit=50)
    assert any(x["target"] == "kb-demo@1.0.0" for x in rows)


# ----------------------------------------------------------------- sign 端点

def test_sign_endpoint_failure_returns_400(admin_client, monkeypatch):
    monkeypatch.setattr(packs_scaffold, "sign_pack",
                        lambda name: "签名失败：PACK_SIGNING_KEY 不可用")
    r = admin_client.post("/api/admin/packs/demo/sign")
    assert r.status_code == 400
    assert r.json()["ok"] is False


def test_sign_endpoint_missing_pack_returns_404(admin_client, monkeypatch):
    monkeypatch.setattr(packs_scaffold, "sign_pack",
                        lambda name: f"领域包「{name}」不存在或缺少 pack.yaml")
    assert admin_client.post("/api/admin/packs/ghost/sign").status_code == 404


def test_sign_endpoint_success_audits(admin_client, monkeypatch):
    monkeypatch.setattr(packs_scaffold, "sign_pack",
                        lambda name: f"领域包「{name}」已签名：abcdef…")
    r = admin_client.post("/api/admin/packs/demo/sign")
    assert r.status_code == 200 and r.json()["ok"] is True
    rows = audit.query(action="包签名", limit=50)
    assert any(x["target"] == "demo" for x in rows)


# --------------------------------------------------------------- delete 端点

def test_delete_endpoint_refuses_platform_pack(admin_client, monkeypatch):
    monkeypatch.setattr(packs_registry, "list_packs",
                        lambda: [{"name": "core-knowledge", "platform": True}])
    called = []
    monkeypatch.setattr(packs_scaffold, "delete_pack",
                        lambda name: called.append(name) or "领域包「x」已删除")
    r = admin_client.post("/api/admin/packs/core-knowledge/delete")
    assert r.status_code == 400
    assert "平台包" in r.json()["message"]
    assert not called, "平台包不得进入删除实现"


def test_delete_endpoint_missing_pack_returns_404(admin_client, monkeypatch):
    monkeypatch.setattr(packs_registry, "list_packs", lambda: [])
    monkeypatch.setattr(packs_scaffold, "delete_pack",
                        lambda name: f"领域包「{name}」不存在")
    assert admin_client.post("/api/admin/packs/ghost/delete").status_code == 404


def test_delete_endpoint_failure_returns_400(admin_client, monkeypatch):
    monkeypatch.setattr(packs_registry, "list_packs", lambda: [])
    monkeypatch.setattr(packs_scaffold, "delete_pack", lambda name: "删除失败：非法包名")
    assert admin_client.post("/api/admin/packs/Bad/delete").status_code == 400


def test_delete_endpoint_success_reloads_and_audits(admin_client, monkeypatch):
    monkeypatch.setattr(packs_registry, "list_packs", lambda: [])
    monkeypatch.setattr(packs_scaffold, "delete_pack",
                        lambda name: f"领域包「{name}」已删除：packs/{name}")
    reloaded = []
    monkeypatch.setattr(agent_runtime, "maybe_reload_custom_tools",
                        lambda: reloaded.append(1))
    r = admin_client.post("/api/admin/packs/demo/delete")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert reloaded
    rows = audit.query(action="删除包", limit=50)
    assert any(x["target"] == "demo" for x in rows)


# --------------------------------------------------- 发布工具打包内容（回归）

def test_publish_skips_cache_and_version_control_residue(tmp_path):
    """v0.36.0 回归：发布工具曾把 tools/__pycache__/*.pyc 打进 zip，
    安装侧按扩展名白名单拒绝（fail-closed），导致发布产物装不进去。
    打包侧必须与安装侧同口径：跳过缓存目录与 .pyc/.pyo。"""
    from tools import pack_market_publish

    pack_dir = tmp_path / "demo"
    (pack_dir / "tools" / "__pycache__").mkdir(parents=True)
    (pack_dir / ".git").mkdir()
    (pack_dir / "pack.yaml").write_text("name: demo\nversion: 1.0.0\n",
                                        encoding="utf-8")
    (pack_dir / "tools" / "run.py").write_text("x = 1\n", encoding="utf-8")
    (pack_dir / "tools" / "__pycache__" / "run.cpython-312.pyc").write_bytes(b"\x00")
    (pack_dir / ".git" / "HEAD").write_text("ref\n", encoding="utf-8")
    (pack_dir / ".DS_Store").write_bytes(b"\x00")

    files, rejected = pack_market_publish._collect_files(pack_dir)
    names = sorted(str(f.relative_to(pack_dir)).replace("\\", "/") for f in files)
    assert names == ["pack.yaml", "tools/run.py"]
    assert rejected == []


def test_publish_rejects_unknown_extension(tmp_path):
    """非白名单扩展名必须发布前拒绝，而不是产出装不进去的 zip。"""
    from tools import pack_market_publish

    pack_dir = tmp_path / "demo"
    pack_dir.mkdir()
    (pack_dir / "pack.yaml").write_text("name: demo\nversion: 1.0.0\n",
                                        encoding="utf-8")
    (pack_dir / "blob.bin").write_bytes(b"\x00")

    files, rejected = pack_market_publish._collect_files(pack_dir)
    assert [str(f.relative_to(pack_dir)) for f in files] == ["pack.yaml"]
    assert rejected == ["blob.bin"]


def test_published_zip_contains_no_cache_entries(tmp_path, monkeypatch):
    """端到端：真正打一次 zip，确认条目里没有缓存/隐藏文件。"""
    from tools import pack_market_publish
    from server import config

    pack_dir = tmp_path / "packs" / "demo"
    (pack_dir / "tools" / "__pycache__").mkdir(parents=True)
    (pack_dir / "pack.yaml").write_text("name: demo\nversion: 1.0.0\n",
                                        encoding="utf-8")
    (pack_dir / "tools" / "run.py").write_text("x = 1\n", encoding="utf-8")
    (pack_dir / "tools" / "__pycache__" / "run.cpython-312.pyc").write_bytes(b"\x00")
    idx = tmp_path / "market"
    monkeypatch.setattr(config, "PACKS_DIR", tmp_path / "packs")
    monkeypatch.setattr(config, "PACK_MARKET_INDEX_DIR", str(idx))
    monkeypatch.setattr(pack_market_publish.packsign, "is_enforced", lambda: False)
    monkeypatch.setattr(__import__("sys"), "argv", ["publish", "demo"])

    assert pack_market_publish.main() == 0
    names = zipfile.ZipFile(idx / "demo-1.0.0.zip").namelist()
    assert "demo/pack.yaml" in names and "demo/tools/run.py" in names
    assert not any("__pycache__" in n or n.endswith(".pyc") for n in names)
