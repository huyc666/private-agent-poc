"""生产就绪自检测试（v0.30.0，spec：docs/specs/production-preflight-v0.30.0.md）。

覆盖：结果模型与计数、单点置坏的 fail/warn 判定、配置组合矩阵、
日志/存储目录异常、网络探测（本地 stub）、CLI 退出码与 JSON 输出、
admin 端点鉴权与审计。
"""
import json
import os
import subprocess
import sys
import threading
import hashlib
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import yaml

from server import audit, auth, config, connectors, packsign, preflight
from server.packs import registry as packs_registry
from server.packs import store as packs_store

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CLI = PROJECT_ROOT / "tools" / "preflight.py"


# ---------------------------------------------------------------- 夹具

@pytest.fixture
def gateway(tmp_path, monkeypatch):
    """把网关配置指到临时文件，避免读到仓库里的真实 litellm 配置。"""
    path = tmp_path / "litellm_config.yaml"
    monkeypatch.setattr(preflight, "_GATEWAY_CONFIG", path, raising=False)

    def _write(data: dict | None) -> Path:
        if data is None:
            if path.exists():
                path.unlink()
        else:
            path.write_text(yaml.safe_dump(data, allow_unicode=True,
                                           sort_keys=False), encoding="utf-8")
        return path

    return _write


@pytest.fixture
def prod_env(tmp_path, monkeypatch, gateway):
    """一份「生产就绪」的配置基线；用例在它之上单点置坏。"""
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    for name, value in {
        "MOCK_LLM": False,
        "LLM_BASE_URL": "http://127.0.0.1:8000/v1",
        "LLM_API_KEY": "EMPTY",
        "MODEL_NAME": "qwen-27b",
        "CONTEXT_MAX_TOKENS": 32768,
        "AUTH_ENABLED": True,
        "AUTH_COOKIE_SECURE": True,
        "AUTH_BOOTSTRAP_ADMIN": "",
        "AUTH_IDENTITY_HEADER": "",
        "AUTH_PROXY_ALLOWED_IPS": "",
        "AUTH_IDENTITY_DEPARTMENT_HEADER": "",
        "PACK_SIGNING_KEY": "unit-test-signing-key",
        # 生产必配沙箱；网络类检查在 network=False 下会 skip，不会真连
        "SANDBOX_URL": "http://127.0.0.1:9001",
        "SANDBOX_AUTH_TOKEN": "unit-test-sandbox-token",
        "LDAP_ENABLED": False,
        # 单机 SQLite：避免用例真连 Postgres（db.state_backend 仅 warn，不影响 ok）
        "STATE_BACKEND": "sqlite",
        "CHECKPOINTER": "postgres",
        "LOG_FILE_ENABLED": True,
        "LOG_DIR": str(tmp_path / "logs"),
        "LOG_RETENTION_DAYS": 7,
    }.items():
        monkeypatch.setattr(config, name, value, raising=False)
    backup_dir = tmp_path / "backups"
    backup_set = backup_dir / "pap-pg-20261212T000000Z"
    backup_set.mkdir(parents=True)
    payload = b"preflight-test-dump"
    (backup_set / "agent_poc.dump").write_bytes(payload)
    verified_at = datetime.now(timezone.utc).isoformat()
    (backup_set / "manifest.json").write_text(json.dumps({
        "format": "pap-pg-backup/1",
        "backup_id": "20261212T000000Z",
        "created_at": verified_at,
        "databases": [{
            "name": "agent_poc",
            "dump": "agent_poc.dump",
            "bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
        }],
        "verification": {"status": "passed", "verified_at": verified_at},
    }, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(config, "BACKUP_DIR", backup_dir, raising=False)
    gateway({"general_settings": {"master_key": "a-real-random-master-key"},
             "model_list": [{"model_name": "qwen-27b"}],
             "router_settings": {}})
    auth.add_user("root", role="admin")
    return config


def _by_id(result: dict) -> dict:
    return {c["id"]: c for c in result["checks"]}


def _one(cid: str, network: bool = False) -> dict:
    """只跑单个检查，返回该项。"""
    result = preflight.run(checks=[cid], network=network)
    assert len(result["checks"]) == 1
    return result["checks"][0]


# ---------------------------------------------------------------- 结果模型

def test_baseline_all_checks_and_no_fail(prod_env):
    result = preflight.run(network=False)
    ids = [c["id"] for c in result["checks"]]
    assert ids == list(preflight.CHECK_IDS)
    assert result["ok"] is True, [c for c in result["checks"]
                                  if c["status"] == "fail"]
    assert result["counts"]["fail"] == 0
    for item in result["checks"]:
        assert set(item) == {"id", "group", "level", "status",
                             "title", "detail", "hint"}
        assert item["status"] in ("pass", "warn", "fail", "skip")
        assert item["level"] in ("fail", "warn", "info")
    assert result["counts"]["pass"] + result["counts"]["warn"] \
        + result["counts"]["fail"] + result["counts"]["skip"] \
        == len(result["checks"])
    assert isinstance(result["duration_ms"], int)


def test_run_subset_only_executes_requested(prod_env):
    result = preflight.run(checks=["llm.mock", "paths.data"], network=False)
    assert [c["id"] for c in result["checks"]] == ["llm.mock", "paths.data"]


def test_checker_exception_becomes_fail(prod_env, monkeypatch):
    def _boom(_network):
        raise RuntimeError("boom")

    patched = [("llm.mock", "模型", "fail", _boom)]
    monkeypatch.setattr(preflight, "CHECKS", patched, raising=False)
    item = _one("llm.mock")
    assert item["status"] == "fail"
    assert "RuntimeError" in item["detail"]


# ---------------------------------------------------------------- 模型

def test_mock_llm_fails(prod_env, monkeypatch):
    monkeypatch.setattr(config, "MOCK_LLM", True, raising=False)
    assert _one("llm.mock")["status"] == "fail"
    # Mock 模式下认证缺失只算 warn（开发期可接受）
    monkeypatch.setattr(config, "AUTH_ENABLED", False, raising=False)
    assert _one("auth.enabled")["status"] == "warn"


def test_auth_disabled_with_real_model_fails(prod_env, monkeypatch):
    monkeypatch.setattr(config, "AUTH_ENABLED", False, raising=False)
    assert _one("auth.enabled")["status"] == "fail"


def test_llm_base_url_invalid(prod_env, monkeypatch):
    monkeypatch.setattr(config, "LLM_BASE_URL", "not-a-url", raising=False)
    assert _one("llm.base_url")["status"] == "fail"


def test_deepseek_small_context_warns(prod_env, monkeypatch):
    monkeypatch.setattr(config, "MODEL_NAME", "deepseek-v4-pro", raising=False)
    assert _one("llm.context_window")["status"] == "warn"
    monkeypatch.setattr(config, "CONTEXT_MAX_TOKENS", 131072, raising=False)
    assert _one("llm.context_window")["status"] == "pass"


def test_safe_url_strips_credentials_and_query():
    shown = preflight._safe_url("https://user:pass@example.com:8443/v1?key=abc")
    assert shown == "https://example.com:8443/v1"
    assert preflight._safe_url("") == ""
    assert preflight._safe_url("http://[::1]:8000/v1") == "http://[::1]:8000/v1"


# ---------------------------------------------------------------- 认证

def test_admin_exists_requires_admin(prod_env):
    assert _one("auth.admin_exists")["status"] == "pass"
    auth.revoke_user("root")
    item = _one("auth.admin_exists")
    assert item["status"] == "fail"


def test_cookie_secure(prod_env, monkeypatch):
    monkeypatch.setattr(config, "AUTH_COOKIE_SECURE", False, raising=False)
    assert _one("auth.cookie_secure")["status"] == "fail"
    monkeypatch.setattr(config, "AUTH_ENABLED", False, raising=False)
    assert _one("auth.cookie_secure")["status"] == "skip"


def test_sso_header_requires_whitelist(prod_env, monkeypatch):
    monkeypatch.setattr(config, "AUTH_IDENTITY_HEADER", "X-Auth-User",
                        raising=False)
    assert _one("auth.sso_whitelist")["status"] == "fail"
    monkeypatch.setattr(config, "AUTH_PROXY_ALLOWED_IPS", "127.0.0.1/32",
                        raising=False)
    assert _one("auth.sso_whitelist")["status"] == "pass"
    monkeypatch.setattr(config, "AUTH_IDENTITY_HEADER", "", raising=False)
    assert _one("auth.sso_whitelist")["status"] == "warn"


def test_department_header_requires_identity_header(prod_env, monkeypatch):
    monkeypatch.setattr(config, "AUTH_IDENTITY_DEPARTMENT_HEADER",
                        "X-Auth-Dept", raising=False)
    assert _one("auth.dept_header")["status"] == "fail"
    monkeypatch.setattr(config, "AUTH_IDENTITY_HEADER", "X-Auth-User",
                        raising=False)
    assert _one("auth.dept_header")["status"] == "pass"


def test_bootstrap_admin_leftover_warns(prod_env, monkeypatch):
    monkeypatch.setattr(config, "AUTH_BOOTSTRAP_ADMIN", "boss", raising=False)
    assert _one("auth.bootstrap_admin")["status"] == "warn"


# ---------------------------------------------------------------- 密钥

def test_pack_signing_empty_fails(prod_env, monkeypatch):
    monkeypatch.setattr(config, "PACK_SIGNING_KEY", "", raising=False)
    assert _one("secrets.pack_signing")["status"] == "fail"


def test_sandbox_token(prod_env, monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_URL", "", raising=False)
    assert _one("secrets.sandbox_token")["status"] == "skip"
    monkeypatch.setattr(config, "SANDBOX_URL", "http://127.0.0.1:9001",
                        raising=False)
    monkeypatch.setattr(config, "SANDBOX_AUTH_TOKEN", "", raising=False)
    assert _one("secrets.sandbox_token")["status"] == "fail"
    monkeypatch.setattr(config, "SANDBOX_AUTH_TOKEN", "shared-token",
                        raising=False)
    assert _one("secrets.sandbox_token")["status"] == "pass"


def test_gateway_default_key_fails(prod_env, gateway):
    gateway({"general_settings": {"master_key": "sk-poc-gateway"}})
    assert _one("secrets.gateway_master_key")["status"] == "fail"


def test_gateway_empty_master_key_fails(prod_env, gateway):
    gateway({"general_settings": {"master_key": ""}})
    assert _one("secrets.gateway_master_key")["status"] == "fail"


def test_gateway_missing_config_skips(prod_env, gateway):
    gateway(None)
    assert _one("secrets.gateway_master_key")["status"] == "skip"
    assert _one("residual.gateway_fallback")["status"] == "skip"


def test_gateway_cloud_fallback_fails(prod_env, gateway):
    gateway({"general_settings": {"master_key": "real-key"},
             "model_list": [{"model_name": "qwen-27b"},
                            {"model_name": "deepseek-chat"}],
             "router_settings": {"fallbacks": [{"qwen-27b": ["deepseek-chat"]}]}})
    assert _one("residual.gateway_fallback")["status"] == "fail"


def test_gateway_fallback_only_fails(prod_env, gateway):
    gateway({"general_settings": {"master_key": "real-key"},
             "model_list": [{"model_name": "qwen-27b"},
                            {"model_name": "qwen-72b"}],
             "router_settings": {"fallbacks": [{"qwen-27b": ["qwen-72b"]}]}})
    assert _one("residual.gateway_fallback")["status"] == "fail"


def test_residual_cloud_key_fails(prod_env, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-should-not-be-here")
    item = _one("residual.deepseek_key")
    assert item["status"] == "fail"
    assert "sk-should-not-be-here" not in json.dumps(item, ensure_ascii=False)


# ---------------------------------------------------------------- 领域包

def _mk_pack(root: Path, name: str, manifest: dict) -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "pack.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    return d


def test_enabled_broken_pack_fails(prod_env, tmp_path):
    _mk_pack(Path(config.PACKS_DIR), "broken",
             {"name": "broken", "version": "0.1.0",
              "description": "缺依赖的包", "core_version": ">=0.1.0",
              "requires_modules": ["no_such_module_xyz"]})
    from server import packs
    packs.invalidate_scan_cache()
    item = _one("packs.status")
    assert item["status"] == "fail"
    assert "broken" in item["detail"]


def test_packs_trust_skipped_without_enforcement(prod_env, monkeypatch):
    monkeypatch.setattr(config, "PACK_SIGNING_KEY", "", raising=False)
    assert _one("packs.trust")["status"] == "skip"


def test_packs_trust_flags_unsigned_pack(prod_env):
    _mk_pack(Path(config.PACKS_DIR), "unsigned",
             {"name": "unsigned", "version": "0.1.0",
              "description": "未签名", "core_version": ">=0.1.0"})
    from server import packs
    packs.invalidate_scan_cache()
    item = _one("packs.trust")
    assert item["status"] == "fail"
    assert "unsigned" in item["detail"]


def test_packs_trust_flags_tampered_pack(prod_env):
    d = _mk_pack(Path(config.PACKS_DIR), "tampered",
                 {"name": "tampered", "version": "0.1.0",
                  "description": "签名后篡改", "core_version": ">=0.1.0"})
    packsign.sign_pack_files(d)
    (d / "pack.yaml").write_text(
        (d / "pack.yaml").read_text(encoding="utf-8")
        + "\n# tampered after signing\n", encoding="utf-8")
    from server import packs
    packs.invalidate_scan_cache()
    item = _one("packs.trust")
    assert item["status"] == "fail"
    assert "tampered" in item["detail"]


def test_no_platform_pack_warns(prod_env):
    assert _one("packs.platform")["status"] == "warn"


# ---------------------------------------------------------------- 连接器

def _write_connector(name: str, data: dict) -> None:
    base = Path(config.CONNECTORS_DIR)
    base.mkdir(parents=True, exist_ok=True)
    (base / f"{name}.json").write_text(
        json.dumps({"name": name, **data}, ensure_ascii=False),
        encoding="utf-8")
    connectors.invalidate_cache()


def test_inbound_connector_without_secret_fails(prod_env, monkeypatch):
    monkeypatch.delenv("PAP_TEST_SECRET", raising=False)
    _write_connector("im-notify", {"type": "http", "enabled": True,
                                   "inbound": {"enabled": True,
                                               "secret_env": "PAP_TEST_SECRET"}})
    item = _one("connectors.inbound_secret")
    assert item["status"] == "fail"
    assert "im-notify" in item["detail"]
    monkeypatch.setenv("PAP_TEST_SECRET", "s3cret")
    assert _one("connectors.inbound_secret")["status"] == "pass"


def test_connector_outbound_url_missing_warns(prod_env):
    _write_connector("no-out", {"type": "http", "enabled": True})
    assert _one("connectors.outbound_url")["status"] == "warn"
    _write_connector("with-out", {"type": "http", "enabled": True,
                                  "outbound": {"url": "http://127.0.0.1:9/hook"}})
    (Path(config.CONNECTORS_DIR) / "no-out.json").unlink()
    connectors.invalidate_cache()
    assert _one("connectors.outbound_url")["status"] == "pass"


# ---------------------------------------------------------------- 目录

def test_ldap_plaintext_fails(prod_env, monkeypatch):
    for name, value in {"LDAP_ENABLED": True,
                        "LDAP_SERVER_URL": "ldap://dc.example.com:389",
                        "LDAP_BASE_DN": "DC=example,DC=com",
                        "LDAP_BIND_DN": "CN=svc,DC=example,DC=com",
                        "LDAP_BIND_PASSWORD": "pw",
                        "LDAP_USER_FILTER": "",
                        "LDAP_TLS_VALIDATE": True}.items():
        monkeypatch.setattr(config, name, value, raising=False)
    assert _one("ldap.tls")["status"] == "fail"
    assert _one("ldap.config")["status"] == "pass"
    assert _one("ldap.tls_validate")["status"] == "pass"

    monkeypatch.setattr(config, "LDAP_SERVER_URL",
                        "ldaps://dc.example.com:636", raising=False)
    assert _one("ldap.tls")["status"] == "pass"
    monkeypatch.setattr(config, "LDAP_TLS_VALIDATE", False, raising=False)
    assert _one("ldap.tls_validate")["status"] == "warn"


def test_ldap_filter_without_placeholder_fails(prod_env, monkeypatch):
    for name, value in {"LDAP_ENABLED": True,
                        "LDAP_SERVER_URL": "ldaps://dc.example.com:636",
                        "LDAP_BASE_DN": "DC=example,DC=com",
                        "LDAP_BIND_DN": "CN=svc,DC=example,DC=com",
                        "LDAP_BIND_PASSWORD": "pw",
                        "LDAP_USER_FILTER": "(sAMAccountName=*)"}.items():
        monkeypatch.setattr(config, name, value, raising=False)
    item = _one("ldap.config")
    assert item["status"] == "fail"
    assert "username" in item["detail"]


def test_db_backend_and_checkpointer(prod_env, monkeypatch):
    monkeypatch.setattr(config, "STATE_BACKEND", "sqlite", raising=False)
    assert _one("db.state_backend")["status"] == "warn"
    monkeypatch.setattr(config, "CHECKPOINTER", "memory", raising=False)
    assert _one("db.checkpointer")["status"] == "fail"
    assert _one("db.reachable")["status"] == "skip"


# ---------------------------------------------------------------- 日志与存储

def test_logs_disabled_fails(prod_env, monkeypatch):
    monkeypatch.setattr(config, "LOG_FILE_ENABLED", False, raising=False)
    assert _one("logs.file_enabled")["status"] == "fail"


def test_logs_dir_unwritable_fails(prod_env, monkeypatch, tmp_path):
    blocker = tmp_path / "blocker"
    blocker.write_text("i am a file", encoding="utf-8")
    monkeypatch.setattr(config, "LOG_DIR", str(blocker / "logs"), raising=False)
    assert _one("logs.dir_writable")["status"] == "fail"


def test_logs_retention_short_warns(prod_env, monkeypatch):
    monkeypatch.setattr(config, "LOG_RETENTION_DAYS", 3, raising=False)
    assert _one("logs.retention")["status"] == "warn"


def test_data_dir_unusable_fails(prod_env, monkeypatch, tmp_path):
    blocker = tmp_path / "data-blocker"
    blocker.write_text("i am a file", encoding="utf-8")
    monkeypatch.setattr(config, "STATE_DB", str(blocker / "state.db"),
                        raising=False)
    assert _one("paths.data")["status"] == "fail"


# ---------------------------------------------------------------- 网络探测

class _Stub(BaseHTTPRequestHandler):
    status = 200
    seen: list[tuple[str, str]] = []

    def _handle(self) -> None:
        _Stub.seen.append((self.command, self.path))
        # 必须消费请求体：否则客户端在写 body 时收到 RST，
        # 探测会抛 ConnectionAborted 而不是拿到状态码（Windows 上尤其明显）。
        length = int(self.headers.get("Content-Length") or 0)
        if length:
            self.rfile.read(length)
        body = b'{"status":"ok"}'
        self.send_response(_Stub.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_GET = _handle
    do_POST = _handle

    def log_message(self, *args):  # noqa: D102 - 静音测试输出
        pass


@pytest.fixture
def stub_server():
    _Stub.seen = []
    _Stub.status = 200
    server = HTTPServer(("127.0.0.1", 0), _Stub)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def test_sandbox_reachable_and_auth(prod_env, monkeypatch, stub_server):
    monkeypatch.setattr(config, "SANDBOX_URL", stub_server, raising=False)
    assert _one("sandbox.reachable", network=True)["status"] == "pass"
    # stub 对无令牌 POST 也返回 200 → 视为「接受无令牌调用」
    assert _one("sandbox.auth", network=True)["status"] == "fail"
    _Stub.status = 401
    assert _one("sandbox.auth", network=True)["status"] == "pass"


def test_sandbox_local_packs_must_be_empty(prod_env, monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_LOCAL_PACKS", set(), raising=False)
    assert _one("sandbox.local_packs")["status"] == "pass"
    monkeypatch.setattr(config, "SANDBOX_LOCAL_PACKS", {"kb-demo"},
                        raising=False)
    item = _one("sandbox.local_packs")
    assert item["status"] == "fail"
    assert "kb-demo" in item["detail"]


def test_sandbox_local_exec_rejects_local_and_auto(prod_env, monkeypatch):
    monkeypatch.setattr(config, "MOCK_LLM", False, raising=False)
    for raw in ("local", "auto"):
        monkeypatch.setattr(config, "CUSTOM_TOOLS_EXEC", raw, raising=False)
        item = _one("sandbox.local_exec")
        assert item["status"] == "fail", raw
        assert raw in item["detail"]
    monkeypatch.setattr(config, "CUSTOM_TOOLS_EXEC", "sandbox", raising=False)
    assert _one("sandbox.local_exec")["status"] == "pass"
    monkeypatch.setattr(config, "MOCK_LLM", True, raising=False)
    monkeypatch.setattr(config, "CUSTOM_TOOLS_EXEC", "local", raising=False)
    assert _one("sandbox.local_exec")["status"] == "skip"


def test_sandbox_kb_deps_checks_sandbox_modules(prod_env, monkeypatch):
    scanned = [{"name": "kb-demo", "status": "ok",
                "knowledge_bases": ["hr"]}]
    monkeypatch.setattr(packs_store, "scan_packs", lambda: scanned)
    monkeypatch.setattr(packs_registry, "is_enabled", lambda _p: True)
    monkeypatch.setattr(preflight.sandbox_build, "sandbox_modules",
                        lambda _names: {"numpy": True, "fastembed": False})
    item = _one("sandbox.kb_deps", network=True)
    assert item["status"] == "fail"
    assert "fastembed" in item["detail"]

    monkeypatch.setattr(preflight.sandbox_build, "sandbox_modules",
                        lambda _names: {"numpy": True, "fastembed": True})
    assert _one("sandbox.kb_deps", network=True)["status"] == "pass"


def test_network_checks_skipped_without_network(prod_env, monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_URL", "http://127.0.0.1:1",
                        raising=False)
    _Stub.seen = []
    for cid in ("llm.reachable", "sandbox.reachable", "sandbox.auth",
                "sandbox.exec_mode", "sandbox.kb_deps", "db.reachable"):
        assert _one(cid, network=False)["status"] == "skip", cid


# ---------------------------------------------------------------- CLI

def _run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(CLI), *args],
                          cwd=str(PROJECT_ROOT), capture_output=True,
                          text=True, encoding="utf-8", errors="replace",
                          timeout=180)


def test_cli_json_and_exit_codes(prod_env):
    proc = _run_cli("--json", "--skip-network", "--only", "paths.data")
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout[proc.stdout.index("{"):])
    assert payload["ok"] is True
    assert [c["id"] for c in payload["checks"]] == ["paths.data"]


def test_cli_strict_turns_warning_into_failure(prod_env):
    ok = _run_cli("--skip-network", "--only", "packs.platform")
    assert ok.returncode == 0
    assert "警告" in ok.stdout
    strict = _run_cli("--strict", "--skip-network", "--only", "packs.platform")
    assert strict.returncode == 1


def test_cli_failure_exit_code(prod_env, monkeypatch):
    # 子进程读不到 monkeypatch，改用环境变量置坏：PACK_SIGNING_KEY 为空即 fail
    env = {**os.environ, "PACK_SIGNING_KEY": ""}
    proc = subprocess.run(
        [sys.executable, str(CLI), "--skip-network", "--only",
         "secrets.pack_signing"],
        cwd=str(PROJECT_ROOT), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=env, timeout=180)
    assert proc.returncode == 1
    assert "失败" in proc.stdout


def test_cli_unknown_check_id(prod_env):
    proc = _run_cli("--only", "no.such.check")
    assert proc.returncode == 2
    assert "未知检查 id" in proc.stderr


# ---------------------------------------------------------------- 端点

def test_endpoint_requires_admin(client_factory, prod_env):
    user_key = auth.add_user("plain", role="user")
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {user_key}"})
    resp = c.post("/api/admin/preflight", json={"skip_network": True})
    assert resp.status_code == 403


def test_endpoint_unauthenticated_401(client_factory, prod_env):
    c = client_factory()
    resp = c.post("/api/admin/preflight", json={"skip_network": True})
    assert resp.status_code == 401


def test_endpoint_admin_returns_report_and_audits(client_factory, prod_env):
    admin_key = auth.add_user("root2", role="admin")
    c = client_factory()
    c.headers.update({"Authorization": f"Bearer {admin_key}"})
    resp = c.post("/api/admin/preflight", json={"skip_network": True})
    assert resp.status_code == 200
    body = resp.json()
    assert body["counts"]["fail"] == 0
    assert [x["id"] for x in body["checks"]] == list(preflight.CHECK_IDS)
    rows = audit.query(action="生产自检", limit=10)
    assert rows, "自检应写审计"
    assert rows[0]["actor"] == "root2"
