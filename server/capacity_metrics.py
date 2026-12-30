"""PLAN 22.4 进程内容量指标、慢请求阶段账本与扩容判据。

设计约束：
- 纯 stdlib 实现，不引入 prometheus_client，不外发遥测；
- 指标 label 仅允许低基数白名单键（kind/code/status/category/route_group），
  绝不写 run_id/session_id/用户名/正文/密钥；
- 所有对外/DB/内部采集接口异常隔离，任何观测故障不影响主链路。
"""
from __future__ import annotations

import asyncio
import collections
import contextlib
import contextvars
import json
import logging
import math
import re
import threading
import time
import urllib.request

from . import config

logger = logging.getLogger(__name__)

_ALLOWED_LABELS = frozenset({"kind", "code", "status", "category", "route_group"})
_SAFE_VALUE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_PROM_NAME = re.compile(r"^[a-zA-Z_:][a-zA-Z0-9_:]*$")
_LOOPBACKS = frozenset({"127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"})
_MAX_SAMPLES = 2048
_MAX_RUNS = 256
_VLLM_KEYS = {
    "vllm:num_requests_running": "num_requests_running",
    "vllm:num_requests_waiting": "num_requests_waiting",
    "vllm:kv_cache_usage_perc": "kv_cache_usage_perc",
}

_lock = threading.RLock()
_counters: dict[str, int] = {}
_series: dict[str, dict[tuple, int]] = {}
_hist: dict[str, collections.deque] = {}
_runs: collections.OrderedDict[str, dict] = collections.OrderedDict()
_internal_errors = 0
_vllm_cache: dict = {"value": None, "mono": 0.0, "is_error": False}
_loop_task: asyncio.Task | None = None

_turn_waits: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "cm_turn_waits", default=None)
_entry_mono: contextvars.ContextVar[float] = contextvars.ContextVar(
    "cm_entry_mono", default=0.0)


def _note_internal_error() -> None:
    global _internal_errors
    _internal_errors += 1


def reset_metrics() -> None:
    global _loop_task
    with _lock:
        _counters.clear()
        _series.clear()
        _hist.clear()
        _runs.clear()
        _internal_errors = 0
        _vllm_cache.update({"value": None, "mono": 0.0, "is_error": False})


def _clean_labels(labels: dict | None) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(labels, dict):
        return out
    for k, v in labels.items():
        if k not in _ALLOWED_LABELS:
            continue
        s = str(v)
        if not _SAFE_VALUE.match(s) or s.lower().startswith("sk-"):
            continue
        out[k] = s
    return out


def inc(name: str, amount: int = 1, labels: dict | None = None) -> None:
    try:
        if not _PROM_NAME.match(name):
            return
        clean = _clean_labels(labels)
        with _lock:
            _counters[name] = _counters.get(name, 0) + int(amount)
            if clean:
                key = tuple(sorted(clean.items()))
                bucket = _series.setdefault(name, {})
                bucket[key] = bucket.get(key, 0) + int(amount)
    except Exception:
        with _lock:
            _note_internal_error()


def record_histogram(name: str, value: float, labels: dict | None = None) -> None:
    try:
        if not _PROM_NAME.match(name):
            return
        v = float(value)
        if not math.isfinite(v) or v < 0:
            return
        clean = _clean_labels(labels)
        key = tuple(sorted(clean.items()))
        with _lock:
            q = _hist.get(name)
            if q is None:
                q = _hist[name] = collections.deque(maxlen=_MAX_SAMPLES)
            q.append((key, v))
    except Exception:
        with _lock:
            _note_internal_error()


def _percentile(vals: list[float], q: float) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    if len(s) == 1:
        return round(s[0], 3)
    pos = (len(s) - 1) * q
    lo = int(math.floor(pos))
    hi = min(lo + 1, len(s) - 1)
    frac = pos - lo
    return round(s[lo] * (1 - frac) + s[hi] * frac, 3)


def _hist_summary(name: str, label_filter: dict | None = None) -> dict:
    with _lock:
        items = list(_hist.get(name, ()))
    want = None
    if label_filter:
        want = tuple(sorted(_clean_labels(label_filter).items()))
    vals = [v for k, v in items if want is None or k == want]
    last2048 = vals[-_MAX_SAMPLES:]
    return {
        "count": len(vals),
        "p50_ms": _percentile(last2048, 0.50),
        "p95_ms": _percentile(last2048, 0.95),
        "max_ms": round(max(last2048), 3) if last2048 else None,
    }


# ---------------- 业务挂点采集接口 ----------------

def mark_request_start() -> None:
    with contextlib.suppress(Exception):
        _entry_mono.set(time.monotonic())


def record_model_wait(wait_ms: float, kind: str = "interactive") -> None:
    record_histogram("model_wait_ms", wait_ms, labels={"kind": kind})
    lst = _turn_waits.get()
    if lst is not None:
        lst.append(max(0.0, float(wait_ms)))


def record_pg_pool_wait(wait_ms: float) -> None:
    record_histogram("pg_pool_wait_ms", wait_ms)


def record_loop_lag(lag_ms: float) -> None:
    record_histogram("loop_lag_ms", max(0.0, lag_ms))


async def sample_loop_lag_once(interval: float | None = None) -> float:
    iv = float(interval if interval is not None
               else getattr(config, "CAPACITY_LOOP_SAMPLE_INTERVAL", 1.0))
    t0 = time.monotonic()
    await asyncio.sleep(iv)
    actual = time.monotonic() - t0
    lag_ms = max(0.0, (actual - iv) * 1000.0)
    record_loop_lag(lag_ms)
    return lag_ms


async def _loop_sampler_loop() -> None:
    while True:
        with contextlib.suppress(Exception):
            await sample_loop_lag_once()


async def start_loop_sampler() -> None:
    global _loop_task
    try:
        if _loop_task is not None and not _loop_task.done():
            return
        _loop_task = asyncio.create_task(_loop_sampler_loop())
    except Exception:
        _note_internal_error()


async def stop_loop_sampler() -> None:
    global _loop_task
    try:
        t, _loop_task = _loop_task, None
        if t is not None and not t.done():
            t.cancel()
            with contextlib.suppress(BaseException):
                await t
    except Exception:
        _note_internal_error()


def _tool_category(name: str) -> str:
    n = (name or "").lower()
    if any(k in n for k in ("search", "kb", "rerank", "retriev")):
        return "kb"
    if any(k in n for k in ("python", "sandbox", "code")):
        return "sandbox"
    if any(k in n for k in ("file", "docx", "read_text", "write_text")):
        return "file"
    return "other"


def record_tool_duration(tool_name: str, duration_ms: float) -> None:
    cat = _tool_category(tool_name)
    record_histogram("tool_duration_ms", duration_ms, labels={"category": cat})


def record_rerank_fallback() -> None:
    inc("rerank_fallback_total")


def record_kb_acl_denied() -> None:
    inc("kb_acl_denied_total")


def record_http_response(status_code: int) -> None:
    code = str(int(status_code))
    inc("http_responses_total", labels={"status": code[:1] + "xx" if code[:1].isdigit() else "other"})
    if 500 <= int(status_code) < 600:
        inc("http_5xx_total")


def metrics_access_allowed(peer_host: str, authorization: str,
                           x_forwarded_for: str = "") -> bool:
    peer_ok = peer_host in _LOOPBACKS
    if peer_ok and x_forwarded_for:
        first = x_forwarded_for.split(",", 1)[0].strip()
        if first not in _LOOPBACKS:
            peer_ok = False
    token = getattr(config, "METRICS_SCRAPE_TOKEN", "") or ""
    token_ok = bool(token) and authorization == f"Bearer {token}"
    return bool(peer_ok or token_ok)


# ---------------- 单 run 阶段账本 ----------------

def begin_turn() -> list[float]:
    waits: list[float] = []
    with contextlib.suppress(Exception):
        _turn_waits.set(waits)
        inc("business_turns_total")
    return waits


def current_waits() -> list[float]:
    return _turn_waits.get() or []


def request_entry_mono() -> float:
    return float(_entry_mono.get() or 0.0)


def record_turn_ledger_safe(ledger: dict) -> None:
    try:
        _store_ledger(ledger)
    except Exception:
        with _lock:
            _note_internal_error()


def _store_ledger(ledger: dict) -> None:
    run_id = str(ledger.get("run_id") or "")
    if not run_id:
        return
    stages = ["entry_ms", "model_wait_ms", "ttft_ms", "gen_ms", "tool_ms"]
    present = [(k, ledger[k]) for k in stages if ledger.get(k) is not None]
    missing = {k: "no_observation" for k in stages if ledger.get(k) is None}
    ledger = dict(ledger)
    ledger["missing_reason"] = missing
    ledger["dominant_stage"] = (max(present, key=lambda kv: kv[1])[0] if present else None)
    with _lock:
        _runs[run_id] = ledger
        _runs.move_to_end(run_id)
        while len(_runs) > _MAX_RUNS:
            _runs.popitem(last=False)
        turn_ms = float(ledger.get("turn_ms") or 0.0)
    if (turn_ms > float(getattr(config, "CAPACITY_SLOW_REQUEST_MS", 10000))
            or ledger.get("status") not in (None, "ok")):
        safe_keys = ("run_id", "session_id", "task_id", "status", "entry_ms",
                     "model_wait_ms", "model_wait_max_ms", "ttft_ms", "gen_ms",
                     "tool_ms", "turn_ms", "dominant_stage")
        logger.warning("capacity_slow_turn %s", json.dumps(
            {k: ledger.get(k) for k in safe_keys}, ensure_ascii=False))
    with contextlib.suppress(Exception):
        _hook_langfuse_metadata(ledger)


def _hook_langfuse_metadata(ledger: dict) -> None:
    from . import telemetry
    hook = getattr(telemetry, "update_current_trace_metadata", None)
    if callable(hook):
        hook({k: ledger.get(k) for k in ("run_id", "entry_ms", "model_wait_ms",
                                         "ttft_ms", "gen_ms", "tool_ms", "turn_ms")})


def get_run_ledger(run_id: str) -> dict | None:
    with _lock:
        item = _runs.get(run_id)
        return dict(item) if item is not None else None


# ---------------- 外部/DB 采集与扩容规则 ----------------

def _http_get_text(url: str, timeout: float) -> str:
    with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310 内网显式配置 URL
        raw = resp.read(512 * 1024)
    return raw.decode("utf-8", errors="replace")


def _vllm_snapshot() -> dict:
    enabled = bool(getattr(config, "CAPACITY_SCRAPE_VLLM", False))
    url = (getattr(config, "CAPACITY_VLLM_METRICS_URL", "") or "").strip()
    if not enabled or not url:
        return {"status": "disabled", "metrics": None}
    now = time.monotonic()
    with _lock:
        cached = _vllm_cache["value"]
        age = now - float(_vllm_cache["mono"])
        ttl = 30.0 if _vllm_cache["is_error"] else 5.0
        if cached is not None and age < ttl:
            return cached
    timeout = min(2.0, float(getattr(config, "CAPACITY_VLLM_TIMEOUT", 2.0)))
    try:
        text = _http_get_text(url, timeout)
        vals: dict[str, float] = {}
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            metric = parts[0].split("{", 1)[0]
            if metric in _VLLM_KEYS:
                num = float(parts[1])
                if not math.isfinite(num):
                    raise ValueError("non-finite metric")
                vals[_VLLM_KEYS[metric]] = num
        if len(vals) < len(_VLLM_KEYS):
            raise ValueError("incomplete vllm metrics")
        out = {"status": "ok", "metrics": vals}
        is_err = False
    except Exception:
        out = {"status": "unavailable",
               "metrics": {k: None for k in _VLLM_KEYS.values()}}
        is_err = True
    with _lock:
        _vllm_cache.update({"value": out, "mono": time.monotonic(), "is_error": is_err})
    return out


def _collect_pg_pool() -> dict:
    url = getattr(config, "STATE_DATABASE_URL", "") or ""
    if not url.lower().startswith("postgres"):
        return {"enabled": False}
    from . import db
    pool = db._pool(url)
    stats = pool.get_stats() if pool is not None else {}
    safe_stats = {k: v for k, v in dict(stats).items()
                  if isinstance(v, (int, float)) and not isinstance(v, bool)}
    return {"enabled": True, "stats": safe_stats}


def _scheduler_snapshot() -> dict:
    from . import db
    out = {"samples": 0, "on_time_rate": None,
           "threshold_ms": getattr(config, "CAPACITY_SCHED_ON_TIME_MS", 35000)}
    threshold = float(out["threshold_ms"])
    conn = db.connect("state")
    try:
        rows = conn.execute(
            "SELECT trigger_id, created_at FROM workflow_trigger_attempts"
            " ORDER BY created_at DESC LIMIT 5000").fetchall()
        delays: list[float] = []
        for r in rows:
            tid = r[0] if not isinstance(r, dict) else r.get("trigger_id")
            created = r[1] if not isinstance(r, dict) else r.get("created_at")
            if not isinstance(tid, str) or not tid.startswith("timer-") or created is None:
                continue
            tail = tid.rsplit("-", 1)[-1]
            try:
                planned = float(tail)
            except ValueError:
                continue
            delays.append((float(created) - planned) * 1000.0)
        if delays:
            on_time = sum(1 for d in delays if d <= threshold)
            out.update({"samples": len(delays), "on_time_rate": round(on_time / len(delays), 4)})
    finally:
        with contextlib.suppress(Exception):
            conn.close()
    return out


def evaluate_scaling_rules(view: dict) -> list[dict]:
    rules: list[dict] = []

    def add(code: str, severity: str, value, threshold, advice: str) -> None:
        rules.append({"code": code, "severity": severity, "value": value,
                      "threshold": threshold, "advice": advice})

    mw_p95 = view.get("model_wait_p95_ms")
    m429 = view.get("model_429_rate_5m")
    if (mw_p95 is not None and mw_p95 > 15000) or (m429 is not None and m429 > 0.01):
        add("scale_model", "warning", mw_p95 if mw_p95 is not None else m429, 15000,
            "建议增加 vLLM/GPU 副本或复核 MODEL_INTERACTIVE_LIMIT，优先扩容推理侧")
    b429 = view.get("business_429_rate")
    if (b429 is not None and b429 > 0.01
            and (view.get("model_total") or 0) < (view.get("model_limit") or 32)):
        add("scale_agent_or_business_slots", "warning", b429, 0.01,
            "模型未打满但业务槽 429 偏高：建议增加 Agent 节点或复核 CHAT_GLOBAL_CONCURRENCY（先核对 PG 连接预算）")
    if (view.get("pg_requests_waiting") or 0) > 0 or (view.get("pg_pool_wait_p95_ms") or 0) > 1000:
        add("tune_pg_pool", "critical", view.get("pg_pool_wait_p95_ms"), 1000,
            "PG 池出现等待：建议调大连接池并核对 PG max_connections 预算")
    lag = view.get("loop_lag_p95_ms")
    if lag is not None and lag > 500:
        add("scale_agent_or_async_offload", "warning", lag, 500,
            "事件循环阻塞 p95>500ms：建议增加 Agent 副本并将同步阻塞卸载至线程/后台")
    ttft = view.get("ttft_p95_ms")
    turn = view.get("turn_p95_ms")
    if (ttft is not None and ttft > 5000) or (turn is not None and turn > 30000):
        add("latency_slo_breach", "warning", {"ttft_p95_ms": ttft, "turn_p95_ms": turn},
            {"ttft_p95_ms": 5000, "turn_p95_ms": 30000},
            f"时延超 22.1 SLO，主导阶段为 {view.get('dominant_stage') or 'unknown'}，按主导阶段扩容或降载")
    if (view.get("rerank_requests") or 0) >= 20 and (view.get("rerank_fallback_rate") or 0) > 0.05:
        add("rerank_degradation", "warning", view.get("rerank_fallback_rate"), 0.05,
            "精排降级率超 5%：检查精排服务负载或临时降载候选数")
    if (view.get("sched_samples") or 0) >= 20 and (view.get("sched_on_time_rate") or 1.0) < 0.99:
        add("scheduler_late", "warning", view.get("sched_on_time_rate"), 0.99,
            "调度准点率低于 99%（样本≥20）：检查调度循环/锁竞争与后台执行积压")
    return rules


_RECENT_RUN_KEYS = ("run_id", "status", "entry_ms", "model_wait_ms", "ttft_ms", "gen_ms", "tool_ms", "turn_ms", "dominant_stage")


def get_snapshot() -> dict:
    global _internal_errors
    counters = dict(_counters)
    histograms = {name: _hist_summary(name) for name in list(_hist.keys())}

    try:
        from . import limits
        business = limits.slot_counts()
    except Exception:
        business = None
        with _lock:
            _note_internal_error()

    try:
        from . import model_admission
        ma = dict(model_admission.active_counts())
        ma["limits"] = {
            "interactive": config.MODEL_INTERACTIVE_LIMIT,
            "background": config.MODEL_BACKGROUND_LIMIT,
            "total": config.MODEL_TOTAL_INFLIGHT_LIMIT,
        }
    except Exception:
        ma = {"interactive": None, "background": None, "total": None}
        with _lock:
            _note_internal_error()

    try:
        pg_pool = _collect_pg_pool()
    except Exception:
        pg_pool = {"enabled": True, "error": "stats_unavailable"}
        with _lock:
            _note_internal_error()

    try:
        sched = _scheduler_snapshot()
    except Exception:
        sched = {"samples": 0, "on_time_rate": None}
        with _lock:
            _note_internal_error()

    mw_p95 = histograms.get("model_wait_ms", {}).get("p95_ms")
    ttft_p95 = histograms.get("turn_ttft_ms", {}).get("p95_ms") or histograms.get("ttft_ms", {}).get("p95_ms")
    turn_p95 = histograms.get("turn_total_ms", {}).get("p95_ms") or histograms.get("turn_ms", {}).get("p95_ms")
    loop_p95 = histograms.get("loop_lag_ms", {}).get("p95_ms")
    pg_p95 = histograms.get("pg_pool_wait_p95", {}).get("p95_ms")
    pg_wait_p95 = histograms.get("pg_pool_wait_ms", {}).get("p95_ms")
    rr_req = counters.get("rerank_requests_total", 0)
    rr_fb = counters.get("rerank_fallback_total", 0)
    b_turns = counters.get("business_turns_total", 0)
    b429 = counters.get("business_429_total", 0)
    m_turns = counters.get("model_calls_total", 0)
    m429 = counters.get("model_429_total", 0)

    with _lock:
        recent_ledgers = list(_runs.values())[-50:]
    dom = None
    if recent_ledgers:
        dom = recent_ledgers[-1].get("dominant_stage")

    view = {
        "model_wait_p95_ms": mw_p95,
        "model_429_rate_5m": (m429 / m_turns if m_turns >= 20 else None),
        "business_429_rate": (b429 / b_turns if b_turns >= 20 else None),
        "model_total": ma.get("total") or 0,
        "model_limit": (ma.get("limits") or {}).get("total", 32),
        "pg_requests_waiting": ((pg_pool.get("stats") or {}).get("requests_waiting") or 0) if pg_pool.get("enabled") else 0,
        "pg_pool_wait_p95_ms": pg_wait_p95,
        "loop_lag_p95_ms": loop_p95,
        "ttft_p95_ms": ttft_p95,
        "turn_p95_ms": turn_p95,
        "rerank_requests": rr_req,
        "rerank_fallback_rate": (rr_fb / rr_req if rr_req else 0.0),
        "sched_samples": sched.get("samples", 0),
        "sched_on_time_rate": sched.get("on_time_rate"),
        "dominant_stage": dom,
    }
    try:
        rules = evaluate_scaling_rules(view)
    except Exception:
        rules = []
        with _lock:
            _note_internal_error()

    tools_by_cat = {c: _hist_summary("tool_duration_ms", {"category": c})
                    for c in ("kb", "sandbox", "file", "other")}
    with _lock:
        err_total = _internal_errors
    with _lock:
        recent_runs = [
            {k: item.get(k) for k in _RECENT_RUN_KEYS}
            for item in reversed(list(_runs.values()))
        ][:50]
    return {
        "schema_version": 1,
        "counters": counters,
        "recent_runs": recent_runs,
        "histograms": histograms,
        "business": business,
        "model_admission": ma,
        "pg_pool": pg_pool,
        "loop_lag_ms": {k: v for k, v in histograms.get("loop_lag_ms", {"count": 0, "p50_ms": None, "p95_ms": None, "max_ms": None}).items()},
        "tools": {"categories": tools_by_cat},
        "rerank": {"requests": rr_req, "fallbacks": rr_fb,
                   "fallback_rate": view["rerank_fallback_rate"]},
        "kb_acl_denied_total": counters.get("kb_acl_denied_total", 0),
        "scheduler": sched,
        "gpu_vllm": _vllm_snapshot(),
        "scaling_rules": rules,
        "metrics_internal_errors_total": err_total,
    }


def to_prometheus(snapshot: dict | None = None) -> str:
    snap = snapshot or get_snapshot()
    lines = ["# TYPE capacity_metrics_info gauge", 'capacity_metrics_info{version="1"} 1']
    for name, val in sorted(snap["counters"].items()):
        if not _PROM_NAME.match(name):
            continue
        lines.append(f"# TYPE {name} counter")
        lines.append(f"{name} {val}")
        for lkey, lval in sorted(_series.get(name, {}).items()):
            lbl = ",".join(f'{k}="{_escape(v)}"' for k, v in lkey)
            if lbl:
                lines.append(f"{name}{{{lbl}}} {lval}")
    for name, h in sorted(snap["histograms"].items()):
        if not _PROM_NAME.match(name):
            continue
        lines.append(f"# TYPE {name}_p95_ms gauge")
        if h.get("p95_ms") is not None:
            lines.append(f"{name}_p95_ms {h['p95_ms']}")
        lines.append(f"# TYPE {name}_count counter")
        lines.append(f"{name}_count {h['count']}")
    ma = snap.get("model_admission") or {}
    for k in ("interactive", "background", "total"):
        if ma.get(k) is not None:
            lines.append(f"# TYPE model_admission_inflight_{k} gauge")
            lines.append(f"model_admission_inflight_{k} {ma[k]}")
    loop = snap.get("loop_lag_ms") or {}
    if loop.get("p95_ms") is not None:
        lines.append("# TYPE loop_lag_p95_ms gauge")
        lines.append(f"loop_lag_p95_ms {loop['p95_ms']}")
    return "\n".join(lines) + "\n"


def _escape(s: str) -> str:
    return str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")
