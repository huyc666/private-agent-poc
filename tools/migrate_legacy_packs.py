# 既有领域包兼容迁移 CLI（v0.55.0）
"""扫描旧包并为缺失项补 rules.json / formula_eval.py。

默认只扫描；--apply 执行迁移。legacy 规则只登记 pack.yaml env 的数值默认值，
不生成判定表达式，避免迁移过程伪造业务口径。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _gate_line(gates: dict) -> str:
    marks = {"pass": "通过", "fail": "失败", "skipped": "跳过"}
    return " ".join(
        f"{key}:{marks.get((row or {}).get('status'), '?')}"
        for key, row in (gates or {}).items())


def _print_scan(rows: list[dict]) -> None:
    print(f"{'包名':<22} {'清单':<8} {'rules':<6} {'helper':<7} "
          f"{'数值env':<7} {'工具':<4}")
    for row in rows:
        print(f"{row['name']:<22} {str(row.get('status')):<8} "
              f"{('有' if row['has_rules'] else '缺'):<6} "
              f"{('有' if row['has_helper'] else '缺'):<7} "
              f"{row['numeric_env_keys']:<7} {row['tool_count']:<4}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="旧领域包兼容迁移")
    parser.add_argument("--apply", action="store_true", help="执行迁移")
    parser.add_argument("--pack", action="append", default=[],
                        help="只处理指定包，可重复")
    parser.add_argument("--no-rules", action="store_true",
                        help="不写 rules.json")
    parser.add_argument("--no-helper", action="store_true",
                        help="不复制 formula_eval.py")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--strict", action="store_true",
                        help="复检失败时退出码 1")
    args = parser.parse_args(argv)

    from server import pack_migration

    rows = pack_migration.scan_packs()
    if args.pack:
        wanted = {x.strip().lower() for x in args.pack}
        rows = [r for r in rows if r["name"] in wanted]
        missing = wanted - {r["name"] for r in rows}
        if missing:
            print(f"包不存在：{', '.join(sorted(missing))}", file=sys.stderr)
            return 2
    if not args.apply:
        if args.json:
            print(json.dumps(rows, ensure_ascii=False, indent=1))
        else:
            _print_scan(rows)
        return 0

    results = []
    for row in rows:
        result = pack_migration.migrate_pack(
            row["name"], write_rules=not args.no_rules,
            write_helper=not args.no_helper)
        results.append(result)
        if args.json:
            continue
        changed = "、".join(result.get("changed") or []) or "无"
        skipped = "；".join(result.get("skipped") or [])
        print(f"\n{result['name']}：已迁移 {changed}")
        if skipped:
            print(f"  跳过：{skipped}")
        if result.get("error"):
            print(f"  错误：{result['error']}")
            continue
        verify = result.get("verify") or {}
        print(f"  复检：{_gate_line(verify.get('gates') or {})}"
              f"（模型 {verify.get('models', 0)} / "
              f"阈值 {verify.get('thresholds', 0)}）")

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=1))
    if args.strict:
        bad = [r for r in results
               if r.get("error") or not (r.get("verify") or {}).get("ok")]
        return 1 if bad else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
