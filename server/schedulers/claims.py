"""schedulers.claims: 从 server/schedulers.py 等价拆出。"""
import asyncio
import fnmatch
import json
import logging
import os
import secrets
import sqlite3
import threading
import time
from pathlib import Path

from .. import audit, auth, config, custom_tools, db, instance
from .. import orchestration as orch, usage
from ..state import STATE

logger = logging.getLogger(__name__)

import server.schedulers.schema as _schema

def _resolve_creator(creator: str) -> tuple[dict | None, str]:
    """重解析创建者当前有效身份：账号存在、未吊销、未过期、角色满足 Q3。"""
    if not auth.enabled():
        # 开放模式无账号体系：按 admin 口径放行（登记入口本身就无 RBAC）
        return {"username": creator or "anonymous", "role": "admin",
                "department": ""}, ""
    user = auth.user_by_name(creator)
    if user is None:
        return None, "创建者身份失效（账号不存在或已吊销）"
    expires = user.get("expires_at")
    if isinstance(expires, (int, float)) and expires <= time.time():
        return None, "创建者账号已过期"
    if user.get("role") not in ("approver", "admin"):
        return None, "创建者角色不满足（需 approver/admin）"
    return {"username": creator, "role": user["role"],
            "department": user.get("department", "")}, ""

def _definition_dept_ok(definition: dict, user: dict) -> tuple[bool, str]:
    """创建者调岗后，定义引用的包工具部门白名单仍须满足。"""
    meta = orch._pack_tool_meta()
    role, department = user["role"], user.get("department", "")
    for r in definition.get("roles") or []:
        if not isinstance(r, dict):
            continue
        for tool_name in r.get("tools") or []:
            pack = meta.get(tool_name)
            if not isinstance(pack, dict):
                continue
            denied = custom_tools.pack_scope_denied(
                pack.get("name", ""), pack.get("allowed_roles") or [],
                pack.get("allowed_departments") or [],
                role=role, department=department)
            if denied:
                return False, f"部门权限不满足：{denied}"
    return True, ""

def _load_for_claim(schedule: dict, user: dict) -> tuple[dict | None, str]:
    """claim 时校验定义可加载、登记参数仍合法。"""
    identity = usage.Identity(username=user["username"], role=user["role"],
                              department=user.get("department", ""),
                              auth_source="local")
    resolved = orch.resolve_definition(schedule["definition_name"], identity)
    if resolved["status"] != "ok":
        return None, f"定义不存在或已失效：{schedule['definition_name']}"
    loaded = orch.load_definition(resolved["path"])
    if loaded["status"] != "ok":
        return None, f"定义校验失败：{loaded['error']}"
    definition = loaded["definition"]
    try:
        params = json.loads(schedule["params_json"])
    except (ValueError, TypeError):
        params = {}
    values, perr = orch._resolve_trigger_params(definition, params)
    if perr:
        return None, f"登记参数不合法：{perr}"
    return {"definition": definition, "params": values}, ""

def _event_vars(payload: dict | None) -> dict:
    """上传事件白名单变量（不含正文/preview/绝对路径）。"""
    if not payload:
        return {}
    rel = str(payload.get("rel_path", "") or "")
    return {"event_path": f"uploads/{rel}" if rel else "",
            "event_id": str(payload.get("event_id", "") or ""),
            "event_uploader": str(payload.get("uploader", "") or "")}

def _job(schedule: dict, params: dict, trigger_id: str, source: str,
         planned_at: float, event: dict | None = None) -> dict:
    return {"schedule_id": schedule["schedule_id"],
            "definition_name": schedule["definition_name"],
            "params": params,
            "creator": schedule["creator"],
            "trigger_source": source, "trigger_id": trigger_id,
            "planned_at": planned_at,
            "event": event or {}}

def _insert_attempt(conn: sqlite3.Connection, schedule: dict, trigger_id: str,
                    source: str, result: str, reason: str,
                    payload: dict, at: float) -> bool:
    """写触发尝试留痕；唯一键冲突（幂等重放）返回 False。"""
    attempt_id = "wft-" + secrets.token_hex(6)
    cursor = conn.execute(
        "INSERT OR IGNORE INTO workflow_trigger_attempts (attempt_id,"
        " schedule_id, trigger_id, trigger_source, definition_name, creator,"
        " result, reason, payload_json, owner_id, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (attempt_id, schedule["schedule_id"], trigger_id, source,
         schedule["definition_name"], schedule["creator"], result, reason,
         json.dumps(payload, ensure_ascii=False, default=str),
         instance.INSTANCE_ID, at))
    inserted = cursor.rowcount > 0
    if inserted:
        _trim_attempts(conn)
    return inserted

def _trim_attempts(conn: sqlite3.Connection) -> None:
    """触发尝试超容量裁最旧（同事务内执行，保留 floor(CAPACITY*RATIO)）。"""
    (total,) = conn.execute(
        "SELECT COUNT(*) FROM workflow_trigger_attempts").fetchone()
    if total > _schema.ATTEMPT_CAPACITY:
        keep = int(_schema.ATTEMPT_CAPACITY * _schema.ATTEMPT_TRIM_RATIO)
        if db.is_postgres(conn):
            conn.execute(
                "DELETE FROM workflow_trigger_attempts WHERE attempt_id IN"
                " (SELECT attempt_id FROM workflow_trigger_attempts"
                " ORDER BY created_at, attempt_id LIMIT %s)",
                (total - keep,))
        else:
            conn.execute(
                "DELETE FROM workflow_trigger_attempts WHERE rowid IN"
                " (SELECT rowid FROM workflow_trigger_attempts"
                " ORDER BY rowid ASC LIMIT ?)", (total - keep,))

def _claim_common(conn: sqlite3.Connection, schedule: dict, trigger_id: str,
                  source: str, at: float,
                  event_payload: dict | None = None) -> dict | None:
    """claim 事务内的公共路径：身份重解析 → 留痕 → 组装作业。

    留痕载荷仅事件白名单字段（定时触发留空载荷，计划时间在 created_at）；
    返回 None 表示拒绝/跳过/幂等重放（不执行）。
    """
    user, uerr = _resolve_creator(schedule["creator"])
    if user is None:
        _insert_attempt(conn, schedule, trigger_id, source, "denied",
                        uerr, event_payload or {}, at)
        return None
    loaded, derr = _load_for_claim(schedule, user)
    if loaded is None:
        _insert_attempt(conn, schedule, trigger_id, source, "skipped",
                        derr, event_payload or {}, at)
        return None
    ok, derr = _definition_dept_ok(loaded["definition"], user)
    if not ok:
        # 身份时效类拒绝（P1-2）：调岗后部门白名单不满足
        _insert_attempt(conn, schedule, trigger_id, source, "denied",
                        derr, event_payload or {}, at)
        return None
    if STATE.llm is None:
        # Mock 模式无真实模型：claim 前即跳过，留痕与执行结果一致
        _insert_attempt(conn, schedule, trigger_id, source, "skipped",
                        "需要真实模型支持（当前为 Mock 模式）",
                        event_payload or {}, at)
        return None
    if not _insert_attempt(conn, schedule, trigger_id, source, "triggered",
                           "", event_payload or {}, at):
        return None  # 幂等：该触发键已留痕（事件重复派发）
    return _job(schedule, loaded["params"], trigger_id, source, at,
                _event_vars(event_payload))

def process_due(now: float | None = None) -> list[dict]:
    """到点 claim（同步 claim-only）：返回待执行作业，不执行编排。

    单事务（BEGIN IMMEDIATE）完成到点判断、claim、next_run 推进与
    留痕；next_run 按周期推进到未来（长任务跨周期不追赶）。
    """
    if now is None:
        now = time.time()
    jobs: list[dict] = []
    with _schema._SCHED_LOCK:
        conn = _schema._connect()
        try:
            _schema._ensure_schema(conn)
            db.execute(conn, "BEGIN IMMEDIATE")
            due_sql = (
                "SELECT * FROM workflow_schedules WHERE status = 'active'"
                " AND interval_seconds > 0 AND next_run IS NOT NULL"
                " AND next_run <= ?"
            )
            if db.is_postgres(conn):
                due_sql += " FOR UPDATE SKIP LOCKED"
            rows = conn.execute(due_sql, (now,)).fetchall()
            for row in rows:
                schedule = dict(row)
                planned = schedule["next_run"]
                nxt = planned
                while nxt <= now:  # 跨周期推进到未来，不追赶
                    nxt += schedule["interval_seconds"]
                trigger_id = f"timer-{schedule['schedule_id']}-{planned}"
                conn.execute(
                    "UPDATE workflow_schedules SET next_run = ?,"
                    " claimed_at = ? WHERE schedule_id = ?",
                    (nxt, now, schedule["schedule_id"]))
                job = _claim_common(conn, schedule, trigger_id, "scheduled",
                                    planned)
                if job is not None:
                    jobs.append(job)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    return jobs

def on_file_uploaded(*, event_id: str, rel_path: str, uploader: str,
                     scope: str, chars: int,
                     occurred_at: float | None = None) -> list[dict]:
    """文件上传成功事件钩（同步 claim-only）。

    精确 scope 绑定 + 可选文件名过滤；（事件 ID × 调度）唯一触发键幂等；
    载荷白名单仅入留痕（无 preview/全文/绝对路径）。
    """
    if occurred_at is None:
        occurred_at = time.time()
    jobs: list[dict] = []
    with _schema._SCHED_LOCK:
        conn = _schema._connect()
        try:
            _schema._ensure_schema(conn)
            db.execute(conn, "BEGIN IMMEDIATE")
            rows_sql = (
                "SELECT * FROM workflow_schedules WHERE status = 'active'"
                " AND event_scope != '' AND event_scope = ?"
            )
            if db.is_postgres(conn):
                rows_sql += " FOR UPDATE SKIP LOCKED"
            rows = conn.execute(rows_sql, (scope,)).fetchall()
            fname = Path(rel_path).name
            for row in rows:
                schedule = dict(row)
                if schedule["name_filter"] and not fnmatch.fnmatch(
                        fname, schedule["name_filter"]):
                    continue
                payload = {"event_id": event_id, "rel_path": rel_path,
                           "uploader": uploader, "scope": scope,
                           "chars": chars, "occurred_at": occurred_at}
                job = _claim_common(conn, schedule, event_id, "event",
                                    occurred_at, payload)
                if job is not None:
                    jobs.append(job)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
    return jobs

_TAKEOVER_REASON = "运行租约被接管，执行结果未知"

def _acquire_run(schedule_id: str, definition_name: str, trigger_id: str,
                 now: float) -> bool:
    """领取定义级运行租约；活动租约互斥，过期租约可原子接管。

    P17.3（VR-01）：接管过期租约把旧尝试判 abandoned 时，同事务记下
    (schedule_id, creator, run_id)，提交并离开 _SCHED_LOCK 后逐条
    _audit_failure（触发失败审计与告警）；回滚路径不回调。
    """
    taken: list[tuple[str, str, str]] = []
    with _schema._SCHED_LOCK:
        conn = _schema._connect()
        try:
            _schema._ensure_schema(conn)
            db.execute(conn, "BEGIN IMMEDIATE")
            if db.is_postgres(conn):
                conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))",
                              (definition_name,))
            rows = conn.execute(
                "SELECT schedule_id, running_since, running_trigger_id,"
                " running_owner, running_heartbeat FROM workflow_schedules"
                " WHERE definition_name = ? AND running_trigger_id != ''",
                (definition_name,)).fetchall()
            for row in rows:
                owner = row["running_owner"] or ""
                hb = row["running_heartbeat"]
                if owner:
                    active = hb is not None and hb >= now - instance.RUN_LEASE_TTL
                else:
                    active = (row["running_since"] is not None
                              and row["running_since"] >= now - _schema.STALE_RUNNING_GRACE)
                if active:
                    conn.rollback()
                    return False
                # 过期租约：同一事务内清租约，并把旧实例/尝试判终态。
                conn.execute(
                    "UPDATE workflow_schedules SET running_since = NULL,"
                    " running_trigger_id = '', running_owner = '',"
                    " running_heartbeat = NULL WHERE schedule_id = ?"
                    " AND running_trigger_id = ?",
                    (row["schedule_id"], row["running_trigger_id"]))
                conn.execute(
                    "UPDATE workflow_instances SET status = 'failed',"
                    " error = '运行租约被接管', finished_at = ?"
                    " WHERE schedule_id = ? AND trigger_id = ?"
                    " AND status = 'running'",
                    (now, row["schedule_id"], row["running_trigger_id"]))
                cur = conn.execute(
                    "UPDATE workflow_trigger_attempts SET outcome = 'abandoned',"
                    " reason = ?, finished_at = ?"
                    " WHERE schedule_id = ? AND trigger_id = ?"
                    " AND outcome = ''",
                    (_TAKEOVER_REASON, now, row["schedule_id"],
                     row["running_trigger_id"]))
                if cur.rowcount > 0:
                    attempt_row = conn.execute(
                        "SELECT creator, run_id FROM workflow_trigger_attempts"
                        " WHERE schedule_id = ? AND trigger_id = ?",
                        (row["schedule_id"],
                         row["running_trigger_id"])).fetchone()
                    taken.append((
                        row["schedule_id"],
                        (attempt_row["creator"] if attempt_row else "") or "",
                        (attempt_row["run_id"] if attempt_row else "") or ""))
            cur = conn.execute(
                "UPDATE workflow_schedules SET running_since = ?,"
                " running_trigger_id = ?, running_owner = ?,"
                " running_heartbeat = ? WHERE schedule_id = ?"
                " AND running_trigger_id = ''",
                (now, trigger_id, instance.INSTANCE_ID, now, schedule_id))
            if cur.rowcount != 1:
                conn.rollback()
                return False
            conn.commit()
        finally:
            conn.close()
    for sid, creator, run_id in taken:
        _audit_failure(sid, creator, "abandoned", _TAKEOVER_REASON, run_id)
    return True

def _heartbeat_run(schedule_id: str, trigger_id: str, owner: str,
                   now: float | None = None) -> bool | None:
    return _heartbeat_run_at(schedule_id, trigger_id, owner, now)

def _heartbeat_run_at(schedule_id: str, trigger_id: str, owner: str,
                      now: float | None) -> bool | None:
    try:
        with _schema._SCHED_LOCK:
            conn = _schema._connect()
            try:
                _schema._ensure_schema(conn)
                ts = instance.clock(conn) if now is None else now
                cur = conn.execute(
                    "UPDATE workflow_schedules SET running_heartbeat = ?"
                    " WHERE schedule_id = ? AND running_trigger_id = ?"
                    " AND running_owner = ?",
                    (ts, schedule_id, trigger_id, owner))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()
    except Exception as e:
        logger.error("[scheduler] 运行租约续约失败（%s）", type(e).__name__)
        return None

def _release_run(schedule_id: str, trigger_id: str,
                 owner: str | None = None) -> None:
    """释放运行租约；仅当租约仍属本次触发时清空（防误清他轮）。"""
    try:
        with _schema._SCHED_LOCK:
            conn = _schema._connect()
            try:
                _schema._ensure_schema(conn)
                conn.execute(
                    "UPDATE workflow_schedules SET running_since = NULL,"
                    " running_trigger_id = '', running_owner = '',"
                    " running_heartbeat = NULL WHERE schedule_id = ?"
                    " AND running_trigger_id = ?"
                    + (" AND running_owner = ?" if owner else ""),
                    ((schedule_id, trigger_id, owner) if owner
                     else (schedule_id, trigger_id)))
                conn.commit()
            finally:
                conn.close()
    except Exception as e:
        logger.error("[scheduler] 运行租约释放失败（%s）", type(e).__name__)

def _audit_failure(schedule_id: str, creator: str, outcome: str,
                   reason: str = "", run_id: str = "") -> None:
    """P17.2：failed/abandoned 终态写审计「调度执行失败」（写失败不影响调度）。"""
    detail = outcome
    if run_id:
        detail += f" · run_id={run_id}"
    if reason:
        detail += f" · {reason}"
    try:
        audit.log(creator or "scheduler", "", "调度执行失败",
                  target=schedule_id, detail=detail)
    except Exception as e:
        logger.warning("[scheduler] 调度失败审计写入异常（%s）", type(e).__name__)
    try:
        from .. import scheduler_alerts
        scheduler_alerts.notify_failure(schedule_id, outcome=outcome,
                                        reason=reason, run_id=run_id,
                                        creator=creator)
    except Exception as e:
        logger.warning("[scheduler] 调度失败告警派发异常（%s）", type(e).__name__)

def _finish_attempt(schedule_id: str, trigger_id: str, outcome: str,
                    reason: str = "", run_id: str = "",
                    owner: str | None = None) -> None:
    """回写触发尝试终态（P2-3/P2-1）：completed/failed/cancelled/skipped/denied。

    只回写尚未终结（outcome 为空）的尝试，避免覆盖启动清扫的 abandoned；
    run_id 关联本次实际执行（P2-1：不用 trigger_id 推断实例）。
    P17.2：failed/abandoned 且确实回写成功时补写审计「调度执行失败」。
    """
    try:
        updated = False
        creator = ""
        with _schema._SCHED_LOCK:
            conn = _schema._connect()
            try:
                _schema._ensure_schema(conn)
                row = conn.execute(
                    "SELECT creator, run_id FROM workflow_trigger_attempts"
                    " WHERE schedule_id = ? AND trigger_id = ?",
                    (schedule_id, trigger_id)).fetchone()
                if row is not None:
                    creator = row["creator"] or ""
                    if not run_id:
                        run_id = row["run_id"] or ""
                sql = (
                    "UPDATE workflow_trigger_attempts SET outcome = ?,"
                    " reason = ?, finished_at = ?, run_id = ?"
                    " WHERE schedule_id = ? AND trigger_id = ?"
                    " AND outcome = ''")
                params = [outcome, reason, time.time(), run_id,
                          schedule_id, trigger_id]
                if owner:
                    sql += (
                        " AND owner_id = ?"
                        " AND EXISTS (SELECT 1 FROM workflow_schedules s"
                        " WHERE s.schedule_id = ?"
                        " AND s.running_trigger_id = ?"
                        " AND s.running_owner = ?)")
                    params.extend((owner, schedule_id, trigger_id, owner))
                cur = conn.execute(sql, tuple(params))
                updated = cur.rowcount > 0
                conn.commit()
            finally:
                conn.close()
        if updated and outcome in ("failed", "abandoned"):
            _audit_failure(schedule_id, creator, outcome, reason, run_id)
    except Exception as e:
        logger.error("[scheduler] 触发尝试终态回写失败（%s）", type(e).__name__)

def sweep_stale_running(now: float | None = None,
                        grace: float = _schema.STALE_RUNNING_GRACE) -> int:
    """兼容旧调用：按失联实例语义恢复孤儿运行。"""
    return recover_orphaned_runs(now=now, grace=grace)["instances"]

def recover_orphaned_runs(now: float | None = None, dead: set[str] | None = None,
                          grace: float = _schema.STALE_RUNNING_GRACE) -> dict[str, int]:
    """只恢复已停止/心跳过期实例拥有的运行，绝不全局清扫。

    legacy 空 owner 行只在超过 ``grace`` 后回收；活动实例的租约保持不动。
    """
    if now is None:
        now = instance.db_now()
    if dead is None:
        dead = instance.dead_ids(now) - {instance.INSTANCE_ID}
    dead = set(dead)
    result = {"instances": 0, "schedules": 0, "attempts": 0}
    if not dead and not _has_legacy_stale(now, grace):
        return result
    try:
        with orch._WF_LOCK:
            conn = orch._wf_connect()
            try:
                orch._wf_ensure_schema(conn)
                if dead:
                    placeholders = ",".join("?" for _ in dead)
                    cur = conn.execute(
                        "UPDATE workflow_instances SET status = 'failed',"
                        " error = '实例已失联', finished_at = ?"
                        " WHERE status = 'running'"
                        f" AND owner_id IN ({placeholders})",
                        (now, *sorted(dead)))
                    result["instances"] = cur.rowcount
                conn.commit()
            finally:
                conn.close()
    except Exception as e:
        logger.error("[scheduler] 失联实例恢复失败（%s）", type(e).__name__)
    abandoned: list[tuple[str, str, str, str]] = []
    try:
        with _schema._SCHED_LOCK:
            conn = _schema._connect()
            try:
                _schema._ensure_schema(conn)
                if dead:
                    dead_sorted = tuple(sorted(dead))
                    placeholders = ",".join("?" for _ in dead_sorted)
                    dead_reason = "实例失联，执行结果未知"
                    rows = conn.execute(
                        "SELECT attempt_id, schedule_id, trigger_id, creator,"
                        " run_id FROM workflow_trigger_attempts"
                        " WHERE result = 'triggered' AND outcome = ''"
                        f" AND owner_id IN ({placeholders})",
                        dead_sorted).fetchall()
                    cur = conn.execute(
                        "UPDATE workflow_schedules SET running_since = NULL,"
                        " running_trigger_id = '', running_owner = '',"
                        " running_heartbeat = NULL"
                        f" WHERE running_owner IN ({placeholders})",
                        dead_sorted)
                    result["schedules"] += cur.rowcount
                    for a in rows:
                        ucur = conn.execute(
                            "UPDATE workflow_trigger_attempts SET"
                            " outcome = 'abandoned', reason = ?,"
                            " finished_at = ?"
                            " WHERE attempt_id = ?"
                            " AND result = 'triggered' AND outcome = ''"
                            f" AND owner_id IN ({placeholders})",
                            (dead_reason, now, a["attempt_id"], *dead_sorted))
                        if ucur.rowcount > 0:
                            abandoned.append((a["schedule_id"],
                                              a["creator"] or "",
                                              a["run_id"] or "", dead_reason))
                            result["attempts"] += 1
                # legacy 三步次序（VR-03）：①批量清过期 legacy 租约 ②SELECT 候选 ③逐行按 attempt_id 重判 UPDATE
                cur = conn.execute(
                    "UPDATE workflow_schedules SET running_since = NULL,"
                    " running_trigger_id = '', running_owner = '',"
                    " running_heartbeat = NULL"
                    " WHERE running_trigger_id != ''"
                    " AND (running_owner = '' OR running_owner IS NULL)"
                    " AND running_since <= ?", (now - grace,))
                result["schedules"] += cur.rowcount
                legacy_where = (
                    "result = 'triggered' AND outcome = ''"
                    " AND (owner_id = '' OR owner_id IS NULL)"
                    " AND NOT EXISTS (SELECT 1 FROM workflow_schedules s"
                    "  WHERE s.schedule_id = workflow_trigger_attempts.schedule_id"
                    "  AND s.running_trigger_id = workflow_trigger_attempts.trigger_id"
                    "  AND s.running_trigger_id != '')"
                    " AND created_at <= ?")
                legacy_rows = conn.execute(
                    "SELECT attempt_id, schedule_id, trigger_id, creator, run_id"
                    " FROM workflow_trigger_attempts WHERE " + legacy_where,
                    (now - grace,)).fetchall()
                legacy_reason = "进程重启中断，执行结果未知"
                for a in legacy_rows:
                    ucur = conn.execute(
                        "UPDATE workflow_trigger_attempts SET"
                        " outcome = 'abandoned', reason = ?,"
                        " finished_at = ?"
                        " WHERE attempt_id = ? AND " + legacy_where,
                        (legacy_reason, now, a["attempt_id"], now - grace))
                    if ucur.rowcount > 0:
                        abandoned.append((a["schedule_id"],
                                          a["creator"] or "",
                                          a["run_id"] or "", legacy_reason))
                        result["attempts"] += 1
                conn.commit()
            finally:
                conn.close()
        for sid, creator, run_id, reason in abandoned:
            _audit_failure(sid, creator, "abandoned", reason, run_id)
    except Exception as e:
        logger.error("[scheduler] 孤儿调度恢复失败（%s）", type(e).__name__)
    return result

def _has_legacy_stale(now: float, grace: float) -> bool:
    try:
        conn = _schema._connect()
        try:
            _schema._ensure_schema(conn)
            row = conn.execute(
                "SELECT 1 FROM workflow_schedules WHERE running_trigger_id != ''"
                " AND (running_owner = '' OR running_owner IS NULL)"
                " AND running_since <= ? LIMIT 1", (now - grace,)).fetchone()
            if row is not None:
                return True
            row = conn.execute(
                "SELECT 1 FROM workflow_trigger_attempts a"
                " WHERE a.result = 'triggered' AND a.outcome = ''"
                " AND (a.owner_id = '' OR a.owner_id IS NULL)"
                " AND a.created_at <= ?"
                " AND NOT EXISTS (SELECT 1 FROM workflow_schedules s"
                "  WHERE s.schedule_id = a.schedule_id"
                "  AND s.running_trigger_id = a.trigger_id"
                "  AND s.running_trigger_id != '') LIMIT 1",
                (now - grace,)).fetchone()
            return row is not None
        finally:
            conn.close()
    except Exception:
        return False
