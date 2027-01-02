"""PLAN 24.5（v0.108）kb_admin 路由剥离与包拆分的静态/单元回归。"""
from __future__ import annotations

import ast
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "server" / "kb_admin"
EXPECTED_FILES = {
    "__init__.py", "common.py", "store.py", "retrieval.py", "acl.py",
    "importer.py", "scope.py", "audit_trail.py", "maintenance.py",
}
FORBIDDEN_ROUTE_CALLS = {
    "create_library", "save_document", "delete_document", "import_zip",
    "update_pack_scope", "rebuild_library", "register_owner",
}
PUBLIC_NAMES = [
    "KbAdminError", "KB_NAME_RE", "DOC_EXTS", "MAX_DOC_NAME", "RESERVED_NAMES",
    "VALID_ROLES", "SCOPE_KEYS", "MAX_IMPORT_ENTRIES", "MAX_IMPORT_BYTES",
    "kb_home", "valid_kb_name", "safe_doc_name", "list_libraries",
    "create_library", "rebuild_library", "save_document", "delete_document",
    "index_state", "doc_chunk_counts", "doc_chunks", "search_preview",
    "get_doc_acl", "set_doc_acl", "clear_doc_acl", "import_zip",
    "set_yaml_list", "validate_scope", "update_pack_scope", "visible_libraries",
]
PRIVATE_NAMES = [
    "_access_report", "_lock_for", "_preview_channels_pg", "_query_vector",
    "_read_meta", "_RRF_K", "_SEARCH_TOPN",
]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _tree(rel: str) -> ast.Module:
    return ast.parse(_read(rel))


def test_ac6_routes_keep_only_guards_validation_and_status_mapping():
    tree = _tree("server/routes/kb_admin.py")
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add((node.module or "").split(".")[0])
            imported.update(alias.name for alias in node.names)
    assert not {"csv", "io", "time", "kb_members"} & imported

    defined = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    assert "_audit" not in defined

    called: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name):
            called.add(node.func.id)
        elif isinstance(node.func, ast.Attribute):
            called.add(node.func.attr)
    assert not FORBIDDEN_ROUTE_CALLS & called


def test_ac6_export_csv_matches_legacy_format():
    from server import kb_search_audit

    rec = {
        "ts": 1_700_000_000_123, "actor": "alice", "role": "admin",
        "department": "研发", "kb": "rules", "surface": "search",
        "outcome": "ok", "reason": "", "hit_docs": ["a.docx", "b.docx"],
        "denied_docs": ["c.docx"],
    }
    text = kb_search_audit.export_csv([rec])
    assert text.startswith("\ufeff")
    lines = text.lstrip("\ufeff").splitlines()
    assert lines[0] == "时间,查询人,角色,部门,知识库,入口,结果,原因,命中文档,拒绝文档"
    stamp = time.strftime("%Y-%m-%d %H:%M:%S",
                          time.localtime(rec["ts"] / 1000.0))
    assert lines[1] == f"{stamp},alice,admin,研发,rules,search,ok,,a.docx;b.docx,c.docx"
    assert kb_search_audit.export_csv([]).lstrip("\ufeff").count("\n") == 1


def test_ac7_package_file_set_and_dag():
    assert PKG.is_dir()
    assert not (ROOT / "server" / "kb_admin.py").exists()
    assert {p.name for p in PKG.glob("*.py")} == EXPECTED_FILES

    def _kb_deps(tree: ast.Module) -> set[str]:
        deps: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                if node.level == 1 and node.module is None:
                    deps.update(a.name for a in node.names if a.name in EXPECTED_FILES)
                elif node.level == 1 and node.module:
                    deps.add(node.module.split(".")[0])
                elif node.module and node.module.startswith("server.kb_admin."):
                    deps.add(node.module.split(".")[2])
        return {d for d in deps if d in EXPECTED_FILES or d + ".py" in EXPECTED_FILES}

    internal: dict[str, set[str]] = {}
    for path in PKG.glob("*.py"):
        internal[path.stem] = _kb_deps(ast.parse(path.read_text(encoding="utf-8")))
    assert internal["common"] == set()
    assert internal["audit_trail"] == set()
    assert internal["store"] == {"common"}
    assert internal["scope"] <= {"common", "store"}
    assert internal["retrieval"] <= {"common", "store", "scope"}
    assert internal["acl"] <= {"common"}
    assert internal["importer"] <= {"common"}
    assert internal["maintenance"] <= {"common", "audit_trail"}
    # store 对 scope/retrieval 的依赖只允许是函数内惰性导入（避免模块级环）
    store_tree = ast.parse((PKG / "store.py").read_text(encoding="utf-8"))
    lazy_deps: set[str] = set()
    for node in store_tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            lazy_deps |= _kb_deps(ast.Module(body=list(node.body), type_ignores=[]))
    assert lazy_deps <= {"scope", "retrieval"}

    def _acyclic(graph: dict[str, set[str]]) -> bool:
        state: dict[str, int] = {}

        def visit(node: str) -> bool:
            if state.get(node) == 1:
                return False
            if state.get(node) == 2:
                return True
            state[node] = 1
            for dep in graph.get(node, ()):
                if not visit(dep):
                    return False
            state[node] = 2
            return True

        return all(visit(n) for n in graph)

    assert _acyclic(internal)

    for path in PKG.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef) and node.name == "__getattr__":
                raise AssertionError(f"{path.name} 不得定义 __getattr__")
            if isinstance(node, ast.Name) and node.id == "_FacadeModule":
                raise AssertionError(f"{path.name} 不得使用 _FacadeModule")


def test_ac7_package_namespace_exports_and_no_facade():
    from server import kb_admin

    for name in PUBLIC_NAMES + PRIVATE_NAMES:
        assert hasattr(kb_admin, name), f"kb_admin 缺少 {name}"
        assert getattr(kb_admin, name) is not None
    assert not hasattr(kb_admin, "__getattr__")
    import server.kb_admin.common as common
    import server.kb_admin.store as store
    import server.kb_admin.retrieval as retrieval
    import server.kb_admin.scope as scope
    assert kb_admin.rebuild_library is store.rebuild_library
    assert kb_admin.search_preview is retrieval.search_preview
    assert kb_admin.update_pack_scope is scope.update_pack_scope
    assert kb_admin.KbAdminError is common.KbAdminError


def test_ac7_patched_package_attributes_are_used_once(monkeypatch):
    from server import kb_admin

    calls = {"import_zip": 0, "rebuild": 0}

    def fake_import_zip(name, filename, data, *, overwrite=False):
        calls["import_zip"] += 1
        return {"name": name, "imported": ["a.md"], "skipped": [],
                "replaced": [], "bytes": len(data)}

    def fake_rebuild(name):
        calls["rebuild"] += 1
        return {"docs": 1, "chunks": 2}

    audits: list[tuple] = []
    monkeypatch.setattr(kb_admin, "import_zip", fake_import_zip)
    monkeypatch.setattr(kb_admin, "rebuild_library", fake_rebuild)
    monkeypatch.setattr(kb_admin.maintenance, "audit_action",
                        lambda *a, **k: audits.append((a, k)))
    out = kb_admin.import_archive("hr", "x.zip", b"zip-bytes", overwrite=True,
                                  operator="admin", role="admin")
    assert calls == {"import_zip": 1, "rebuild": 1}
    assert out["ok"] is True and out["rebuild"] == {"docs": 1, "chunks": 2}
    actions = [a[0][1] for a in audits]
    assert actions == ["知识库批量导入", "重建知识库索引"]


def test_ac7_patch_anchors_point_at_retrieval_submodule():
    perf = _read("tests/test_kb_pg_perf_v19_3.py")
    rerank = _read("tests/test_kb_rerank.py")
    assert 'kb_admin.retrieval, "_pg_connect"' in perf
    assert 'kb_admin.retrieval, "_query_vector"' in rerank
