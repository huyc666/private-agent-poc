"""v0.64 文件资产共享化验收（spec: docs/specs/shared-file-assets-v0.64.md）。

覆盖 S1-S9：环境变量根目录、跨节点可见性、编排附件、ACL、原子写、
存储不可用语义、KB root、启动迁移门控、一次性迁移工具。
"""
import concurrent.futures
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from server import auth, config, usage

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _hdr(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def _run_python(code: str, env: dict | None = None) -> subprocess.CompletedProcess:
    full_env = os.environ.copy()
    full_env["PYTHONPATH"] = str(PROJECT_ROOT)
    if env:
        full_env.update(env)
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=PROJECT_ROOT, env=full_env, text=True,
        capture_output=True, timeout=60)


def _json_tail(stdout: str) -> dict:
    return json.loads(stdout.strip().splitlines()[-1])


# ---------------------------------------------------------------- S1

def test_s1_roots_from_env_and_defaults(tmp_path):
    share = tmp_path / "share"
    env = {
        "UPLOADS_DIR": str(share / "uploads"),
        "OUTPUTS_DIR": str(share / "outputs"),
        "KB_HOME": str(share / "kb"),
    }
    code = (
        "import json\n"
        "from server import config\n"
        "print(json.dumps({\n"
        "  'uploads': str(config.UPLOADS_DIR),\n"
        "  'outputs': str(config.OUTPUTS_DIR),\n"
        "  'kb': str(config.KB_HOME),\n"
        "}, ensure_ascii=False))\n")
    ok = _run_python(code, env)
    assert ok.returncode == 0, ok.stderr
    body = _json_tail(ok.stdout)
    assert Path(body["uploads"]) == (share / "uploads").resolve()
    assert Path(body["outputs"]) == (share / "outputs").resolve()
    assert Path(body["kb"]) == (share / "kb").resolve()

    default_env = os.environ.copy()
    default_env.pop("UPLOADS_DIR", None)
    default_env.pop("OUTPUTS_DIR", None)
    default_env.pop("KB_HOME", None)
    default_env["PYTHONPATH"] = str(PROJECT_ROOT)
    defaults = subprocess.run(
        [sys.executable, "-c", code], cwd=PROJECT_ROOT, env=default_env,
        text=True, capture_output=True, timeout=60)
    assert defaults.returncode == 0, defaults.stderr
    body = _json_tail(defaults.stdout)
    assert Path(body["uploads"]) == Path(
        default_env.get("TOOL_WORKSPACE", str(PROJECT_ROOT))) / "uploads"
    assert Path(body["outputs"]) == Path(
        default_env.get("TOOL_WORKSPACE", str(PROJECT_ROOT))) / "outputs"
    assert Path(body["kb"]) == PROJECT_ROOT / "kb"


# ---------------------------------------------------------------- S2

def test_s2_upload_visible_from_second_client(
        tmp_path, monkeypatch, client_factory, make_user):
    from server import tools_builtin

    share = tmp_path / "share"
    uploads = share / "uploads"
    outputs = share / "outputs"
    uploads.mkdir(parents=True)
    outputs.mkdir(parents=True)
    monkeypatch.setattr(config, "UPLOADS_DIR", uploads)
    monkeypatch.setattr(config, "OUTPUTS_DIR", outputs)

    key = make_user("node-user")
    headers = _hdr(key)
    scope = config.user_scope("node-user")
    with client_factory() as node_a:
        r = node_a.post("/api/uploads", params={"name": "shared.txt"},
                        content="跨节点共享内容".encode("utf-8"), headers=headers)
        assert r.status_code == 200, r.text

    with client_factory() as node_b:
        listed = node_b.get("/api/uploads", headers=headers)
        assert listed.status_code == 200
        names = [x["name"] for x in listed.json()["uploads"]]
        assert f"{scope}/shared.txt" in names

        usage.current_user.set("node-user")
        text = tools_builtin.read_text_file(f"uploads/{scope}/shared.txt")
        assert "跨节点共享内容" in text

        (outputs / scope).mkdir(parents=True, exist_ok=True)
        (outputs / scope / "result.txt").write_text("节点产出", encoding="utf-8")
        download = node_b.get(f"/api/files/{scope}/result.txt", headers=headers)
        assert download.status_code == 200
        assert download.text == "节点产出"


# ---------------------------------------------------------------- S3

def test_s3_workflow_attachment_reads_shared_root(tmp_path, monkeypatch):
    from server import orchestration as orch

    uploads = tmp_path / "share" / "uploads"
    (uploads / "domain-a").mkdir(parents=True)
    (uploads / "domain-a" / "doc.txt").write_text("流程附件正文", encoding="utf-8")
    monkeypatch.setattr(config, "UPLOADS_DIR", uploads)

    item = orch._read_upload_attachment("uploads/domain-a/doc.txt", "domain-a")
    assert item is not None
    assert item["text"] == "流程附件正文"
    assert item["path"] == "uploads/domain-a/doc.txt"

    identity = usage.Identity(
        username="alice", role="user", department="", auth_source="bearer")
    monkeypatch.setattr(config, "user_scope", lambda name: "domain-a")
    resolved, logical, error = orch._resolve_doc_path(
        "uploads/domain-a/doc.txt", identity)
    assert error == ""
    assert logical == "uploads/domain-a/doc.txt"
    assert resolved == (uploads / "domain-a" / "doc.txt").resolve()


# ---------------------------------------------------------------- S4

def test_s4_cross_scope_denied_on_shared_root(
        tmp_path, monkeypatch, client_factory, make_user):
    from server import tools_builtin

    uploads = tmp_path / "share" / "uploads"
    outputs = tmp_path / "share" / "outputs"
    uploads.mkdir(parents=True)
    outputs.mkdir(parents=True)
    monkeypatch.setattr(config, "UPLOADS_DIR", uploads)
    monkeypatch.setattr(config, "OUTPUTS_DIR", outputs)

    alice_key = make_user("alice")
    bob_key = make_user("bob")
    admin_key = make_user("root", role="admin")
    alice_scope = config.user_scope("alice")
    bob_scope = config.user_scope("bob")
    (uploads / alice_scope).mkdir()
    (uploads / bob_scope).mkdir()
    (uploads / alice_scope / "a.txt").write_text("alice", encoding="utf-8")
    (uploads / bob_scope / "b.txt").write_text("bob-secret", encoding="utf-8")

    with client_factory() as api:
        r = api.get("/api/uploads", headers=_hdr(alice_key))
        assert r.status_code == 200
        names = [x["name"] for x in r.json()["uploads"]]
        assert f"{alice_scope}/a.txt" in names
        assert f"{bob_scope}/b.txt" not in names

        denied = api.delete(f"/api/uploads/{bob_scope}/b.txt",
                            headers=_hdr(alice_key))
        assert denied.status_code == 404
        assert (uploads / bob_scope / "b.txt").is_file()

        admin = api.get("/api/uploads", headers=_hdr(admin_key))
        assert admin.status_code == 200
        admin_names = [x["name"] for x in admin.json()["uploads"]]
        assert {f"{alice_scope}/a.txt", f"{bob_scope}/b.txt"} <= set(admin_names)

    usage.current_user.set("alice")
    text = tools_builtin.read_text_file(f"uploads/{bob_scope}/b.txt")
    assert "拒绝访问" in text
    assert "bob-secret" not in text


# ---------------------------------------------------------------- S5

def test_s5_atomic_replace_keeps_old_on_failure(tmp_path, monkeypatch):
    from server import file_assets

    target = tmp_path / "asset.txt"
    target.write_text("old-complete", encoding="utf-8")

    def _boom(src, dst):
        raise OSError(f"replace failed at {tmp_path}")

    monkeypatch.setattr(file_assets.os, "replace", _boom)
    with pytest.raises(file_assets.AssetStorageError) as exc:
        file_assets.atomic_write_text(target, "new")
    assert target.read_text(encoding="utf-8") == "old-complete"
    assert str(tmp_path) not in str(exc.value)
    assert list(tmp_path.glob(".*.pap-tmp-*")) == []


def test_s5_concurrent_writes_are_complete(tmp_path):
    from server import file_assets

    target = tmp_path / "asset.txt"
    payloads = ["A" * 200_000, "B" * 200_000]
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
        futures = [
            ex.submit(file_assets.atomic_write_text, target, payload)
            for _ in range(10) for payload in payloads
        ]
        for future in futures:
            future.result()
    assert target.read_text(encoding="utf-8") in payloads


# ---------------------------------------------------------------- S6

def test_s6_storage_unavailable_returns_503(
        tmp_path, monkeypatch, client_factory, make_user):
    from server import tools_builtin

    share = tmp_path / "share"
    outputs = share / "outputs"
    kb_home = share / "kb"
    outputs.mkdir(parents=True)
    kb_home.mkdir()
    missing_uploads = share / "uploads"
    monkeypatch.setattr(config, "UPLOADS_DIR", missing_uploads)
    monkeypatch.setattr(config, "OUTPUTS_DIR", outputs)
    monkeypatch.setattr(config, "KB_HOME", kb_home)

    key = make_user("node-user")
    headers = _hdr(key)
    with client_factory() as api:
        ready = api.get("/api/readiness")
        assert ready.status_code == 503
        assert ready.json()["status"] == "not_ready"
        assert ready.json()["file_assets"] == "uploads"
        assert ready.json()["checks"]["file_assets"] == {
            "required": True, "status": "unavailable"}
        assert str(tmp_path) not in ready.text

        listed = api.get("/api/uploads", headers=headers)
        assert listed.status_code == 503
        assert listed.json() == {"error": "共享存储不可用"}
        assert str(tmp_path) not in listed.text

        download = api.get("/api/files/missing.txt", headers=headers)
        assert download.status_code == 503
        assert download.json() == {"error": "共享存储不可用"}

        health = api.get("/api/health", headers=headers)
        assert health.status_code == 200
        assert health.json()["status"] == "degraded"
        assert health.json()["file_assets"] == "uploads"

    usage.current_user.set("node-user")
    assert tools_builtin.list_uploaded_docs() == "共享存储不可用，请稍后重试"
    assert tools_builtin.read_text_file("uploads/x.txt") == \
        "共享存储不可用，请稍后重试"

    missing_uploads.mkdir()
    with client_factory() as api:
        ready = api.get("/api/readiness")
        assert ready.status_code == 200
        assert ready.json()["status"] == "ready"
        assert ready.json()["file_assets"] == "ok"
        assert ready.json()["checks"]["file_assets"] == {
            "required": True, "status": "ok"}


# ---------------------------------------------------------------- S7

def test_s7_kb_home_and_missing_index(
        tmp_path, monkeypatch, client_factory, make_user):
    from server import kb_access

    kb_home = tmp_path / "shared-kb"
    (kb_home / "demo").mkdir(parents=True)
    (kb_home / "demo" / "doc.md").write_text("知识库共享正文\n", encoding="utf-8")
    monkeypatch.setattr(config, "KB_HOME", kb_home)
    monkeypatch.setattr(kb_access, "_declared_kb_packs", lambda: [{
        "name": "demo-pack", "knowledge_bases": ["demo"],
        "allowed_roles": [], "allowed_departments": [],
    }])

    key = make_user("kb-admin", role="admin")
    headers = _hdr(key)
    with client_factory() as api:
        hit = api.get("/api/kb/source", params={
            "kb": "demo", "doc": "doc.md", "kind": "line", "a": 1, "b": 1,
        }, headers=headers)
        assert hit.status_code == 200
        assert "知识库共享正文" in hit.text

        missing = api.get("/api/kb/source", params={
            "kb": "demo", "doc": "missing.md",
        }, headers=headers)
        assert missing.status_code == 404

    unavailable = tmp_path / "no-kb"
    monkeypatch.setattr(config, "KB_HOME", unavailable)
    with client_factory() as api:
        down = api.get("/api/kb/source", params={
            "kb": "demo", "doc": "doc.md",
        }, headers=headers)
        assert down.status_code == 503
        assert down.json() == {"error": "共享存储不可用"}
        assert str(tmp_path) not in down.text


# ---------------------------------------------------------------- S8

def test_s8_startup_migration_skipped_for_external_root(
        tmp_path, monkeypatch):
    from server import main

    external = tmp_path / "external"
    external.mkdir()
    (external / "legacy.txt").write_text("external-old", encoding="utf-8")
    inside_outputs = config.TOOL_WORKSPACE / "outputs"
    inside_outputs.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(config, "UPLOADS_DIR", external)
    monkeypatch.setattr(config, "OUTPUTS_DIR", inside_outputs)

    main._migrate_legacy_file_dirs()
    assert (external / "legacy.txt").is_file()
    assert not (external / "shared" / "legacy.txt").exists()

    local = config.TOOL_WORKSPACE / "uploads"
    local.mkdir(parents=True, exist_ok=True)
    (local / "legacy.txt").write_text("local-old", encoding="utf-8")
    monkeypatch.setattr(config, "UPLOADS_DIR", local)
    main._migrate_legacy_file_dirs()
    assert (local / "shared" / "legacy.txt").is_file()
    assert not (local / "legacy.txt").exists()


# ---------------------------------------------------------------- S9

def _migrate_cmd(src, dst, *extra: str) -> list[str]:
    return [
        sys.executable, str(PROJECT_ROOT / "tools" / "migrate_file_assets.py"),
        "--source-uploads", str(src / "uploads"),
        "--source-outputs", str(src / "outputs"),
        "--source-kb", str(src / "kb"),
        "--target-uploads", str(dst / "uploads"),
        "--target-outputs", str(dst / "outputs"),
        "--target-kb", str(dst / "kb"),
        *extra,
    ]


def _seed_migration_source(src: Path) -> None:
    for rel, text in {
        "uploads/domain-a/a.txt": "upload-a",
        "outputs/domain-a/out.txt": "output-a",
        "kb/demo/doc.md": "kb-doc",
        "kb/demo/kb.db.tmp": "tmp-index",
        "kb/demo/kb.db.bak": "bak-index",
    }.items():
        p = src / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def test_s9_migrate_dry_run_and_conflict(tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    _seed_migration_source(src)

    dry = subprocess.run(_migrate_cmd(src, dst, "--dry-run"),
                         cwd=PROJECT_ROOT, text=True, capture_output=True,
                         timeout=60)
    assert dry.returncode == 0, dry.stderr
    assert not dst.exists()

    first = subprocess.run(_migrate_cmd(src, dst, "--verify", "sha256"),
                           cwd=PROJECT_ROOT, text=True, capture_output=True,
                           timeout=60)
    assert first.returncode == 0, first.stderr
    assert (dst / "uploads/domain-a/a.txt").read_text(encoding="utf-8") == "upload-a"
    assert (dst / "kb/demo/doc.md").read_text(encoding="utf-8") == "kb-doc"
    assert not (dst / "kb/demo/kb.db.tmp").exists()
    assert not (dst / "kb/demo/kb.db.bak").exists()

    (dst / "uploads/domain-a/a.txt").write_text("target-different", encoding="utf-8")
    conflict = subprocess.run(_migrate_cmd(src, dst, "--verify", "sha256"),
                              cwd=PROJECT_ROOT, text=True, capture_output=True,
                              timeout=60)
    assert conflict.returncode != 0
    assert "冲突" in (conflict.stdout + conflict.stderr)
    assert (dst / "uploads/domain-a/a.txt").read_text(
        encoding="utf-8") == "target-different"

    forced = subprocess.run(_migrate_cmd(src, dst, "--force", "--verify", "sha256"),
                            cwd=PROJECT_ROOT, text=True, capture_output=True,
                            timeout=60)
    assert forced.returncode == 0, forced.stderr
    assert (dst / "uploads/domain-a/a.txt").read_text(encoding="utf-8") == "upload-a"
