"""容量与 vLLM 权重/KV 测算 + 现场探测工具（PLAN 22.5，v0.104）。

仅输出测算假设与现场实测值；固定 is_production_purchase_commitment=false，
绝不把测算值伪装成采购承诺或已实测生产容量。
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server.topology_guard import budget_check

_BYTES_PER_PARAM = {
    "fp32": 4.0,
    "fp16": 2.0,
    "bf16": 2.0,
    "int8": 1.0,
    "fp8": 1.0,
    "int4": 0.5,
}


def compute_sizing(baseline_path: str, replicas: int = 2, pg_max_connections: int = 100,
                   model_params_b: float = 27.0, quant: str = "fp16",
                   gpu_mem_gb: float = 80.0, interactive_limit: int = 32,
                   total_limit: int = 32, bg_reserve: int = 2) -> dict:
    baseline = {}
    p = Path(baseline_path)
    if p.exists():
        baseline = json.loads(p.read_text(encoding="utf-8"))
    bpp = _BYTES_PER_PARAM.get(quant.lower(), 2.0)
    weights_bytes = model_params_b * 1e9 * bpp
    weights_gib = weights_bytes / (1024 ** 3)
    # KV cache 测算假设（无模型 config.json 实测时的显式 assumption）：64 层、GQA 8 KV 头、head_dim 128
    kv_layers, kv_heads, head_dim, kv_dtype_bytes = 64, 8, 128, 2
    kv_bytes_per_token = 2 * kv_layers * kv_heads * head_dim * kv_dtype_bytes
    reserve_gib = max(0.0, gpu_mem_gb - weights_gib - 2.0)
    kv_tokens_total = int((reserve_gib * (1024 ** 3)) / kv_bytes_per_token)

    per_node_max = 8 + 8 + 4  # 默认 1 业务池(8) + checkpointer 池(8) + 管理预留(4)
    pg_budget = budget_check(per_node_max, replicas, pg_max_connections)
    usable_inter = min(interactive_limit, total_limit - max(0, bg_reserve - 0))
    return {
        "schema_version": 1,
        "is_production_purchase_commitment": False,
        "gpu_measured": False,
        "gpu_mem_gb_input": gpu_mem_gb,
        "replicas": replicas,
        "pg_budget": pg_budget,
        "vllm_sizing": {
            "model_params_b": model_params_b,
            "quant": quant,
            "bytes_per_param": bpp,
            "weights_gib": round(weights_gib, 2),
            "weights_bytes": weights_bytes,
            "source": "formula",
            "kv_source": "assumption",
            "kv_bytes_per_token": kv_bytes_per_token,
            "kv_assumption": {"layers": kv_layers, "kv_heads": kv_heads,
                              "head_dim": head_dim, "dtype_bytes": kv_dtype_bytes},
            "estimated_total_kv_tokens": kv_tokens_total,
            "note": "weights 由参数公式计算；KV 为假设参数测算，须结合现场模型 config.json 与压测复核",
        },
        "model_admission": {
            "interactive_limit": interactive_limit,
            "total_limit": total_limit,
            "bg_reserve": bg_reserve,
            "usable_interactive_slots": usable_inter,
        },
        "baseline_trace_summary": {
            "present": bool(baseline),
            "source_kind": (baseline.get("trace_distribution") or {}).get("source_kind")
            if isinstance(baseline.get("trace_distribution"), dict) else None,
        },
    }


def _http_json(req: urllib.request.Request, timeout: float) -> dict:
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def probe_vllm(base_url: str, model_name: str, timeout: float = 10.0,
               requests: int = 2, api_key: str = "") -> dict:
    root = base_url.rstrip("/")
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    try:
        models = _http_json(urllib.request.Request(
            f"{root}/models", headers=headers), timeout=timeout)
    except Exception as exc:
        return {"ok": False, "weight_load_status": "failed",
                "tokens_per_second": None, "error": f"{type(exc).__name__}: {exc}"[:200]}

    durations = []
    tps_list = []
    for _ in range(max(1, int(requests))):
        payload = json.dumps({
            "model": model_name,
            "messages": [{"role": "user", "content": "用一句话说明关系型数据库的作用"}],
            "stream": True,
            "max_tokens": 64,
        }).encode("utf-8")
        req = urllib.request.Request(f"{root}/chat/completions",
                                     data=payload, headers=headers, method="POST")
        try:
            chunks = 0
            start = time.perf_counter()
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                for raw in resp:
                    line = raw.decode("utf-8", errors="ignore").strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except Exception:
                        continue
                    for ch in obj.get("choices") or []:
                        piece = (ch.get("delta") or {}).get("content")
                        if piece:
                            chunks += 1
            elapsed = max(time.perf_counter() - start, 1e-4)
            if chunks > 0:
                durations.append(elapsed)
                tps_list.append(chunks / elapsed)
        except Exception as exc:
            return {"ok": False, "weight_load_status": "failed",
                    "tokens_per_second": None, "models_count": len(models.get("data") or []),
                    "error": f"{type(exc).__name__}: {exc}"[:200]}

    if not tps_list:
        return {"ok": False, "weight_load_status": "failed",
                "tokens_per_second": None, "error": "流式响应无内容片段"}
    avg_tps = sum(tps_list) / len(tps_list)
    return {
        "ok": True,
        "weight_load_status": "passed",
        "tokens_per_second": round(avg_tps, 2),
        "requests_ok": len(tps_list),
        "mean_latency_ms": round(sum(durations) / len(durations) * 1000, 2),
        "models_count": len(models.get("data") or []),
        "source": "measured",
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="PAP 生产容量测算与 vLLM 现场探测")
    ap.add_argument("--baseline", default="tools/capacity/baseline_v22_1.json")
    ap.add_argument("--replicas", type=int, default=2)
    ap.add_argument("--pg-max-connections", type=int, default=100)
    ap.add_argument("--model-params-b", type=float, default=27.0)
    ap.add_argument("--quant", default="fp16")
    ap.add_argument("--gpu-mem-gb", type=float, default=80.0)
    ap.add_argument("--probe-url", default="")
    ap.add_argument("--probe-model", default="local-model")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    rep = compute_sizing(args.baseline, args.replicas, args.pg_max_connections,
                         args.model_params_b, args.quant, args.gpu_mem_gb)
    if args.probe_url:
        rep["vllm_probe"] = probe_vllm(args.probe_url, args.probe_model)
        rep["gpu_measured"] = bool(rep["vllm_probe"]["ok"])
        if not rep["vllm_probe"]["ok"]:
            rep["gpu"]["weight_load_status"] = "failed" if "gpu" in rep else None
            rep.pop("gpu", None)
            rep["weight_load_status"] = "failed"
    text = json.dumps(rep, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
