"""PLAN 7.4 沙箱镜像自动构建：依赖汇总 / 清单写入 / 校验口径对齐 / 构建编排。"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from server import config, custom_tools, packs, sandbox_build


def _mk_pack(root, name, manifest: dict):
    d = root / name
    d.mkdir(parents=True)
    (d / "pack.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False), encoding="utf-8")
    packs.invalidate_scan_cache()
    return d


def _manifest(name: str, **extra) -> dict:
    m = {"name": name, "version": "0.1.0", "description": "测试领域包",
         "core_version": ">=0.1.0"}
    m.update(extra)
    return m


# ------------------------------------------------------------ 依赖汇总与清单

def test_normalize_modules_dedup_and_reject_illegal():
    assert sandbox_build.normalize_modules(
        [" pandas ", "numpy", "pandas", "", None]) == ["numpy", "pandas"]
    # requirements 注入面：以 - 开头（pip 选项）或含换行的一律剔除
    assert sandbox_build.normalize_modules(
        ["-r", "--index-url=x", "a\nb", "1abc", "ok.mod"]) == ["ok.mod"]


def test_collect_requires_modules_maps_back_to_packs():
    root = config.PACKS_DIR
    _mk_pack(root, "alpha", _manifest("alpha", requires_modules=["pandas", "numpy"]))
    _mk_pack(root, "beta", _manifest("beta", requires_modules=["numpy", "requests"]))
    _mk_pack(root, "gamma", _manifest("gamma"))
    mapping = sandbox_build.collect_requires_modules()
    assert mapping == {"numpy": ["alpha", "beta"],
                       "pandas": ["alpha"],
                       "requests": ["beta"]}


def test_collect_skips_disabled_pack():
    root = config.PACKS_DIR
    _mk_pack(root, "alpha", _manifest("alpha", requires_modules=["pandas"]))
    _mk_pack(root, "beta", _manifest("beta", requires_modules=["numpy"]))
    packs.disable_pack("beta")
    assert sandbox_build.collect_requires_modules() == {"pandas": ["alpha"]}


def test_collect_includes_unavailable_pack():
    """因缺模块而 unavailable 的包正是要修的对象，不能漏掉它声明的依赖。"""
    root = config.PACKS_DIR
    _mk_pack(root, "needy",
             _manifest("needy", requires_modules=["definitely_not_a_real_module_xyz"]))
    info = {p["name"]: p for p in packs.list_packs()}["needy"]
    assert info["status"] == "unavailable"
    assert "definitely_not_a_real_module_xyz" in sandbox_build.collect_requires_modules()


def test_write_requirements_is_atomic_and_readable():
    mods, path = sandbox_build.write_requirements(["numpy", "pandas"])
    assert mods == ["numpy", "pandas"]
    assert path == config.SANDBOX_REQUIREMENTS_FILE
    assert sandbox_build.read_requirements() == ["numpy", "pandas"]
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# 由 PLAN 7.4")
    # 原子写：目录里不应残留临时文件
    assert [p.name for p in path.parent.iterdir()] == ["requirements.pack.txt"]


def test_write_requirements_defaults_to_collected():
    root = config.PACKS_DIR
    _mk_pack(root, "alpha", _manifest("alpha", requires_modules=["numpy"]))
    mods, _ = sandbox_build.write_requirements()
    assert mods == ["numpy"]


# ------------------------------------------------------------ 校验口径对齐

class _ModulesHandler(BaseHTTPRequestHandler):
    seen: dict = {}

    def do_GET(self):  # noqa: N802
        parts = urlsplit(self.path)
        q = parse_qs(parts.query)
        names = [n for n in (q.get("names") or [""])[0].split(",") if n]
        _ModulesHandler.seen["names"] = names
        _ModulesHandler.seen["token"] = self.headers.get("X-Sandbox-Token", "")
        body = json.dumps({"modules": {n: n == "present_mod" for n in names}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def sandbox_http(monkeypatch):
    _ModulesHandler.seen = {}
    server = HTTPServer(("127.0.0.1", 0), _ModulesHandler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    monkeypatch.setattr(config, "SANDBOX_URL",
                        f"http://127.0.0.1:{server.server_address[1]}", raising=False)
    monkeypatch.setattr(config, "SANDBOX_AUTH_TOKEN", "tok-123", raising=False)
    monkeypatch.setattr(custom_tools, "exec_mode", lambda: "sandbox")
    sandbox_build.invalidate_modules_cache()
    yield
    server.shutdown()
    server.server_close()
    sandbox_build.invalidate_modules_cache()


def test_sandbox_modules_queries_endpoint_with_token(sandbox_http):
    found = sandbox_build.sandbox_modules(["present_mod", "absent_mod"])
    assert found == {"present_mod": True, "absent_mod": False}
    assert _ModulesHandler.seen["names"] == ["absent_mod", "present_mod"]
    assert _ModulesHandler.seen["token"] == "tok-123"


def test_sandbox_modules_unreachable_returns_none(monkeypatch):
    monkeypatch.setattr(config, "SANDBOX_URL", "http://127.0.0.1:1", raising=False)
    sandbox_build.invalidate_modules_cache()
    assert sandbox_build.sandbox_modules(["numpy"]) is None


def test_missing_modules_uses_sandbox_verdict(sandbox_http):
    missing, mode = sandbox_build.missing_modules(["present_mod", "absent_mod"])
    assert (missing, mode) == (["absent_mod"], "sandbox")


def test_missing_modules_sandbox_down_is_fail_closed(monkeypatch):
    monkeypatch.setattr(custom_tools, "exec_mode", lambda: "sandbox-down")
    missing, mode = sandbox_build.missing_modules(["numpy", "pandas"])
    assert mode == "sandbox-down"
    assert missing == ["numpy", "pandas"]


def test_missing_modules_sandbox_unreachable_is_fail_closed(monkeypatch):
    monkeypatch.setattr(custom_tools, "exec_mode", lambda: "sandbox")
    monkeypatch.setattr(config, "SANDBOX_URL", "http://127.0.0.1:1", raising=False)
    sandbox_build.invalidate_modules_cache()
    missing, mode = sandbox_build.missing_modules(["numpy"])
    assert (missing, mode) == (["numpy"], "sandbox-down")


def test_missing_modules_local_mode_uses_find_spec(monkeypatch):
    monkeypatch.setattr(custom_tools, "exec_mode", lambda: "local")
    missing, mode = sandbox_build.missing_modules(
        ["json", "definitely_not_a_real_module_xyz"])
    assert mode == "local"
    assert missing == ["definitely_not_a_real_module_xyz"]


# ------------------------------------------------------------ packs 集成

def test_pack_missing_module_in_local_mode_reports_local_hint(monkeypatch):
    monkeypatch.setattr(custom_tools, "exec_mode", lambda: "local")
    root = config.PACKS_DIR
    _mk_pack(root, "needy",
             _manifest("needy", requires_modules=["definitely_not_a_real_module_xyz"]))
    info = {p["name"]: p for p in packs.list_packs()}["needy"]
    assert info["status"] == "unavailable"
    assert info["dependency_mode"] == "local"
    assert "pip install" in info["error"]
    assert info["requires_modules"] == ["definitely_not_a_real_module_xyz"]


def test_pack_missing_module_in_sandbox_mode_points_to_rebuild(sandbox_http):
    root = config.PACKS_DIR
    _mk_pack(root, "needy",
             _manifest("needy", requires_modules=["absent_mod"]))
    info = {p["name"]: p for p in packs.list_packs()}["needy"]
    assert info["status"] == "unavailable"
    assert info["dependency_mode"] == "sandbox"
    assert "/api/admin/sandbox/rebuild" in info["error"]


def test_pack_with_sandbox_present_module_is_ok(sandbox_http):
    root = config.PACKS_DIR
    _mk_pack(root, "happy",
             _manifest("happy", requires_modules=["present_mod"]))
    info = {p["name"]: p for p in packs.list_packs()}["happy"]
    assert info["status"] == "ok"
    assert info["requires_modules"] == ["present_mod"]


def test_pack_without_requires_modules_skips_probe(sandbox_http):
    root = config.PACKS_DIR
    _mk_pack(root, "plain", _manifest("plain"))
    info = {p["name"]: p for p in packs.list_packs()}["plain"]
    assert info["status"] == "ok"
    assert _ModulesHandler.seen.get("names") is None  # 未发起任何探测


# ------------------------------------------------------------ 构建编排

def test_build_image_dry_run_writes_manifest_without_docker(monkeypatch):
    root = config.PACKS_DIR
    _mk_pack(root, "alpha", _manifest("alpha", requires_modules=["numpy"]))
    called = []
    monkeypatch.setattr(sandbox_build, "_run",
                        lambda cmd, timeout: called.append(cmd) or (0, ""))
    result = sandbox_build.build_image(dry_run=True)
    assert result["status"] == "ok" and result["dry_run"] is True
    assert result["modules"] == ["numpy"]
    assert called == []
    assert sandbox_build.read_requirements() == ["numpy"]


def test_build_image_fails_closed_without_docker(monkeypatch):
    monkeypatch.setattr(sandbox_build, "docker_available", lambda: False)
    result = sandbox_build.build_image(dry_run=False)
    assert result["status"] == "error"
    assert "docker" in result["message"]


def test_build_image_runs_compose_build_then_up(monkeypatch):
    root = config.PACKS_DIR
    _mk_pack(root, "alpha", _manifest("alpha", requires_modules=["numpy"]))
    monkeypatch.setattr(sandbox_build, "docker_available", lambda: True)
    calls = []

    def fake_run(cmd, timeout):
        calls.append(cmd)
        return (0, "ok")

    monkeypatch.setattr(sandbox_build, "_run", fake_run)
    result = sandbox_build.build_image(dry_run=False, recreate=True)
    assert result["status"] == "ok"
    assert calls[0][:4] == ["docker", "compose", "-f",
                             str(config.SANDBOX_COMPOSE_FILE)]
    assert calls[0][4] == "build"
    assert f"SANDBOX_PIP_INDEX_URL={config.SANDBOX_PIP_INDEX_URL}" in calls[0]
    assert calls[1][4:] == ["up", "-d"]


def test_build_image_reports_build_failure(monkeypatch):
    monkeypatch.setattr(sandbox_build, "docker_available", lambda: True)
    monkeypatch.setattr(sandbox_build, "_run", lambda cmd, timeout: (1, "boom"))
    result = sandbox_build.build_image(dry_run=False)
    assert result["status"] == "error"
    assert "退出码 1" in result["message"]
    assert result["output"] == "boom"


def test_build_image_without_recreate_skips_up(monkeypatch):
    monkeypatch.setattr(sandbox_build, "docker_available", lambda: True)
    calls = []
    monkeypatch.setattr(sandbox_build, "_run",
                        lambda cmd, timeout: calls.append(cmd) or (0, ""))
    result = sandbox_build.build_image(dry_run=False, recreate=False)
    assert result["status"] == "ok"
    assert len(calls) == 1


# ------------------------------------------------------------ 端点 / 工具

def test_rebuild_endpoint_requires_admin(client_factory):
    with client_factory() as c:
        assert c.post("/api/admin/sandbox/rebuild", json={}).status_code == 401


def test_rebuild_endpoint_dry_run_for_admin(client_factory, make_user):
    root = config.PACKS_DIR
    _mk_pack(root, "alpha", _manifest("alpha", requires_modules=["numpy"]))
    key = make_user("sbx-admin", role="admin")
    with client_factory() as c:
        r = c.post("/api/admin/sandbox/rebuild", json={},
                   headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200
    body = r.json()
    assert body["dry_run"] is True and body["modules"] == ["numpy"]


def test_rebuild_endpoint_rejects_non_admin(client_factory, make_user):
    key = make_user("sbx-user", role="user")
    with client_factory() as c:
        r = c.post("/api/admin/sandbox/rebuild", json={"dry_run": False},
                   headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 403


def test_rebuild_tool_is_registered():
    from server import tools_admin
    names = {t.name for t in tools_admin.builtin_langchain_tools()}
    assert "rebuild_sandbox_image" in names


# --------------------------------------------------- 基础镜像依赖锁版本

def test_dockerfile_installs_locked_base_requirements():
    """镜像必须装 requirements.base.txt：不锁版本会拉到不兼容的 fastapi/otel。"""
    dockerfile = (config.PROJECT_ROOT / "sandbox" / "Dockerfile").read_text(
        encoding="utf-8")
    assert "requirements.base.txt" in dockerfile
    assert "pip install --no-cache-dir -r requirements.base.txt" in dockerfile


def test_base_requirements_pin_fastapi_and_otel():
    """回归守卫：fastapi 0.165.1 + opentelemetry-api 1.46.0 会让每个请求 500。"""
    lines = [
        line.strip()
        for line in (config.PROJECT_ROOT / "sandbox" / "requirements.base.txt")
        .read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    pins = {line.split("==")[0].split("[")[0].split("<")[0]: line for line in lines}
    assert "fastapi" in pins and "==" in pins["fastapi"]
    assert "uvicorn" in pins and "==" in pins["uvicorn"]
    assert "opentelemetry-api" in pins
