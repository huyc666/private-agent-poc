"""PLAN 24.5（v0.108）custom_tools 三模块拆分的静态/行为回归。"""
from __future__ import annotations

import ast
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
SPLIT_FILES = ("tool_import_guard.py", "tool_scope_guard.py", "tool_sandbox.py")
PATCHABLE_NAMES = {"_up_cache", "_auto_warn_cache", "_sandbox_up",
                   "_sandbox_run_tool", "exec_mode_config"}
PATCHABLE_FUNCS = ("_sandbox_up", "sandbox_reachable", "exec_mode_config",
                   "exec_mode", "_make_sandbox_tool")
EXPORTS = {
    "tool_import_guard": [
        "check_tool_imports", "_scope_of", "TOOL_ALLOWED_MODULES",
        "TOOL_DENIED_MODULES", "_TOOL_CONTROLLED_MODULES",
    ],
    "tool_scope_guard": [
        "pack_role_denied", "_norm_dept", "pack_scope_denied",
        "kb_pack_tool_denied", "_guard_pack_tool",
    ],
    "tool_sandbox": [
        "_up_cache", "_auto_warn_cache", "_sandbox_up", "sandbox_reachable",
        "exec_mode_config", "exec_mode", "_sandbox_run_tool",
        "_make_sandbox_tool", "make_local_tool",
    ],
}
KEPT_IN_CUSTOM_TOOLS = [
    "_dir", "current_scope", "_personal_root", "_personal_dir",
    "personal_scopes", "_global_tool_names", "personal_tool_path",
    "list_personal_tools", "list_personal_all", "signature", "_file_sig",
    "_extract_doc", "list_custom_tools", "validate_tool_code",
    "write_custom_tool", "delete_custom_tool_file", "_ann_to_type",
    "_extract_signature", "build_tool", "load_langchain_tools",
    "_resolve_personal", "run_personal_tool", "personal_index_prompt",
    "urllib", "NAME_PATTERN", "MAX_CODE_BYTES", "LEGACY_MAX_CODE_BYTES",
]


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"))


def _top_level_imports(tree: ast.Module) -> list[tuple[str, list[str]]]:
    out: list[tuple[str, list[str]]] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            for alias in node.names:
                out.append((alias.name, []))
        elif isinstance(node, ast.ImportFrom):
            out.append((node.module or "", [a.name for a in node.names]))
    return out


def test_ac8_split_files_exist_and_not_packages():
    assert (SERVER / "custom_tools.py").is_file()
    assert not (SERVER / "custom_tools").exists()
    for name in SPLIT_FILES:
        path = SERVER / name
        assert path.is_file(), name
        text = path.read_text(encoding="utf-8")
        assert "_FacadeModule" not in text
        assert "def __getattr__" not in text
    text = (SERVER / "custom_tools.py").read_text(encoding="utf-8")
    assert "_FacadeModule" not in text
    assert "def __getattr__" not in text


def test_ac8_no_ring_imports_between_tool_modules():
    graph: dict[str, set[str]] = {}
    for mod in ("tool_import_guard", "tool_scope_guard", "tool_sandbox", "custom_tools"):
        deps: set[str] = set()
        for module, names in _top_level_imports(_tree(SERVER / f"{mod}.py")):
            if module == "server.custom_tools":
                deps.add("custom_tools")
            elif module == "server" and "custom_tools" in names:
                deps.add("custom_tools")
            elif module.startswith("server.tool_"):
                deps.add(module.split(".")[1])
        graph[mod] = deps
    assert graph["tool_import_guard"] == set()
    assert graph["tool_scope_guard"] == set()
    assert graph["tool_sandbox"] == set()
    assert graph["custom_tools"] == {"tool_import_guard", "tool_scope_guard", "tool_sandbox"}

    for name in ("tool_import_guard.py", "tool_scope_guard.py"):
        for node in ast.walk(_tree(SERVER / name)):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("server.custom_tools"):
                raise AssertionError(f"{name} 不得导入 custom_tools")
            if isinstance(node, ast.ImportFrom) and node.module == "server":
                assert "custom_tools" not in {a.name for a in node.names}, name


def test_ac8_sandbox_reads_patchable_collaborators_via_custom_tools_attr():
    tree = _tree(SERVER / "tool_sandbox.py")
    for fn in tree.body:
        if not isinstance(fn, ast.FunctionDef) or fn.name not in PATCHABLE_FUNCS:
            continue
        bare_loads = {
            node.id for node in ast.walk(fn)
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
        }
        leaked = bare_loads & PATCHABLE_NAMES
        assert not leaked, f"{fn.name} 直接读取 {leaked}，补丁将失效"
        imports = [
            node for node in ast.walk(fn)
            if isinstance(node, ast.ImportFrom) and node.module == "server"
            and any(a.name == "custom_tools" for a in node.names)
        ]
        assert imports, f"{fn.name} 应经函数内 import 取 custom_tools 属性"
    # 被补丁的协作者确实全部在 PATCHABLE_FUNCS 中覆盖
    names = {fn.name for fn in tree.body if isinstance(fn, ast.FunctionDef)}
    assert set(PATCHABLE_FUNCS) <= names


def test_ac8_reexports_identity_and_kept_names():
    from server import custom_tools
    import importlib

    for mod_name, attrs in EXPORTS.items():
        mod = importlib.import_module(f"server.{mod_name}")
        for attr in attrs:
            assert hasattr(mod, attr), f"{mod_name} 缺少 {attr}"
            assert getattr(custom_tools, attr) is getattr(mod, attr), attr
    for attr in KEPT_IN_CUSTOM_TOOLS:
        assert hasattr(custom_tools, attr), f"custom_tools 缺少 {attr}"
    assert custom_tools.exec_mode.__module__ == "server.tool_sandbox"
    assert custom_tools.check_tool_imports.__module__ == "server.tool_import_guard"
    assert custom_tools.pack_scope_denied.__module__ == "server.tool_scope_guard"


def test_ac8_patched_exec_mode_config_and_sandbox_up_are_visible(monkeypatch):
    from server import custom_tools

    monkeypatch.setattr(custom_tools, "exec_mode_config", lambda: "sandbox")
    monkeypatch.setattr(custom_tools, "_sandbox_up", lambda: True)
    assert custom_tools.exec_mode() == "sandbox"
    monkeypatch.setattr(custom_tools, "_sandbox_up", lambda: False)
    assert custom_tools.exec_mode() == "sandbox-down"
    monkeypatch.setattr(custom_tools, "exec_mode_config", lambda: "local")
    assert custom_tools.exec_mode() == "local"


def test_ac8_patched_up_cache_is_used(monkeypatch):
    from server import custom_tools

    fresh = {"t": time.time(), "v": True}
    monkeypatch.setattr(custom_tools, "_up_cache", fresh)
    assert custom_tools.sandbox_reachable(force=False) is True


def test_ac8_patched_sandbox_run_tool_is_used(monkeypatch):
    from server import custom_tools

    seen: list[tuple] = []
    monkeypatch.setattr(custom_tools, "_sandbox_run_tool",
                        lambda name, args, pack="", env=None, code="": seen.append((name, args)) or "patched")
    tool = custom_tools._make_sandbox_tool(
        {"name": "demo_tool", "description": "d", "params": []})
    assert tool.invoke({}) == "patched"
    assert seen and seen[0][0] == "demo_tool"


def test_ac8_make_local_tool_finds_shared_kb_modules(tmp_path):
    from server import custom_tools

    path = tmp_path / "probe_tool.py"
    path.write_text(
        "import kb_rerank\nimport kb_doc_acl\n\n"
        "def probe_tool(x: str) -> str:\n"
        '    """probe"""\n'
        '    return "ok:" + x\n',
        encoding="utf-8")
    tool = custom_tools.make_local_tool(path)
    assert tool is not None
    assert tool.invoke({"x": "a"}) == "ok:a"
