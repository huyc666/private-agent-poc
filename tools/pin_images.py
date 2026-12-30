#!/usr/bin/env python
"""镜像摘要固定（v0.75，spec：docs/specs/image-pinning-v0.75.md）。

用法（项目根目录）：
    python tools/pin_images.py --write            # 解析 registry 当前摘要并回写 pins 与 compose
    python tools/pin_images.py --check            # 校验 compose 摘要与 pins 一致，并联网比对 registry
    python tools/pin_images.py --check --offline  # 离线：只校验 compose 与 pins 自洽

设计要点：
- compose 里写多架构 index digest（`repo@sha256:<index>`），运行时按本机架构选 manifest；
  平台 manifest digest 另存 `docker/image-pins.json` 供审计与离线导出。
- Docker Hub 直连在内网/本机常不可达，解析统一走镜像站（默认 docker.m.daocloud.io，
  可用 PAP_DOCKER_HUB_MIRROR 覆盖）。摘要与 registry 无关，镜像站返回的 index digest
  与 Docker Hub 一致。
- `poc-sandbox` 是本地构建镜像，不写摘要（compose 里 `build:` 决定内容），
  只在 pins 的 `local_builds` 里记录最近一次构建的镜像 ID。

退出码：0 通过；1 校验失败或解析失败；2 用法错误。
"""
import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PINS_PATH = ROOT / "docker" / "image-pins.json"
COMPOSE_GLOB = "docker/*.yml"

ACCEPT = ",".join((
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
))

HUB_MIRROR = os.environ.get("PAP_DOCKER_HUB_MIRROR", "https://docker.m.daocloud.io").rstrip("/")
REGISTRY_ENDPOINTS = {
    "docker.io": HUB_MIRROR,
    "ghcr.io": "https://ghcr.io",
    "quay.io": "https://quay.io",
}

LOCAL_BUILDS = ("poc-sandbox", "pap-agent")

# 替代来源记录（spec D2）：pgsty/minio 为项目长期采用的镜像，不回切官方；
# 该映射只在 pins 缺 replaces 字段时兜底写入，不参与摘要解析。
REPLACEMENTS = {"pgsty/minio:latest": "minio/minio:latest"}

IMAGE_LINE = re.compile(r"^(\s*image:\s*)(\S+)\s*$")


def _split_tag(ref: str) -> tuple[str, str]:
    """`repo/name:tag` → (repo/name, tag)。已带 digest 的输入返回原样。"""
    if "@" in ref:
        return ref.split("@", 1)[0], ""
    head, _, last = ref.rpartition("/")
    if ":" in last:
        name, _, tag = last.partition(":")
        return (f"{head}/{name}" if head else name), tag
    return ref, "latest"


def _parse_ref(ref: str) -> tuple[str, str, str]:
    """返回 (registry, 规范 repository, tag)。"""
    body, tag = _split_tag(ref)
    first, sep, rest = body.partition("/")
    if sep and ("." in first or ":" in first or first == "localhost"):
        registry, repository = first, rest
    else:
        registry, repository = "docker.io", body
    if registry == "docker.io" and "/" not in repository:
        repository = f"library/{repository}"
    return registry, repository, tag or "latest"


def _token(realm: str, service: str, scope: str) -> str:
    query = urllib.parse.urlencode({"service": service, "scope": scope})
    with urllib.request.urlopen(f"{realm}?{query}", timeout=60) as resp:
        return json.loads(resp.read())["token"]


def _request(url: str, token: str | None, method: str = "GET"):
    headers = {"Accept": ACCEPT}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, method=method, headers=headers)
    return urllib.request.urlopen(req, timeout=120)


def _resolve(registry: str, repository: str, tag: str) -> dict:
    """解析 registry 上的 index digest 与平台 manifest digest。"""
    endpoint = REGISTRY_ENDPOINTS.get(registry, f"https://{registry}")
    url = f"{endpoint}/v2/{repository}/manifests/{tag}"
    token = None
    try:
        resp = _request(url, token)
    except urllib.error.HTTPError as exc:
        if exc.code != 401:
            raise
        challenge = exc.headers.get("WWW-Authenticate") or ""
        if not challenge.startswith("Bearer "):
            raise
        fields = dict(
            part.split("=", 1) for part in challenge[len("Bearer "):].split(",") if "=" in part
        )
        token = _token(
            fields["realm"].strip('"'),
            fields["service"].strip('"'),
            fields["scope"].strip('"'),
        )
        resp = _request(url, token)

    with resp:
        digest = resp.headers.get("Docker-Content-Digest") or ""
        media_type = resp.headers.get("Content-Type") or ""
        payload = json.loads(resp.read() or b"{}")

    platforms: dict[str, str] = {}
    for entry in payload.get("manifests") or []:
        platform = entry.get("platform") or {}
        os_name, arch = platform.get("os"), platform.get("architecture")
        if not os_name or not arch or os_name == "unknown":
            continue
        variant = platform.get("variant")
        key = f"{os_name}/{arch}" + (f"/{variant}" if variant else "")
        platforms[key] = entry.get("digest") or ""

    if not digest:
        raise RuntimeError(f"{registry}/{repository}:{tag} 未返回 Docker-Content-Digest")
    return {
        "index_digest": digest,
        "media_type": media_type.split(";")[0].strip(),
        "platform_digests": platforms,
    }


def _compose_entries() -> list[dict]:
    entries: list[dict] = []
    for path in sorted(ROOT.glob(COMPOSE_GLOB)):
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), start=1):
            match = IMAGE_LINE.match(line)
            if match:
                entries.append({
                    "file": str(path.relative_to(ROOT)).replace("\\", "/"),
                    "line": lineno,
                    "raw": match.group(2),
                    "indent": match.group(1),
                })
    return entries


def _is_local(raw: str) -> bool:
    body, _ = _split_tag(raw)
    return body in LOCAL_BUILDS


def _pinned_ref(raw: str, digest: str) -> str:
    """保留原 tag 再追加摘要：`repo:tag@sha256:...`，便于人读且符合 OCI 引用语法。"""
    return f"{raw.split('@', 1)[0]}@{digest}"


def _load_pins() -> dict:
    if not PINS_PATH.exists():
        return {"schema": 1, "pins": [], "local_builds": []}
    return json.loads(PINS_PATH.read_text(encoding="utf-8"))


def _write_json(payload: dict) -> None:
    PINS_PATH.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8", newline="\n",
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _local_image_id(reference: str) -> str:
    try:
        proc = subprocess.run(
            ["docker", "image", "inspect", reference, "--format", "{{.Id}}"],
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def cmd_write() -> int:
    entries = _compose_entries()
    previous = _load_pins().get("pins") or []
    previous_by_digest = {p.get("index_digest"): p for p in previous if p.get("index_digest")}
    pins: list[dict] = []
    local_builds: list[dict] = []
    failures = 0

    for entry in entries:
        raw = entry["raw"]
        if _is_local(raw):
            if any(b["reference"] == raw for b in local_builds):
                continue
            local_builds.append({
                "reference": raw,
                "image_id": _local_image_id(raw),
                "resolved_at": _now(),
            })
            continue

        # compose 已被 --write 改写成 `repo@sha256:` 时，原 tag 只能从既有 pins 反查
        pinned_digest = raw.split("@", 1)[1] if "@sha256:" in raw else ""
        known = previous_by_digest.get(pinned_digest) if pinned_digest else None
        reference = raw
        if known:
            reference = known.get("reference") or f"{known['compose_repo']}:{known['tag']}"
        registry, repository, tag = _parse_ref(reference)
        try:
            resolved = _resolve(registry, repository, tag)
        except Exception as exc:  # noqa: BLE001 - 网络异常统一报错并继续
            print(f"解析失败 {raw}：{type(exc).__name__}: {exc}", file=sys.stderr)
            failures += 1
            continue

        old = known or {}
        changed = old.get("index_digest") != resolved["index_digest"]
        replacement = old.get("replaces") or REPLACEMENTS.get(reference)
        pin = {
            "reference": reference,
            "upstream": old.get("upstream") or reference,
            "registry": registry,
            "repository": repository,
            "tag": tag,
            "index_digest": resolved["index_digest"],
            "media_type": resolved["media_type"],
            "platform_digests": resolved["platform_digests"],
            "resolved_at": _now() if changed or not old else old.get("resolved_at"),
        }
        if replacement:
            pin["replaces"] = replacement
        pins.append(pin)

    if failures:
        print(f"有 {failures} 个镜像解析失败，未写入 pins", file=sys.stderr)
        return 1

    by_digest = {p["index_digest"]: p for p in pins}
    for path in sorted(ROOT.glob(COMPOSE_GLOB)):
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        touched = False
        for index, line in enumerate(lines):
            match = IMAGE_LINE.match(line)
            if not match:
                continue
            raw = match.group(2)
            if _is_local(raw):
                continue
            digest = raw.split("@", 1)[1] if "@sha256:" in raw else ""
            pin = by_digest.get(digest) if digest else next(
                (p for p in pins if p["reference"] == raw), None)
            if not pin:
                continue
            new_line = f"{match.group(1)}{_pinned_ref(pin['reference'], pin['index_digest'])}"
            if new_line != line:
                lines[index] = new_line
                touched = True
        if touched:
            path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    _write_json({"schema": 1, "generated_at": _now(), "pins": pins,
                 "local_builds": local_builds})
    print(f"已写入 {PINS_PATH.relative_to(ROOT)}：{len(pins)} 个镜像，"
          f"{len(local_builds)} 个本地构建")
    for pin in pins:
        print(f"  - {pin['reference']} → {pin['index_digest']}")
    return 0


def cmd_check(offline: bool) -> int:
    pins_payload = _load_pins()
    by_digest = {p["index_digest"]: p for p in pins_payload.get("pins") or []}
    if not by_digest:
        print("docker/image-pins.json 缺失或为空，请先运行 --write", file=sys.stderr)
        return 1

    problems: list[str] = []
    checked = 0
    for entry in _compose_entries():
        raw = entry["raw"]
        if _is_local(raw):
            continue
        where = f"{entry['file']}:{entry['line']}"
        if "@sha256:" not in raw:
            problems.append(f"{where} 未固定摘要：{raw}")
            continue
        repo, digest = raw.split("@", 1)
        pin = by_digest.get(digest)
        if not pin:
            problems.append(f"{where} 摘要不在 image-pins.json 中：{raw[:60]}")
            continue
        if pin["reference"] != repo:
            problems.append(
                f"{where} 引用与 pins 不一致：compose={repo} pins={pin['reference']}")
            continue
        checked += 1
        if offline:
            continue
        try:
            current = _resolve(pin["registry"], pin["repository"], pin["tag"])
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{where} 无法解析 registry：{type(exc).__name__}: {exc}")
            continue
        if current["index_digest"] != pin["index_digest"]:
            problems.append(
                f"{where} 上游已漂移：pins={pin['index_digest'][:19]}… "
                f"registry={current['index_digest'][:19]}…（确认升级后运行 --write）"
            )

    for problem in problems:
        print(f"  ✗ {problem}", file=sys.stderr)
    if problems:
        print(f"\n镜像摘要校验未通过：{len(problems)} 项问题", file=sys.stderr)
        return 1
    mode = "离线（未比对 registry）" if offline else "含 registry 比对"
    print(f"镜像摘要校验通过：{checked} 个引用，模式={mode}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="镜像摘要固定（v0.75）")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--write", action="store_true", help="解析 registry 并回写 pins 与 compose")
    group.add_argument("--check", action="store_true", help="校验 compose 与 pins 一致")
    parser.add_argument("--offline", action="store_true", help="--check 时跳过 registry 比对")
    args = parser.parse_args(argv)

    if args.write:
        return cmd_write()
    return cmd_check(args.offline)


if __name__ == "__main__":
    sys.exit(main())
