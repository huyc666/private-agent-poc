"""P19.5 离线模型交付与加载降级超时（v0.93）测试。"""
import ast
import importlib.util
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import types
import urllib.request
from pathlib import Path

import pytest

from server import config, kb_admin
from tools import build_kb
from tests.source_tree import main_worktree_files

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean_embed_env(monkeypatch):
    monkeypatch.setenv("KB_INDEX_BACKEND", "sqlite")
    monkeypatch.setenv("EMBED_BACKEND", "local")
    monkeypatch.setenv("EMBED_MODEL", "fake-local-model")
    monkeypatch.delenv("EMBED_CACHE_DIR", raising=False)
    monkeypatch.delenv("EMBED_LOCAL_FILES_ONLY", raising=False)
    monkeypatch.delenv("EMBED_LOAD_TIMEOUT", raising=False)
    monkeypatch.setattr(build_kb, "_ENGINE", None, raising=False)
    monkeypatch.setattr(build_kb, "_ENGINE_ERROR", None, raising=False)


def _fake_fastembed(monkeypatch, ctor, calls=None):
    mod = types.ModuleType("fastembed")

    def _ctor(*args, **kwargs):
        if calls is not None:
            calls.append((args, kwargs))
        return ctor(*args, **kwargs)

    mod.TextEmbedding = _ctor
    monkeypatch.setitem(sys.modules, "fastembed", mod)
    return mod


def _write_kb(kb_dir: Path, text: str = "# 请假\n\n年假五天，提前申请。"):
    kb_dir.mkdir(parents=True, exist_ok=True)
    (kb_dir / "制度.md").write_text(text, encoding="utf-8")


def test_ac1_local_only_default_and_missing_fast_fail(monkeypatch):
    import server.kb_embed as kb_embed
    calls = []

    def _missing(*args, **kwargs):
        raise ValueError("model not found in local cache")

    _fake_fastembed(monkeypatch, _missing, calls)
    start = time.monotonic()
    with pytest.raises(kb_embed.EmbedUnavailable) as exc:
        kb_embed.load_text_embedding("fake-local-model", None, timeout=5)
    assert time.monotonic() - start < 1.5
    assert "本地嵌入模型不可用" in str(exc.value)
    assert calls and calls[0][1].get("local_files_only") is True


def test_ac2_load_timeout_and_failure_cache(monkeypatch):
    import server.kb_embed as kb_embed
    gate = threading.Event()

    def _stuck(*args, **kwargs):
        gate.wait(5)
        return object()

    _fake_fastembed(monkeypatch, _stuck)
    start = time.monotonic()
    with pytest.raises(kb_embed.EmbedLoadTimeout) as exc:
        kb_embed.load_text_embedding("fake-local-model", None, timeout=0.2)
    elapsed = time.monotonic() - start
    assert elapsed < 1.5 and "超时" in str(exc.value)
    gate.set()

    monkeypatch.setenv("EMBED_LOAD_TIMEOUT", "0.2")
    monkeypatch.setattr(build_kb, "_ENGINE", None, raising=False)
    monkeypatch.setattr(build_kb, "_ENGINE_ERROR", None, raising=False)
    gate2 = threading.Event()

    def _stuck2(*args, **kwargs):
        gate2.wait(5)
        return object()

    _fake_fastembed(monkeypatch, _stuck2)
    t1 = time.monotonic()
    with pytest.raises(kb_embed.EmbedLoadTimeout):
        build_kb._get_engine()
    assert time.monotonic() - t1 < 1.5
    t2 = time.monotonic()
    with pytest.raises(kb_embed.EmbedLoadTimeout):
        build_kb._get_engine()
    assert time.monotonic() - t2 < 0.2, "失败应缓存，后续调用立即失败"
    gate2.set()


def test_ac3_env_parsing(monkeypatch):
    import server.kb_embed as kb_embed
    for raw, expected in (("", 10.0), ("abc", 10.0), ("0", 10.0),
                          ("-1", 10.0), ("3.5", 3.5)):
        monkeypatch.setenv("EMBED_LOAD_TIMEOUT", raw)
        assert kb_embed.embed_load_timeout() == expected
    monkeypatch.delenv("EMBED_LOCAL_FILES_ONLY", raising=False)
    assert kb_embed.embed_local_files_only() is True
    for raw in ("0", "false", "NO", "off"):
        monkeypatch.setenv("EMBED_LOCAL_FILES_ONLY", raw)
        assert kb_embed.embed_local_files_only() is False
    monkeypatch.setenv("EMBED_LOCAL_FILES_ONLY", "1")
    assert kb_embed.embed_local_files_only() is True


def test_ac4_build_kb_degrades_to_bm25_fast(tmp_path, capsys, monkeypatch):
    def _missing(*args, **kwargs):
        raise ValueError("model not found in local cache")

    _fake_fastembed(monkeypatch, _missing)
    kb = tmp_path / "kb"
    _write_kb(kb)
    start = time.monotonic()
    result = build_kb.build(kb)
    assert time.monotonic() - start < 3.0
    out = capsys.readouterr().out
    assert "WARNING" in out and "本地嵌入模型不可用" in out and "BM25" in out
    assert result["docs"] == 1
    import sqlite3
    conn = sqlite3.connect(kb / "kb.db")
    try:
        meta = dict(conn.execute("SELECT key, value FROM meta"))
    finally:
        conn.close()
    assert meta["has_vec"] == "0"


def test_ac5_search_preview_degrades_fast_with_warning(tmp_path, monkeypatch,
                                                        caplog):
    kb = tmp_path / "kb"
    _write_kb(kb)
    build_kb.build(kb, embed_fn=lambda texts: [[0.1, 0.2] for _ in texts])
    monkeypatch.setattr(config, "KB_HOME", tmp_path)

    def _missing(*args, **kwargs):
        raise ValueError("model not found in local cache")

    _fake_fastembed(monkeypatch, _missing)
    monkeypatch.setattr(build_kb, "_ENGINE", None, raising=False)
    monkeypatch.setattr(build_kb, "_ENGINE_ERROR", None, raising=False)
    start = time.monotonic()
    with caplog.at_level(logging.WARNING):
        data = kb_admin.search_preview("kb", "年假")
    assert time.monotonic() - start < 3.0
    assert data["bm25"] and data["has_vec"] is True
    assert "本地嵌入模型不可用" in (data.get("vec_error") or "")
    assert "本地嵌入模型不可用" in caplog.text


def test_ac6_pack_tools_use_shared_loader(monkeypatch, capsys):
    tools = [
        "packs/core-knowledge/tools/search_common_knowledge.py",
        "packs/kb-demo/tools/search_hr_knowledge.py",
        "packs/kb-finance-demo/tools/search_finance_knowledge.py",
    ]
    for rel in tools:
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert "import kb_embed" in text, rel
        assert "load_text_embedding" in text, rel

    def _missing(*args, **kwargs):
        raise ValueError("model not found in local cache")

    _fake_fastembed(monkeypatch, _missing)
    spec = importlib.util.spec_from_file_location(
        "pack_common_tool_195", ROOT / tools[0])
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "_ENGINE", None, raising=False)
    monkeypatch.setattr(mod, "_ENGINE_ERROR", None, raising=False)
    monkeypatch.setattr(mod, "_WARNED", False, raising=False)
    assert mod._embed_texts(["年假"]) is None
    err = capsys.readouterr().err
    assert "WARNING" in err and "本地嵌入模型不可用" in err and "BM25" in err


def test_ac7_offline_bundle_models_manifest_and_verify(tmp_path, monkeypatch):
    import tools.offline_bundle as bundle
    recorded = {}

    def _fake_preload(out, embed_model, rerank_model, hf_endpoint):
        recorded.update(embed=embed_model, rerank=rerank_model,
                        endpoint=hf_endpoint)
        cache = out / "models" / "fastembed-cache"
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "model.onnx").write_bytes(b"fake-weights")
        return {"cache_dir": "models/fastembed-cache",
                "embed": embed_model, "rerank": rerank_model or ""}

    monkeypatch.setattr(bundle, "_preload_models", _fake_preload, raising=False)
    out = tmp_path / "bundle"
    rc = bundle.main(["--out", str(out), "--skip-wheels", "--skip-images",
                      "--embed-model", "fake/embed", "--rerank-model",
                      "fake/rerank"])
    assert rc == 0
    manifest = json.loads((out / "MANIFEST.json").read_text(encoding="utf-8"))
    assert manifest["models"]["cache_dir"] == "models/fastembed-cache"
    assert manifest["models"]["embed"] == "fake/embed"
    assert recorded == {"embed": "fake/embed", "rerank": "fake/rerank",
                        "endpoint": "https://hf-mirror.com"}
    assert any(f["path"] == "models/fastembed-cache/model.onnx"
               for f in manifest["files"])
    install = (out / "install.sh").read_text(encoding="utf-8")
    assert "models/fastembed-cache" in install and "EMBED_CACHE_DIR" in install
    assert bundle.cmd_verify(str(out)) == 0

    model = out / "models" / "fastembed-cache" / "model.onnx"
    model.write_bytes(b"tampered")
    assert bundle.cmd_verify(str(out)) == 1
    model.unlink()
    assert bundle.cmd_verify(str(out)) == 1


def test_ac7_legacy_manifest_without_models_still_verifies(tmp_path):
    import tools.offline_bundle as bundle
    out = tmp_path / "legacy"
    out.mkdir()
    manifest = {"schema": 1, "project_version": "0.75",
                "images": [], "files": []}
    (out / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert bundle.cmd_verify(str(out)) == 0

    manifest["models"] = {"cache_dir": "models/fastembed-cache",
                          "embed": "m", "rerank": ""}
    (out / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert bundle.cmd_verify(str(out)) == 1


def test_ac8_sandbox_assets_and_allowlist():
    dockerfile = (ROOT / "sandbox/Dockerfile").read_text(encoding="utf-8")
    assert dockerfile.count("local_files_only=True") >= 2
    assert "WARNING: embedding model preload failed" in dockerfile
    assert "WARNING: rerank model preload skipped" in dockerfile
    compose = (ROOT / "docker/docker-compose.sandbox.yml").read_text(
        encoding="utf-8")
    assert "../server/kb_embed.py:/app/kb_embed.py:ro" in compose
    import_guard = (ROOT / "server/tool_import_guard.py").read_text(encoding="utf-8")
    assert '"kb_embed"' in import_guard
    sources = [p.relative_to(ROOT).as_posix()
               for p in main_worktree_files(ROOT, "kb_embed.py")]
    assert sources == ["server/kb_embed.py"]
    tree = ast.parse((ROOT / "server/kb_embed.py").read_text(encoding="utf-8"))
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            roots.add((node.module or "").split(".")[0])
    assert "server" not in roots and "tools" not in roots
    assert "fastembed" not in roots


def test_ac9_offline_index_search_no_network(tmp_path, monkeypatch):
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "model.bin").write_bytes(b"local-weights")
    calls = []

    class _Engine:
        def embed(self, texts, batch_size=32):
            for text in texts:
                h = sum(ord(ch) for ch in text)
                yield [((h % 7) + 1) / 10.0, ((h % 5) + 1) / 10.0,
                       ((h % 3) + 1) / 10.0, ((h % 11) + 1) / 10.0]

    def _ctor(model_name=None, cache_dir=None, local_files_only=None, **kw):
        calls.append({"model_name": model_name, "cache_dir": cache_dir,
                      "local_files_only": local_files_only})
        assert local_files_only is True
        assert cache_dir and (Path(cache_dir) / "model.bin").is_file()
        return _Engine()

    _fake_fastembed(monkeypatch, _ctor)
    monkeypatch.setenv("EMBED_CACHE_DIR", str(cache))
    monkeypatch.setenv("EMBED_LOAD_TIMEOUT", "5")

    def _no_net(*args, **kwargs):
        raise AssertionError("离线路径不得访问网络")

    monkeypatch.setattr(socket.socket, "connect", _no_net)
    monkeypatch.setattr(urllib.request, "urlopen", _no_net)

    kb = tmp_path / "kb"
    _write_kb(kb)
    result = build_kb.build(kb)
    assert result["docs"] == 1 and calls
    monkeypatch.setattr(config, "KB_HOME", tmp_path)
    monkeypatch.setattr(kb_admin, "_logger", None, raising=False)
    data = kb_admin.search_preview("kb", "年假")
    assert data["has_vec"] is True and data["vector"]
    assert data["vec_error"] is None
    assert calls[0]["local_files_only"] is True


def test_ac10_docs_plan_readme_updated():
    plan = (ROOT / "docs/PLAN.md").read_text(encoding="utf-8")
    line = next(l for l in plan.splitlines() if l.startswith("| 19.5 |"))
    assert "✅" in line and "19.5-kb-offline-models.md" in line
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "v0.93" in readme and "PLAN P19.5" in readme
    env = (ROOT / ".env.example").read_text(encoding="utf-8")
    for key in ("EMBED_LOCAL_FILES_ONLY", "EMBED_LOAD_TIMEOUT",
                "HF_HUB_OFFLINE"):
        assert key in env, key
    dep = (ROOT / "docs/DEPLOYMENT.md").read_text(encoding="utf-8")
    runbook = (ROOT / "docs/DEPLOY_RUNBOOK.md").read_text(encoding="utf-8")
    for text in (dep, runbook):
        assert "models/fastembed-cache" in text
        assert "EMBED_LOAD_TIMEOUT" in text
    assert "首次建索引需联网下载 embedding 模型" not in dep
    assert "首次运行需联网下载模型" not in runbook
    guide = (ROOT / "docs/KB_GUIDE.md").read_text(encoding="utf-8")
    assert "EMBED_LOAD_TIMEOUT" in guide
    handoff = (ROOT / "docs/HANDOFF.md").read_text(encoding="utf-8")
    assert "v0.93" in handoff
    assert "只提交 local/domain-packs、不推送、不触碰 master/.sync-master" in handoff


def test_ac10_eval_baseline_no_regression(tmp_path):
    report_path = tmp_path / "eval.json"
    md_path = tmp_path / "eval.md"
    env = os.environ.copy()
    for key in list(env):
        if key.startswith("CODEBUDDY_") or key.startswith("KB_INDEX_"):
            env.pop(key)
    env.update({"PYTHONUTF8": "1", "EMBED_BACKEND": "openai",
                "EMBED_API_BASE": ""})
    proc = subprocess.run(
        [sys.executable, "tools/eval_kb_retrieval.py",
         "--backends", "sqlite", "--rerank", "off", "--embed", "fake",
         "--out", str(report_path), "--markdown", str(md_path)],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    current = json.loads(report_path.read_text(encoding="utf-8"))
    baseline = json.loads((ROOT / "docs/reviews/2026-12-26-plan-19.1-kb-eval-baseline.json")
                          .read_text(encoding="utf-8"))
    cur_run = next(r for r in current["runs"]
                   if r["backend"] == "sqlite" and r["rerank"] == "off")
    base_run = next(r for r in baseline["runs"]
                    if r["backend"] == "sqlite" and r["rerank"] == "off")
    for key, value in base_run["metrics"].items():
        assert abs(cur_run["metrics"][key] - value) < 1e-9, key
