"""PLAN 24.5 · bootstrap 拆分契约：启动/关闭顺序、失败回滚、readiness 语义与边界。"""
from __future__ import annotations

import ast
import asyncio
import logging
from pathlib import Path

import pytest

from server import (agent, approval_worker, audit, auth, capacity_metrics,
                    config, connectors, custom_tools, db, errorlog, file_assets,
                    instance, ldap_auth, memories, packs, readiness, schedulers,
                    telemetry)
from server import bootstrap
from server import sandbox_build
from server.bootstrap import StartupState, lifespan
from server.bootstrap import (config_warnings, foundation, integrations,
                              migrations, sampling, storage, teardown, workers)
from server.bootstrap.foundation import start_logging
from server.bootstrap.sampling import start_sampling
from server.bootstrap.storage import start_storage
from server.bootstrap.teardown import shutdown as boot_shutdown
from server.bootstrap.workers import start_workers
from server.schedulers import runtime as schedulers_runtime
from server.auth import users as auth_users
from server.auth import identity as auth_identity
from server.packs import registry as packs_registry
from server.agent import runtime as agent_runtime
from server.agent import checkpointer as agent_checkpointer
from server.schedulers import claims as schedulers_claims

ROOT = Path(__file__).resolve().parents[1]


class Wire:
    """把 lifespan 的全部协作者换成记录器，可注入失败与开关。"""

    def __init__(self, monkeypatch):
        self.events: list[str] = []
        self.fail: dict[str, BaseException] = {}
        self.register_ok = True
        self.running = {"scheduler": False, "approval": False}
        self._mp = monkeypatch

    def rec(self, name, result=None, attr=None):
        def fn(*args, **kwargs):
            self.events.append(name)
            if name in self.fail:
                raise self.fail[name]
            if attr is not None:
                self.running[attr] = result
            return result
        return fn

    def arec(self, name, result=None, attr=None):
        async def fn(*args, **kwargs):
            self.events.append(name)
            if name in self.fail:
                raise self.fail[name]
            if attr is not None:
                self.running[attr] = result
            return result
        return fn

    def install(self):
        mp = self._mp
        self.events = []
        self.fail = {}
        self.register_ok = True
        self.running = {"scheduler": False, "approval": False}

        real_create_task = asyncio.create_task
        events = self.events

        def record_create_task(coro, *, name=None):
            cname = name or getattr(getattr(coro, "cr_code", None), "co_name", "task")
            events.append(f"create_task:{cname}")
            return real_create_task(coro, name=name)

        mp.setattr(asyncio, "create_task", record_create_task)
        mp.setattr(errorlog, "setup", self.rec("errorlog.setup"))
        mp.setattr(errorlog, "shutdown", self.rec("errorlog.shutdown"))
        mp.setattr(instance, "register", self._register)
        mp.setattr(instance, "INSTANCE_HEARTBEAT_INTERVAL", 10 ** 6)
        mp.setattr(instance, "release_lease", self.rec("instance.release_lease"))
        mp.setattr(instance, "stop", self.rec("instance.stop"))
        mp.setattr(instance, "db_now", self.rec("instance.db_now", 1000))
        mp.setattr(instance, "dead_ids", self.rec("instance.dead_ids", {"other"}))
        mp.setattr(config, "STATE_BACKEND", "postgres")
        mp.setattr(auth_users, "bootstrap_admin", self.rec("auth.bootstrap_admin"))
        mp.setattr(auth_identity, "enabled", lambda: False)
        mp.setattr(audit, "init", self.rec("audit.init"))
        mp.setattr(memories, "cleanup_expired", self.rec("memories.cleanup_expired"))
        mp.setattr(packs_registry, "load_disabled_packs", self.rec("packs.load_disabled_packs"))
        mp.setattr(file_assets, "ensure_local_roots",
                   self.rec("file_assets.ensure_local_roots"))
        mp.setattr(storage, "_migrate_legacy_file_dirs",
                   self.rec("storage._migrate_legacy_file_dirs"))
        mp.setattr(storage, "_migrate_scope_dirs",
                   self.rec("storage._migrate_scope_dirs"))
        mp.setattr(ldap_auth, "enabled", lambda: False)
        mp.setattr(config, "CONNECTORS_ENABLED", True)
        mp.setattr(connectors, "list_connectors",
                   self.rec("connectors.list_connectors", []))
        mp.setattr(config, "SANDBOX_AUTO_BUILD", True)
        mp.setattr(config, "SANDBOX_URL", "http://sandbox.invalid")
        mp.setattr(sandbox_build, "build_image",
                   self.rec("sandbox_build.build_image", {"status": "ok", "message": "ok"}))
        mp.setattr(agent_runtime, "build_agent", self.arec("agent.build_agent"))
        mp.setattr(agent_checkpointer, "close_checkpointer", self.arec("agent.close_checkpointer"))
        mp.setattr(schedulers_claims, "recover_orphaned_runs",
                   self.rec("schedulers.recover_orphaned_runs"))
        mp.setattr(schedulers_runtime, "start_loop",
                   self.rec("schedulers.start_loop", True, attr="scheduler"))
        mp.setattr(schedulers_runtime, "stop_loop",
                   self.arec("schedulers.stop_loop", False, attr="scheduler"))
        mp.setattr(approval_worker, "start_loop",
                   self.rec("approval_worker.start_loop", True, attr="approval"))
        mp.setattr(approval_worker, "stop_loop",
                   self.arec("approval_worker.stop_loop", False, attr="approval"))
        mp.setattr(capacity_metrics, "start_loop_sampler",
                   self.arec("capacity_metrics.start_loop_sampler"))
        mp.setattr(capacity_metrics, "stop_loop_sampler",
                   self.arec("capacity_metrics.stop_loop_sampler"))
        mp.setattr(telemetry, "flush", self.rec("telemetry.flush"))
        return self

    def _register(self):
        self.events.append("instance.register")
        if "instance.register" in self.fail:
            raise self.fail["instance.register"]
        return self.register_ok


STARTUP_SEQUENCE = [
    "errorlog.setup",
    "instance.register",
    "create_task:instance-heartbeat",
    "auth.bootstrap_admin",
    "audit.init",
    "memories.cleanup_expired",
    "packs.load_disabled_packs",
    "file_assets.ensure_local_roots",
    "storage._migrate_legacy_file_dirs",
    "storage._migrate_scope_dirs",
    "connectors.list_connectors",
    "sandbox_build.build_image",
    "agent.build_agent",
    "create_task:_approval_scan_loop",
    "instance.db_now",
    "instance.dead_ids",
    "schedulers.recover_orphaned_runs",
    "schedulers.start_loop",
    "approval_worker.start_loop",
    "capacity_metrics.start_loop_sampler",
]

SHUTDOWN_SEQUENCE = [
    "capacity_metrics.stop_loop_sampler",
    "approval_worker.stop_loop",
    "schedulers.stop_loop",
    "instance.release_lease",
    "instance.stop",
    "telemetry.flush",
    "agent.close_checkpointer",
    "errorlog.shutdown",
]


def _startup_events(events):
    return [e for e in events if e not in (
        "capacity_metrics.stop_loop_sampler", "approval_worker.stop_loop",
        "schedulers.stop_loop", "instance.release_lease", "instance.stop",
        "telemetry.flush", "agent.close_checkpointer", "errorlog.shutdown")]


def test_ac1_startup_order_and_shutdown_order(monkeypatch):
    w = Wire(monkeypatch).install()

    async def main():
        async with lifespan(None):
            pass

    asyncio.run(main())
    assert _startup_events(w.events) == STARTUP_SEQUENCE
    tail = w.events[w.events.index("capacity_metrics.start_loop_sampler") + 1:
                    w.events.index("errorlog.shutdown") + 1]
    assert tail[0] == "capacity_metrics.stop_loop_sampler"
    assert [e for e in tail if e in SHUTDOWN_SEQUENCE] == SHUTDOWN_SEQUENCE


def test_ac1_cluster_false_skips_workers_but_starts_sampler(monkeypatch):
    w = Wire(monkeypatch).install()
    w.register_ok = False

    async def main():
        async with lifespan(None):
            pass

    asyncio.run(main())
    assert "instance.register" in w.events
    assert not any(e.startswith("create_task:") for e in w.events)
    assert "schedulers.recover_orphaned_runs" not in w.events
    assert "schedulers.start_loop" not in w.events
    assert "approval_worker.start_loop" not in w.events
    assert "instance.stop" not in w.events
    assert "capacity_metrics.start_loop_sampler" in w.events
    assert "capacity_metrics.stop_loop_sampler" in w.events
    # 正常关闭 S4 无条件释放租约
    assert "instance.release_lease" in w.events


@pytest.mark.parametrize("fail_at, expect_rollback", [
    ("auth.bootstrap_admin", [
        "instance.release_lease", "instance.stop", "errorlog.shutdown"]),
    ("agent.build_agent", [
        "instance.release_lease", "instance.stop", "errorlog.shutdown"]),
    ("schedulers.start_loop", [
        "instance.release_lease", "instance.stop", "telemetry.flush",
        "agent.close_checkpointer", "errorlog.shutdown"]),
    ("capacity_metrics.start_loop_sampler", [
        "approval_worker.stop_loop", "schedulers.stop_loop",
        "instance.release_lease", "instance.stop", "telemetry.flush",
        "agent.close_checkpointer", "errorlog.shutdown"]),
])
def test_ac3_startup_failure_rolls_back_started_resources(
        monkeypatch, fail_at, expect_rollback):
    w = Wire(monkeypatch).install()
    boom = RuntimeError(f"boom at {fail_at}")
    w.fail[fail_at] = boom

    async def main():
        async with lifespan(None):
            raise AssertionError("yield 不应到达")

    with pytest.raises(RuntimeError) as ei:
        asyncio.run(main())
    assert ei.value is boom
    after = w.events[w.events.index(fail_at) + 1:]
    assert [e for e in after if e in expect_rollback or e in (
        "capacity_metrics.stop_loop_sampler",)] == expect_rollback
    # 「已启动才清理」：失败点之前的采样器未启动，不得调用 stop_loop_sampler
    if fail_at == "capacity_metrics.start_loop_sampler":
        assert "capacity_metrics.stop_loop_sampler" not in w.events
    if fail_at == "auth.bootstrap_admin":
        assert "telemetry.flush" not in w.events


def test_ac3_rollback_continues_when_cleanup_fails_and_keeps_original(
        monkeypatch, caplog):
    w = Wire(monkeypatch).install()
    original = RuntimeError("startup failed")
    w.fail["capacity_metrics.start_loop_sampler"] = original
    w.fail["approval_worker.stop_loop"] = ValueError("cleanup failed")
    with caplog.at_level(logging.WARNING, logger="server.main"):
        async def main():
            async with lifespan(None):
                pass
        with pytest.raises(RuntimeError) as ei:
            asyncio.run(main())
    assert ei.value is original
    assert "schedulers.stop_loop" in w.events
    assert "agent.close_checkpointer" in w.events
    assert "errorlog.shutdown" in w.events
    assert any("清理失败 approval_worker.stop_loop: ValueError" in r.message
               for r in caplog.records)
    # 阶段失败 ERROR 日志不含异常文本
    errs = [r for r in caplog.records if r.levelno == logging.ERROR
            and "启动阶段 start_sampling" in r.message]
    assert errs and "startup failed" not in errs[0].message


def test_ac3_cancelled_error_is_not_swallowed(monkeypatch):
    w = Wire(monkeypatch).install()
    w.fail["agent.build_agent"] = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        async def main():
            async with lifespan(None):
                pass
        asyncio.run(main())
    assert "errorlog.shutdown" in w.events


def _wire_readiness(monkeypatch, running):
    monkeypatch.setattr(db, "probe", lambda kind: True)
    monkeypatch.setattr(file_assets, "check_roots",
                        lambda: {p: "ok" for p in file_assets.ASSET_PREFIXES})
    monkeypatch.setattr(config, "MOCK_LLM", True)
    monkeypatch.setattr(config, "CHECKPOINTER", "sqlite")
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", True)
    monkeypatch.setattr(schedulers_runtime, "multi_worker", lambda: False)
    monkeypatch.setattr(schedulers_runtime, "is_running", lambda: running["scheduler"])
    monkeypatch.setattr(approval_worker, "is_running", lambda: running["approval"])
    monkeypatch.setattr(custom_tools, "exec_mode_config", lambda: "local")


def test_ac4_partial_bootstrap_readiness_is_503(monkeypatch):
    w = Wire(monkeypatch).install()
    running = {"scheduler": False, "approval": False}
    _wire_readiness(monkeypatch, running)

    async def main():
        start_logging()
        await start_storage()
        code, body = await readiness.snapshot()
        assert code == 503
        assert body["checks"]["scheduler"] == {"required": True, "status": "unavailable"}
        assert body["checks"]["approval_worker"] == {
            "required": True, "status": "unavailable"}

    asyncio.run(main())
    assert w.events[0] == "errorlog.setup"


def test_ac4_cluster_false_full_lifespan_readiness_503(monkeypatch):
    w = Wire(monkeypatch).install()
    w.register_ok = False
    _wire_readiness(monkeypatch, w.running)

    async def main():
        async with lifespan(None):
            code, body = await readiness.snapshot()
            assert code == 503
            assert body["checks"]["scheduler"]["status"] == "unavailable"
            assert body["checks"]["approval_worker"]["status"] == "unavailable"

    asyncio.run(main())
    assert "capacity_metrics.start_loop_sampler" in w.events


def test_ac4_workers_running_readiness_200_then_shutdown_503(monkeypatch):
    w = Wire(monkeypatch).install()
    _wire_readiness(monkeypatch, w.running)

    async def main():
        state = StartupState(cluster_ok=True)
        await start_workers(state)
        await start_sampling(state)
        code, body = await readiness.snapshot()
        assert code == 200 and body["status"] == "ready"
        assert body["checks"]["scheduler"]["status"] == "ok"
        assert body["checks"]["approval_worker"]["status"] == "ok"
        await boot_shutdown(state)
        assert schedulers.is_running() is False
        assert approval_worker.is_running() is False
        code, body = await readiness.snapshot()
        assert code == 503

    asyncio.run(main())


def test_ac5_reexport_identity_and_logger_names():
    from server import main as server_main
    assert server_main.lifespan is bootstrap.lifespan
    assert server_main._warn_sqlite_multi_instance is \
        foundation._warn_sqlite_multi_instance
    assert server_main._warn_ldap_weak_transport is \
        config_warnings._warn_ldap_weak_transport
    assert server_main._migrate_legacy_file_dirs is \
        migrations._migrate_legacy_file_dirs
    assert server_main._migrate_scope_dirs is migrations._migrate_scope_dirs
    for mod in (foundation, storage, migrations, config_warnings, integrations,
                workers, sampling, teardown):
        if hasattr(mod, "logger"):
            assert mod.logger.name == "server.main"


def _imports_of(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names.update(f"{node.module}.{a.name}" for a in node.names)
    return names


def test_ac5_ac10_module_boundaries():
    for path in (ROOT / "server" / "routes").glob("*.py"):
        for name in _imports_of(path):
            assert name != "server.main" and not name.startswith("server.main."), path
            assert not name.startswith("server.bootstrap"), path
    for path in (ROOT / "server" / "bootstrap").glob("*.py"):
        for name in _imports_of(path):
            assert not name.startswith("server.routes"), path
            assert name != "server.main" and not name.startswith("server.main."), path
        text = path.read_text(encoding="utf-8")
        assert "_FacadeModule" not in text and "def __getattr__" not in text
    assert not (ROOT / "server" / "bootstrap" / "_FacadeModule.py").exists()
