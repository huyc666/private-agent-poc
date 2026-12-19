"""schedulers.store: 从 server/schedulers.py 等价拆出。"""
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

def _context_identity() -> usage.Identity:
    return orch._identity_from_context()

def create_schedule(definition_name: str, interval_seconds: int = 0,
                    params: dict | None = None, event_scope: str = "",
                    name_filter: str = "", now: float | None = None) -> dict:
    """登记调度：interval 定时和/或文件上传事件（精确 scope 绑定）。

    Q3：仅 approver/admin 可登记（开放模式放行）。登记要求定义含
    task_template（自动触发无对话任务）。
    """
    if now is None:
        now = time.time()
    identity = _context_identity()
    if auth.enabled() and identity.role not in ("approver", "admin"):
        audit.log(identity.username or "", identity.role, "调度拒绝",
                  target=definition_name, detail="仅 approver/admin 可登记调度")
        return {"status": "error", "error": "仅 approver/admin 可登记调度"}

    # interval 契约：整数、非负、下限 60
    if isinstance(interval_seconds, bool) or not isinstance(interval_seconds, int):
        return {"status": "error", "error": "interval_seconds 必须为整数"}
    if interval_seconds < 0:
        return {"status": "error", "error": "interval_seconds 必须为非负整数"}
    if interval_seconds and interval_seconds < _schema.MIN_INTERVAL_SECONDS:
        return {"status": "error",
                "error": f"interval_seconds 不得低于 {_schema.MIN_INTERVAL_SECONDS} 秒"}
    if not interval_seconds and not event_scope:
        return {"status": "error",
                "error": "需要有效 interval_seconds 或事件绑定（event_scope）"}
    scope_clean = ""
    if event_scope:
        # 精确绑定：登记必须传规范 scope 串（清洗后与输入不一致即拒绝，
        # 防止「../etc」类输入被静默归一成他人域）
        scope_clean = config.scope_segment(event_scope)
        if not event_scope.strip() or scope_clean != event_scope.strip():
            return {"status": "error", "error": "event_scope 不合法"}

    resolved = orch.resolve_definition(definition_name, identity)
    if resolved["status"] != "ok":
        return {"status": "error",
                "error": f"编排定义「{definition_name}」不存在或无权限"}
    loaded = orch.load_definition(resolved["path"])
    if loaded["status"] != "ok":
        return {"status": "error", "error": f"定义校验失败：{loaded['error']}"}
    definition = loaded["definition"]
    template = definition.get("task_template")
    if not (isinstance(template, str) and template.strip()):
        return {"status": "error",
                "error": "定义缺少 task_template，无法登记自动触发"}
    values, perr = orch._resolve_trigger_params(definition, params)
    if perr:
        return {"status": "error", "error": perr}

    schedule_id = "wfs-" + secrets.token_hex(6)
    next_run = now + interval_seconds if interval_seconds else None
    # 存登记时的原始参数（默认值在 claim 时按当前定义重解析：改参致登记
    # 失效的语义由 claim 留痕承接）
    try:
        with _schema._SCHED_LOCK:
            conn = _schema._connect()
            try:
                _schema._ensure_schema(conn)
                conn.execute(
                    "INSERT INTO workflow_schedules (schedule_id,"
                    " definition_name, params_json, interval_seconds,"
                    " event_scope, name_filter, status, creator,"
                    " creator_role, creator_department, next_run, created_at)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (schedule_id, definition_name,
                     json.dumps(dict(params or {}), ensure_ascii=False,
                                default=str),
                     interval_seconds, scope_clean, name_filter, "active",
                     identity.username or "anonymous",
                     identity.role or "", identity.department or "",
                     next_run, now))
                conn.commit()
            finally:
                conn.close()
    except Exception as e:
        logger.error("[scheduler] 调度登记写库失败（%s）", type(e).__name__)
        return {"status": "error", "error": "调度登记失败，请稍后重试"}
    audit.log(identity.username or "anonymous", identity.role or "",
              "登记调度", target=schedule_id, detail=definition_name)
    return {"status": "ok", "schedule_id": schedule_id, "next_run": next_run,
            "next_run_text": _fmt_ts(next_run) if next_run else "",
            "event_scope": scope_clean, "name_filter": name_filter}

def delete_schedule(schedule_id: str) -> dict:
    """删除调度：只停未来触发，在途实例自然结束（契约见 spec AC1）。"""
    identity = _context_identity()
    try:
        with _schema._SCHED_LOCK:
            conn = _schema._connect()
            try:
                _schema._ensure_schema(conn)
                row = conn.execute(
                    "SELECT * FROM workflow_schedules WHERE schedule_id = ?",
                    (schedule_id,)).fetchone()
                if row is None:
                    return {"status": "error", "error": "调度不存在"}
                if auth.enabled() and identity.role != "admin" \
                        and identity.username != row["creator"]:
                    audit.log(identity.username or "", identity.role,
                              "调度拒绝", target=schedule_id,
                              detail="仅创建者本人或 admin 可删除调度")
                    return {"status": "error",
                            "error": "仅创建者本人或 admin 可删除调度"}
                conn.execute(
                    "UPDATE workflow_schedules SET status = 'deleted'"
                    " WHERE schedule_id = ?", (schedule_id,))
                conn.commit()
            finally:
                conn.close()
    except Exception as e:
        logger.error("[scheduler] 调度删除写库失败（%s）", type(e).__name__)
        return {"status": "error", "error": "调度删除失败，请稍后重试"}
    audit.log(identity.username or "anonymous", identity.role or "",
              "删除调度", target=schedule_id, detail=row["definition_name"])
    return {"status": "ok"}

def _visible_schedules(identity: usage.Identity) -> list[dict]:
    try:
        with _schema._SCHED_LOCK:
            conn = _schema._connect()
            try:
                _schema._ensure_schema(conn)
                rows = conn.execute(
                    "SELECT * FROM workflow_schedules"
                    " ORDER BY created_at").fetchall()
            finally:
                conn.close()
    except Exception as e:
        logger.error("[scheduler] 调度查询失败（%s）", type(e).__name__)
        return []
    out = []
    for r in rows:
        # 可见性同 4.1 口径：user 仅本人；approver/admin 全部
        if auth.enabled() and identity.role == "user" \
                and r["creator"] != identity.username:
            continue
        out.append(dict(r))
    return out

def _fmt_ts(ts) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError):
        return str(ts or "")

def _fmt_duration(created_at, finished_at) -> str:
    try:
        created = float(created_at)
        finished = float(finished_at)
    except (TypeError, ValueError):
        return ""
    if not finished or finished < created:
        return ""
    delta = finished - created
    if delta < 1:
        return f"{int(delta * 1000)}ms"
    return f"{delta:.1f}s"

def _params_summary(params_json: str) -> str:
    try:
        data = json.loads(params_json)
    except (ValueError, TypeError):
        return ""
    if not isinstance(data, dict):
        return ""
    return ";".join(f"{k}={data[k]}" for k in sorted(data))[:200]

def list_schedules() -> str:
    """列举当前身份可见的调度登记（触发方式、参数摘要、创建者、状态）。"""
    identity = _context_identity()
    rows = _visible_schedules(identity)
    if not rows:
        return "当前没有调度登记（可用 create_schedule 工具登记）。"
    lines = []
    for r in rows:
        kind = ""
        if r["interval_seconds"]:
            kind = (f"周期 {r['interval_seconds']}s，"
                    f"下次触发 {_fmt_ts(r['next_run'])}")
        if r["event_scope"]:
            extra = f"（过滤：{r['name_filter']}）" if r["name_filter"] else ""
            kind = f"{kind}；" if kind else ""
            kind += f"事件：文件上传至 {r['event_scope']}{extra}"
        lines.append(f"- {r['schedule_id']} {r['definition_name']}（{kind}）"
                     f" 参数：{_params_summary(r['params_json'])}"
                     f" 创建者：{r['creator']} 状态：{r['status']}")
    return "\n".join(lines)

def list_trigger_attempts(schedule_id: str = "", limit: int = 20) -> str:
    """查询触发历史：每次尝试（triggered/skipped/denied）+ 原因 + 时间。

    跳过/失效原因不只存在日志，可经工具查询（spec AC4）。
    """
    identity = _context_identity()
    try:
        limit = max(1, min(int(limit), 100))
    except (TypeError, ValueError):
        limit = 20
    try:
        with _schema._SCHED_LOCK:
            conn = _schema._connect()
            try:
                _schema._ensure_schema(conn)
                sql = ("SELECT * FROM workflow_trigger_attempts"
                       " WHERE schedule_id LIKE ?")
                args: list = [f"%{schedule_id}" if schedule_id else "%"]
                if auth.enabled() and identity.role == "user":
                    sql += " AND creator = ?"
                    args.append(identity.username or "")
                sql += " ORDER BY created_at DESC LIMIT ?"
                args.append(limit)
                rows = conn.execute(sql, args).fetchall()
            finally:
                conn.close()
    except Exception as e:
        logger.error("[scheduler] 触发历史查询失败（%s）", type(e).__name__)
        return "触发历史查询失败，请稍后重试"
    if not rows:
        return "暂无触发历史。"
    lines = []
    for r in rows:
        line = (f"- {r['attempt_id']} [{r['result']}] {r['definition_name']}"
                f" 调度：{r['schedule_id']}"
                f" {_fmt_ts(r['created_at'])}")
        if r["outcome"]:
            line += f" 终态：{r['outcome']}"
            duration = _fmt_duration(r["created_at"], r["finished_at"])
            if duration:
                line += f" 耗时：{duration}"
        if r["run_id"]:
            line += f" run_id：{r['run_id']}"
        if r["reason"]:
            line += f" 原因：{r['reason']}"
        lines.append(line)
    return "\n".join(lines)
