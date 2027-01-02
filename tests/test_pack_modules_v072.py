"""v0.72 packs / pack_draft 拆包边界、facade 兼容与共享状态验收。"""
import ast
import importlib
import os
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"

PACKS_FILES = {
    "__init__.py", "store.py", "registry.py", "loader.py", "scaffold.py",
    "spec_io.py",
}
PACKS_RANK = {"store": 0, "registry": 1, "scaffold": 1, "spec_io": 1,
              "loader": 2}

DRAFT_FILES = {
    "__init__.py", "text.py", "store.py", "gaps.py", "diff.py", "parsing.py",
    "postprocess.py", "gates.py", "generation.py", "review.py", "editing.py",
    "console.py",
}
DRAFT_RANK = {
    "text": 0, "store": 1, "gaps": 2, "parsing": 2, "postprocess": 2,
    "gates": 2, "diff": 3, "generation": 4, "review": 4, "editing": 5,
    "console": 5,
}


def _sibling_imports(path):
    """(模块级同级导入, 函数内同级导入)。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    top, deferred = set(), set()
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module is None:
            top.update(alias.name for alias in node.names)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level == 1 and node.module is None:
            deferred.update(alias.name for alias in node.names)
    return top, deferred - top


@pytest.mark.parametrize("package,expected", [
    ("packs", PACKS_FILES), ("pack_draft", DRAFT_FILES),
])
def test_ac1_package_layout_and_legacy_file_removed(package, expected):
    pkg = SERVER / package
    assert pkg.is_dir(), f"缺失包目录 server/{package}/"
    names = {p.name for p in pkg.glob("*.py")}
    assert names >= expected, sorted(expected - names)
    assert not (SERVER / f"{package}.py").exists(), (
        f"旧 server/{package}.py 应已移除")


@pytest.mark.parametrize("package,rank", [
    ("packs", PACKS_RANK), ("pack_draft", DRAFT_RANK),
])
def test_ac2_submodule_imports_downward_acyclic(package, rank):
    files = {p.stem: p for p in (SERVER / package).glob("*.py")
             if p.name != "__init__.py"}
    for name, path in files.items():
        top, _deferred = _sibling_imports(path)
        assert name not in top, f"{package}.{name} 不得导入自身"
        for sibling in top:
            assert sibling in files, f"{package}.{name} 导入了未知子模块 {sibling}"
            assert rank[sibling] <= rank[name], (
                f"{package}.{name} 不得导入更高层 {package}.{sibling}")


def test_ac2_only_expected_deferred_sibling_import():
    """store↔gaps 的真实环必须只靠 store 内函数级延迟导入打破。"""
    deferred = {
        (package, path.stem, sibling)
        for package in ("packs", "pack_draft")
        for path in (SERVER / package).glob("*.py")
        if path.name != "__init__.py"
        for sibling in _sibling_imports(path)[1]
    }
    assert deferred == {("pack_draft", "store", "gaps")}, sorted(deferred)


def test_ac3_facade_exports_real_functions_and_owners():
    from server import pack_draft, packs

    for facade, package in ((packs, "packs"), (pack_draft, "pack_draft")):
        owners = type(facade).__getattribute__(facade, "_OWNERS")
        assert owners, f"{package} facade 缺少 _OWNERS"
        for name, owner in owners.items():
            mod = importlib.import_module(f"server.{package}.{owner}")
            assert getattr(facade, name) is getattr(mod, name), (
                f"{package}.{name} 未转发到 {owner}")

    for fn in (packs.list_packs, packs.enable_pack, packs.disable_pack,
               packs.create_pack, packs.delete_pack):
        assert fn.__doc__, f"{fn.__name__} 缺少 docstring（tools_admin 依赖）"
    assert pack_draft.draft_pack_from_doc.__doc__


@pytest.mark.parametrize("package,seams", [
    ("packs", {
        "_packs_dir": "store", "scan_packs": "store",
        "_parse_pack": "store", "_scan_cache": "store",
        "_persist_disabled": "registry", "enabled_packs": "registry",
        "load_pack_tools": "loader", "packs_signature": "loader",
        "create_pack": "scaffold", "read_pack_as_spec": "spec_io",
        "write_pack_from_spec": "spec_io",
    }),
    ("pack_draft", {
        "_load_draft": "store", "_save_draft": "store",
        "_ensure_gap_items": "gaps", "diff_pack_specs": "diff",
        "_resolve_doc": "parsing", "_postprocess_spec": "postprocess",
        "run_gates": "gates", "draft_pack_from_doc": "generation",
        "preview_text": "review", "edit_pack_draft_fields": "editing",
        "draft_detail": "console",
    }),
])
def test_ac4_owner_monkeypatch_visible_through_facade(monkeypatch, package, seams):
    facade = importlib.import_module(f"server.{package}")
    for name, owner in seams.items():
        marker = object()
        mod = importlib.import_module(f"server.{package}.{owner}")
        monkeypatch.setattr(mod, name, marker)
        assert getattr(mod, name) is marker, name
        assert getattr(facade, name) is marker, name


def test_ac5_shared_mutable_state_keeps_identity():
    from server import config, pack_draft, packs
    from server.packs import loader as packs_loader
    from server.packs import registry as packs_registry

    assert packs._disabled is packs_registry._disabled
    assert packs._injected_env is packs_loader._injected_env
    assert packs.config is config
    assert packs.os is os
    assert pack_draft.config is config
    assert pack_draft.packs is packs

    packs._disabled.add("probe-pack")
    try:
        assert "probe-pack" in packs_registry._disabled
    finally:
        packs._disabled.discard("probe-pack")
    packs._injected_env["PROBE_KEY"] = "1"
    try:
        assert packs_loader._injected_env["PROBE_KEY"] == "1"
    finally:
        packs._injected_env.pop("PROBE_KEY", None)


def test_ac6_scan_cache_stays_inside_store(monkeypatch):
    from server import packs
    from server.packs import store as packs_store

    monkeypatch.setattr(packs_store, "_scan_cache", [{"name": "probe"}])
    assert packs._scan_cache == [{"name": "probe"}]
    packs.invalidate_scan_cache()
    assert packs_store._scan_cache is None
    assert packs._scan_cache is None


def test_ac7_scan_pack_uses_module_local_parse(tmp_path, monkeypatch):
    """scan_packs 必须以模块内名字查找 _parse_pack，才能被测试替换。"""
    from server import config, packs
    from server.packs import store as packs_store

    packs_root = tmp_path / "packs"
    (packs_root / "probe-pack").mkdir(parents=True)
    monkeypatch.setattr(config, "PACKS_DIR", packs_root)

    def boom(_sub):
        raise OSError("MARKER_LINK_LOOP")

    monkeypatch.setattr(packs_store, "_parse_pack", boom)
    packs.invalidate_scan_cache()
    rows = packs.scan_packs()
    assert rows, "扫描结果为空，无法验证异常隔离"
    assert all("包扫描异常" in row["error"] for row in rows)
    assert all("MARKER_LINK_LOOP" not in row["error"] for row in rows)
    assert packs_store._parse_pack is boom


def test_ac8_generation_prompt_and_spec_limits_unchanged():
    from server import pack_draft, packs

    assert (packs.SPEC_MAX_TOOLS, packs.SPEC_MAX_SKILLS,
            packs.SPEC_MAX_ENV_KEYS) == (3, 2, 40)
    assert packs.CORE_VERSION == "0.17.7"
    for marker in ("常量比较阈值", "prompt 必须自包含", "ASCII 数学符号",
                   "env/value/expr/op"):
        assert marker in pack_draft._GEN_SYSTEM
