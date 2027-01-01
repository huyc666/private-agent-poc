import json
import re
import importlib.util
import shutil
import socket
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def _supply():
    spec = importlib.util.spec_from_file_location(
        "frontend_supply", ROOT / "tools" / "frontend_supply.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _copy_project(tmp_path: Path) -> Path:
    for rel in ("package.json", ".nvmrc", "package-lock.json", "web/ui/sse.ts",
                "web/assets/chat/sse.js", "web/assets/dist/sse.js",
                "web/assets/dist/memory.js", "web/assets/dist/manifest.json",
                "web/assets/console/main.js", "web/assets/console/console.css"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, target)
    for source in (ROOT / "web/ui/memory").rglob("*"):
        if source.is_file():
            target = tmp_path / source.relative_to(ROOT)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    return tmp_path


def test_ac1_node_and_package_scripts_are_fixed_and_offline_safe():
    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    assert (ROOT / ".nvmrc").read_text(encoding="utf-8").strip() == "24.22.0"
    assert package["packageManager"] == "npm@12.2.1"
    assert package["engines"] == {"node": "24.22.0", "npm": "12.2.1"}
    assert package["scripts"]["dev"] == ".venv\\Scripts\\python.exe server\\main.py"
    for script in ("build", "typecheck", "test:unit", "test:e2e",
                   "supply:check", "supply:sbom", "supply:audit"):
        assert script in package["scripts"]
    for group in ("dependencies", "devDependencies"):
        for name, version in package.get(group, {}).items():
            assert re.fullmatch(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?", version), (
                name, version)
            assert not version.startswith(("^", "~", "git", "http"))
    assert package["dependencies"]["vue"].startswith("3.")
    for name in ("vite", "typescript", "vitest", "@playwright/test",
                 "@vitejs/plugin-vue", "@cyclonedx/cyclonedx-npm"):
        assert name in package["devDependencies"]


def test_ac1_typescript_and_unit_test_configs_are_strict_and_isolated():
    tsconfig = json.loads((ROOT / "tsconfig.json").read_text(encoding="utf-8"))
    assert tsconfig["compilerOptions"]["strict"] is True
    assert tsconfig["compilerOptions"]["noEmit"] is True
    assert tsconfig["compilerOptions"]["moduleResolution"] == "Bundler"
    vitest = (ROOT / "vitest.config.ts").read_text(encoding="utf-8")
    assert "web/tests/unit/**/*.spec.ts" in vitest
    assert 'environment: "node"' in vitest
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for entry in ("/node_modules/", "/web/test-results/", "/playwright-report/"):
        assert entry in ignore.splitlines()


def test_ac1_supply_check_passes_on_repository_and_cli_exits_zero():
    supply = _supply()
    assert supply.check_all(ROOT) == []
    proc = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "frontend_supply.py"), "--check"],
        cwd=ROOT, capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_ac2_sse_slice_is_typescript_and_legacy_path_is_reexport_only():
    source = (ROOT / "web/ui/sse.ts").read_text(encoding="utf-8")
    assert "export async function* sseEvents(" in source
    assert "AsyncGenerator" in source and "ReadableStream<Uint8Array>" in source
    legacy = (ROOT / "web/assets/chat/sse.js").read_text(encoding="utf-8")
    code_lines = [line.strip() for line in legacy.splitlines()
                  if line.strip() and not line.strip().startswith("//")]
    assert code_lines == ["export { sseEvents } from '/assets/dist/sse.js';"]
    unit_dir = ROOT / "web/tests/unit"
    assert {"sse.spec.ts", "auth-session.spec.ts"} <= {
        item.name for item in unit_dir.glob("*.spec.ts")}


def test_ac3_real_artifacts_are_deterministic_and_free_of_external_links():
    supply = _supply()
    assert supply.check_artifacts(ROOT) == []
    dist = ROOT / "web/assets/dist"
    assert sorted(item.name for item in dist.rglob("*") if item.is_file()) == [
        "manifest.json", "memory.js", "sse.js"]
    manifest = json.loads((dist / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest) == {"version", "files", "sources"}
    assert manifest["version"] == 2
    assert set(manifest["files"]) == {"sse.js", "memory.js"}
    assert "manifest.json" not in manifest["files"]
    assert not any(part in json.dumps(manifest) for part in ("2026-", ":\\", "temp"))
    text = (dist / "sse.js").read_text(encoding="utf-8")
    assert "export" in text and "sourceMappingURL" not in text
    assert not re.search(r"https?://", text)


def test_ac3_tamper_missing_stale_and_unregistered_artifacts_fail(tmp_path):
    supply = _supply()
    assert supply.check_artifacts(_copy_project(tmp_path)) == []

    dist = tmp_path / "web/assets/dist"
    original = (dist / "sse.js").read_text(encoding="utf-8")

    (dist / "sse.js").write_text(original + "\n// tampered\n", encoding="utf-8")
    assert any("哈希不匹配" in error for error in supply.check_artifacts(tmp_path))
    (dist / "sse.js").write_text(original, encoding="utf-8")

    (dist / "sse.js").unlink()
    assert any("缺件" in error for error in supply.check_artifacts(tmp_path))
    (dist / "sse.js").write_text(original, encoding="utf-8")

    (dist / "extra.js").write_text("console.log(1)\n", encoding="utf-8")
    assert any("未登记文件" in error for error in supply.check_artifacts(tmp_path))
    (dist / "extra.js").unlink()

    (dist / "sse.js.map").write_text("{}", encoding="utf-8")
    assert any("未登记文件" in error for error in supply.check_artifacts(tmp_path))
    (dist / "sse.js.map").unlink()

    (dist / "sse.js").write_text(original + "\n//# sourceMappingURL=sse.js.map\n",
                                 encoding="utf-8")
    manifest = json.loads((dist / "manifest.json").read_text(encoding="utf-8"))
    manifest["files"]["sse.js"] = supply._sha256(dist / "sse.js")
    (dist / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert any("sourcemap" in error for error in supply.check_artifacts(tmp_path))
    (dist / "sse.js").write_text(original, encoding="utf-8")
    manifest["files"]["sse.js"] = supply._sha256(dist / "sse.js")
    (dist / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    source = tmp_path / "web/ui/sse.ts"
    source.write_text(source.read_text(encoding="utf-8") + "\n// drift\n",
                      encoding="utf-8")
    assert any("已过期" in error for error in supply.check_artifacts(tmp_path))
    shutil.copy2(ROOT / "web/ui/sse.ts", source)

    legacy = tmp_path / "web/assets/chat/sse.js"
    legacy.write_text("export function sseEvents() {}\n", encoding="utf-8")
    assert any("兼容路径" in error for error in supply.check_artifacts(tmp_path))


def test_ac3_manifest_rejects_self_hash_and_external_url(tmp_path):
    supply = _supply()
    _copy_project(tmp_path)
    dist = tmp_path / "web/assets/dist"
    manifest_path = dist / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"]["manifest.json"] = supply._sha256(manifest_path)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    errors = supply.check_artifacts(tmp_path)
    assert any("不得登记自身哈希" in error for error in errors), errors

    shutil.copy2(ROOT / "web/assets/dist/manifest.json", manifest_path)
    (dist / "sse.js").write_text(
        "import('https://cdn.example.com/x.js');\n" + (dist / "sse.js").read_text(
            encoding="utf-8"), encoding="utf-8")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"]["sse.js"] = supply._sha256(dist / "sse.js")
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert any("外部 URL" in error for error in supply.check_artifacts(tmp_path))


def test_ac3_fastapi_serves_artifact_and_rejects_traversal(client_factory):
    client = client_factory()
    response = client.get("/assets/dist/sse.js")
    assert response.status_code == 200
    assert "javascript" in response.headers["content-type"]
    assert response.headers["cache-control"] == "no-store"
    assert "sseEvents" in response.text
    legacy = client.get("/assets/chat/sse.js")
    assert legacy.status_code == 200
    assert "/assets/dist/sse.js" in legacy.text
    memory = client.get("/assets/dist/memory.js")
    assert memory.status_code == 200
    assert "javascript" in memory.headers["content-type"]
    assert memory.headers["cache-control"] == "no-store"
    assert "createMemoryApp" in memory.text
    for path in ("/assets/%2e%2e/chat/main.js", "/assets/%2e%2e/%2e%2e/server/main.py",
                 "/assets/..%2f..%2fserver/main.py", "/assets/dist/manifest.json",
                 "/assets/dist/missing.js"):
        assert client.get(path).status_code == 404, path


def test_ac4_browser_matrix_is_real_and_does_not_mock_apis():
    config = (ROOT / "playwright.config.ts").read_text(encoding="utf-8")
    assert "reuseExistingServer: false" in config
    assert "browserName: 'chromium'" in config
    assert "frontend_test_server.py" in config
    assert "--root" in config
    e2e_dir = ROOT / "web/tests/e2e"
    specs = sorted(item.name for item in e2e_dir.glob("f*.spec.ts"))
    assert specs == ["f1-auth.spec.ts", "f2-chat.spec.ts", "f3-approval.spec.ts",
                     "f4-document.spec.ts", "f5-rbac.spec.ts", "f6-memory.spec.ts"]
    for spec in e2e_dir.glob("*.ts"):
        text = spec.read_text(encoding="utf-8")
        assert ".route(" not in text, spec
        assert "waitForTimeout" not in text, spec
        assert not re.search(r"https?://(?!127\.0\.0\.1)", text), spec
    monitor = (e2e_dir / "fixtures.ts").read_text(encoding="utf-8")
    assert "pageerror" in monitor and "externalRequests" in monitor
    assert "status() >= 500" in monitor and "auto: true" in monitor
    f4 = (e2e_dir / "f4-document.spec.ts").read_text(encoding="utf-8")
    assert "x-frame-options" in f4.lower()


def test_ac5_test_server_isolates_state_in_temp_root_and_binds_loopback():
    server = (ROOT / "tools/frontend_test_server.py").read_text(encoding="utf-8")
    for key in ("STATE_DB", "USAGE_DB", "KB_HOME", "PACKS_DIR",
                "LOG_DIR", "SKILLS_DIR", "CONNECTORS_DIR"):
        assert f'"{key}": str(root /' in server, key
    assert 'workspace = root / "workspace"' in server
    assert '"TOOL_WORKSPACE": str(workspace)' in server
    assert '"MOCK_LLM": "true"' in server
    assert '"AUTH_ENABLED": "true"' in server
    assert 'host="127.0.0.1"' in server
    assert "shutil.rmtree(root" in server
    # 测试账号由运行期随机临时目录中的 fixture 提供，不得是 pat-/pak- 固定令牌
    assert "pat-" not in server and "pak-" not in server
    for spec in (ROOT / "web/tests/e2e").glob("*.ts"):
        text = spec.read_text(encoding="utf-8")
        assert not re.search(r"pat-[0-9a-f]{8}", text)
        assert not re.search(r"pak-[0-9a-f]{8}", text)


def test_ac5_occupied_port_fails_closed_inside_given_temp_root(tmp_path):
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    port = blocker.getsockname()[1]
    root = tmp_path / "e2e-root"
    try:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "tools/frontend_test_server.py"),
             "--port", str(port), "--root", str(root)],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=120)
    finally:
        blocker.close()
    assert proc.returncode != 0
    fixture = json.loads((root / "fixture.json").read_text(encoding="utf-8"))
    assert Path(fixture["root"]).resolve() == root.resolve()
    assert fixture["password"] not in (proc.stdout + proc.stderr)
    assert not (ROOT / "fixture.json").exists()


def test_ac6_lock_drift_missing_integrity_and_insecure_sources_fail(tmp_path):
    supply = _supply()
    _copy_project(tmp_path)
    assert supply.check_lock(tmp_path) == []
    lock_path = tmp_path / "package-lock.json"
    original = json.loads(lock_path.read_text(encoding="utf-8"))

    def write(lock):
        lock_path.write_text(json.dumps(lock), encoding="utf-8")

    lock = json.loads(json.dumps(original))
    lock["lockfileVersion"] = 2
    write(lock)
    assert any("lockfileVersion" in error for error in supply.check_lock(tmp_path))

    lock = json.loads(json.dumps(original))
    lock["packages"][""]["dependencies"]["vue"] = "3.5.0"
    write(lock)
    assert any("包.json 不一致" in error or "不一致" in error
               for error in supply.check_lock(tmp_path))

    lock = json.loads(json.dumps(original))
    lock["packages"]["node_modules/vue"]["version"] = "3.5.0"
    write(lock)
    assert any("版本漂移" in error for error in supply.check_lock(tmp_path))

    lock = json.loads(json.dumps(original))
    lock["packages"]["node_modules/vue"].pop("integrity", None)
    write(lock)
    assert any("缺 integrity" in error for error in supply.check_lock(tmp_path))

    lock = json.loads(json.dumps(original))
    lock["packages"]["node_modules/vue"]["resolved"] = (
        "http://registry.npmmirror.com/vue/-/vue-3.5.48.tgz")
    write(lock)
    assert any("非 HTTPS" in error for error in supply.check_lock(tmp_path))

    lock = json.loads(json.dumps(original))
    lock["packages"]["node_modules/vue"]["resolved"] = (
        "git+https://github.com/example/vue.git")
    write(lock)
    assert any("被禁止" in error for error in supply.check_lock(tmp_path))


def test_ac6_sbom_and_audit_evidence_cover_npm_dependencies_with_scope():
    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    sbom = json.loads(
        (ROOT / "docs/sbom/frontend-0.106.0.cdx.json").read_text(encoding="utf-8"))
    assert sbom["bomFormat"] == "CycloneDX"
    assert sbom["specVersion"] == "1.5"
    assert "serialNumber" not in sbom
    assert "timestamp" not in json.dumps(sbom.get("metadata", {}))
    components = sbom["components"]
    assert len(components) > 50
    names = set()
    scopes = set()
    for component in components:
        assert component["purl"].startswith("pkg:npm/")
        assert "?" not in component["purl"]
        assert component["scope"] in {"required", "optional"}
        scopes.add(component["scope"])
        group = component.get("group")
        names.add(f"{group}/{component['name']}" if group else component["name"])
    assert scopes == {"required", "optional"}
    assert set(package["dependencies"]) | set(package["devDependencies"]) <= names

    audit = json.loads(
        (ROOT / "docs/sbom/frontend-audit-0.106.0.json").read_text(encoding="utf-8"))
    assert audit["metadata"]["vulnerabilities"]["total"] == 0
    supply = _supply()
    direct = set(package["dependencies"]) | set(package["devDependencies"])
    ok, blocking, recorded = supply.evaluate_audit(audit, direct)
    assert ok is True and blocking == [] and recorded == []


def test_ac6_audit_evaluation_is_fail_closed_and_blocks_direct_any_severity():
    supply = _supply()
    assert supply.evaluate_audit({}, set())[0] is False
    assert supply.evaluate_audit(
        {"metadata": {}, "vulnerabilities": {}}, set())[0] is False
    assert supply.evaluate_audit(
        {"metadata": {"vulnerabilities": {}}, "vulnerabilities": {}}, set())[0] is False
    assert supply.evaluate_audit(
        {"metadata": {"vulnerabilities": {"total": 1}},
         "vulnerabilities": {"pkg": {"severity": "unknown"}}}, set())[0] is False

    direct_low = {"metadata": {"vulnerabilities": {"total": 1}},
                  "vulnerabilities": {"vue": {"severity": "low", "isDirect": True,
                                             "range": "<3.6.0"}}}
    ok, blocking, recorded = supply.evaluate_audit(direct_low, {"vue"})
    assert ok is False and len(blocking) == 1 and recorded == []

    transitive_high = {"metadata": {"vulnerabilities": {"total": 1}},
                       "vulnerabilities": {"dep": {"severity": "high",
                                                   "isDirect": False, "range": "*"}}}
    ok, blocking, _ = supply.evaluate_audit(transitive_high, {"vue"})
    assert ok is False and len(blocking) == 1

    transitive_moderate = {"metadata": {"vulnerabilities": {"total": 1}},
                           "vulnerabilities": {"dep": {"severity": "moderate",
                                                       "isDirect": False, "range": "*"}}}
    ok, blocking, recorded = supply.evaluate_audit(transitive_moderate, {"vue"})
    assert ok is True and blocking == [] and len(recorded) == 1


def test_ac6_audit_non_json_output_fails_and_preserves_raw_evidence(tmp_path, monkeypatch):
    supply = _supply()
    _copy_project(tmp_path)

    def fake_run(cmd, root, timeout=300):
        return subprocess.CompletedProcess(cmd, 1, stdout="<html>gateway error</html>",
                                           stderr="")

    monkeypatch.setattr(supply, "_run", fake_run)
    assert supply.run_audit(tmp_path) == 1
    version = json.loads((tmp_path / "package.json").read_text(encoding="utf-8"))["version"]
    raw = tmp_path / f"docs/sbom/frontend-audit-{version}.raw.txt"
    assert raw.is_file() and "gateway error" in raw.read_text(encoding="utf-8")
    assert not (tmp_path / f"docs/sbom/frontend-audit-{version}.json").exists()

    def offline(cmd, root, timeout=300):
        raise OSError("network unreachable")

    monkeypatch.setattr(supply, "_run", offline)
    assert supply.run_audit(tmp_path) == 1
