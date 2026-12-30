"""v0.75 / PLAN 9.9 第二部分：镜像摘要固定、镜像漏洞门禁、离线制品。

AC1：tools/pin_images.py --check --offline 一致时退出 0，摘要/引用漂移时退出 1；
AC2：docker/image-pins.json 覆盖全部 compose 引用，本地构建单列；
AC3：tools/image_scan.py 判定四档（有修复高危阻断 / 无修复告警 / 白名单放行 / 白名单过期阻断）；
AC4：tools/offline_bundle.py 的 MANIFEST 校验能发现篡改与缺件；
AC5：preflight images.pins 在通过、缺摘要、摘要不在清单三种状态下分别 pass/fail；
AC6：沙箱 Dockerfile 保留构建期补丁与运行期卸载 pip 的处置。
"""
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

from server import preflight

ROOT = Path(__file__).resolve().parents[1]
PINS = ROOT / "docker" / "image-pins.json"
DOCKERFILE = ROOT / "sandbox" / "Dockerfile"


def _run(*args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
    return subprocess.run([sys.executable, *args], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, timeout=600,
                          encoding="utf-8", errors="replace")


def _pins() -> dict:
    return json.loads(PINS.read_text(encoding="utf-8"))


def _compose_images() -> list[tuple[str, int, str]]:
    import re

    pattern = re.compile(r"^\s*image:\s*(\S+)\s*$")
    found = []
    for path in sorted((ROOT / "docker").glob("*.yml")):
        for lineno, line in enumerate(
                path.read_text(encoding="utf-8").splitlines(), start=1):
            match = pattern.match(line)
            if match:
                found.append((path.name, lineno, match.group(1)))
    return found


# ---------------------------------------------------------------- AC1 / AC2

def test_ac1_pin_check_offline_passes():
    proc = _run("tools/pin_images.py", "--check", "--offline")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "镜像摘要校验通过" in proc.stdout


def test_ac2_every_compose_image_is_pinned_or_local_build():
    payload = _pins()
    local = {b["reference"] for b in payload.get("local_builds") or []}
    assert local, "本地构建镜像（poc-sandbox）必须单列，不能混入 registry 摘要"
    images = _compose_images()
    assert len(images) >= 9
    for name, lineno, ref in images:
        if ref in local:
            continue
        assert "@sha256:" in ref, f"{name}:{lineno} 未固定摘要：{ref}"


def test_ac2_pins_cover_all_compose_digests():
    known = {p["index_digest"] for p in _pins()["pins"]}
    for name, lineno, ref in _compose_images():
        if "@sha256:" not in ref:
            continue
        digest = ref.split("@", 1)[1]
        assert digest in known, f"{name}:{lineno} 摘要未登记：{ref[:60]}"


def test_ac2_pins_record_reference_and_platforms():
    for pin in _pins()["pins"]:
        assert pin["reference"] and pin["index_digest"].startswith("sha256:")
        assert pin["repository"] and pin["tag"]
        assert pin["resolved_at"]
        assert pin["platform_digests"], f"{pin['reference']} 缺少平台 digest"
        for digest in pin["platform_digests"].values():
            assert digest.startswith("sha256:")


def test_ac2_minio_replacement_is_documented():
    """官方 minio 镜像在当前网络不可达，pins 必须写明替代来源（spec D2）。"""
    payload = _pins()
    refs = {p["reference"]: p for p in payload["pins"]}
    assert not any(ref.startswith("minio/minio") for ref in refs), \
        "不得引用不可达的 minio/minio"
    assert "pgsty/minio:latest" in refs
    assert refs["pgsty/minio:latest"].get("replaces") == "minio/minio:latest"


def test_ac1_check_detects_unpinned_and_unknown(tmp_path, monkeypatch):
    import tools.pin_images as pin_images

    compose = tmp_path / "docker"
    compose.mkdir()
    (compose / "a.yml").write_text(
        "services:\n  x:\n    image: redis:7-alpine\n", encoding="utf-8")
    monkeypatch.setattr(pin_images, "ROOT", tmp_path)
    monkeypatch.setattr(pin_images, "PINS_PATH", compose / "image-pins.json")
    assert pin_images.cmd_check(True) == 1

    (compose / "a.yml").write_text(
        "services:\n  x:\n    image: redis:7-alpine@sha256:" + "0" * 64 + "\n",
        encoding="utf-8")
    assert pin_images.cmd_check(True) == 1

    pins = {"schema": 1, "pins": [{
        "reference": "redis:7-alpine", "registry": "docker.io",
        "repository": "library/redis", "tag": "7-alpine",
        "index_digest": "sha256:" + "0" * 64,
        "media_type": "x", "platform_digests": {}, "resolved_at": "2026-01-01",
    }], "local_builds": []}
    (compose / "image-pins.json").write_text(json.dumps(pins), encoding="utf-8")
    assert pin_images.cmd_check(True) == 0

    (compose / "a.yml").write_text(
        "services:\n  x:\n    image: redis:7@sha256:" + "0" * 64 + "\n",
        encoding="utf-8")
    assert pin_images.cmd_check(True) == 1, "tag 与 pins 不一致必须报错"


def test_ac1_reference_parsing_and_pinning():
    import tools.pin_images as pin_images

    assert pin_images._split_tag("postgres:16") == ("postgres", "16")
    assert pin_images._split_tag("localhost:5000/a/b:1") == ("localhost:5000/a/b", "1")
    assert pin_images._split_tag("redis") == ("redis", "latest")
    assert pin_images._parse_ref("postgres:16") == ("docker.io", "library/postgres", "16")
    assert pin_images._parse_ref("ghcr.io/x/y:1") == ("ghcr.io", "x/y", "1")
    assert pin_images._pinned_ref("postgres:16", "sha256:ab") == "postgres:16@sha256:ab"
    assert pin_images._is_local("poc-sandbox:latest")
    assert not pin_images._is_local("poc-sandbox-other:latest")


# ---------------------------------------------------------------- AC3

def _record(vuln_id: str, severity: str, fixed: str, package: str = "pkg") -> dict:
    return {"id": vuln_id, "package": package, "installed": "1.0",
            "fixed": fixed, "severity": severity, "target": "t",
            "class": "os-pkgs", "title": ""}


def test_ac3_classify_four_states():
    import tools.image_scan as image_scan

    today = date(2026, 12, 16)
    records = [
        _record("CVE-FIXABLE", "HIGH", "2.0"),
        _record("CVE-NOFIX", "HIGH", ""),
        _record("CVE-ALLOWED", "CRITICAL", "3.0"),
        _record("CVE-EXPIRED", "HIGH", "4.0"),
        _record("CVE-LOW", "LOW", "5.0"),
    ]
    allowlist = {
        "CVE-ALLOWED": {"reason": "组件不可达", "expires": "2027-01-31", "package": "pkg"},
        "CVE-EXPIRED": {"reason": "等待升级", "expires": "2026-01-01", "package": "pkg"},
    }
    verdict = image_scan._classify(records, allowlist, today)
    blocking = {item["id"] for item in verdict["blocking"]}
    warnings = {item["id"] for item in verdict["warnings"]}
    allowed = {item["id"] for item in verdict["allowed"]}
    invalid = {item["id"] for item in verdict["invalid_allowlist"]}

    assert blocking == {"CVE-FIXABLE", "CVE-EXPIRED"}
    assert warnings == {"CVE-NOFIX"}
    assert allowed == {"CVE-ALLOWED"}
    assert invalid == {"CVE-EXPIRED"}
    assert "CVE-LOW" not in blocking | warnings | allowed


def test_ac3_allowlist_states():
    import tools.image_scan as image_scan

    today = date(2026, 12, 16)
    assert image_scan._allow_state(None, today) == "absent"
    assert image_scan._allow_state({"reason": "", "expires": "2027-01-01",
                                    "package": ""}, today) == "missing-reason"
    assert image_scan._allow_state({"reason": "r", "expires": "",
                                    "package": ""}, today) == "missing-expiry"
    assert image_scan._allow_state({"reason": "r", "expires": "2027/01/01",
                                    "package": ""}, today) == "invalid-expiry"
    assert image_scan._allow_state({"reason": "r", "expires": "2026-12-15",
                                    "package": ""}, today) == "expired"
    assert image_scan._allow_state({"reason": "r", "expires": "2026-12-16",
                                    "package": ""}, today) == "ok"


def test_ac3_records_flatten_trivy_payload():
    import tools.image_scan as image_scan

    payload = {"Results": [
        {"Target": "img (debian 13)", "Class": "os-pkgs", "Vulnerabilities": [
            {"VulnerabilityID": "CVE-1", "PkgName": "libc6",
             "InstalledVersion": "2.41", "FixedVersion": "2.42",
             "Severity": "high", "Title": "t"},
        ]},
        {"Target": "python", "Class": "lang-pkgs"},
    ]}
    records = image_scan._records(payload)
    assert len(records) == 1
    assert records[0]["severity"] == "HIGH"
    assert records[0]["fixed"] == "2.42"
    assert records[0]["class"] == "os-pkgs"


def test_ac3_report_artifact_is_archived_and_clean():
    """归档报告必须存在，且当前沙箱镜像没有「有修复版本」的高危项。"""
    report_path = ROOT / "docs" / "sbom" / "image-scan-v0.75.json"
    assert report_path.exists(), "镜像扫描报告必须随发布归档"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["schema"] == 1
    assert report["images"], "报告不能为空"
    sandbox = [i for i in report["images"] if i["image"].startswith("poc-sandbox")]
    assert sandbox, "报告必须覆盖沙箱镜像"
    assert not sandbox[0]["blocking"], \
        f"沙箱镜像存在可修复高危：{[i['id'] for i in sandbox[0]['blocking']]}"
    assert not sandbox[0]["invalid_allowlist"]


def test_ac3_allowlist_entries_are_valid():
    path = ROOT / "docs" / "sbom" / "image-scan-allowlist.json"
    if not path.exists():
        return
    payload = json.loads(path.read_text(encoding="utf-8"))
    for entry in payload.get("entries") or []:
        assert entry.get("id"), "白名单条目必须写明漏洞编号"
        assert entry.get("reason"), "白名单条目必须写明理由"
        date.fromisoformat(entry["expires"])


# ---------------------------------------------------------------- AC4

def test_ac4_image_file_names_do_not_collide():
    import tools.offline_bundle as bundle

    a = bundle._image_file_name("postgres:16@sha256:" + "a" * 64)
    b = bundle._image_file_name("postgres:16-alpine@sha256:" + "b" * 64)
    assert a != b, "同一仓库不同 tag 的导出文件不能同名"
    assert bundle._image_file_name("ghcr.io/x/y:1@sha256:" + "c" * 64).endswith(".tar")


def test_ac4_pinned_images_match_compose():
    import tools.offline_bundle as bundle

    refs = bundle._pinned_images()
    assert len(refs) >= 10
    local = {b["reference"] for b in _pins().get("local_builds") or []}
    assert any(r.startswith("poc-sandbox:") for r in refs)
    for ref in refs:
        assert "@sha256:" in ref or ref in local


def test_ac4_verify_detects_missing_and_tampered(tmp_path):
    import tools.offline_bundle as bundle

    out = tmp_path / "bundle"
    (out / "wheelhouse").mkdir(parents=True)
    (out / "images").mkdir()
    wheel = out / "wheelhouse" / "demo-1.0-py3-none-any.whl"
    wheel.write_bytes(b"wheel-bytes")
    image = out / "images" / "postgres_16.tar"
    image.write_bytes(b"\x1f\x8b" + b"tar-bytes")
    manifest = {
        "schema": 1, "project_version": "0.75",
        "images": [{"reference": "postgres:16", "file": "images/postgres_16.tar",
                    "sha256": bundle._sha256(image), "bytes": image.stat().st_size}],
        "files": [
            {"path": "wheelhouse/demo-1.0-py3-none-any.whl",
             "sha256": bundle._sha256(wheel), "bytes": wheel.stat().st_size},
        ],
    }
    (out / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert bundle.cmd_verify(str(out)) == 0

    wheel.write_bytes(b"tampered")
    assert bundle.cmd_verify(str(out)) == 1

    wheel.write_bytes(b"wheel-bytes")
    image.unlink()
    assert bundle.cmd_verify(str(out)) == 1


def test_ac4_install_script_is_offline_only():
    import tools.offline_bundle as bundle

    assert "--no-index" in bundle.INSTALL_SH
    assert "--find-links" in bundle.INSTALL_SH
    assert "docker load" in bundle.INSTALL_SH


# ---------------------------------------------------------------- AC5

def _prepare_preflight_root(tmp_path: Path, compose_line: str,
                            pins: dict | None = None) -> Path:
    root = tmp_path / "repo"
    (root / "docker").mkdir(parents=True)
    (root / "docker" / "a.yml").write_text(
        f"services:\n  x:\n{compose_line}\n", encoding="utf-8")
    if pins is not None:
        (root / "docker" / "image-pins.json").write_text(
            json.dumps(pins), encoding="utf-8")
    return root


_DIGEST = "sha256:" + "a" * 64


def test_ac5_preflight_passes_when_pinned(tmp_path, monkeypatch):
    pins = {"schema": 1, "pins": [{
        "reference": "redis:7-alpine", "index_digest": _DIGEST,
    }], "local_builds": []}
    root = _prepare_preflight_root(
        tmp_path, f"    image: redis:7-alpine@{_DIGEST}", pins)
    monkeypatch.setattr(preflight, "_REPO_ROOT", root)
    result = preflight._check_images_pins(False)
    assert result["status"] == "pass"
    assert "1 个引用" in result["detail"]


def test_ac5_preflight_fails_when_unpinned(tmp_path, monkeypatch):
    pins = {"schema": 1, "pins": [{"reference": "redis:7-alpine",
                                   "index_digest": _DIGEST}],
            "local_builds": []}
    root = _prepare_preflight_root(tmp_path, "    image: redis:7-alpine", pins)
    monkeypatch.setattr(preflight, "_REPO_ROOT", root)
    result = preflight._check_images_pins(False)
    assert result["status"] == "fail"
    assert "未固定摘要" in result["detail"]


def test_ac5_preflight_fails_when_digest_unknown(tmp_path, monkeypatch):
    pins = {"schema": 1, "pins": [{"reference": "redis:7-alpine",
                                   "index_digest": _DIGEST}],
            "local_builds": []}
    other = "sha256:" + "b" * 64
    root = _prepare_preflight_root(
        tmp_path, f"    image: redis:7-alpine@{other}", pins)
    monkeypatch.setattr(preflight, "_REPO_ROOT", root)
    result = preflight._check_images_pins(False)
    assert result["status"] == "fail"
    assert "摘要不在清单中" in result["detail"]


def test_ac5_preflight_accepts_local_build(tmp_path, monkeypatch):
    pins = {"schema": 1, "pins": [{"reference": "redis:7-alpine",
                                   "index_digest": _DIGEST}],
            "local_builds": [{"reference": "poc-sandbox:latest"}]}
    root = _prepare_preflight_root(
        tmp_path, f"    image: redis:7-alpine@{_DIGEST}", pins)
    (root / "docker" / "b.yml").write_text(
        "services:\n  y:\n    image: poc-sandbox:latest\n", encoding="utf-8")
    monkeypatch.setattr(preflight, "_REPO_ROOT", root)
    assert preflight._check_images_pins(False)["status"] == "pass"


def test_ac5_preflight_fails_when_pins_missing(tmp_path, monkeypatch):
    root = _prepare_preflight_root(tmp_path, f"    image: redis:7-alpine@{_DIGEST}")
    monkeypatch.setattr(preflight, "_REPO_ROOT", root)
    result = preflight._check_images_pins(False)
    assert result["status"] == "fail"
    assert "image-pins.json" in result["detail"] or "image-pins.json" in result["hint"]


def test_ac5_registered_in_checks():
    assert "images.pins" in preflight.CHECK_IDS
    assert "supply.lock" in preflight.CHECK_IDS


# ---------------------------------------------------------------- AC6

def test_ac6_dockerfile_keeps_build_time_patches():
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "Acquire::ForceIPv4=true" in text, "容器默认走 IPv6 会让 apt 挂死"
    assert "apt-get upgrade -y" in text
    assert "apt-get install -y --no-install-recommends -o Acquire::ForceIPv4=true iptables" in text
    assert "rm -rf /var/lib/apt/lists/*" in text


def test_ac6_dockerfile_uses_domestic_apt_mirror_by_default():
    """官方 deb.debian.org 在容器内慢且易挂死；默认走国内镜像，仍可用 ARG 覆盖。"""
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "ARG SANDBOX_APT_MIRROR=https://mirrors.ustc.edu.cn" in text
    assert "debian.sources" in text, "需要改写 sources 才能让 apt 走镜像"
    assert "${SANDBOX_APT_MIRROR}/debian-security" in text


def test_ac6_dockerfile_drops_packaging_tools():
    text = DOCKERFILE.read_text(encoding="utf-8")
    assert "pip uninstall -y pip setuptools" in text
    assert "rm -rf /usr/local/lib/python3.12/ensurepip" in text
    assert "import fastapi, uvicorn, fastembed" in text, "卸载后必须验证运行期依赖仍可导入"


def test_ac6_entrypoint_still_blocks_egress():
    text = (ROOT / "sandbox" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "iptables" in text and "DROP" in text
