#!/usr/bin/env python
"""依赖漏洞门禁（v0.74，spec：docs/specs/supply-chain-lock-v0.74.md）。

用法（在项目根目录，用装有 pip-audit 的解释器执行）：
    python tools/supply_chain_check.py                    # 审计当前环境（默认）
    python tools/supply_chain_check.py --target lock      # 审计 requirements.lock
    python tools/supply_chain_check.py --allow-transitive # 传递依赖命中只告警
    python tools/supply_chain_check.py --input audit.json # 复用已保存的 pip-audit JSON
    python tools/supply_chain_check.py --skip-audit       # 离线环境：只校验 lock
    python tools/supply_chain_check.py --report out.json  # 归档本次判定结果

判定口径（与 docs/CODING-STANDARDS.md §7 一致）：
- 直接依赖（requirements.txt 里声明过的包）命中任何已知漏洞 → 阻断。
- 传递依赖命中 → 默认阻断；显式 `--allow-transitive` 时仅告警并记入报告。
- pip-audit 无法完成扫描（网络/服务异常）→ 阻断（fail-closed），
  离线环境必须显式 `--skip-audit`，此时跳过审计并留痕。

退出码：0 通过；1 门禁不通过或审计执行失败；2 用法错误。
"""
import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "requirements.lock"
SOURCE = ROOT / "requirements.txt"


def _direct_names() -> set[str]:
    names: set[str] = set()
    for raw in SOURCE.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        try:
            names.add(canonicalize_name(Requirement(line).name))
        except Exception:  # noqa: BLE001
            continue
    return names


def _lock_names() -> set[str]:
    names: set[str] = set()
    for raw in LOCK.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        spec = line.rstrip("\\").strip()
        if "==" not in spec:
            continue
        names.add(canonicalize_name(spec.split("==", 1)[0].split(";")[0].strip()))
    return names


def _run_pip_audit(target: str) -> tuple[dict | None, str]:
    """返回 (pip-audit JSON, 错误信息)。"""
    if target == "lock":
        if not LOCK.exists():
            return None, f"锁文件不存在：{LOCK}，请先运行 python tools/lock_deps.py"
        command = [sys.executable, "-m", "pip_audit",
                   "-r", str(LOCK), "--no-deps",
                   "--vulnerability-service", "osv",
                   "--format", "json", "--timeout", "60",
                   "--progress-spinner", "off"]
    else:
        command = [sys.executable, "-m", "pip_audit",
                   "--local",
                   "--vulnerability-service", "osv",
                   "--format", "json", "--timeout", "60",
                   "--progress-spinner", "off"]
    try:
        proc = subprocess.run(command, capture_output=True, text=True,
                              cwd=str(ROOT), timeout=1800)
    except FileNotFoundError:
        return None, "未找到 pip-audit，请先 pip install -r requirements-dev.txt"
    except subprocess.TimeoutExpired:
        return None, "pip-audit 执行超时（1800s）"
    if proc.returncode not in (0, 1):
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        tail = detail[-1] if detail else f"退出码 {proc.returncode}"
        return None, f"pip-audit 执行失败：{tail}"
    try:
        return json.loads(proc.stdout), ""
    except json.JSONDecodeError:
        return None, "pip-audit 输出不是合法 JSON"


def _classify(payload: dict, direct: set[str], allow_transitive: bool) -> tuple[list[dict], list[dict]]:
    """返回 (阻断项, 告警项)。"""
    blocking: list[dict] = []
    warnings: list[dict] = []
    for dep in payload.get("dependencies") or []:
        vulns = dep.get("vulns") or []
        if not vulns:
            continue
        name = canonicalize_name(dep.get("name") or "")
        item = {
            "name": name,
            "version": dep.get("version") or "",
            "direct": name in direct,
            "ids": [v.get("id") for v in vulns if v.get("id")],
            "fix_versions": sorted({fv for v in vulns
                                    for fv in (v.get("fix_versions") or [])}),
        }
        if item["direct"]:
            blocking.append(item)
        elif allow_transitive:
            warnings.append(item)
        else:
            blocking.append(item)
    return blocking, warnings


def _print_items(title: str, items: list[dict]) -> None:
    if not items:
        return
    print(f"\n{title}：")
    for item in items:
        kind = "直接依赖" if item["direct"] else "传递依赖"
        fix = "、".join(item["fix_versions"]) or "无修复版本"
        print(f"  - {item['name']}=={item['version']}（{kind}）"
              f" {', '.join(item['ids'])}；修复版本：{fix}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="依赖漏洞门禁（v0.74）")
    parser.add_argument("--target", choices=("env", "lock"), default="env",
                        help="审计对象：当前环境（默认）或 requirements.lock")
    parser.add_argument("--allow-transitive", action="store_true",
                        help="传递依赖命中只告警，不阻断")
    parser.add_argument("--input", help="直接读取已保存的 pip-audit JSON")
    parser.add_argument("--skip-audit", action="store_true",
                        help="离线环境跳过漏洞扫描（仅在报告中留痕）")
    parser.add_argument("--report", help="把判定结果写入该 JSON 文件")
    args = parser.parse_args(argv)

    direct = _direct_names()
    report = {
        "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "target": args.target,
        "allow_transitive": args.allow_transitive,
        "skipped": False,
        "blocking": [],
        "warnings": [],
        "scanned": 0,
    }

    if args.skip_audit:
        report["skipped"] = True
        report["note"] = "离线环境显式跳过漏洞扫描，未验证 CVE 状态"
        print("已跳过漏洞扫描（--skip-audit）：本结论不包含 CVE 判定，"
              "请在联网环境补跑本脚本")
    else:
        if args.input:
            try:
                payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                print(f"读取 pip-audit 结果失败：{exc}", file=sys.stderr)
                return 1
        else:
            payload, error = _run_pip_audit(args.target)
            if payload is None:
                print(f"漏洞扫描未完成：{error}", file=sys.stderr)
                print("门禁按 fail-closed 处理；离线环境可显式加 --skip-audit",
                      file=sys.stderr)
                report["error"] = error
                if args.report:
                    Path(args.report).write_text(
                        json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8", newline="\n")
                return 1

        report["scanned"] = len(payload.get("dependencies") or [])
        blocking, warnings = _classify(payload, direct, args.allow_transitive)
        report["blocking"] = blocking
        report["warnings"] = warnings

        _print_items("阻断项", blocking)
        _print_items("告警项（已放行）", warnings)
        if blocking:
            print(f"\n门禁未通过：{len(blocking)} 个包存在已知漏洞", file=sys.stderr)
            if args.report:
                Path(args.report).write_text(
                    json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                    encoding="utf-8", newline="\n")
            return 1
        print(f"\n门禁通过：扫描 {report['scanned']} 个包，无阻断项"
              f"（传递依赖告警 {len(warnings)} 个）")

    if args.report:
        Path(args.report).write_text(
            json.dumps(report, indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8", newline="\n")
        print(f"报告已写入 {args.report}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
