"""PLAN 22.1 容量基线收口：SLO/四计数契约、真实模型 trace 统计与元数据绑定校验。"""

from __future__ import annotations

import argparse
import copy
import json
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import eval_agent_tasks as ev  # noqa: E402

SCHEMA_VERSION = "capacity-baseline/1"
LOAD_VERSION = "22.1-load-v1"

SLO = {
    "ttft_p95_ms": 5000,
    "first_event_p95_ms": 1000,
    "queue_p95_ms": 15000,
    "turn_p95_ms": 30000,
    "p1_success_rate_min": 0.999,
    "p2_success_rate_min": 0.995,
    "slo_status": "business_confirmed_target_not_yet_verified_in_production",
}

COUNTERS = {
    "registered_users": {
        "value": 1000,
        "unit": "accounts",
        "meaning": "注册用户账号总数（身份规模，不等于同时在线连接）",
    },
    "active_connections": {
        "target_range": [100, 300],
        "unit": "sse_or_page_connections",
        "meaning": "同时保持页面或 SSE 流的活跃连接数",
    },
    "business_executions": {
        "limit": 100,
        "unit": "business_execution_slots",
        "meaning": "全集群正在执行的业务会话链数（CHAT_GLOBAL_CONCURRENCY）",
    },
    "model_inflight": {
        "interactive_limit": 32,
        "background_limit": 8,
        "unit": "inflight_model_requests",
        "meaning": "正在占用模型推理的在途请求数（22.2 ModelAdmission 独立管控）",
    },
}

LOAD_ASSUMPTIONS = {
    "is_assumption": True,
    "input_tokens_mean": 1000,
    "input_tokens_p95": 4000,
    "output_tokens_mean": 512,
    "output_tokens_p95": 1500,
    "output_tokens_max": 2048,
    "tool_session_ratio": 0.40,
    "kb_ratio": 0.20,
    "sandbox_ratio": 0.10,
    "background_inflight": 8,
    "note": "负载模型与压测参数假设（非实测分布）；实测 trace 见 measured_traces，二者不得混用。",
}

DEFAULT_TRACE_REL_PATHS = (
    "docs/reviews/2026-12-27-plan-21.4-real-calibrated.json",
    "docs/reviews/21.6-approval-trigger-variants/prompt_and_desc_report.json",
)
DEFAULT_CONTRACT_REL = "tools/capacity/baseline_v22_1.json"
DEFAULT_REPORT_JSON_REL = "docs/reviews/2026-12-30-plan-22.1-capacity-baseline.json"
DEFAULT_REPORT_MD_REL = "docs/reviews/2026-12-30-plan-22.1-capacity-baseline.md"

SOURCE_DISCLAIMER = (
    "本 measured_traces 来自 Windows 开发机评测进程经 HTTPS 调用外网 deepseek-flash API（32×2 条金标任务），"
    "模型权重精度与 vLLM 版本对客户端不可见；它不是目标 Linux+PG+vLLM 生产拓扑上的硬件压测结论，"
    "也不能证明生产 SLO 已达标。沙箱工具 run_python_code 虽被调用，但开发环境未挂真实沙箱（fail-closed 未启用），"
    "故工具调用占比不等于真实沙箱有效执行占比。"
)

_REQUIRED_METADATA_KEYS = (
    "schema_version", "load_version", "git_commit", "app_version", "model_name",
    "model_precision", "model_precision_note", "context_window_tokens", "vllm_version", "vllm_version_note",
    "hardware", "topology", "prompt_hash", "tools_hash", "kb_snapshot_hash",
)
_REQUIRED_SLO_KEYS = (
    "ttft_p95_ms", "first_event_p95_ms", "queue_p95_ms", "turn_p95_ms",
    "p1_success_rate_min", "p2_success_rate_min",
)


def percentile(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(float(v) for v in values)
    if len(s) == 1:
        return round(s[0], 4)
    pos = (len(s) - 1) * float(q)
    lo = int(pos)
    hi = min(lo + 1, len(s) - 1)
    frac = pos - lo
    return round(s[lo] + (s[hi] - s[lo]) * frac, 4)


def _dist(values: list[float]) -> dict:
    return {
        "mean": round(sum(values) / len(values), 2) if values else 0.0,
        "p50": percentile(values, 0.50),
        "p95": percentile(values, 0.95),
    }


def _tool_category(name: str) -> str:
    n = (name or "").lower()
    if n == "run_python_code" or "sandbox" in n:
        return "sandbox"
    if "kb" in n or "knowledge" in n:
        return "kb"
    if "calculate" in n or "formula" in n:
        return "calc"
    if "file" in n or "uploaded" in n:
        return "file_io"
    return "other"


def compute_trace_stats(cases: list[dict]) -> dict:
    n = len(cases)
    prompt_toks = [float((c.get("usage") or {}).get("prompt_tokens") or 0) for c in cases]
    out_toks = [float((c.get("usage") or {}).get("output_tokens") or 0) for c in cases]
    latencies = [float(c.get("latency_ms") or 0) for c in cases]
    tool_cases = sum(1 for c in cases if c.get("tool_calls"))
    counts = {"kb": 0, "sandbox": 0, "file_io": 0, "calc": 0, "other": 0}
    total_calls = 0
    for c in cases:
        for tc in c.get("tool_calls") or []:
            cat = _tool_category(str(tc.get("name", "")))
            counts[cat] += 1
            total_calls += 1
    share = {k: (v / total_calls if total_calls else 0.0) for k, v in counts.items()}
    return {
        "is_assumption": False,
        "case_count": n,
        "prompt_tokens": _dist(prompt_toks),
        "output_tokens": _dist(out_toks),
        "latency_ms": _dist(latencies),
        "session_with_tool_rate": round(tool_cases / n, 4) if n else 0.0,
        "tool_call_count": total_calls,
        "tool_call_counts_by_kind": counts,
        "tool_call_share": share,
    }


def _git_dirty(repo_root: Path) -> bool:
    p = subprocess.run(["git", "-C", str(repo_root), "status", "--porcelain"],
                       capture_output=True, text=True, encoding="utf-8")
    if p.returncode != 0:
        return True
    return bool(p.stdout.strip())


def build_metadata(repo_root: Path = ROOT, model_name: str = "deepseek-flash") -> dict:
    base = ev.build_metadata("real", model_name)
    meta = dict(base)
    meta.update({
        "schema_version": SCHEMA_VERSION,
        "load_version": LOAD_VERSION,
        "git_dirty": _git_dirty(repo_root),
        "model_precision": None,
        "model_precision_note": "外网模型 API 不向客户端暴露权重精度；22.5/22.6 生产 vLLM 标定时必须填写实测精度。",
        "context_window_tokens": 32768,
        "vllm_version": None,
        "vllm_version_note": "开发 trace 直接调用外网模型 API，不经自建 vLLM；生产实测报告必须填写实际 vLLM 版本。",
        "hardware": {
            "client_os": platform.platform(),
            "client_python": platform.python_version(),
            "local_gpu": "无（开发机纯客户端，推理在远端模型服务）",
            "production_gpu_target": "2 台 × 2×80GB GPU（起步假设，待 22.5 实测标定）",
        },
        "topology": {
            "kind": "dev_single_client_to_remote_cloud_api",
            "description": "Windows 单机单进程评测客户端经 HTTPS 访问远端模型 API",
            "production_target": "双 Agent（各 16C32G）+ PG 主备 + HA 共享存储 + 独立 vLLM 推理节点 + 内网模型路由",
        },
    })
    return meta


def _load_cases(path: Path) -> tuple[list[dict], str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    model = (data.get("metadata") or {}).get("model_name") or data.get("model") or "deepseek-flash"
    return list(data.get("results") or []), str(model)


def build_baseline(repo_root: Path | None = None, contract_path: Path | None = None,
                   report_json: Path | None = None, report_md: Path | None = None,
                   write_files: bool = True) -> dict:
    root = Path(repo_root) if repo_root is not None else ROOT
    per_source = {}
    all_cases: list[dict] = []
    model_names: set[str] = set()
    for rel in DEFAULT_TRACE_REL_PATHS:
        p = root / rel
        cases, model = _load_cases(p)
        model_names.add(model)
        per_source[rel] = compute_trace_stats(cases)
        all_cases.extend(cases)
    model_name = sorted(model_names)[0] if model_names else "deepseek-flash"

    measured = dict(per_source)
    measured["combined"] = compute_trace_stats(all_cases)

    report = {
        "schema_version": SCHEMA_VERSION,
        "load_version": LOAD_VERSION,
        "slo": copy.deepcopy(SLO),
        "counters": copy.deepcopy(COUNTERS),
        "source_disclaimer": SOURCE_DISCLAIMER,
        "metadata": build_metadata(root, model_name=model_name),
        "measured_traces": measured,
        "load_assumptions": copy.deepcopy(LOAD_ASSUMPTIONS),
        "non_goals": [
            "不宣称当前版本已满足生产 SLO 或已通过 22.5/22.6 生产同构压测。",
            "不修改生产准入、审批或限流代码；ModelAdmission 属 22.2 范围。",
        ],
    }
    if write_files:
        cj = Path(contract_path) if contract_path else root / DEFAULT_CONTRACT_REL
        rj = Path(report_json) if report_json else root / DEFAULT_REPORT_JSON_REL
        rm = Path(report_md) if report_md else root / DEFAULT_REPORT_MD_REL
        for p in (cj, rj, rm):
            p.parent.mkdir(parents=True, exist_ok=True)
        contract = {
            "schema_version": SCHEMA_VERSION,
            "load_version": LOAD_VERSION,
            "slo": report["slo"],
            "counters": report["counters"],
            "load_assumptions": report["load_assumptions"],
            "metadata_contract": {
                "required_keys": list(_REQUIRED_METADATA_KEYS),
                "nullable_keys_with_note": ["model_precision", "vllm_version"],
                "slo_relaxation_forbidden": True,
            },
        }
        cj.write_text(json.dumps(contract, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        rj.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        rm.write_text(render_markdown(report), encoding="utf-8")
    return report


def render_markdown(report: dict) -> str:
    s, c, tr = report["slo"], report["counters"], report["measured_traces"]
    lines = [
        "# PLAN 22.1 生产容量契约与负载基线冻结报告（v0.100.1）",
        "",
        f"- schema_version：`{report['schema_version']}`；load_version：`{report['load_version']}`。",
        f"- 代码：`{report['metadata']['git_commit']}`（dirty={report['metadata']['git_dirty']}）；模型：`{report['metadata']['model_name']}`；context_window：`{report['metadata']['context_window_tokens']}`。",
        f"- 精度/vLLM：开发 trace 不可见，均记 `null` 并附说明（vllm_version_note 见 JSON）。",
        f"- **SLO 性质**：`{s['slo_status']}`，为已确认业务目标，**不是当前已达标的宣称**。",
        "",
        "## 1. 已确认首版 SLO",
        "",
        "| 指标 | 目标 |",
        "| --- | ---: |",
        f"| 普通问答 TTFT p95 | ≤ {s['ttft_p95_ms']} ms |",
        f"| 排队时首事件 p95 | ≤ {s['first_event_p95_ms']} ms |",
        f"| 排队等待 p95 | ≤ {s['queue_p95_ms']} ms |",
        f"| 普通问答整轮 p95 | ≤ {s['turn_p95_ms']} ms |",
        f"| P1 无工具稳态成功率 | ≥ {s['p1_success_rate_min']:.3f} |",
        f"| P2 混合负载成功率 | ≥ {s['p2_success_rate_min']:.3f}（权限/审批零退化） |",
        "",
        "## 2. 四种计数契约（严禁混用）",
        "",
        "| 计数 | 配置/初值 | 单位 | 含义 |",
        "| --- | --- | --- | --- |",
    ]
    for key, val in c.items():
        cfg = {k: v for k, v in val.items() if k not in ("unit", "meaning")}
        lines.append(f"| `{key}` | `{json.dumps(cfg, ensure_ascii=False)}` | {val['unit']} | {val['meaning']} |")
    comb = tr["combined"]
    lines += [
        "",
        "## 3. 开发态真实模型 trace 实测分布（非负载假设）",
        "",
        f"> {report['source_disclaimer']}",
        "",
        f"- 样本量：{comb['case_count']} 条用例（两份各 32 条的 `deepseek-flash` 实跑报告合并），`is_assumption=false`。",
        f"- prompt tokens：均值 {comb['prompt_tokens']['mean']} / p50 {comb['prompt_tokens']['p50']} / p95 {comb['prompt_tokens']['p95']}。",
        f"- output tokens：均值 {comb['output_tokens']['mean']} / p50 {comb['output_tokens']['p50']} / p95 {comb['output_tokens']['p95']}。",
        f"- 单用例端到端时延 latency_ms：均值 {comb['latency_ms']['mean']} / p50 {comb['latency_ms']['p50']} / p95 {comb['latency_ms']['p95']}（含评测环境工具与审批交互，非纯模型 TTFT）。",
        f"- 含工具调用会话率：{comb['session_with_tool_rate']:.2%}；工具调用总次数：{comb['tool_call_count']}。",
        "- 按调用次数的工具类别占比：" + "，".join(f"{k}={v:.2%}" for k, v in comb["tool_call_share"].items()) + "。",
        "",
        "## 4. 压测负载假设（仅供 22.5/22.6 初始化，is_assumption=true）",
        "",
        f"`{json.dumps(report['load_assumptions'], ensure_ascii=False)}`",
        "",
    ]
    return "\n".join(lines)


def validate_baseline(report: dict) -> tuple[bool, str]:
    if not isinstance(report, dict):
        return False, "report 不是对象"
    meta = report.get("metadata")
    if not isinstance(meta, dict):
        return False, "缺少 metadata"
    for k in _REQUIRED_METADATA_KEYS:
        if k not in meta:
            return False, f"metadata 缺少必需字段 {k}"
        if meta[k] is None and k not in ("model_precision", "vllm_version"):
            return False, f"metadata.{k} 不能为空"
    if meta["schema_version"] != SCHEMA_VERSION:
        return False, f"schema_version 不匹配：{meta['schema_version']}"
    if not isinstance(meta.get("git_dirty"), bool):
        return False, "metadata.git_dirty 必须为布尔值"
    for k in ("model_precision", "vllm_version"):
        if not meta.get(f"{k}_note"):
            return False, f"缺 {k}_note 说明"
    for k in _REQUIRED_SLO_KEYS:
        if k not in report.get("slo", {}):
            return False, f"slo 缺少 {k}"
        if not isinstance(report["slo"][k], (int, float)) or report["slo"][k] <= 0:
            return False, f"slo.{k} 必须为正数"
    counters = report.get("counters")
    expected_counters = {"registered_users", "active_connections", "business_executions", "model_inflight"}
    if not isinstance(counters, dict) or set(counters.keys()) != expected_counters:
        return False, "四种计数键不完整或混用了其他计数名"
    units = [counters[k].get("unit") for k in expected_counters]
    if any(not u for u in units) or len(set(units)) != 4:
        return False, "四种计数 unit 必须各自独立且非空"
    if report.get("load_assumptions", {}).get("is_assumption") is not True:
        return False, "load_assumptions 必须标记 is_assumption=true"
    comb = (report.get("measured_traces") or {}).get("combined") or {}
    if comb.get("is_assumption") is not False or not comb.get("case_count"):
        return False, "measured_traces.combined 必须存在且标记 is_assumption=false"
    return True, "ok"


def check_against_baseline(candidate: dict, baseline: dict) -> tuple[bool, str]:
    ok, msg = validate_baseline(candidate)
    if not ok:
        return False, f"候选报告结构非法：{msg}"
    if candidate["metadata"]["load_version"] != baseline["metadata"]["load_version"]:
        return False, "load_version 与基线不一致"
    for k, bv in baseline["slo"].items():
        if not isinstance(bv, (int, float)):
            continue
        cv = candidate["slo"].get(k)
        if cv is None:
            return False, f"候选缺少 SLO {k}"
        if k.endswith("_ms") and cv > bv:
            return False, f"候选放宽了时延 SLO {k}：{cv} > {bv}"
        if k.endswith("_min") and cv < bv:
            return False, f"候选降低了成功率下限 {k}：{cv} < {bv}"
    return True, "ok"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="PLAN 22.1 容量基线生成与契约校验")
    ap.add_argument("--check", type=Path, default=None, help="校验指定报告 JSON 是否符合基线契约")
    ap.add_argument("--baseline", type=Path, default=ROOT / DEFAULT_REPORT_JSON_REL, help="对比用基线报告 JSON")
    ap.add_argument("--build", action="store_true", help="重新生成契约与基线报告（默认动作）")
    args = ap.parse_args(argv)

    if args.check is not None:
        try:
            cand = json.loads(args.check.read_text(encoding="utf-8"))
            base = json.loads(args.baseline.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"[capacity-baseline] 读取报告失败：{exc}")
            return 2
        ok, msg = check_against_baseline(cand, base)
        print(f"[capacity-baseline] check {'PASS' if ok else 'FAIL'}：{msg}")
        return 0 if ok else 1

    rep = build_baseline(repo_root=ROOT)
    print(f"[capacity-baseline] 已生成契约与基线报告：样本 {rep['measured_traces']['combined']['case_count']} 条，load_version={LOAD_VERSION}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
