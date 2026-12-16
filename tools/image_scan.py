#!/usr/bin/env python
"""镜像漏洞扫描与门禁（v0.75，spec：docs/specs/image-pinning-v0.75.md）。

用法（项目根目录，需本机 Kiri/docker 可用）：
    python tools/image_scan.py                                  # 扫描沙箱镜像
    python tools/image_scan.py --image poc-sandbox:latest --image postgres:16
    python tools/image_scan.py --input trivy.json --label poc-sandbox  # 复用已有结果
    python tools/image_scan.py --download-db                    # 先拉漏洞库再扫

判定口径（spec §3 D3/D4）：
- CRITICAL 或 HIGH 且存在修复版本（FixedVersion 非空）→ 阻断。
- 无修复版本的 CRITICAL/HIGH → 只告警并计入报告（上游未修，无法在本仓库解决）。
- 白名单 `docs/sbom/image-scan-allowlist.json` 命中且未过期 → 放行并留痕；
  白名单条目缺理由或缺到期日、或已过期 → 视为未命中（仍然阻断）。

退出码：0 通过；1 门禁不通过或扫描失败；2 用法错误。
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "docs" / "sbom" / "image-scan-v0.75.json"
DEFAULT_ALLOWLIST = ROOT / "docs" / "sbom" / "image-scan-allowlist.json"
TRIVY_IMAGE = "aquasec/trivy:latest"
DB_REPOSITORY = "docker.m.daocloud.io/aquasec/trivy-db:2"
BLOCKING_SEVERITIES = ("CRITICAL", "HIGH")


def _cache_dir(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).resolve()
    env = os.environ.get("TRIVY_CACHE_DIR")
    if env:
        return Path(env).resolve()
    return Path(os.environ.get("TEMP") or os.path.expanduser("~/.cache")) / "trivycache"


def _docker(args: list[str], cache: Path) -> subprocess.CompletedProcess:
    command = [
        "docker", "run", "--rm",
        "-v", "/var/run/docker.sock:/var/run/docker.sock",
        "-v", f"{cache}:/root/.cache",
        TRIVY_IMAGE, *args,
    ]
    return subprocess.run(command, capture_output=True, text=True, timeout=3600)


def _download_db(cache: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    proc = _docker(
        ["image", "--download-db-only", "--db-repository", DB_REPOSITORY], cache
    )
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise RuntimeError(f"下载漏洞库失败：{tail[-1] if tail else proc.returncode}")
    print(f"漏洞库已就绪：{cache}")


def _scan(image: str, cache: Path, timeout: str) -> dict:
    cache.mkdir(parents=True, exist_ok=True)
    # fanal 以 layer digest 为键；本地重建过的镜像会命中旧缓存并报 unknown diffID
    shutil.rmtree(cache / "trivy" / "fanal", ignore_errors=True)
    name = image.replace("/", "_").replace(":", "_")
    out = cache / f"{name}.json"
    proc = _docker(
        ["image", "--skip-db-update", "--scanners", "vuln", "--format", "json",
         "-o", f"/root/.cache/{out.name}", "--timeout", timeout, image],
        cache,
    )
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise RuntimeError(f"扫描 {image} 失败：{tail[-1] if tail else proc.returncode}")
    return json.loads(out.read_text(encoding="utf-8"))


def _records(payload: dict) -> list[dict]:
    records: list[dict] = []
    for result in payload.get("Results") or []:
        for vuln in result.get("Vulnerabilities") or []:
            records.append({
                "id": vuln.get("VulnerabilityID") or "",
                "package": vuln.get("PkgName") or "",
                "installed": vuln.get("InstalledVersion") or "",
                "fixed": vuln.get("FixedVersion") or "",
                "severity": (vuln.get("Severity") or "UNKNOWN").upper(),
                "target": result.get("Target") or "",
                "class": result.get("Class") or "",
                "title": vuln.get("Title") or "",
            })
    return records


def _allowlist(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    entries: dict[str, dict] = {}
    for item in payload.get("entries") or []:
        vuln_id = (item.get("id") or "").strip()
        if not vuln_id:
            continue
        entries[vuln_id] = {
            "reason": (item.get("reason") or "").strip(),
            "expires": (item.get("expires") or "").strip(),
            "package": (item.get("package") or "").strip(),
        }
    return entries


def _allow_state(entry: dict | None, today: date) -> str:
    """返回 ok / missing-reason / missing-expiry / invalid-expiry / expired。"""
    if not entry:
        return "absent"
    if not entry["reason"]:
        return "missing-reason"
    if not entry["expires"]:
        return "missing-expiry"
    try:
        expires = date.fromisoformat(entry["expires"])
    except ValueError:
        return "invalid-expiry"
    return "expired" if expires < today else "ok"


def _classify(records: list[dict], allowlist: dict[str, dict],
              today: date) -> dict:
    blocking: list[dict] = []
    warnings: list[dict] = []
    allowed: list[dict] = []
    invalid: list[dict] = []

    for record in records:
        severity = record["severity"]
        fixable = bool(record["fixed"])
        entry = allowlist.get(record["id"])
        state = _allow_state(entry, today)
        item = dict(record)
        if state != "ok" and entry is not None:
            item["allowlist_state"] = state
            invalid.append(item)

        if severity not in BLOCKING_SEVERITIES:
            continue
        if not fixable:
            warnings.append(item)
            continue
        if state == "ok":
            item["reason"] = entry["reason"]
            item["expires"] = entry["expires"]
            allowed.append(item)
            continue
        blocking.append(item)
    return {"blocking": blocking, "warnings": warnings,
            "allowed": allowed, "invalid_allowlist": invalid}


def _print_items(title: str, items: list[dict], limit: int = 20) -> None:
    if not items:
        return
    print(f"\n{title}（{len(items)}）：")
    for item in items[:limit]:
        fix = item["fixed"] or "无修复版本"
        print(f"  - [{item['severity']}] {item['package']} {item['installed']} "
              f"→ {fix} {item['id']}")
    if len(items) > limit:
        print(f"  … 其余 {len(items) - limit} 项见报告")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="镜像漏洞扫描与门禁（v0.75）")
    parser.add_argument("--image", action="append", default=[],
                        help="要扫描的镜像（可重复，默认 poc-sandbox:latest）")
    parser.add_argument("--input", help="复用已保存的 Trivy JSON（需配 --label）")
    parser.add_argument("--label", help="--input 对应的镜像名")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="报告输出路径")
    parser.add_argument("--allowlist", default=str(DEFAULT_ALLOWLIST))
    parser.add_argument("--cache-dir", help="Trivy 缓存目录（默认 %%TEMP%%/trivycache）")
    parser.add_argument("--download-db", action="store_true", help="扫描前先下载漏洞库")
    parser.add_argument("--timeout", default="20m", help="单镜像扫描超时（Trivy 格式）")
    args = parser.parse_args(argv)

    cache = _cache_dir(args.cache_dir)
    allowlist = _allowlist(Path(args.allowlist))
    today = date.today()

    images: list[tuple[str, dict]] = []
    if args.input:
        if not args.label:
            parser.error("--input 必须同时给 --label")
        images.append((args.label, json.loads(Path(args.input).read_text(encoding="utf-8"))))
    else:
        targets = args.image or ["poc-sandbox:latest"]
        if args.download_db:
            try:
                _download_db(cache)
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                print(f"漏洞库准备失败：{exc}", file=sys.stderr)
                return 1
        for image in targets:
            try:
                images.append((image, _scan(image, cache, args.timeout)))
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
                print(f"镜像扫描失败：{exc}", file=sys.stderr)
                return 1

    report = {
        "schema": 1,
        "generated_at": date.today().isoformat(),
        "policy": {
            "blocking": "CRITICAL/HIGH 且存在修复版本，且未被有效白名单覆盖",
            "warning": "CRITICAL/HIGH 但上游无修复版本",
        },
        "images": [],
    }
    total_blocking = 0
    for image, payload in images:
        records = _records(payload)
        verdict = _classify(records, allowlist, today)
        counts: dict[str, int] = {}
        for record in records:
            counts[record["severity"]] = counts.get(record["severity"], 0) + 1
        total_blocking += len(verdict["blocking"])
        report["images"].append({
            "image": image,
            "counts": counts,
            "blocking": verdict["blocking"],
            "warnings": verdict["warnings"],
            "allowlisted": verdict["allowed"],
            "invalid_allowlist": verdict["invalid_allowlist"],
        })
        print(f"{image}: 共 {len(records)} 条 "
              f"(CRITICAL={counts.get('CRITICAL', 0)} HIGH={counts.get('HIGH', 0)} "
              f"MEDIUM={counts.get('MEDIUM', 0)} LOW={counts.get('LOW', 0)} "
              f"UNKNOWN={counts.get('UNKNOWN', 0)})")
        _print_items("阻断项（有修复版本未修）", verdict["blocking"])
        _print_items("告警项（上游无修复版本）", verdict["warnings"], limit=5)
        _print_items("白名单放行", verdict["allowed"])
        _print_items("白名单无效（按阻断处理）", verdict["invalid_allowlist"], limit=5)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8", newline="\n")
    print(f"\n报告已写入 {out_path}")

    if total_blocking:
        print(f"门禁未通过：{total_blocking} 条有修复版本的高危/严重漏洞",
              file=sys.stderr)
        return 1
    print("门禁通过：无「有修复版本」的 CRITICAL/HIGH 漏洞")
    return 0


if __name__ == "__main__":
    sys.exit(main())
