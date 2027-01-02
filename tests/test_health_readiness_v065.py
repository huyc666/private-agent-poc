"""v0.65 liveness/readiness 验收（spec: docs/specs/health-readiness-v0.65.md）。

覆盖 S1-S12：轻量 liveness、分项 readiness、按部署形态裁剪必检项、
失败/超时/恢复与未认证信息最小化。
"""
import time

import pytest

from server import approval_worker, config, custom_tools, db, file_assets
from server.schedulers import runtime as schedulers_runtime


CHECK_NAMES = {
    "state_db", "usage_db", "checkpointer", "file_assets",
    "model", "sandbox", "scheduler", "approval_worker",
}


def _rd():
    """惰性导入：红测试阶段模块不存在时逐用例报 ModuleNotFoundError。"""
    from server import readiness
    return readiness


def _all_ok(monkeypatch):
    from server import schedulers

    monkeypatch.setattr(db, "probe", lambda database: True)
    monkeypatch.setattr(
        file_assets, "check_roots",
        lambda: {prefix: "ok" for prefix in file_assets.ASSET_PREFIXES})
    monkeypatch.setattr(schedulers_runtime, "is_running", lambda: True, raising=False)
    monkeypatch.setattr(
        approval_worker, "is_running", lambda: True, raising=False)
    monkeypatch.setattr(config, "MOCK_LLM", True)
    monkeypatch.setattr(config, "CHECKPOINTER", "memory")
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", True)
    monkeypatch.setattr(config, "CUSTOM_TOOLS_EXEC", "local")


def _assert_checks_contract(body):
    assert set(body) == {"status", "file_assets", "checks"}
    assert set(body["checks"]) == CHECK_NAMES
    for name, item in body["checks"].items():
        assert set(item) == {"required", "status"}, name
        assert isinstance(item["required"], bool)
        assert item["status"] in {"ok", "unavailable", "disabled"}


# ---------------------------------------------------------------- S1

def test_s1_liveness_is_dependency_free(client_factory, monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("liveness 不得访问业务依赖")

    monkeypatch.setattr(db, "probe", boom)
    monkeypatch.setattr(file_assets, "check_roots", boom)
    with client_factory() as api:
        response = api.get("/api/liveness")

    assert response.status_code == 200
    assert response.json() == {"status": "alive"}
    assert response.headers.get("cache-control") == "no-store"


# ---------------------------------------------------------------- S2

def test_s2_all_required_checks_pass(client_factory, monkeypatch):
    _all_ok(monkeypatch)
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 200
    body = response.json()
    _assert_checks_contract(body)
    assert body["status"] == "ready"
    assert body["file_assets"] == "ok"
    assert body["checks"]["state_db"] == {"required": True, "status": "ok"}
    assert body["checks"]["usage_db"] == {"required": True, "status": "ok"}
    assert body["checks"]["file_assets"] == {"required": True, "status": "ok"}


# ---------------------------------------------------------------- S3/S4

def test_s3_state_db_failure_is_not_ready(client_factory, monkeypatch):
    _all_ok(monkeypatch)
    monkeypatch.setattr(db, "probe", lambda database: database != "state")
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 503
    body = response.json()
    _assert_checks_contract(body)
    assert body["status"] == "not_ready"
    assert body["checks"]["state_db"] == {
        "required": True, "status": "unavailable"}


def test_s4_usage_db_failure_is_not_ready(client_factory, monkeypatch):
    _all_ok(monkeypatch)
    monkeypatch.setattr(db, "probe", lambda database: database != "usage")
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 503
    body = response.json()
    assert body["checks"]["state_db"]["status"] == "ok"
    assert body["checks"]["usage_db"] == {
        "required": True, "status": "unavailable"}


# ---------------------------------------------------------------- S5

def test_s5_file_asset_failure_is_not_ready(client_factory, monkeypatch):
    _all_ok(monkeypatch)
    roots = {prefix: "ok" for prefix in file_assets.ASSET_PREFIXES}
    roots["uploads"] = "unavailable"
    monkeypatch.setattr(file_assets, "check_roots", lambda: roots)
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 503
    body = response.json()
    assert body["file_assets"] == "uploads"
    assert body["checks"]["file_assets"] == {
        "required": True, "status": "unavailable"}


# ---------------------------------------------------------------- S6

def test_s6_postgres_checkpointer_failure_is_not_ready(
        client_factory, monkeypatch):
    _all_ok(monkeypatch)
    monkeypatch.setattr(config, "CHECKPOINTER", "postgres")
    monkeypatch.setattr(db, "probe_postgres", lambda url: False, raising=False)
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 503
    body = response.json()
    assert body["checks"]["checkpointer"] == {
        "required": True, "status": "unavailable"}


def test_s6_memory_checkpointer_is_disabled(client_factory, monkeypatch):
    _all_ok(monkeypatch)
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 200
    assert response.json()["checks"]["checkpointer"] == {
        "required": False, "status": "disabled"}


# ---------------------------------------------------------------- S7

def test_s7_live_model_failure_is_not_ready(client_factory, monkeypatch):
    _all_ok(monkeypatch)
    readiness = _rd()
    monkeypatch.setattr(readiness, "probe_model", lambda: False)
    with client_factory() as api:
        monkeypatch.setattr(config, "MOCK_LLM", False)
        response = api.get("/api/readiness")

    assert response.status_code == 503
    body = response.json()
    assert body["checks"]["model"] == {
        "required": True, "status": "unavailable"}


def test_s7_mock_model_is_disabled(client_factory, monkeypatch):
    _all_ok(monkeypatch)
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 200
    assert response.json()["checks"]["model"] == {
        "required": False, "status": "disabled"}


# ---------------------------------------------------------------- S8

def test_s8_required_sandbox_failure_is_not_ready(
        client_factory, monkeypatch):
    _all_ok(monkeypatch)
    monkeypatch.setattr(config, "CUSTOM_TOOLS_EXEC", "sandbox")
    monkeypatch.setattr(
        custom_tools, "sandbox_reachable", lambda force=False: False,
        raising=False)
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 503
    body = response.json()
    assert body["checks"]["sandbox"] == {
        "required": True, "status": "unavailable"}


def test_s8_local_sandbox_is_disabled(client_factory, monkeypatch):
    _all_ok(monkeypatch)
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 200
    assert response.json()["checks"]["sandbox"] == {
        "required": False, "status": "disabled"}


def test_s8_auto_sandbox_failure_is_not_required(
        client_factory, monkeypatch):
    _all_ok(monkeypatch)
    monkeypatch.setattr(config, "CUSTOM_TOOLS_EXEC", "auto")
    monkeypatch.setattr(
        custom_tools, "sandbox_reachable", lambda force=False: False,
        raising=False)
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"]["sandbox"] == {
        "required": False, "status": "unavailable"}


# ---------------------------------------------------------------- S9

def test_s9_scheduler_stopped_is_not_ready(client_factory, monkeypatch):
    from server import schedulers

    _all_ok(monkeypatch)
    monkeypatch.setattr(schedulers_runtime, "is_running", lambda: False)
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 503
    body = response.json()
    assert body["checks"]["scheduler"] == {
        "required": True, "status": "unavailable"}


def test_s9_approval_worker_stopped_is_not_ready(
        client_factory, monkeypatch):
    _all_ok(monkeypatch)
    monkeypatch.setattr(approval_worker, "is_running", lambda: False)
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 503
    body = response.json()
    assert body["checks"]["approval_worker"] == {
        "required": True, "status": "unavailable"}


def test_s9_scheduler_disabled_is_not_required(client_factory, monkeypatch):
    from server import schedulers

    _all_ok(monkeypatch)
    monkeypatch.setattr(config, "SCHEDULER_ENABLED", False)
    monkeypatch.setattr(schedulers_runtime, "is_running", lambda: False)
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 200
    assert response.json()["checks"]["scheduler"] == {
        "required": False, "status": "disabled"}


# ---------------------------------------------------------------- S10

def test_s10_readiness_total_timeout_bounds_request(
        client_factory, monkeypatch):
    _all_ok(monkeypatch)
    monkeypatch.setattr(config, "READINESS_CHECK_TIMEOUT", 0.05)
    monkeypatch.setattr(config, "READINESS_TOTAL_TIMEOUT", 0.20)
    monkeypatch.setattr(db, "probe", lambda database: time.sleep(0.5) or True)
    with client_factory() as api:
        started = time.monotonic()
        response = api.get("/api/readiness")
        elapsed = time.monotonic() - started

    assert response.status_code == 503
    assert elapsed < 2.0
    assert response.json()["checks"]["state_db"]["status"] == "unavailable"


# ---------------------------------------------------------------- S11

def test_s11_unauthenticated_response_has_no_internal_details(
        client_factory, monkeypatch, tmp_path):
    _all_ok(monkeypatch)

    def broken(database):
        raise RuntimeError(
            f"postgresql://user:secret@host/db at {tmp_path} SELECT 1")

    monkeypatch.setattr(db, "probe", broken)
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 503
    _assert_checks_contract(response.json())
    for forbidden in (
            "postgresql://", "secret", str(tmp_path),
            "Traceback", "SELECT 1", "RuntimeError"):
        assert forbidden not in response.text


# ---------------------------------------------------------------- S12

def test_s12_optional_telemetry_does_not_affect_readiness(
        client_factory, monkeypatch):
    from server import telemetry

    _all_ok(monkeypatch)
    monkeypatch.setattr(config, "LANGFUSE_ENABLED", True, raising=False)

    def boom():
        raise RuntimeError("langfuse unreachable")

    monkeypatch.setattr(telemetry, "get_client", boom)
    with client_factory() as api:
        response = api.get("/api/readiness")

    assert response.status_code == 200
    body = response.json()
    assert "telemetry" not in body["checks"]
    assert "langfuse" not in response.text.lower()
