"""就绪探针（v0.65，spec health-readiness-v0.65）。

`/api/liveness` 不进入本模块；readiness 按部署形态对关键依赖做短超时
并发探测。对外只返回固定检查名与 ``ok/unavailable/disabled``，不携带
连接串、物理路径、模型名或异常文本。
"""
from __future__ import annotations

import asyncio
import urllib.request

from . import approval_worker, config, custom_tools, db, file_assets, schedulers

CHECK_NAMES = (
    "state_db", "usage_db", "checkpointer", "file_assets",
    "model", "sandbox", "scheduler", "approval_worker",
)


def _check_timeout() -> float:
    return max(0.05, float(getattr(config, "READINESS_CHECK_TIMEOUT", 2.0)))


def _total_timeout() -> float:
    return max(0.1, float(getattr(config, "READINESS_TOTAL_TIMEOUT", 5.0)))


def check_state_db() -> bool:
    return db.probe("state")


def check_usage_db() -> bool:
    return db.probe("usage")


def check_checkpointer() -> bool:
    return db.probe_postgres(
        config.DATABASE_URL, timeout=_check_timeout())


def check_file_assets() -> str:
    roots = file_assets.check_roots()
    return next(
        (prefix for prefix in file_assets.ASSET_PREFIXES
         if roots.get(prefix) != "ok"),
        "ok",
    )


def probe_model() -> bool:
    """只验证模型端点 HTTP 2xx；不推理、不解析响应体。"""
    url = config.LLM_READINESS_URL.strip()
    if not url:
        url = config.LLM_BASE_URL.rstrip("/") + "/models"
    request = urllib.request.Request(
        url, headers={"Authorization": f"Bearer {config.LLM_API_KEY}"})
    try:
        with urllib.request.urlopen(
                request, timeout=max(0.1, _check_timeout())) as response:
            return 200 <= response.status < 300
    except Exception:
        return False


def probe_sandbox() -> bool:
    return custom_tools.sandbox_reachable(force=True)


def check_scheduler() -> bool:
    return schedulers.is_running()


def check_approval_worker() -> bool:
    return approval_worker.is_running()


async def _run(fn) -> object:
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(fn), timeout=_check_timeout())
    except Exception:
        return None


def _item(required: bool, status: str) -> dict:
    return {"required": required, "status": status}


async def snapshot() -> tuple[int, dict]:
    checks: dict[str, dict] = {}
    tasks: dict[str, asyncio.Task] = {}

    def schedule(name: str, required: bool, fn) -> None:
        tasks[name] = asyncio.create_task(_run(fn), name=f"readiness:{name}")

    schedule("state_db", True, check_state_db)
    schedule("usage_db", True, check_usage_db)

    if config.CHECKPOINTER == "postgres":
        schedule("checkpointer", True, check_checkpointer)
    else:
        checks["checkpointer"] = _item(False, "disabled")

    schedule("file_assets", True, check_file_assets)

    if config.MOCK_LLM:
        checks["model"] = _item(False, "disabled")
    else:
        schedule("model", True, probe_model)

    sandbox_mode = custom_tools.exec_mode_config()
    if sandbox_mode == "local":
        checks["sandbox"] = _item(False, "disabled")
    else:
        schedule("sandbox", sandbox_mode == "sandbox", probe_sandbox)

    if not config.SCHEDULER_ENABLED:
        checks["scheduler"] = _item(False, "disabled")
    elif schedulers.multi_worker():
        checks["scheduler"] = _item(True, "unavailable")
    else:
        schedule("scheduler", True, check_scheduler)

    schedule("approval_worker", True, check_approval_worker)

    if tasks:
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks.values()), timeout=_total_timeout())
        except asyncio.TimeoutError:
            pass

    file_assets_value = "unavailable"
    for name, task in tasks.items():
        raw = None
        if task.done() and not task.cancelled():
            try:
                raw = task.result()
            except Exception:
                raw = None
        required = name in {
            "state_db", "usage_db", "checkpointer", "file_assets",
            "model", "scheduler", "approval_worker",
        }
        if name == "sandbox":
            required = sandbox_mode == "sandbox"
        if name == "file_assets":
            if isinstance(raw, str):
                file_assets_value = raw
            status = "ok" if raw == "ok" else "unavailable"
        else:
            status = "ok" if raw is True else "unavailable"
        checks[name] = _item(required, status)

    # 保持固定字段顺序，便于探针与人工排查。
    ordered = {name: checks[name] for name in CHECK_NAMES}
    if getattr(config, "MULTI_NODE_MODE", False):
        from . import topology_guard
        tg_ok = False
        try:
            tg_ok = bool(topology_guard.check_topology(network=False)["ok"])
        except Exception:
            tg_ok = False
        ordered["topology_guard"] = _item(True, "ok" if tg_ok else "unavailable")
    ready = all(
        item["status"] == "ok" for item in ordered.values()
        if item["required"])
    body = {
        "status": "ready" if ready else "not_ready",
        "file_assets": file_assets_value,
        "checks": ordered,
    }
    return (200 if ready else 503), body
