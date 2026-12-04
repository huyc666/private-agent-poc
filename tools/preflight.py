#!/usr/bin/env python
"""生产就绪自检 CLI（v0.30.0，spec：docs/specs/production-preflight-v0.30.0.md）。

用法（在项目根目录）：
    python tools/preflight.py                # 全量检查（含网络探测）
    python tools/preflight.py --skip-network # 只做配置/状态检查
    python tools/preflight.py --json         # 机器可读输出（供 CI/运维脚本消费）
    python tools/preflight.py --strict       # warn 也算不通过（退出码 1）
    python tools/preflight.py --only auth.cookie_secure,secrets.pack_signing

退出码：0 通过；1 有 fail（--strict 时 warn 也算）；2 参数错误。
自检只读：不改 .env、不签包、不启停容器。
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from server import preflight  # noqa: E402

_STATUS_LABEL = {"pass": "通过", "warn": "警告", "fail": "失败", "skip": "跳过"}
_STATUS_ORDER = {"fail": 0, "warn": 1, "skip": 2, "pass": 3}


def _render(result: dict) -> None:
    """按分组打印表格；失败项排在各分组最前。"""
    groups: dict[str, list[dict]] = {}
    for item in result["checks"]:
        groups.setdefault(item["group"], []).append(item)
    for group, items in groups.items():
        print(f"\n[{group}]")
        for item in sorted(items, key=lambda i: _STATUS_ORDER.get(i["status"], 9)):
            label = _STATUS_LABEL.get(item["status"], item["status"])
            print(f"  {label}  {item['id']:<28} {item['title']}")
            if item.get("detail"):
                print(f"          {item['detail']}")
            if item["status"] in ("fail", "warn") and item.get("hint"):
                print(f"          → {item['hint']}")
    counts = result["counts"]
    verdict = "通过" if result["ok"] else "未通过"
    print(f"\n结论：{verdict} · 通过 {counts['pass']} / 警告 {counts['warn']}"
          f" / 失败 {counts['fail']} / 跳过 {counts['skip']}"
          f"（{result['duration_ms']} ms）")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="生产就绪自检（只读）",
        epilog="检查项 id 见 docs/specs/production-preflight-v0.30.0.md §2.3")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--strict", action="store_true", help="警告也算不通过")
    parser.add_argument("--skip-network", action="store_true",
                        help="跳过网络探测（沙箱/模型/数据库连通性）")
    parser.add_argument("--only", default="",
                        help="只跑指定检查 id（逗号分隔）")
    args = parser.parse_args(argv)

    checks = [c.strip() for c in args.only.split(",") if c.strip()] or None
    if checks:
        unknown = [c for c in checks if c not in preflight.CHECK_IDS]
        if unknown:
            print(f"未知检查 id：{', '.join(unknown)}", file=sys.stderr)
            return 2

    result = preflight.run(checks=checks, network=not args.skip_network)
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _render(result)
    return preflight.exit_code(result, strict=args.strict)


if __name__ == "__main__":
    sys.exit(main())
