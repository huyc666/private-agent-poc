"""容量指标与单 run 阶段账本只读端点（PLAN 22.4）。"""
from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from server import capacity_metrics
from server.contracts.capacity import CapacityLedgerResponse, CapacityMetricsResponse
from server.contracts.common import ErrorResponse
from server.webdeps import _admin_guard

router = APIRouter()


@router.get("/api/admin/capacity/metrics",
             response_model=CapacityMetricsResponse | CapacityLedgerResponse,
             response_model_exclude_unset=True,
             responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}})
async def get_capacity_metrics(request: Request, run_id: str = "") -> Any:
    if err := _admin_guard(request):
        return err
    if run_id:
        ledger = await asyncio.to_thread(capacity_metrics.get_run_ledger, run_id)
        return JSONResponse({"run_id": run_id, "ledger": ledger})
    return JSONResponse(await asyncio.to_thread(capacity_metrics.get_snapshot))


@router.get("/metrics")
async def prometheus_metrics(request: Request) -> Any:
    peer = request.client.host if request.client else ""
    allowed = capacity_metrics.metrics_access_allowed(
        peer, request.headers.get("authorization", ""),
        request.headers.get("x-forwarded-for", ""))
    if not allowed:
        return JSONResponse({"error": "forbidden"}, status_code=403)
    text = await asyncio.to_thread(capacity_metrics.to_prometheus)
    return PlainTextResponse(text, media_type="text/plain; version=0.0.4; charset=utf-8")
