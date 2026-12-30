"""生产多节点拓扑与 PG 连接预算门禁（PLAN 22.5，v0.104）。

仅在 ``MULTI_NODE_MODE=true`` 时启用强制 fail-closed；默认关闭不影响单机部署。
所有返回字典只包含计数与布尔状态，不包含连接串口令或密钥。
"""
from __future__ import annotations

import json
import math
import os
import uuid
from pathlib import Path

from . import config


def validate_pool_limits(min_size: int, max_size: int, timeout: float) -> None:
    if int(min_size) < 0 or int(max_size) < 1 or int(min_size) > int(max_size):
        raise ValueError(f"非法连接池上下限: min={min_size}, max={max_size}")
    if not float(timeout) > 0:
        raise ValueError(f"非法连接池超时: {timeout}")


def per_node_pg_budget() -> dict:
    pmax = int(getattr(config, "PG_POOL_MAX_SIZE", 8))
    cpmax = int(getattr(config, "PG_CHECKPOINTER_POOL_MAX", 8))
    admin = int(getattr(config, "PG_ADMIN_CONN_RESERVE", 4))
    state_url = config.STATE_DATABASE_URL or config.DATABASE_URL
    usage_url = config.USAGE_DATABASE_URL or config.DATABASE_URL
    business_pools = 1 if state_url == usage_url else 2
    cp_used = int((config.CHECKPOINTER or "").lower() == "postgres")
    cp_max_total = cpmax * cp_used
    per_node = business_pools * pmax + cp_max_total + admin
    return {
        "business_pools": business_pools,
        "per_business_pool_max": pmax,
        "business_pool_max_sum": business_pools * pmax,
        "checkpointer_pool_max": cp_max_total,
        "admin_conn_reserve": admin,
        "per_node_max_conns": per_node,
    }


def budget_check(per_node_max: int, replicas: int, pg_max_connections: int,
                 cap: float | None = None) -> dict:
    ratio = float(getattr(config, "PG_CONNECTION_UTILIZATION_CAP", 0.8) if cap is None else cap)
    ceiling = math.floor(int(pg_max_connections) * ratio)
    required = int(per_node_max) * int(replicas)
    return {
        "ok": required <= ceiling,
        "per_node_max": int(per_node_max),
        "replicas": int(replicas),
        "required_max": required,
        "pg_max_connections": int(pg_max_connections),
        "cap": ratio,
        "ceiling": ceiling,
    }


def check_topology(*, strict: bool = False, network: bool = False,
                   pg_max_connections: int | None = None,
                   replicas: int = 2) -> dict:
    del strict  # 多节点开关即严格模式；保留参数便于调用方显式表达语义
    if not getattr(config, "MULTI_NODE_MODE", False):
        return {"ok": True, "multi_node_mode": False, "checks": [], "budget": {}}

    checks: list[dict] = []

    def add(cid: str, ok: bool, detail: str) -> None:
        checks.append({"id": cid, "ok": bool(ok), "detail": detail})

    pg_ok = (
        (config.STATE_BACKEND or "").lower() == "postgres"
        and (config.USAGE_BACKEND or "").lower() == "postgres"
        and (config.CHECKPOINTER or "").lower() == "postgres"
    )
    add("multi_node_pg_backends", pg_ok,
        "state/usage/checkpointer 均为 postgres" if pg_ok
        else "多节点模式要求 STATE_BACKEND/USAGE_BACKEND=postgres 且 CHECKPOINTER=postgres")

    kb_backend = (os.environ.get("KB_INDEX_BACKEND")
                  or getattr(config, "KB_INDEX_BACKEND", "")
                  or config.STATE_BACKEND or "").lower()
    add("kb_index_backend", kb_backend == "postgres",
        "KB 索引后端为 postgres" if kb_backend == "postgres" else f"多节点共享 KB 索引必须为 postgres，当前={kb_backend}")

    root_str = (getattr(config, "SHARED_STORAGE_ROOT", "") or "").strip()
    paths_ok = False
    root = None
    if root_str:
        try:
            root = Path(root_str).resolve()
            work = Path(config.TOOL_WORKSPACE).resolve()
            kb = Path(config.KB_HOME).resolve()
            paths_ok = work.is_relative_to(root) and kb.is_relative_to(root)
        except Exception:
            paths_ok = False
    add("shared_paths", paths_ok,
        "TOOL_WORKSPACE 与 KB_HOME 均位于共享存储根内" if paths_ok
        else "TOOL_WORKSPACE 与 KB_HOME 必须同时位于 SHARED_STORAGE_ROOT 内")

    marker_ok = False
    marker_detail = "共享根未就绪"
    if root is not None and paths_ok:
        try:
            mpath = root / ".pap-shared-marker.json"
            data = json.loads(mpath.read_text(encoding="utf-8"))
            vid = str(data.get("volume_id") or "").strip()
            expected = (getattr(config, "EXPECTED_SHARED_VOLUME_ID", "") or "").strip()
            id_match = bool(vid) and (not expected or vid == expected)
            probe = root / f".pap-probe-{uuid.uuid4().hex}.tmp"
            probe.write_text("ok", encoding="utf-8")
            rw_ok = probe.read_text(encoding="utf-8") == "ok"
            probe.unlink(missing_ok=True)
            marker_ok = id_match and rw_ok
            marker_detail = "共享 marker 与读写探针通过" if marker_ok else "volume_id 与预期不符或探针失败"
        except Exception as exc:
            marker_detail = f"共享 marker 缺失或不可写（{type(exc).__name__}）"
    add("shared_marker", marker_ok, marker_detail)

    if getattr(config, "SANDBOX_URL", ""):
        tok_ok = bool(getattr(config, "SANDBOX_TOKEN", "") or getattr(config, "SANDBOX_AUTH_TOKEN", ""))
        add("sandbox_token_configured", tok_ok,
            "已配置沙箱地址与令牌" if tok_ok else "配置了沙箱地址但缺少沙箱令牌")

    pnb = per_node_pg_budget()
    budget_info = {"per_node_max_conns": pnb["per_node_max_conns"]}
    pg_max = pg_max_connections
    if pg_max is None and network:
        conn = None
        try:
            from . import db
            conn = db.connect("state")
            row = db.execute(conn, "SHOW max_connections").fetchone()
            pg_max = int(row[0])
        except Exception:
            pg_max = None
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    if pg_max is not None:
        bc = budget_check(pnb["per_node_max_conns"], replicas, int(pg_max))
        budget_info.update(bc)
        add("pg_connection_budget", bc["ok"],
            f"每节点上限 {bc['per_node_max']} × {bc['replicas']} = {bc['required_max']} "
            f"对比上限额度 {bc['ceiling']}（PG max_connections={bc['pg_max_connections']} × {bc['cap']}）")
    elif network:
        add("pg_connection_budget", False, "无法读取 PG max_connections，无法确认多节点连接预算")

    return {
        "ok": all(c["ok"] for c in checks),
        "multi_node_mode": True,
        "checks": checks,
        "budget": budget_info,
        "per_node_budget": pnb,
    }
