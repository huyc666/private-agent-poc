"""orchestration.instances: 从 server/orchestration.py 等价拆出。"""
import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path

import yaml
from langchain_core.callbacks import adispatch_custom_event
from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.tools import StructuredTool

from .. import (audit, auth, config, custom_tools, db, file_assets,
                instance, packs, sessions, tools_builtin, usage)
from ..state import STATE

logger = logging.getLogger(__name__)

import server.orchestration.attachments as _attachments
import server.orchestration.constants as _constants

_WF_LOCK = threading.Lock()

def _wf_connect() -> sqlite3.Connection:
    conn = db.connect("state")
    if db.is_postgres(conn):
        return conn
    path = Path(config.STATE_DB)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=3000")
    return conn

def _wf_ensure_schema(conn: sqlite3.Connection) -> None:
    if db.is_postgres(conn):
        return
    conn.execute("""
        CREATE TABLE IF NOT EXISTS workflow_instances (
            instance_id        TEXT PRIMARY KEY,
            definition_name    TEXT NOT NULL,
            definition_version TEXT NOT NULL,
            definition_hash    TEXT NOT NULL,
            initiator          TEXT NOT NULL,
            department         TEXT NOT NULL DEFAULT '',
            session_id         TEXT NOT NULL DEFAULT '',
            run_id             TEXT NOT NULL DEFAULT '',
            params_json        TEXT NOT NULL DEFAULT '{}',
            status             TEXT NOT NULL,
            failed_step        TEXT NOT NULL DEFAULT '',
            error              TEXT NOT NULL DEFAULT '',
            started_at         REAL NOT NULL,
            finished_at        REAL,
            outputs_json       TEXT NOT NULL DEFAULT '{}',
            summary            TEXT NOT NULL DEFAULT '',
            trigger_source     TEXT NOT NULL DEFAULT 'manual',
            schedule_id        TEXT NOT NULL DEFAULT '',
            trigger_id         TEXT NOT NULL DEFAULT '',
            planned_at         REAL,
            steps_json         TEXT NOT NULL DEFAULT '[]',
            owner_id           TEXT NOT NULL DEFAULT ''
        )
    """)
    # 4.2 触发字段：存量库启动自动迁移（沿 v0.17.22 ALTER 先例，幂等）
    cols = {r[1] for r in conn.execute(
        "PRAGMA table_info(workflow_instances)")}
    for col, ddl in (("trigger_source", "TEXT NOT NULL DEFAULT 'manual'"),
                      ("schedule_id", "TEXT NOT NULL DEFAULT ''"),
                      ("trigger_id", "TEXT NOT NULL DEFAULT ''"),
                      ("planned_at", "REAL"),
                      ("steps_json", "TEXT NOT NULL DEFAULT '[]'"),
                      ("owner_id", "TEXT NOT NULL DEFAULT ''")):
        if col not in cols:
            conn.execute(
                f"ALTER TABLE workflow_instances ADD COLUMN {col} {ddl}")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wf_initiator"
                 " ON workflow_instances(initiator)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_wf_started"
                 " ON workflow_instances(started_at)")

def _new_instance_id() -> str:
    return "wfi-" + secrets.token_hex(6)

_STEP_PROGRESS_STATUS = {
    "start": "running",
    "waiting": "waiting",
    "end": "completed",
    "fail": "failed",
}

def _initial_step_states(definition: dict) -> list[dict]:
    """把定义中的步骤固化成可查询的状态快照（含 aggregate）。"""
    roles = {
        r.get("id"): r for r in (definition.get("roles") or [])
        if isinstance(r, dict)
    }
    states = []
    for index, step in enumerate(definition.get("steps") or [], start=1):
        if not isinstance(step, dict):
            continue
        role = roles.get(step.get("role"), {})
        states.append({
            "step_id": str(step.get("id") or ""),
            "step_index": index,
            "description": str(step.get("description") or step.get("id") or ""),
            "role_id": str(step.get("role") or ""),
            "role_name": str(role.get("name") or step.get("role") or ""),
            "role_type": str(role.get("type") or "llm"),
            "status": "pending",
            "decision": "",
            "actor": "",
            "assignees": [],
            "detail": "",
            "updated_at": 0.0,
        })
    aggregate = definition.get("aggregate")
    if isinstance(aggregate, dict):
        role = roles.get(aggregate.get("role"), {})
        states.append({
            "step_id": "aggregate",
            "step_index": len(states) + 1,
            "description": str(aggregate.get("description") or "汇总"),
            "role_id": str(aggregate.get("role") or ""),
            "role_name": str(role.get("name") or aggregate.get("role") or ""),
            "role_type": str(role.get("type") or "llm"),
            "status": "pending",
            "decision": "",
            "actor": "",
            "assignees": [],
            "detail": "",
            "updated_at": 0.0,
        })
    return states

def _parse_step_states(raw) -> list[dict]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except (TypeError, ValueError):
            raw = []
    if not isinstance(raw, list):
        return []
    result = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        assignees = item.get("assignees")
        result.append({
            "step_id": str(item.get("step_id") or ""),
            "step_index": int(item.get("step_index") or 0),
            "description": str(item.get("description") or ""),
            "role_id": str(item.get("role_id") or ""),
            "role_name": str(item.get("role_name") or ""),
            "role_type": str(item.get("role_type") or "llm"),
            "status": str(item.get("status") or "pending"),
            "decision": str(item.get("decision") or ""),
            "actor": str(item.get("actor") or ""),
            "assignees": [str(v) for v in assignees if v]
            if isinstance(assignees, list) else [],
            "detail": str(item.get("detail") or ""),
            "updated_at": float(item.get("updated_at") or 0.0),
        })
    return result

_INSTANCE_FLOW_SQL = (
    "SELECT instance_id, definition_name, definition_version, definition_hash,"
    " initiator, department, session_id, run_id, status, failed_step, error,"
    " started_at, finished_at, summary, trigger_source, steps_json"
    " FROM workflow_instances"
)

def _flow_from_row(row) -> dict:
    steps = _parse_step_states(row[15])
    status = row[8]
    current = None
    if status in ("rejected", "failed"):
        current = next(
            (s for s in steps if s["status"] in ("rejected", "failed")), None)
    if current is None:
        current = next(
            (s for s in steps if s["status"] in ("running", "waiting")), None)
    if current is None:
        current = next((s for s in steps if s["status"] == "pending"), None)
    if current is None and status in ("completed", "rejected", "failed",
                                      "aborted"):
        current = next(
            (s for s in reversed(steps)
             if s["status"] in ("completed", "rejected", "failed")), None)
    return {
        "instance_id": row[0],
        "definition_name": row[1],
        "definition_version": row[2],
        "definition_hash": row[3],
        "initiator": row[4],
        "department": row[5],
        "session_id": row[6],
        "run_id": row[7],
        "status": status,
        "failed_step": row[9],
        "error": row[10],
        "started_at": row[11],
        "finished_at": row[12],
        "summary": row[13],
        "trigger_source": row[14],
        "current_step": current or {},
        "total_steps": len(steps),
        "steps": steps,
    }

def update_instance_step(instance_id: str | None, step_id: str, *,
                         status: str = "", decision: str | None = None,
                         actor: str | None = None,
                         assignees: list[str] | None = None,
                         detail: str | None = None,
                         owner_id: str | None = None) -> bool:
    """更新实例内单个节点状态（尽力而为，失败不阻塞流程执行）。"""
    if not instance_id or not step_id:
        return False
    owner = owner_id or instance.INSTANCE_ID
    try:
        with _WF_LOCK:
            conn = _wf_connect()
            try:
                _wf_ensure_schema(conn)
                row = conn.execute(
                    "SELECT steps_json FROM workflow_instances"
                    " WHERE instance_id = ? AND status = 'running'"
                    " AND owner_id = ?", (instance_id, owner)).fetchone()
                if row is None:
                    return False
                steps = _parse_step_states(row[0])
                target = next(
                    (s for s in steps if s["step_id"] == step_id), None)
                if target is None:
                    return False
                if status:
                    target["status"] = status
                if decision is not None:
                    target["decision"] = str(decision)
                if actor is not None:
                    target["actor"] = str(actor)
                if assignees is not None:
                    target["assignees"] = [str(v) for v in assignees if v]
                if detail is not None:
                    target["detail"] = _attachments._clip_display(
                        detail, _constants.STEP_DETAIL_TRUNCATE)
                target["updated_at"] = time.time()
                cur = conn.execute(
                    "UPDATE workflow_instances SET steps_json = ?"
                    " WHERE instance_id = ? AND status = 'running'"
                    " AND owner_id = ?",
                    (json.dumps(steps, ensure_ascii=False, default=str),
                     instance_id, owner))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()
    except Exception as e:
        logger.error("[orchestration] 节点状态写入失败（%s）",
                     type(e).__name__)
        return False

def get_instance_flow(instance_id: str) -> dict | None:
    """读取实例流程图快照；不存在返回 None。"""
    if not instance_id:
        return None
    try:
        with _WF_LOCK:
            conn = _wf_connect()
            try:
                _wf_ensure_schema(conn)
                row = conn.execute(
                    _INSTANCE_FLOW_SQL + " WHERE instance_id = ?",
                    (instance_id,)).fetchone()
                return _flow_from_row(row) if row else None
            finally:
                conn.close()
    except Exception as e:
        logger.error("[orchestration] 流程快照查询失败（%s）",
                     type(e).__name__)
        return None

def can_view_instance_flow(flow: dict, username: str,
                           role: str = "") -> bool:
    """发起人、实际处理人、候选人、admin 可查看流程节点状态。"""
    if not isinstance(flow, dict) or not username:
        return False
    if role == "admin" or flow.get("initiator") == username:
        return True
    for step in flow.get("steps") or []:
        if step.get("actor") == username:
            return True
        if username in (step.get("assignees") or []):
            return True
    return False

def list_instance_flows(username: str, role: str = "",
                        limit: int = 50) -> list[dict]:
    """列出当前用户可查看的流程实例（参与者/发起人；admin 全部）。"""
    if not username:
        return []
    try:
        with _WF_LOCK:
            conn = _wf_connect()
            try:
                _wf_ensure_schema(conn)
                rows = conn.execute(
                    _INSTANCE_FLOW_SQL + " ORDER BY started_at DESC LIMIT ?",
                    (200,)).fetchall()
                flows = [_flow_from_row(row) for row in rows]
            finally:
                conn.close()
        visible = [
            flow for flow in flows
            if can_view_instance_flow(flow, username, role)
        ]
        return visible[:max(1, min(int(limit), 200))]
    except Exception as e:
        logger.error("[orchestration] 流程列表查询失败（%s）",
                     type(e).__name__)
        return []

def create_instance_row(definition: dict, identity: usage.Identity,
                        values: dict, def_hash: str, *,
                        trigger_source: str = "manual", schedule_id: str = "",
                        trigger_id: str = "", planned_at: float | None = None,
                        session_id: str | None = None,
                        run_id: str | None = None,
                        owner_id: str | None = None) -> str | None:
    """创建 running 实例行；失败仅记日志返回 None（实例是记录，不是执行前提）。

    4.2：trigger_source/schedule_id/trigger_id/planned_at 标记触发来源；
    自动触发的 session_id/run_id 显式传空串（不绑会话生命周期）。
    """
    instance_id = _new_instance_id()
    sess = usage.current_session.get() or "" if session_id is None else session_id
    rid = usage.current_run.get() or "" if run_id is None else run_id
    try:
        with _WF_LOCK:
            conn = _wf_connect()
            try:
                _wf_ensure_schema(conn)
                conn.execute(
                    "INSERT INTO workflow_instances (instance_id,"
                    " definition_name, definition_version, definition_hash,"
                    " initiator, department, session_id, run_id, params_json,"
                    " status, started_at, trigger_source, schedule_id,"
                    " trigger_id, planned_at, steps_json, owner_id)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (instance_id, definition.get("name", ""),
                     str(definition.get("version", "1")), def_hash,
                     identity.username or "anonymous", identity.department or "",
                     sess, rid,
                     json.dumps(values, ensure_ascii=False, default=str),
                     "running", time.time(),
                      trigger_source, schedule_id, trigger_id, planned_at,
                      json.dumps(_initial_step_states(definition),
                                 ensure_ascii=False, default=str),
                      owner_id or instance.INSTANCE_ID))
                conn.commit()
            finally:
                conn.close()
        return instance_id
    except Exception as e:
        logger.error("[orchestration] 实例创建写入失败（%s），执行继续",
                     type(e).__name__)
        return None

def finish_instance_row(instance_id: str | None, *, status: str,
                        failed_step: str = "", error: str = "",
                        outputs: dict | None = None, summary: str = "",
                        owner_id: str | None = None) -> bool:
    """回写终态与产出（截断口径防 DB 膨胀）；失败仅记日志。"""
    if not instance_id:
        return False
    owner = owner_id or instance.INSTANCE_ID
    outputs_json = json.dumps(
        {k: str(v)[:_constants.INSTANCE_OUTPUT_TRUNCATE] for k, v in (outputs or {}).items()},
        ensure_ascii=False, default=str)
    try:
        with _WF_LOCK:
            conn = _wf_connect()
            try:
                _wf_ensure_schema(conn)
                cur = conn.execute(
                    "UPDATE workflow_instances SET status=?, failed_step=?,"
                    " error=?, finished_at=?, outputs_json=?, summary=?"
                    " WHERE instance_id=? AND status='running' AND owner_id=?",
                    (status, failed_step or "",
                     (error or "")[:_constants.INSTANCE_ERROR_TRUNCATE], time.time(),
                     outputs_json, (summary or "")[:_constants.INSTANCE_SUMMARY_TRUNCATE],
                     instance_id, owner))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()
    except Exception as e:
        logger.error("[orchestration] 实例终态写入失败（%s）", type(e).__name__)
        return False

def instance_status_for_run(run_id: str) -> str:
    """按本次执行 run_id 精确取实例状态（P2-1：不用 trigger_id 全局推断，
    接管/重入场景下 trigger_id 会命中他轮实例）。"""
    if not run_id:
        return ""
    try:
        with _WF_LOCK:
            conn = _wf_connect()
            try:
                _wf_ensure_schema(conn)
                row = conn.execute(
                    "SELECT status FROM workflow_instances WHERE run_id = ?"
                    " ORDER BY started_at DESC LIMIT 1",
                    (run_id,)).fetchone()
                return row[0] if row else ""
            finally:
                conn.close()
    except Exception as e:
        logger.error("[orchestration] 实例状态查询失败（%s）", type(e).__name__)
        return ""

def abort_instance_for_run(run_id: str, reason: str) -> int:
    """停机取消补偿：仅终止本次 run_id 仍在 running 的实例（P2-1：按
    run_id 精确执行，不波及同 trigger 下他轮运行；不覆盖已有终态）。"""
    if not run_id:
        return 0
    try:
        with _WF_LOCK:
            conn = _wf_connect()
            try:
                _wf_ensure_schema(conn)
                cur = conn.execute(
                    "UPDATE workflow_instances SET status = 'failed', error = ?,"
                    " finished_at = ? WHERE run_id = ? AND status = 'running'",
                    ((reason or "")[:_constants.INSTANCE_ERROR_TRUNCATE], time.time(),
                     run_id))
                n = cur.rowcount
                conn.commit()
            finally:
                conn.close()
        return n
    except Exception as e:
        logger.error("[orchestration] 实例取消补偿失败（%s）", type(e).__name__)
        return 0
