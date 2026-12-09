# 文档转包质量评测的纯计算层（v0.54.0）。
"""语料加载、阈值比对与报告渲染。

这里不导入 server.config、模型客户端或沙箱，保证离线单测不依赖 .env
和外部服务。实际执行见 tools/eval_pack_drafts.py。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

DEFAULT_TOL = 0.0001
DEFAULT_REL_TOL = 0.001
GATE_KEYS = ("G1", "G2", "G3", "G4", "G5")
NUMBER_RE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)(?![\w.])")


def _norm_ws(value) -> str:
    return re.sub(r"\s+", "", str(value or ""))


def _as_float(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value or "").strip().replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _quote_hit(quote: str, text: str) -> bool:
    """片段匹配，但数字边界必须完整，避免 "5%" 命中 "0.05%"。"""
    if not quote:
        return True
    start = 0
    while True:
        idx = text.find(quote, start)
        if idx < 0:
            return False
        before = text[idx - 1] if idx else ""
        after_idx = idx + len(quote)
        after = text[after_idx] if after_idx < len(text) else ""
        left_partial = (quote[0].isdigit() or quote[0] == ".") and (
            before.isdigit() or before == ".")
        right_partial = (quote[-1].isdigit() or quote[-1] == ".") and (
            after.isdigit() or after == ".")
        if not left_partial and not right_partial:
            return True
        start = idx + 1


def load_corpus(root) -> list[dict]:
    """读取 <root>/<case>/doc.md + expect.json，按目录名排序。"""
    base = Path(root)
    if not base.is_dir():
        raise ValueError(f"语料目录不存在：{base}")
    cases = []
    for case_dir in sorted(p for p in base.iterdir() if p.is_dir()):
        doc_path = case_dir / "doc.md"
        expect_path = case_dir / "expect.json"
        if not doc_path.is_file() or not expect_path.is_file():
            continue
        try:
            expect = json.loads(expect_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(f"{expect_path} 读取失败：{exc}") from exc
        if not isinstance(expect, dict):
            raise ValueError(f"{expect_path} 必须是 JSON 对象")
        thresholds = expect.get("thresholds") or []
        if not isinstance(thresholds, list):
            raise ValueError(f"{expect_path} 的 thresholds 必须是数组")
        cases.append({
            "id": case_dir.name,
            "doc": doc_path.read_text(encoding="utf-8"),
            "expect": expect,
        })
    if not cases:
        raise ValueError(f"语料目录没有有效用例：{base}")
    return cases


def _thresholds_by_status(spec: dict) -> dict[str, list[dict]]:
    rows: dict[str, list[dict]] = {"provided": [], "derived": []}
    for model in (spec.get("models") or []):
        if not isinstance(model, dict):
            continue
        for threshold in (model.get("thresholds") or []):
            if not isinstance(threshold, dict):
                continue
            status = str(threshold.get("status") or "")
            if status not in rows:
                continue
            value = _as_float(threshold.get("value"))
            if value is None:
                continue
            rows[status].append({
                "value": value,
                "env": threshold.get("env"),
                "quote": _norm_ws(threshold.get("source_quote")),
                "name": threshold.get("name"),
            })
    return rows


def _code_numbers(spec: dict) -> list[float]:
    parts = []
    for model in (spec.get("models") or []):
        if not isinstance(model, dict):
            continue
        for formula in (model.get("formulas") or []):
            if isinstance(formula, dict) and formula.get("expr"):
                parts.append(str(formula["expr"]))
    for tool in (spec.get("tools") or []):
        if isinstance(tool, dict) and tool.get("code"):
            parts.append(str(tool["code"]))
    return [float(x) for x in NUMBER_RE.findall("\n".join(parts))]


def score_thresholds(spec: dict, expected: list) -> dict:
    """按「数值 + 原文片段」一对一匹配，不依赖模型自拟的 env 名。"""
    pools = _thresholds_by_status(spec or {})
    code_numbers = _code_numbers(spec or {})
    used = {status: [False] * len(rows) for status, rows in pools.items()}
    matched_rows = []
    missing = []
    expected_count = 0
    for item in (expected or []):
        if not isinstance(item, dict):
            continue
        raw_values = item.get("values")
        if isinstance(raw_values, list):
            candidates = [_as_float(v) for v in raw_values]
            candidates = [v for v in candidates if v is not None]
        else:
            first = _as_float(item.get("value"))
            candidates = [first] if first is not None else []
        if not candidates:
            continue
        status = str(item.get("status") or "provided")
        if status not in pools:
            continue
        expected_count += 1
        raw_quotes = item.get("quotes")
        if isinstance(raw_quotes, list):
            quotes = [_norm_ws(q) for q in raw_quotes]
            quotes = [q for q in quotes if q]
        else:
            quote = _norm_ws(item.get("quote"))
            quotes = [quote] if quote else []
        hit = -1
        for want in candidates:
            tol = max(DEFAULT_TOL, abs(want) * DEFAULT_REL_TOL)
            for idx, row in enumerate(pools[status]):
                if used[status][idx] or abs(row["value"] - want) > tol:
                    continue
                if quotes and not any(_quote_hit(q, row["quote"]) for q in quotes):
                    continue
                hit = idx
                break
            if hit >= 0:
                break
        if hit >= 0:
            used[status][hit] = True
            matched_rows.append({
                "value": candidates[0],
                "actual": pools[status][hit]["value"],
                "env": pools[status][hit]["env"],
                "status": status,
            })
        elif item.get("allow_code") and any(
                abs(num - want) <= max(DEFAULT_TOL, abs(want) * DEFAULT_REL_TOL)
                for want in candidates for num in code_numbers):
            matched_rows.append({
                "value": candidates[0],
                "actual": candidates[0],
                "env": "",
                "status": "code",
            })
        else:
            missing.append({"value": candidates[0],
                            "values": candidates,
                            "quote": (quotes[0] if quotes else ""),
                            "quotes": quotes,
                            "status": status})
    extra = [
        {"value": row["value"], "env": row["env"], "quote": row["quote"]}
        for idx, row in enumerate(pools["provided"])
        if not used["provided"][idx]
    ]
    return {
        "expected": expected_count,
        "matched": len(matched_rows),
        "accuracy": (len(matched_rows) / expected_count) if expected_count else 1.0,
        "missing": missing,
        "extra": extra,
        "matched_rows": matched_rows,
    }


def evaluate_case(draft: dict, expect: dict, metrics: dict | None = None) -> dict:
    """把一份草稿折算成评测记录；metrics 由执行层补充耗时/token。"""
    expect = expect or {}
    spec = (draft or {}).get("spec") or {}
    gates = (draft or {}).get("gates") or {}
    statuses = {}
    issues = {}
    for key in GATE_KEYS:
        node = gates.get(key)
        if isinstance(node, dict):
            statuses[key] = str(node.get("status") or "missing")
            issues[key] = [str(x) for x in (node.get("issues") or [])][:3]
        else:
            statuses[key] = "missing"
            issues[key] = []

    gaps = [str(x) for x in ((draft or {}).get("gaps") or [])]
    threshold_score = score_thresholds(spec, expect.get("thresholds") or [])
    models = [m for m in (spec.get("models") or []) if isinstance(m, dict)]
    threshold_total = sum(
        len(m.get("thresholds") or []) for m in models
        if isinstance(m.get("thresholds"), list))

    gap_range = expect.get("gaps") if isinstance(expect.get("gaps"), dict) else {}
    gap_min = int(gap_range.get("min", 0))
    gap_max = int(gap_range.get("max", 99))
    gaps_ok = gap_min <= len(gaps) <= gap_max

    gates_all_pass = all(status == "pass" for status in statuses.values())
    gates_hard_fail = any(status == "fail" for status in statuses.values())
    passed = (gates_all_pass and threshold_score["accuracy"] >= 1.0 and gaps_ok)

    record = {
        "name": (draft or {}).get("name") or spec.get("name") or "",
        "draft_id": (draft or {}).get("draft_id") or "",
        "gates": statuses,
        "gate_issues": issues,
        "gates_all_pass": gates_all_pass,
        "gates_hard_fail": gates_hard_fail,
        "gaps": gaps,
        "gaps_ok": gaps_ok,
        "threshold_expected": threshold_score["expected"],
        "threshold_matched": threshold_score["matched"],
        "threshold_accuracy": round(threshold_score["accuracy"], 4),
        "threshold_missing": threshold_score["missing"],
        "threshold_extra": threshold_score["extra"],
        "models": len(models),
        "thresholds": threshold_total,
        "tools": len([t for t in (spec.get("tools") or []) if isinstance(t, dict)]),
        "skills": len([s for s in (spec.get("skills") or []) if isinstance(s, dict)]),
        "env_keys": len(spec.get("env") or {}),
        "passed": passed,
    }
    record.update(metrics or {})
    return record


def summarize_cases(cases: list[dict]) -> dict:
    total = len(cases)
    if not total:
        return {"total": 0, "passed": 0, "threshold_accuracy": 0.0,
                "elapsed_s": 0.0, "llm_calls": 0, "total_tokens": 0}
    return {
        "total": total,
        "passed": sum(1 for c in cases if c.get("passed")),
        "threshold_accuracy": round(
            sum(float(c.get("threshold_accuracy") or 0) for c in cases) / total, 4),
        "elapsed_s": round(
            sum(float(c.get("elapsed_s") or 0) for c in cases), 1),
        "llm_calls": sum(int(c.get("llm_calls") or 0) for c in cases),
        "total_tokens": sum(int(c.get("total_tokens") or 0) for c in cases),
    }


def build_report(meta: dict, cases: list[dict]) -> dict:
    return {"meta": meta or {}, "summary": summarize_cases(cases),
            "cases": cases}


def _cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_markdown(report: dict) -> str:
    meta = report.get("meta") or {}
    summary = report.get("summary") or summarize_cases(
        report.get("cases") or [])
    cases = report.get("cases") or []
    repeat = int(meta.get("repeat") or 1)
    if repeat > 1 and len(cases) % repeat == 0:
        corpus_text = f"{len(cases) // repeat} 用例 × {repeat} 次 = {len(cases)} 例"
    else:
        corpus_text = f"{len(cases)} 例"
    lines = [
        "# 包草稿质量评测",
        "",
        f"- 模型：{meta.get('model', '')}",
        f"- 开始时间：{meta.get('started_at', '')}",
        f"- 语料：{meta.get('corpus', '')}（{corpus_text}）",
        f"- 结果：通过 {summary.get('passed', 0)}/{summary.get('total', 0)}，"
        f"平均阈值命中 {summary.get('threshold_accuracy', 0) * 100:.0f}%，"
        f"总耗时 {summary.get('elapsed_s', 0):.1f}s，"
        f"模型调用 {summary.get('llm_calls', 0)} 次，"
        f"tokens {summary.get('total_tokens', 0)}",
        "",
        "| 用例 | 门禁 | 阈值 | gaps | 工具/技能 | 耗时(s) | 调用 | tokens | 结果 |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for case in cases:
        gates = case.get("gates") or {}
        gate_pass = sum(1 for key in GATE_KEYS if gates.get(key) == "pass")
        result = "通过" if case.get("passed") else "未通过"
        if case.get("error"):
            result = "错误"
        lines.append(
            f"| {_cell(case.get('id', ''))} | {gate_pass}/5 | "
            f"{case.get('threshold_matched', 0)}/"
            f"{case.get('threshold_expected', 0)} | "
            f"{len(case.get('gaps') or [])} | "
            f"{case.get('tools', 0)}/{case.get('skills', 0)} | "
            f"{float(case.get('elapsed_s') or 0):.1f} | "
            f"{case.get('llm_calls', 0)} | "
            f"{case.get('total_tokens', 0)} | {result} |")

    failed = [c for c in cases if not c.get("passed")]
    if failed:
        lines += ["", "## 未通过明细"]
        for case in failed:
            lines.append(f"### {case.get('id', '')}")
            if case.get("error"):
                lines.append(f"- 错误：{_cell(case.get('error'))}")
            gates = case.get("gates") or {}
            bad = [f"{key}:{gates.get(key)}" for key in GATE_KEYS
                   if gates.get(key) not in ("pass", None)]
            if bad:
                lines.append(f"- 门禁：{'，'.join(bad)}")
            for key in GATE_KEYS:
                for issue in (case.get("gate_issues") or {}).get(key) or []:
                    lines.append(f"- {key}：{_cell(issue)}")
            for item in case.get("threshold_missing") or []:
                quotes = [q for q in (item.get("quotes") or []) if q]
                quote = f"（原文：{' / '.join(quotes)}）" if quotes else ""
                kind = "（推导值）" if item.get("status") == "derived" else ""
                values = item.get("values") or [item.get("value")]
                shown = "/".join(str(v) for v in values)
                lines.append(f"- 缺少阈值 {shown}{kind}{quote}")
            for probe in case.get("probes") or []:
                if probe.get("ok"):
                    continue
                lines.append(
                    f"- 探针 {probe.get('tool')}：{probe.get('status')} "
                    f"{_cell(probe.get('output'))}")
            if case.get("pack_written") is False:
                lines.append(f"- 落包失败：{_cell(case.get('pack_message'))}")
            if not case.get("gaps_ok", True):
                lines.append(f"- gaps 超出预期：{len(case.get('gaps') or [])} 条")
    lines.append("")
    return "\n".join(lines)
