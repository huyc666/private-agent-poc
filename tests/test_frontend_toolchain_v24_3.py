import base64
import gzip
import importlib.util
import json
import os
import re
import shutil
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent

MEMORY_SOURCES = (
    "web/ui/memory/main.ts",
    "web/ui/memory/state.ts",
    "web/ui/memory/api.ts",
    "web/ui/memory/format.ts",
    "web/ui/memory/types.ts",
    "web/ui/memory/MemoryView.vue",
    "web/ui/memory/MemoryFilters.vue",
    "web/ui/memory/MemoryTable.vue",
    "web/ui/memory/MemoryMergeHints.vue",
)
LEGACY_MEMORY_STRINGS = (
    "输入记忆内容（如「我喜欢中文回复」）：",
    "输入类别（preference/fact/project/context，默认 fact）：",
    "编辑记忆内容：",
    "确认删除该记忆？",
    "确认合并？保留记忆 ",
    "加载记忆列表失败",
    "合并建议加载失败",
    "已创建",
    "创建失败",
    "已更新",
    "更新失败",
    "已删除",
    "删除失败",
    "已合并",
    "合并失败",
)
SSE_SHA256_24_2 = "df384abda0cae37eeeaa684dfb0a2c53a95416c7331b7e05064574f3c2e830d3"
MEMORY_RAW_BUDGET = 480 * 1024
MEMORY_GZIP_BUDGET = 150 * 1024
MAIN_JS_BASELINE = 151092
CSS_BASELINE = 31551
CSS_INCREASE_BUDGET = 8 * 1024


def _supply():
    spec = importlib.util.spec_from_file_location(
        "frontend_supply", ROOT / "tools" / "frontend_supply.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _copy_project(tmp_path: Path) -> Path:
    rels = ["package.json", "web/ui/sse.ts", "web/assets/chat/sse.js",
            "web/assets/console/main.js", "web/assets/console/console.css"]
    for rel in rels:
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, target)
    for src in (ROOT / "web" / "ui" / "memory").rglob("*"):
        if src.is_file():
            rel = src.relative_to(ROOT)
            target = tmp_path / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, target)
    for rel in ("web/assets/dist/sse.js", "web/assets/dist/memory.js",
                "web/assets/dist/manifest.json"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / rel, target)
    return tmp_path


def _refresh_manifest(tmp_path: Path, name: str, digest: str) -> None:
    path = tmp_path / "web/assets/dist/manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["files"][name] = digest
    path.write_text(json.dumps(manifest), encoding="utf-8")


def test_ac1_memory_slice_files_exist_without_inline_events_or_v_html():
    for rel in MEMORY_SOURCES:
        assert (ROOT / rel).is_file(), rel
    assert (ROOT / "web/ui/shims-vue.d.ts").is_file()
    assert (ROOT / "web/assets/console/memory-bridge.js").is_file()
    for vue in sorted((ROOT / "web/ui/memory").glob("*.vue")):
        text = vue.read_text(encoding="utf-8")
        assert "<style" not in text, vue
        assert "v-html" not in text, vue
        assert "onclick=" not in text, vue


def test_ac1_console_html_hands_view_memories_to_memory_app_without_inline_handlers():
    html = (ROOT / "web/console.html").read_text(encoding="utf-8")
    match = re.search(
        r'<div class="view" id="view-memories">(.*?)</div><!-- /view-memories -->',
        html, re.S)
    assert match, "缺少 view-memories 外壳"
    body = match.group(1)
    assert '<div id="memoryApp"></div>' in body
    for legacy in ("memFilterEnabled", "memFilterCategory", "memoryRows",
                   "mergeHints", 'onclick="loadMemories()"',
                   'onclick="showMemoryCreate()"'):
        assert legacy not in body, legacy
    assert "记忆按用户隔离" not in body


def test_ac1_main_js_drops_legacy_memory_code_and_wires_bridge():
    main = (ROOT / "web/assets/console/main.js").read_text(encoding="utf-8")
    for legacy in ("function loadMemories", "function renderMemories",
                   "function renderMergeHints", "function showMemoryCreate",
                   "async function mergeMemory", "memFilterEnabled",
                   "memoryRows", "mergeHints"):
        assert legacy not in main, legacy
    assert ("import { initMemoryView, enterMemoryView, refreshMemoryView } "
            "from './memory-bridge.js';") in main
    assert "initMemoryView({" in main
    assert re.search(
        r"else if \(isUser\) \{ switchTab\('view-memories'\); refreshMemoryView\(\); \}",
        main)
    assert re.search(
        r"if \(view === 'view-memories'\) enterMemoryView\(\);", main)
    assert "onUnauthorized:" in main
    assert "auth.apiKey = ''" in main
    assert "showLogin('凭据无效，请重新登录')" in main
    assert "api," in main and "toast," in main


def test_ac2_bridge_contract_is_lazy_and_fails_soft():
    bridge = (ROOT / "web/assets/console/memory-bridge.js").read_text(encoding="utf-8")
    for token in ("export function initMemoryView",
                  "export async function enterMemoryView",
                  "export async function refreshMemoryView",
                  "import('/assets/dist/memory.js')",
                  "createMemoryApp(host)",
                  "console.warn('记忆管理加载失败', e)",
                  "toast('记忆管理加载失败')",
                  "记忆管理加载失败，请刷新页面重试。",
                  "getElementById('memoryApp')"):
        assert token in bridge, token
    assert "from './api.js'" not in bridge
    assert "from './auth.js'" not in bridge
    assert "from 'vue'" not in bridge
    assert "from '/assets/dist/memory.js'" not in bridge
    assert bridge.count("loadPromise") >= 2


def test_ac2_legacy_memory_copy_lives_in_typescript_slice():
    state = (ROOT / "web/ui/memory/state.ts").read_text(encoding="utf-8")
    api = (ROOT / "web/ui/memory/api.ts").read_text(encoding="utf-8")
    text = state + api
    for literal in LEGACY_MEMORY_STRINGS:
        assert literal in text, literal
    assert 'host.toast("加载记忆列表失败")' in state
    assert "merge_from_ids" in api and "keep_id" in api
    assert "/api/memories/similar" in api
    assert "/api/memories/merge" in api
    assert "encodeURIComponent" in api


def test_ac3_vite_and_vitest_configs_enable_vue_multi_entry():
    vite = (ROOT / "vite.config.ts").read_text(encoding="utf-8")
    assert 'import vue from "@vitejs/plugin-vue"' in vite
    assert "plugins: [vue(), manifestPlugin()]" in vite
    assert '"web/ui/sse.ts"' in vite or "web/ui/sse.ts" in vite
    assert "web/ui/memory/main.ts" in vite
    assert "version: 2" in vite
    assert "memory.js" in vite and "sse.js" in vite
    assert "formats: [\"es\"]" in vite
    vitest = (ROOT / "vitest.config.ts").read_text(encoding="utf-8")
    assert 'import vue from "@vitejs/plugin-vue"' in vitest
    assert "plugins: [vue()]" in vitest
    assert 'environment: "node"' in vitest
    tsconfig = json.loads((ROOT / "tsconfig.json").read_text(encoding="utf-8"))
    assert "web/ui/**/*.ts" in tsconfig["include"]
    assert tsconfig["compilerOptions"]["strict"] is True
    shims = (ROOT / "web/ui/shims-vue.d.ts").read_text(encoding="utf-8")
    assert "declare module '*.vue'" in shims or 'declare module "*.vue"' in shims


def test_ac3_real_artifacts_are_v2_dual_entry_within_budget():
    supply = _supply()
    assert supply.check_artifacts(ROOT) == []
    dist = ROOT / "web/assets/dist"
    assert sorted(item.name for item in dist.rglob("*") if item.is_file()) == [
        "manifest.json", "memory.js", "sse.js"]
    manifest = json.loads((dist / "manifest.json").read_text(encoding="utf-8"))
    assert set(manifest) == {"version", "files", "sources"}
    assert manifest["version"] == 2
    assert set(manifest["files"]) == {"sse.js", "memory.js"}
    assert manifest["files"]["sse.js"] == SSE_SHA256_24_2
    memory = (dist / "memory.js").read_text(encoding="utf-8")
    assert "createMemoryApp" in memory
    assert "sourceMappingURL" not in memory
    external_scan = memory
    for literal in ("http://www.w3.org/2000/svg",
                    "http://www.w3.org/1998/Math/MathML",
                    "http://www.w3.org/1999/xlink",
                    "https://vuejs.org/error-reference/#runtime-"):
        external_scan = external_scan.replace(literal, "")
    assert not re.search(r"https?://", external_scan)
    assert not re.search(r"from\s*['\"]vue['\"]", memory)
    assert not re.search(r"import\s*\(\s*['\"]vue['\"]", memory)
    assert not re.search(r"from\s*['\"]\./api", memory)
    raw = (dist / "memory.js").read_bytes()
    assert len(raw) <= MEMORY_RAW_BUDGET
    assert len(gzip.compress(raw, compresslevel=9)) <= MEMORY_GZIP_BUDGET
    assert (ROOT / "web/assets/console/main.js").stat().st_size < MAIN_JS_BASELINE
    css = (ROOT / "web/assets/console/console.css").stat().st_size
    assert css <= CSS_BASELINE + CSS_INCREASE_BUDGET
    sources = manifest["sources"]
    assert "web/ui/sse.ts" in sources
    expected = {"web/ui/memory/" + item.relative_to(
        ROOT / "web/ui/memory").as_posix()
        for item in (ROOT / "web/ui/memory").rglob("*") if item.is_file()}
    listed = {key for key in sources if key.startswith("web/ui/memory/")}
    assert listed == expected
    for key in sorted(expected):
        assert sources[key] == supply._sha256(ROOT / key)
    css_text = (ROOT / "web/assets/console/console.css").read_text(encoding="utf-8")
    for token in ("#memoryApp", "#memoryApp .merge-hint",
                  "#memoryApp .merge-drop", "#memoryApp #mergeHints"):
        assert token in css_text, token


def test_ac3_supply_check_is_fail_closed_for_sources_bare_vue_and_budgets(tmp_path):
    supply = _supply()
    _copy_project(tmp_path)
    assert supply.check_artifacts(tmp_path) == []
    dist = tmp_path / "web/assets/dist"
    memory_path = dist / "memory.js"
    original = memory_path.read_bytes()

    extra = tmp_path / "web/ui/memory/extra.ts"
    extra.write_text("export const extra = 1;\n", encoding="utf-8")
    errors = supply.check_artifacts(tmp_path)
    assert any("源码清单不一致" in error for error in errors), errors
    extra.unlink()
    assert supply.check_artifacts(tmp_path) == []

    memory_path.write_text('import { h } from "vue";\n' + original.decode("utf-8"),
                           encoding="utf-8")
    _refresh_manifest(tmp_path, "memory.js", supply._sha256(memory_path))
    errors = supply.check_artifacts(tmp_path)
    assert any("vue" in error and "裸导入" in error for error in errors), errors
    memory_path.write_bytes(original)
    _refresh_manifest(tmp_path, "memory.js", supply._sha256(memory_path))

    memory_path.write_bytes(original + b"\n// " + b"x" * (MEMORY_RAW_BUDGET + 10))
    _refresh_manifest(tmp_path, "memory.js", supply._sha256(memory_path))
    errors = supply.check_artifacts(tmp_path)
    assert any("memory.js" in error and "预算" in error for error in errors), errors
    memory_path.write_bytes(original)
    _refresh_manifest(tmp_path, "memory.js", supply._sha256(memory_path))

    room = MEMORY_RAW_BUDGET - len(original) - 8
    blob = base64.b64encode(os.urandom((room * 3) // 4))
    memory_path.write_bytes(original + b"\n// " + blob)
    _refresh_manifest(tmp_path, "memory.js", supply._sha256(memory_path))
    assert len(memory_path.read_bytes()) <= MEMORY_RAW_BUDGET
    assert len(gzip.compress(memory_path.read_bytes(), compresslevel=9)) > MEMORY_GZIP_BUDGET
    errors = supply.check_artifacts(tmp_path)
    assert any("gzip" in error for error in errors), errors
    memory_path.write_bytes(original)
    _refresh_manifest(tmp_path, "memory.js", supply._sha256(memory_path))

    memory_path.write_text(
        original.decode("utf-8") + '\nimport("https://cdn.example.com/x.js");\n',
        encoding="utf-8")
    _refresh_manifest(tmp_path, "memory.js", supply._sha256(memory_path))
    errors = supply.check_artifacts(tmp_path)
    assert any("外部 URL" in error and "memory.js" in error for error in errors), errors
    memory_path.write_bytes(original)
    _refresh_manifest(tmp_path, "memory.js", supply._sha256(memory_path))

    main_path = tmp_path / "web/assets/console/main.js"
    main_original = main_path.read_bytes()
    main_path.write_bytes(main_original + b" " * (MAIN_JS_BASELINE - len(main_original) + 1))
    errors = supply.check_artifacts(tmp_path)
    assert any("main.js" in error for error in errors), errors
    main_path.write_bytes(main_original)

    css_path = tmp_path / "web/assets/console/console.css"
    css_original = css_path.read_bytes()
    css_path.write_bytes(css_original + b" " * (
        CSS_BASELINE + CSS_INCREASE_BUDGET + 1 - len(css_original)))
    errors = supply.check_artifacts(tmp_path)
    assert any("console.css" in error for error in errors), errors
    css_path.write_bytes(css_original)
    assert supply.check_artifacts(tmp_path) == []


def test_ac5_e2e_and_unit_tests_cover_memory_slice_without_api_mocks():
    e2e_dir = ROOT / "web/tests/e2e"
    specs = sorted(item.name for item in e2e_dir.glob("f*.spec.ts"))
    assert specs == ["f1-auth.spec.ts", "f2-chat.spec.ts", "f3-approval.spec.ts",
                     "f4-document.spec.ts", "f5-rbac.spec.ts",
                     "f6-memory.spec.ts"]
    f6 = (e2e_dir / "f6-memory.spec.ts").read_text(encoding="utf-8")
    for token in ("from './fixtures'", "installDialogs", "data-mem-edit",
                  "data-mem-del", "/api/memories/merge", "data-admin-only",
                  "凭据无效，请重新登录"):
        assert token in f6, token
    for spec in e2e_dir.glob("*.ts"):
        text = spec.read_text(encoding="utf-8")
        assert ".route(" not in text, spec
        assert "waitForTimeout" not in text, spec
        assert not re.search(r"https?://(?!127\.0\.0\.1)", text), spec
    unit_dir = ROOT / "web/tests/unit"
    names = {item.name for item in unit_dir.glob("*.spec.ts")}
    assert {"memory-state.spec.ts", "memory-render.spec.ts"} <= names
    state = (unit_dir / "memory-state.spec.ts").read_text(encoding="utf-8")
    assert "createMemoryStore" in state and "onUnauthorized" in state
    render = (unit_dir / "memory-render.spec.ts").read_text(encoding="utf-8")
    assert "renderToString" in render and "MemoryView.vue" in render
    server = (ROOT / "tools/frontend_test_server.py").read_text(encoding="utf-8")
    assert '"LLM_BASE_URL": "http://127.0.0.1:9/v1"' in server
    assert '"MEMORY_DEDUP_TIMEOUT": "1"' in server


def test_ac6_version_sbom_audit_and_legacy_evidence():
    package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    assert package["version"] == "0.107.0"
    lock = json.loads((ROOT / "package-lock.json").read_text(encoding="utf-8"))
    assert lock["version"] == "0.107.0"
    assert lock["packages"][""]["version"] == "0.107.0"
    sbom = json.loads(
        (ROOT / "docs/sbom/frontend-0.107.0.cdx.json").read_text(encoding="utf-8"))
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
        (ROOT / "docs/sbom/frontend-audit-0.107.0.json").read_text(encoding="utf-8"))
    assert audit["metadata"]["vulnerabilities"]["total"] == 0
    supply = _supply()
    direct = set(package["dependencies"]) | set(package["devDependencies"])
    ok, blocking, recorded = supply.evaluate_audit(audit, direct)
    assert ok is True and blocking == [] and recorded == []
    for legacy in ("docs/sbom/frontend-0.106.0.cdx.json",
                   "docs/sbom/frontend-audit-0.106.0.json"):
        assert (ROOT / legacy).is_file(), legacy
