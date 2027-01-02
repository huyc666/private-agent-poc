"""v0.68 模块边界、兼容接缝与静态资源白名单验收。

边界测试在迁移前先红，用于固化目标包结构、导入方向与循环消除；
接缝测试验证旧 facade 上的 monkeypatch 会作用到真实调用模块。
"""
import ast
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"

EXPECTED_FILES = {
    "orchestration": {
        "__init__.py", "constants.py", "definitions.py", "attachments.py",
        "human_tasks.py", "tools.py", "instances.py", "execution.py",
        "runners.py", "drafts.py",
    },
    "schedulers": {
        "__init__.py", "schema.py", "store.py", "claims.py", "executor.py",
        "runtime.py",
    },
    "agent": {
        "__init__.py", "runtime.py", "checkpointer.py", "state.py",
        "compaction.py", "streaming.py",
    },
}

ORCH_RANK = {
    "constants": 0,
    "attachments": 1,
    "tools": 1,
    "human_tasks": 2,
    "instances": 2,
    "definitions": 3,
    "drafts": 4,
    "execution": 4,
    "runners": 5,
}
SCHED_RANK = {
    "schema": 0, "store": 1, "claims": 2, "executor": 3, "runtime": 4,
}
AGENT_RANK = {
    "state": 0, "checkpointer": 1, "compaction": 1,
    "streaming": 2, "runtime": 2,
}


def _package_files(name):
    pkg = SERVER / name
    assert pkg.is_dir(), f"缺失包目录 server/{name}/"
    return {p.name for p in pkg.glob("*.py")}


def _module_imports(path, package=None):
    """返回文件中所有导入的绝对模块名（含函数体内导入）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package or ""
                parts = base.split(".") if base else []
                if node.level > 1:
                    parts = parts[:-(node.level - 1)]
                if node.module:
                    parts.extend(node.module.split("."))
                target = ".".join(parts)
                found.add(target)
                for alias in node.names:
                    if alias.name != "*":
                        found.add(f"{target}.{alias.name}" if target else alias.name)
            elif node.module:
                found.add(node.module)
                for alias in node.names:
                    if alias.name != "*":
                        found.add(f"{node.module}.{alias.name}")
    return found


def test_s2_target_package_layout_exists():
    for package, expected in EXPECTED_FILES.items():
        assert _package_files(package) >= expected, (
            f"server/{package}/ 缺少文件：{sorted(expected - _package_files(package))}")
    assert (SERVER / "inbound_chat.py").is_file()


@pytest.mark.parametrize("package,rank", [
    ("orchestration", ORCH_RANK),
    ("schedulers", SCHED_RANK),
    ("agent", AGENT_RANK),
])
def test_s2_package_imports_are_acyclic_and_downward(package, rank):
    root = SERVER / package
    files = {p.stem: p for p in root.glob("*.py") if p.name != "__init__.py"}
    for name, path in files.items():
        imports = _module_imports(path, f"server.{package}")
        assert f"server.{package}" not in imports, (
            f"{path.name} 不得反向导入 facade")
        for target in imports:
            prefix = f"server.{package}."
            if not target.startswith(prefix):
                continue
            sibling = target[len(prefix):].split(".")[0]
            if sibling not in files:
                continue
            assert rank.get(sibling, -1) <= rank[name], (
                f"{package}.{name} 不得导入更高层 {package}.{sibling}")


def test_s2_target_import_graph_has_no_cycles():
    module_files = {}
    for package in EXPECTED_FILES:
        root = SERVER / package
        if not root.is_dir():
            continue
        for path in root.glob("*.py"):
            name = (f"server.{package}" if path.name == "__init__.py"
                    else f"server.{package}.{path.stem}")
            module_files[name] = (path, f"server.{package}")
    for extra in ("connectors", "approval_worker", "inbound_chat", "agent",
                  "schedulers", "orchestration"):
        path = SERVER / f"{extra}.py"
        if path.is_file():
            module_files[f"server.{extra}"] = (path, "server")

    graph = {name: set() for name in module_files}
    names = set(module_files)
    for name, (path, package) in module_files.items():
        if path.is_dir():
            continue
        for target in _module_imports(path, package):
            for candidate in names:
                    if target == candidate:
                        graph[name].add(candidate)
    visiting, done, stack = set(), set(), []

    def visit(node):
        if node in done:
            return
        if node in visiting:
            cycle = stack[stack.index(node):] + [node]
            pytest.fail("目标模块导入环：" + " -> ".join(cycle))
        visiting.add(node)
        stack.append(node)
        for nxt in graph[node]:
            visit(nxt)
        stack.pop()
        visiting.remove(node)
        done.add(node)

    for node in graph:
        visit(node)


def test_s8_connectors_no_agent_and_approval_worker_no_facade():
    conn_imports = _module_imports(SERVER / "connectors.py", "server")
    assert not any(
        i == "server.agent" or i.startswith("server.agent.")
        for i in conn_imports)
    if (SERVER / "inbound_chat.py").is_file():
        inbound = _module_imports(SERVER / "inbound_chat.py", "server")
        assert not any(i == "server.connectors.deliver_inbound"
                       for i in inbound)
    worker = _module_imports(SERVER / "approval_worker.py", "server")
    assert "server.agent" not in worker


def test_s3_s5_s7_facades_import_and_export_contract():
    from server import agent, orchestration, schedulers

    for name in ("stream_reply", "maybe_reload_custom_tools",
                 "prepare_compaction", "session_lock", "_rebuild_graph",
                 "STATE", "_compact_cache", "FencedCheckpointer"):
        assert hasattr(agent, name), name
    for name in ("validate_definition", "load_definition", "execute",
                 "run_orchestration", "confirm_draft", "STATE", "_pack_tool_meta"):
        assert hasattr(orchestration, name), name
    for name in ("_connect", "_TASKS", "_LOOP_TASK", "is_running",
                 "process_due", "execute_job", "start_loop", "stop_loop"):
        assert hasattr(schedulers, name), name


def test_s5_s7_owner_monkeypatch_visible_through_facade(monkeypatch):
    from server import agent, orchestration, schedulers
    from server.agent import streaming
    from server.schedulers import schema
    from server.orchestration import execution

    fake_stream = object()
    monkeypatch.setattr(streaming, "stream_reply", fake_stream)
    assert streaming.stream_reply is fake_stream
    assert agent.stream_reply is fake_stream

    fake_connect = object()
    monkeypatch.setattr(schema, "_connect", fake_connect)
    assert schema._connect is fake_connect
    assert schedulers._connect is fake_connect

    fake_execute = object()
    monkeypatch.setattr(execution, "execute", fake_execute)
    assert execution.execute is fake_execute
    assert orchestration.execute is fake_execute


def test_s12_static_assets_allowlist(client_factory):
    from server import config

    with client_factory() as api:
        js = api.get("/assets/chat/main.js")
        css = api.get("/assets/console/console.css")
        traversal = api.get("/assets/../main.py")
        unknown_ext = api.get("/assets/chat/nope.txt")
        directory = api.get("/assets/chat/")
        missing = api.get("/assets/chat/not-there.js")
        for response in (js, css):
            assert response.status_code == 200
        assert js.headers.get("cache-control") == "no-store"
        assert traversal.status_code == 404
        assert unknown_ext.status_code == 404
        assert directory.status_code == 404
        assert missing.status_code == 404
        assert api.get("/").status_code == 200
        assert api.get("/console").status_code == 200
        assert api.get("/tokens.css").status_code == 200


def test_s12_static_assets_reject_symlink_escape(client_factory, tmp_path):
    assets = ROOT / "web" / "assets" / "chat"
    if not assets.is_dir():
        pytest.skip("资产目录尚未创建")
    link = tmp_path / "escape.js"
    link.write_text("escape", encoding="utf-8")
    target = assets / "_escape_probe.js"
    try:
        target.symlink_to(link)
    except (OSError, NotImplementedError):
        pytest.skip("当前文件系统不支持符号链接")
    try:
        with client_factory() as api:
            response = api.get("/assets/chat/_escape_probe.js")
        assert response.status_code == 404
    finally:
        target.unlink(missing_ok=True)
