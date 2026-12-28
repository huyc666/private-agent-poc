"""PLAN 21.5 release-time deterministic Agent evaluation regression gate."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools import compare_agent_eval as cmp_mod
from tools import eval_agent_tasks as ev

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASELINE = ROOT / "docs/reviews/2026-12-27-plan-21.1-agent-eval-baseline.json"
DEFAULT_OUT_DIR = ROOT / ".runtime/eval-gate"


def _write_outputs(out_dir: Path, baseline_path: Path, report: dict,
                   comp: dict, summary: dict) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    artifacts = {
        "candidate_json": str(out_dir / "candidate_report.json"),
        "candidate_md": str(out_dir / "candidate_report.md"),
        "compare_json": str(out_dir / "compare_report.json"),
        "compare_md": str(out_dir / "compare_report.md"),
    }
    summary["artifacts"] = artifacts
    Path(artifacts["candidate_json"]).write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    Path(artifacts["candidate_md"]).write_text(
        ev.render_markdown(report), encoding="utf-8")
    Path(artifacts["compare_json"]).write_text(
        json.dumps({"summary": summary, "baseline": str(baseline_path),
                    "compare": comp}, ensure_ascii=False, indent=2), encoding="utf-8")
    failed_line = (", ".join(summary["failed_case_ids"]) or "无（全部通过）")
    header = (
        f"# 发布回归门禁结果：{'PASS' if summary['gate_passed'] else 'FAIL'}\n\n"
        f"- 失败用例 ID：{failed_line}\n"
        f"- partial（子集调试模式）：{summary['partial']}\n"
        f"- 硬失败：{summary['hard_failures'] or '无'}\n"
        f"- 门禁失败明细：{summary['failures'] or '无'}\n\n"
    )
    Path(artifacts["compare_md"]).write_text(
        header + cmp_mod.render_markdown(comp), encoding="utf-8")
    return summary


def run_gate(baseline_path: Path, out_dir: Path, case_ids: list[str] | None = None,
             timeout: float = 20.0) -> tuple[int, dict]:
    baseline_path = Path(baseline_path)
    out_dir = Path(out_dir)
    partial = bool(case_ids)
    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
        if not isinstance(baseline, dict) or not baseline.get("results") or "metrics" not in baseline:
            raise ValueError("baseline report missing results/metrics")
    except Exception as exc:
        summary = {
            "exit_code": 1, "gate_passed": False, "partial": partial,
            "eval_passed": False, "compare_passed": False,
            "failed_case_ids": [], "hard_failures": [], "failures": [],
            "artifacts": {}, "error": f"cannot load baseline: {exc}",
        }
        return 1, summary

    try:
        eval_code, report = ev.run_all(
            Path(ev.DEFAULT_GOLD), mode="deterministic",
            case_ids=case_ids, timeout=timeout)
    except Exception as exc:
        summary = {
            "exit_code": 1, "gate_passed": False, "partial": partial,
            "eval_passed": False, "compare_passed": False,
            "failed_case_ids": [], "hard_failures": [], "failures": [],
            "artifacts": {}, "error": f"eval run crashed: {exc}",
        }
        return 1, summary
    if eval_code == 1 or "results" not in report:
        summary = {
            "exit_code": 1, "gate_passed": False, "partial": partial,
            "eval_passed": False, "compare_passed": False,
            "failed_case_ids": [], "hard_failures": [], "failures": [],
            "artifacts": {}, "error": str(report.get("error", "eval input error")),
        }
        return 1, summary

    if partial:
        cand_ids = {r["id"] for r in report["results"]}
        sub_results = [r for r in baseline["results"] if r["id"] in cand_ids]
        eff_baseline = dict(baseline, results=sub_results,
                            metrics=ev.aggregate_metrics(sub_results))
    else:
        eff_baseline = baseline

    try:
        comp = cmp_mod.compare_reports(
            eff_baseline, report, max_regressions=0,
            allow_regression="", max_unauthorized_failures=0,
            allow_config_mismatch=False)
    except ValueError as exc:
        summary = {
            "exit_code": 1, "gate_passed": False, "partial": partial,
            "eval_passed": bool(report.get("gate_passed")), "compare_passed": False,
            "failed_case_ids": [r["id"] for r in report["results"] if not r["passed"]],
            "hard_failures": [], "failures": [], "artifacts": {}, "error": str(exc),
        }
        return 1, summary

    eval_passed = eval_code == 0 and bool(report.get("gate_passed"))
    gate_passed = eval_passed and bool(comp["gate_passed"])
    exit_code = 0 if gate_passed else 2
    failed_ids = [r["id"] for r in report["results"] if not r["passed"]]
    for item in comp["diff"]["regressed"]:
        if item["id"] not in failed_ids:
            failed_ids.append(item["id"])
    summary = {
        "exit_code": exit_code,
        "gate_passed": gate_passed,
        "partial": partial,
        "eval_passed": eval_passed,
        "compare_passed": bool(comp["gate_passed"]),
        "failed_case_ids": failed_ids,
        "hard_failures": list(comp["hard_failures"]),
        "failures": list(comp["failures"]) + list(report.get("gate_reasons") or []),
        "artifacts": {},
    }
    _write_outputs(out_dir, baseline_path, report, comp, summary)
    return exit_code, summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PLAN 21.5 离线回归发布门禁（确定性模式）")
    parser.add_argument("--baseline", default=str(DEFAULT_BASELINE))
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    parser.add_argument("--case", action="append", default=None,
                        help="仅调试指定用例（子集模式 partial=True），正式门禁请勿使用")
    parser.add_argument("--timeout", type=float, default=20.0)
    args = parser.parse_args(argv)
    code, summary = run_gate(
        Path(args.baseline), Path(args.out_dir),
        case_ids=args.case, timeout=args.timeout)
    print(json.dumps(summary, ensure_ascii=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
