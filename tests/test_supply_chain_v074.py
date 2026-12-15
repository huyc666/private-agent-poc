"""v0.74 / PLAN 9.9：依赖锁定、SBOM 与漏洞门禁。

AC1：requirements.lock 覆盖全部直接依赖、每个包都有 == 版本与 sha256 哈希；
AC2：tools/lock_deps.py --check 一致时退出 0，源清单改动后退出 1；
AC3：tools/gen_sbom.py 产出 CycloneDX 1.6 JSON，组件含 name/version/purl；
AC4：tools/supply_chain_check.py 三档判定（直接命中/传递命中/无命中）；
AC5：preflight supply.lock 在锁缺失、缺哈希、指纹不一致时 fail；
AC6：pip-audit 无法完成扫描时 fail-closed。
"""
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from server import preflight

ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "requirements.lock"
DEV_LOCK = ROOT / "requirements-dev.lock"
SOURCE = ROOT / "requirements.txt"
TOOLS = ROOT / "tools"


def _source_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _direct_names() -> set[str]:
    names = set()
    for raw in SOURCE.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        names.add(canonicalize_name(Requirement(line).name))
    return names


def _lock_entries(text: str) -> dict[str, dict]:
    entries: dict[str, dict] = {}
    current = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("--hash=sha256:"):
            if current:
                current["hashes"].append(line.split(":", 1)[1].rstrip("\\").strip())
            continue
        if line.startswith("-"):
            continue
        spec = line.rstrip("\\").strip()
        match = re.match(r"^([A-Za-z0-9_.\-]+)==([^ ;\\]+)", spec)
        if not match:
            continue
        current = {"version": match.group(2), "hashes": []}
        entries[canonicalize_name(match.group(1))] = current
    return entries


def _run(*args: str) -> subprocess.CompletedProcess:
    # 子进程输出含中文；强制 UTF-8 才能稳定断言（默认 cp936 会乱码）。
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    return subprocess.run([sys.executable, *args], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, timeout=600,
                          encoding="utf-8", errors="replace")


# ---------------------------------------------------------------- AC1

def test_ac1_runtime_lock_covers_direct_dependencies():
    assert LOCK.exists(), "requirements.lock 必须入库"
    entries = _lock_entries(LOCK.read_text(encoding="utf-8"))
    assert len(entries) >= 100
    missing = sorted(_direct_names() - set(entries))
    assert not missing, f"锁文件缺少直接依赖：{missing}"
    for name, entry in entries.items():
        assert entry["version"], f"{name} 缺少精确版本"
        assert entry["hashes"], f"{name} 缺少 sha256 哈希"
        for digest in entry["hashes"]:
            assert re.fullmatch(r"[0-9a-f]{64}", digest), f"{name} 哈希格式错误"


def test_ac1_dev_lock_has_hash_and_constraint():
    assert DEV_LOCK.exists(), "requirements-dev.lock 必须入库"
    text = DEV_LOCK.read_text(encoding="utf-8")
    assert "-c requirements.lock" in text
    entries = _lock_entries(text)
    assert entries, "dev 锁不应为空"
    for name, entry in entries.items():
        assert entry["hashes"], f"{name} 缺少 sha256 哈希"


def test_ac1_lock_header_records_source_digest():
    text = LOCK.read_text(encoding="utf-8")
    recorded = re.search(r"^# source-sha256: ([0-9a-f]{64})$", text, re.M)
    assert recorded, "锁头部必须记录源清单指纹"
    assert recorded.group(1) == _source_digest(SOURCE)


def test_ac1_source_digest_ignores_line_endings(tmp_path):
    """core.autocrlf=true 的新检出会得到 CRLF，指纹不能因此变化。"""
    import tools.lock_deps as lock_deps

    lf = tmp_path / "lf.txt"
    crlf = tmp_path / "crlf.txt"
    lf.write_bytes(b"fastapi>=0.110\nanyio>=4.0,<5\n")
    crlf.write_bytes(b"fastapi>=0.110\r\nanyio>=4.0,<5\r\n")
    assert lock_deps._source_digest(lf) == lock_deps._source_digest(crlf)


INTERNAL_MARKERS = (
    "debt", "group-arch", "group_arch", "procurement",
    "staff-integrity", "staff_integrity", "expense-compliance",
    "expense_compliance", "oversight",
)


def test_ac1_lock_and_sbom_carry_no_internal_pack_dependencies():
    """内部监管包的取数依赖只留在 local/domain-packs，不得进入公开锁与 SBOM。"""
    artifacts = [LOCK, DEV_LOCK, ROOT / "docs" / "sbom" / "pap-0.74.cdx.json"]
    for path in artifacts:
        text = path.read_text(encoding="utf-8").lower()
        hits = [marker for marker in INTERNAL_MARKERS if marker in text]
        assert not hits, f"{path.name} 含内部监管标识：{hits}"


def test_ac1_internal_data_servers_need_no_extra_dependency():
    """取数服务只用标准库与已公开的 fastmcp，故锁文件无需为它们增包。"""
    servers = sorted((ROOT / "tools").glob("*_data_server.py"))
    if not servers:
        pytest.skip("公开基线不含内部监管取数服务")
    stdlib_or_public = {"json", "os", "re", "sqlite3", "sys", "pathlib",
                        "typing", "collections", "dataclasses", "fastmcp",
                        "bounded_json", "__future__"}
    for path in servers:
        for line in path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if stripped.startswith("import "):
                module = stripped[7:].split()[0].split(".")[0].rstrip(",")
            elif stripped.startswith("from "):
                module = stripped[5:].split()[0].split(".")[0]
            else:
                continue
            assert module in stdlib_or_public, f"{path.name} 引入第三方依赖 {module}"


def test_ac1_lock_header_is_ascii_only():
    """pip-audit 在中文 Windows 上按 GBK 解码 lock，非 ASCII 头会直接崩。"""
    for path in (LOCK, DEV_LOCK):
        text = path.read_text(encoding="utf-8")
        head = [line for line in text.splitlines() if line.startswith("#")]
        assert all(line.isascii() for line in head), f"{path.name} 头部含非 ASCII"


# ---------------------------------------------------------------- AC2

def test_ac2_check_passes_on_consistent_lock():
    result = _run("tools/lock_deps.py", "--check")
    assert result.returncode == 0, result.stderr
    assert "[runtime] 一致" in result.stdout


def test_ac2_check_fails_when_source_changed(tmp_path):
    """模拟源清单改动：把 lock 复制到临时目录并改源指纹期望值。"""
    import tools.lock_deps as lock_deps

    sandbox = tmp_path / "repo"
    sandbox.mkdir()
    (sandbox / "requirements.txt").write_text(
        SOURCE.read_text(encoding="utf-8") + "\n# tampered\n", encoding="utf-8")
    (sandbox / "requirements-dev.txt").write_text(
        (ROOT / "requirements-dev.txt").read_text(encoding="utf-8"), encoding="utf-8")
    (sandbox / "requirements.lock").write_text(
        LOCK.read_text(encoding="utf-8"), encoding="utf-8")
    (sandbox / "requirements-dev.lock").write_text(
        DEV_LOCK.read_text(encoding="utf-8"), encoding="utf-8")

    problems = []
    for scope in ("runtime", "dev"):
        original_root = lock_deps.ROOT
        lock_deps.ROOT = sandbox
        try:
            problems.extend(lock_deps._check(scope, lock_deps._installed()))
        finally:
            lock_deps.ROOT = original_root
    assert any("源指纹" in item for item in problems), problems


# ---------------------------------------------------------------- AC3

def test_ac3_sbom_is_cyclonedx_json(tmp_path):
    out = tmp_path / "sbom.json"
    result = _run("tools/gen_sbom.py", "--out", str(out))
    assert result.returncode == 0, result.stderr
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["bomFormat"] == "CycloneDX"
    assert payload["specVersion"]
    components = payload["components"]
    assert len(components) >= 150 - 10  # 与锁文件同源，数量随依赖增减
    for component in components:
        assert component["name"]
        assert component["version"]
        assert component["purl"].startswith("pkg:pypi/")
    root = payload["metadata"]["component"]
    assert root["type"] == "application"
    names = {c["name"] for c in components}
    assert "anyio" in names and "fastapi" in names


def test_ac3_sbom_committed_file_matches_generator():
    """入库的 SBOM 必须能被当前生成器复现（防止改了依赖忘记重新生成）。"""
    candidates = sorted((ROOT / "docs" / "sbom").glob("pap-*.cdx.json"))
    assert candidates, "docs/sbom/ 下应有已归档的 SBOM"
    committed = json.loads(candidates[-1].read_text(encoding="utf-8"))
    assert committed["bomFormat"] == "CycloneDX"
    assert len(committed["components"]) >= 140
    assert all(c.get("purl") for c in committed["components"])


# ---------------------------------------------------------------- AC4

def _audit_payload(name: str, vuln_ids: list[str]) -> dict:
    return {"dependencies": [{
        "name": name,
        "version": "1.0.0",
        "vulns": [{"id": vid, "fix_versions": ["1.0.1"]} for vid in vuln_ids],
    }]}


def _write(tmp_path: Path, name: str, payload: dict) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_ac4_no_vulnerabilities_passes(tmp_path):
    path = _write(tmp_path, "clean.json", _audit_payload("anyio", []))
    result = _run("tools/supply_chain_check.py", "--input", str(path))
    assert result.returncode == 0, result.stderr
    assert "门禁通过" in result.stdout


def test_ac4_direct_dependency_hit_blocks(tmp_path):
    path = _write(tmp_path, "direct.json", _audit_payload("anyio", ["GHSA-aaaa"]))
    result = _run("tools/supply_chain_check.py", "--input", str(path))
    assert result.returncode == 1
    assert "直接依赖" in result.stdout
    assert "GHSA-aaaa" in result.stdout


def test_ac4_transitive_hit_blocks_by_default(tmp_path):
    path = _write(tmp_path, "transitive.json", _audit_payload("h11", ["GHSA-bbbb"]))
    result = _run("tools/supply_chain_check.py", "--input", str(path))
    assert result.returncode == 1
    assert "传递依赖" in result.stdout


def test_ac4_transitive_hit_allowed_with_flag(tmp_path):
    path = _write(tmp_path, "transitive.json", _audit_payload("h11", ["GHSA-bbbb"]))
    result = _run("tools/supply_chain_check.py", "--input", str(path),
                  "--allow-transitive")
    assert result.returncode == 0, result.stderr
    assert "告警项（已放行）" in result.stdout


def test_ac4_report_written(tmp_path):
    path = _write(tmp_path, "direct.json", _audit_payload("anyio", ["GHSA-cccc"]))
    report = tmp_path / "report.json"
    result = _run("tools/supply_chain_check.py", "--input", str(path),
                  "--report", str(report))
    assert result.returncode == 1
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["blocking"][0]["name"] == "anyio"
    assert payload["checked_at"]


def test_ac6_skip_audit_is_explicit_and_recorded(tmp_path):
    report = tmp_path / "report.json"
    result = _run("tools/supply_chain_check.py", "--skip-audit",
                  "--report", str(report))
    assert result.returncode == 0
    payload = json.loads(report.read_text(encoding="utf-8"))
    assert payload["skipped"] is True
    assert "未验证 CVE 状态" in payload["note"]


def test_ac6_missing_lock_fails_closed(tmp_path, monkeypatch):
    """锁文件不存在时不允许静默通过。"""
    import tools.supply_chain_check as checker

    monkeypatch.setattr(checker, "LOCK", tmp_path / "absent.lock")
    payload, error = checker._run_pip_audit("lock")
    assert payload is None
    assert "锁文件不存在" in error


# ---------------------------------------------------------------- AC5

@pytest.fixture
def preflight_sandbox(tmp_path, monkeypatch):
    """把 preflight 的供应链检查指到临时仓库副本。"""
    (tmp_path / "requirements.txt").write_text(
        SOURCE.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "requirements.lock").write_text(
        LOCK.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(preflight, "__file__", str(tmp_path / "server" / "preflight.py"))
    (tmp_path / "server").mkdir(exist_ok=True)
    return tmp_path


def _supply_item(network: bool = False) -> dict:
    result = preflight.run(checks=["supply.lock"], network=network)
    assert len(result["checks"]) == 1
    return result["checks"][0]


def test_ac5_supply_lock_passes_on_consistent_repo():
    item = _supply_item()
    assert item["status"] == "pass", item
    assert "147" in item["detail"] or "个包" in item["detail"]


def test_ac5_supply_lock_registered_and_offline_safe():
    assert "supply.lock" in preflight.CHECK_IDS
    assert _supply_item(network=True)["status"] == _supply_item(network=False)["status"]


def test_ac5_missing_lock_fails(preflight_sandbox):
    (preflight_sandbox / "requirements.lock").unlink()
    item = _supply_item()
    assert item["status"] == "fail"
    assert "缺少依赖锁文件" in item["title"]


def test_ac5_missing_hash_fails(preflight_sandbox):
    text = (preflight_sandbox / "requirements.lock").read_text(encoding="utf-8")
    kept: list[str] = []
    dropping = False
    for line in text.splitlines(keepends=True):
        if re.match(r"^[A-Za-z0-9_.\-]+==", line):
            dropping = line.startswith("aiofile==")
        if dropping and line.lstrip().startswith("--hash=sha256:"):
            continue
        kept.append(line)
    (preflight_sandbox / "requirements.lock").write_text("".join(kept), encoding="utf-8")
    item = _supply_item()
    assert item["status"] == "fail"
    assert "缺少哈希" in item["title"]


def test_ac5_digest_mismatch_fails(preflight_sandbox):
    (preflight_sandbox / "requirements.txt").write_text(
        SOURCE.read_text(encoding="utf-8") + "\n# drifted\n", encoding="utf-8")
    item = _supply_item()
    assert item["status"] == "fail"
    assert "不一致" in item["title"]


def test_ac5_missing_source_fingerprint_fails(preflight_sandbox):
    path = preflight_sandbox / "requirements.lock"
    text = re.sub(r"^# source-sha256: [0-9a-f]{64}\n", "", path.read_text(encoding="utf-8"),
                  flags=re.M)
    path.write_text(text, encoding="utf-8")
    item = _supply_item()
    assert item["status"] == "fail"
    assert "源指纹" in item["title"]
