"""Capacity snapshot and per-run timing ledger contracts."""
from typing import Any

from .common import ContractModel


class HistogramSummary(ContractModel):
    count: int
    p50_ms: float | None = None
    p95_ms: float | None = None
    max_ms: float | None = None


class CapacityRun(ContractModel):
    run_id: str
    status: str | None = None
    entry_ms: float | None = None
    model_wait_ms: float | None = None
    ttft_ms: float | None = None
    gen_ms: float | None = None
    tool_ms: float | None = None
    turn_ms: float | None = None
    dominant_stage: str | None = None


class ModelAdmissionLimits(ContractModel):
    interactive: int | None = None
    background: int | None = None
    total: int | None = None


class ModelAdmissionSnapshot(ContractModel):
    interactive: int | None = None
    background: int | None = None
    total: int | None = None
    limits: ModelAdmissionLimits | None = None


class PgPoolSnapshot(ContractModel):
    enabled: bool
    stats: dict[str, int | float] | None = None
    error: str | None = None


class ToolTimingCategories(ContractModel):
    categories: dict[str, HistogramSummary]


class RerankSnapshot(ContractModel):
    requests: int
    fallbacks: int
    fallback_rate: float


class SchedulerSnapshot(ContractModel):
    samples: int
    on_time_rate: float | None = None
    threshold_ms: float | None = None


class GpuVllmSnapshot(ContractModel):
    status: str
    metrics: dict[str, float | None] | None = None


class ScalingRule(ContractModel):
    code: str
    severity: str
    value: Any
    threshold: Any
    advice: str


class CapacityMetricsResponse(ContractModel):
    schema_version: int
    counters: dict[str, int]
    recent_runs: list[CapacityRun]
    histograms: dict[str, HistogramSummary]
    business: dict[str, int] | None = None
    model_admission: ModelAdmissionSnapshot
    pg_pool: PgPoolSnapshot
    loop_lag_ms: HistogramSummary
    tools: ToolTimingCategories
    rerank: RerankSnapshot
    kb_acl_denied_total: int
    scheduler: SchedulerSnapshot
    gpu_vllm: GpuVllmSnapshot
    scaling_rules: list[ScalingRule]
    metrics_internal_errors_total: int


class CapacityLedger(ContractModel):
    run_id: str
    status: str | None = None
    entry_ms: float | None = None
    model_wait_ms: float | None = None
    model_wait_max_ms: float | None = None
    ttft_ms: float | None = None
    gen_ms: float | None = None
    tool_ms: float | None = None
    turn_ms: float | None = None
    dominant_stage: str | None = None
    missing_reason: dict[str, str]


class CapacityLedgerResponse(ContractModel):
    run_id: str
    ledger: CapacityLedger | None
