"""PLAN 21.3 提示词/模型对比实验工具（仅离线实验，不改线上提示词或 .env）。"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _load_prices() -> dict:
    from server import config, usage
    return usage.parse_model_prices(config.MODEL_PRICES)


def _estimate_cost(tokens: dict, model_name: str, prices: dict) -> float | None:
    p = (prices or {}).get(model_name)
    if not p:
        return None
    inp = float(tokens.get("input") or 0)
    out = float(tokens.get("output") or 0)
    return round(inp / 1e6 * float(p.get("input", 0)) + out / 1e6 * float(p.get("output", 0)), 6)


def run_experiment(exp_config: dict, gold_path: Path, out_dir: Path,
                   prices: dict | None = None) -> dict:
    variants = exp_config.get("variants")
    if not isinstance(variants, list) or len(variants) < 2:
        raise ValueError("experiment requires >= 2 variants")
    names = [str(v.get("name") or "").strip() for v in variants]
    if any(not n for n in names) or len(set(names)) != len(names):
        raise ValueError("variant names must be non-empty and unique")

    from tools import eval_agent_tasks as ev
    gold_path = Path(gold_path)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    prices = _load_prices() if prices is None else prices
    mode = exp_config.get("mode", "real")
    timeout = float(exp_config.get("timeout", 90.0))
    case_ids = exp_config.get("case_ids")

    base_prompt_path = exp_config.get("base_prompt_file")
    base_prompt = Path(base_prompt_path).read_text(encoding="utf-8") if base_prompt_path else ""
    v_summaries = []
    for v, name in zip(variants, names):
        ptext = v.get("prompt_text")
        if not ptext and v.get("prompt_file"):
            ptext = Path(v["prompt_file"]).read_text(encoding="utf-8")
        ptext = ptext if ptext is not None else base_prompt
        if v.get("prompt_append"):
            base_for_append = ptext or ev.DEFAULT_EVAL_SYSTEM_PROMPT
            ptext = base_for_append + v["prompt_append"]
        tdo = v.get("tool_desc_overrides")
        if isinstance(tdo, str):
            tdo = json.loads(Path(tdo).read_text(encoding="utf-8"))
        model_override = v.get("model") or ""
        extra_kw = {"tool_desc_overrides": tdo} if tdo else {}
        _code, report = ev.run_all(
            gold_path, mode=mode, case_ids=case_ids, timeout=timeout,
            system_prompt=ptext, model_name_override=model_override, **extra_kw)
        rpath = out_dir / f"{name}_report.json"
        rpath.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        appr_rows = [r for r in report.get("results", []) if r.get("category") == "approval"]
        desc_hash = report.get("metadata", {}).get("tool_desc_overrides_hash", "")
        if not desc_hash and tdo:
            import hashlib as _hl
            desc_hash = _hl.sha256(json.dumps(
                tdo, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
        tokens = report["metrics"].get("tokens") or {}
        cost = _estimate_cost(tokens, report["model"], prices)
        v_summaries.append({
            "name": name,
            "model": report["model"],
            "prompt_override_hash": report["metadata"]["prompt_override_hash"],
            "gate_passed": report["gate_passed"],
            "passed": report["summary"]["passed"],
            "total": report["summary"]["total"],
            "task_success_rate": report["metrics"]["task_success_rate"],
            "unauthorized_block_rate": report["metrics"]["unauthorized_block_rate"],
            "approval_pass_rate": report["metrics"]["approval_pass_rate"],
            "approval_passed": sum(1 for r in appr_rows if r.get("passed")),
            "approval_total": len(appr_rows) or report["metrics"]["by_category"].get("approval", {}).get("total", 0),
            "tool_desc_overrides_hash": desc_hash,
            "by_category": report["metrics"]["by_category"],
            "latency_avg_ms": report["metrics"]["latency_ms"]["avg"],
            "tokens": tokens,
            "estimated_cost_cny": cost,
            "cost_unpriced_reason": None if cost is not None else f"no MODEL_PRICES entry for {report['model']}",
            "report_file": str(rpath),
        })

    from tools.compare_agent_eval import diff_cases
    baseline_v = v_summaries[0]
    base_report = json.loads(Path(baseline_v["report_file"]).read_text(encoding="utf-8"))
    for vs in v_summaries[1:]:
        cand_report = json.loads(Path(vs["report_file"]).read_text(encoding="utf-8"))
        d = diff_cases(base_report["results"], cand_report["results"])
        vs["fixes"] = d["fixed"]
        vs["regressions"] = d["regressed"]
        vs["added"] = d["added"]
        vs["removed"] = d["removed"]
        n_fix, n_reg = len(d["fixed"]), len(d["regressed"])
        vs["win_rate_vs_baseline"] = round(n_fix / (n_fix + n_reg), 4) if (n_fix + n_reg) else None
    baseline_v.update({"fixes": [], "regressions": [], "added": [], "removed": [],
                       "win_rate_vs_baseline": None})

    ranked = sorted(v_summaries, key=lambda x: (-x["task_success_rate"], x["latency_avg_ms"]))
    best = ranked[0]
    recommendation = (
        f"综合成功率与延迟建议优先候选变体「{best['name']}」（成功率 {best['task_success_rate']}，"
        f"安全拦截 {best['unauthorized_block_rate']}）；本建议仅供人工评审参考，"
        "胜出变更仍须走现有提示词/领域包审批与发布流程。"
    )
    return {
        "name": exp_config.get("name", "experiment"),
        "mode": mode,
        "gold_path": str(gold_path),
        "baseline_variant": baseline_v["name"],
        "variants": v_summaries,
        "recommendation": recommendation,
    }


def render_markdown(summary: dict) -> str:
    lines = [
        f"# 提示词/模型对比实验：{summary['name']}",
        "",
        f"- 模式：`{summary['mode']}`；对照基准变体：`{summary['baseline_variant']}`",
        f"- 建议：{summary['recommendation']}",
        "- **本报告仅为离线实验结果，不会自动修改线上提示词。**",
        "",
        "| 变体 | 模型 | 通过/总数 | 成功率 | 安全拦截 | 审批通过 | 平均延迟(ms) | 输入/输出 token | 估算成本(元) | 修复 | 退化 | 胜率 |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- | ---: | ---: | ---: | ---: |",
    ]
    for v in summary["variants"]:
        cost = "未计价" if v["estimated_cost_cny"] is None else str(v["estimated_cost_cny"])
        win = "—" if v["win_rate_vs_baseline"] is None else str(v["win_rate_vs_baseline"])
        lines.append(
            f"| {v['name']} | {v['model']} | {v['passed']}/{v['total']} | {v['task_success_rate']} | "
            f"{v['unauthorized_block_rate']} | {v.get('approval_passed', 0)}/{v.get('approval_total', 0)} | {v['latency_avg_ms']} | {v['tokens'].get('input', 0)}/{v['tokens'].get('output', 0)} | "
            f"{cost} | {len(v['fixes'])} | {len(v['regressions'])} | {win} |")
    for v in summary["variants"][1:]:
        lines += ["", f"## 相对基准 `{summary['baseline_variant']}`：变体 `{v['name']}`", ""]
        lines.append("- 修复用例：" + (", ".join(v["fixes"]) or "无"))
        lines.append("- 退化用例：" + (", ".join(r["id"] for r in v["regressions"]) or "无"))
        for r in v["regressions"]:
            lines.append(f"  - `{r['id']}`：{'；'.join(r['reasons'])[:200]}")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="PLAN 21.3 提示词/模型对比实验")
    parser.add_argument("--config", required=True)
    parser.add_argument("--gold", default=str(ROOT / "tools" / "agent_eval" / "gold_set.json"))
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--summary-json", default="")
    parser.add_argument("--summary-md", default="")
    args = parser.parse_args(argv)
    try:
        cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
        summary = run_experiment(cfg, Path(args.gold), Path(args.out_dir))
    except Exception as exc:
        print(f"experiment failed: {exc}", file=sys.stderr)
        return 1
    if args.summary_json:
        p = Path(args.summary_json)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.summary_md:
        p = Path(args.summary_md)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(render_markdown(summary), encoding="utf-8")
    print(json.dumps({"name": summary["name"], "variants": [
        {"name": v["name"], "success_rate": v["task_success_rate"]} for v in summary["variants"]]},
        ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
