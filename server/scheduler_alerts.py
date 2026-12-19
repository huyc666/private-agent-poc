"""调度失败外发告警（v0.84 / PLAN 17.3，spec: docs/specs/17.3-scheduler-alerts.md）。

叶子模块：被 ``server/schedulers/claims.py::_audit_failure`` 在函数体内懒加载，
不反向 import 调度包（避免循环导入）。所有对外函数整体 try/except，只记异常
类型名，绝不外抛；HTTP 只在后台线程（``notify_failure``）发生。
"""
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

from . import config, db
from .schedulers import schema as _sched_schema

logger = logging.getLogger(__name__)

EVENT = "scheduler_failure"
ALERT_TABLE = "workflow_scheduler_alerts"
LEASE_SLACK_SECONDS = 5.0
MAX_INFLIGHT = 4

# 用 fullmatch 校验整串（`$` 会放过尾随换行等尾字符，见代码评审 P1-1）
_HEADER_NAME_RE = re.compile(r"[A-Za-z0-9-]+")
_FAILURE_OUTCOMES = ("failed", "abandoned")
_TERMINAL_OK = ("completed", "cancelled")

_INFLIGHT = threading.BoundedSemaphore(MAX_INFLIGHT)
_THREADS: set = set()
_THREADS_LOCK = threading.Lock()
_WARNED_KEYS: set = set()
_WARNED_LOCK = threading.Lock()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """R-04：不跟随 3xx，交给 HTTPError 统一按失败处理。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _warn_once(key: str, message: str) -> None:
    with _WARNED_LOCK:
        if key in _WARNED_KEYS:
            return
        _WARNED_KEYS.add(key)
    logger.warning("%s", message)


def _reset_warned() -> None:
    """测试夹具用（V-06）：清空「同一进程只告警一次」记忆。"""
    with _WARNED_LOCK:
        _WARNED_KEYS.clear()


def lease_seconds() -> float:
    return float(config.SCHEDULER_ALERT_TIMEOUT) + LEASE_SLACK_SECONDS


def _valid_url(url: str) -> bool:
    if not isinstance(url, str) or not url:
        return False
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in url):
        return False
    try:
        parsed = urlsplit(url)
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if not parsed.hostname:
        return False
    return True


def _extra_headers() -> dict[str, str]:
    raw = config.SCHEDULER_ALERT_HEADERS or ""
    if not raw.strip():
        return {}
    try:
        obj = json.loads(raw)
    except Exception:
        _warn_once("headers", "[scheduler] 调度告警附加头不是合法 JSON，已忽略")
        return {}
    if not isinstance(obj, dict):
        _warn_once("headers", "[scheduler] 调度告警附加头不是 JSON 对象，已忽略")
        return {}
    for key, value in obj.items():
        if not isinstance(key, str) or not _HEADER_NAME_RE.fullmatch(key):
            _warn_once("headers-value",
                       "[scheduler] 调度告警附加头含非法键名或值，已整体忽略")
            return {}
        if not isinstance(value, str) or any(c in value for c in "\r\n\x00"):
            _warn_once("headers-value",
                       "[scheduler] 调度告警附加头含非法键名或值，已整体忽略")
            return {}
    return dict(obj)


def _reason_code(reason: str, outcome: str) -> str:
    if outcome == "abandoned":
        return "abandoned"
    if reason.startswith("执行异常（"):
        return "exception"
    if reason.startswith("执行失败（实例状态："):
        return "instance_status"
    return "other"


def _ensure_table(conn: sqlite3.Connection) -> None:
    """纯 DDL，自身不取锁（由调用方串行化）；PG 走 db.PG_DDL。"""
    if db.is_postgres(conn):
        return
    conn.execute(
        "CREATE TABLE IF NOT EXISTS workflow_scheduler_alerts ("
        " schedule_id TEXT PRIMARY KEY,"
        " last_alert_at REAL NOT NULL DEFAULT 0,"
        " last_streak INTEGER NOT NULL DEFAULT 0,"
        " last_outcome TEXT NOT NULL DEFAULT '',"
        " last_run_id TEXT NOT NULL DEFAULT '',"
        " claim_token TEXT NOT NULL DEFAULT '',"
        " claim_until REAL NOT NULL DEFAULT 0)")


def _streak(conn: sqlite3.Connection, schedule_id: str,
            input_run_id: str = "") -> tuple[int, str, str]:
    """单结果集（VR-02）：返回 (streak, owner_id, run_id)，口径同 admin_list_schedules。"""
    rows = conn.execute(
        "SELECT result, outcome, owner_id, run_id FROM workflow_trigger_attempts"
        " WHERE schedule_id = ? ORDER BY created_at DESC, attempt_id DESC",
        (schedule_id,)).fetchall()
    streak = 0
    base_owner = ""
    base_run = ""
    seen_base = False
    for row in rows:
        if row["result"] != "triggered":
            continue
        outcome = row["outcome"] or ""
        if not outcome:
            continue
        if outcome in _FAILURE_OUTCOMES:
            streak += 1
            if not seen_base:
                seen_base = True
                base_owner = row["owner_id"] or ""
                base_run = row["run_id"] or ""
        elif outcome in _TERMINAL_OK:
            break
    if not seen_base:
        return (0, "", input_run_id)
    if input_run_id and base_run != input_run_id:
        matched_owner = ""
        for row in rows:
            if (row["run_id"] or "") == input_run_id:
                matched_owner = row["owner_id"] or ""
                break
        return (streak, matched_owner, input_run_id)
    return (streak, base_owner, base_run)


def capture(schedule_id: str, *, outcome: str, reason: str = "",
            run_id: str = "", creator: str = "") -> dict | None:
    """调用方线程内的短 DB 读：固化不可变快照（streak/owner_id/run_id 单结果集一致）。"""
    try:
        if outcome not in _FAILURE_OUTCOMES:
            return None
        with _sched_schema._SCHED_LOCK:
            conn = _sched_schema._connect()
            try:
                _sched_schema._ensure_schema(conn)
                _ensure_table(conn)
                streak, owner_id, rid = _streak(conn, schedule_id, run_id or "")
                row = conn.execute(
                    "SELECT definition_name FROM workflow_schedules"
                    " WHERE schedule_id = ?", (schedule_id,)).fetchone()
                definition_name = (row["definition_name"] or "") if row else ""
                conn.commit()
            finally:
                conn.close()
        return {
            "schedule_id": schedule_id,
            "definition_name": definition_name,
            "creator": creator or "",
            "owner_id": owner_id,
            "outcome": outcome,
            "reason_code": _reason_code(reason or "", outcome),
            "run_id": rid,
            "streak": streak,
            "threshold": int(config.SCHEDULER_ALERT_THRESHOLD),
            "window_seconds": int(config.SCHEDULER_ALERT_WINDOW_SECONDS),
            "ts": time.time(),
        }
    except Exception as e:
        logger.warning("[scheduler] 调度告警快照失败（%s）", type(e).__name__)
        return None


def build_payload(snapshot: dict) -> dict:
    text = (f"调度 {snapshot['schedule_id']}（{snapshot['definition_name']}）"
            f"连续失败 {snapshot['streak']} 次：{snapshot['outcome']}"
            f" · run_id={snapshot['run_id']}")
    return {
        "event": EVENT,
        "schedule_id": snapshot["schedule_id"],
        "definition_name": snapshot["definition_name"],
        "creator": snapshot["creator"],
        "owner_id": snapshot["owner_id"],
        "outcome": snapshot["outcome"],
        "reason_code": snapshot["reason_code"],
        "run_id": snapshot["run_id"],
        "consecutive_failures": snapshot["streak"],
        "threshold": snapshot["threshold"],
        "window_seconds": snapshot["window_seconds"],
        "ts": snapshot["ts"],
        "text": text,
    }


def _claim(schedule_id: str, token: str, *, now: float, lease: float,
           window_seconds: int) -> bool:
    try:
        with _sched_schema._SCHED_LOCK:
            conn = _sched_schema._connect()
            try:
                _sched_schema._ensure_schema(conn)
                _ensure_table(conn)
                cur = conn.execute(
                    "INSERT INTO workflow_scheduler_alerts"
                    " (schedule_id, claim_token, claim_until)"
                    " VALUES (?, ?, ?)"
                    " ON CONFLICT(schedule_id) DO UPDATE SET"
                    " claim_token = excluded.claim_token,"
                    " claim_until = excluded.claim_until"
                    " WHERE workflow_scheduler_alerts.claim_until <= ?"
                    " AND (? = 0"
                    " OR workflow_scheduler_alerts.last_alert_at = 0"
                    " OR workflow_scheduler_alerts.last_alert_at <= ?)",
                    (schedule_id, token, now + lease, now, window_seconds,
                     now - window_seconds))
                ok = cur.rowcount == 1
                conn.commit()
                return ok
            finally:
                conn.close()
    except Exception as e:
        logger.warning("[scheduler] 调度告警占位失败（%s）", type(e).__name__)
        return False


def _commit_success(schedule_id: str, token: str, *, now: float,
                    streak: int, outcome: str, run_id: str) -> bool:
    try:
        with _sched_schema._SCHED_LOCK:
            conn = _sched_schema._connect()
            try:
                _sched_schema._ensure_schema(conn)
                _ensure_table(conn)
                cur = conn.execute(
                    "UPDATE workflow_scheduler_alerts"
                    " SET last_alert_at = ?, last_streak = ?,"
                    " last_outcome = ?, last_run_id = ?,"
                    " claim_token = '', claim_until = 0"
                    " WHERE schedule_id = ? AND claim_token = ?",
                    (now, streak, outcome, run_id, schedule_id, token))
                ok = cur.rowcount == 1
                conn.commit()
            finally:
                conn.close()
        if not ok:
            logger.warning("[scheduler] 调度告警成功提交占位失效（%s）",
                           schedule_id)
        return ok
    except Exception as e:
        logger.warning("[scheduler] 调度告警成功提交异常（%s）",
                       type(e).__name__)
        return False


def _release(schedule_id: str, token: str) -> bool:
    try:
        with _sched_schema._SCHED_LOCK:
            conn = _sched_schema._connect()
            try:
                _sched_schema._ensure_schema(conn)
                _ensure_table(conn)
                cur = conn.execute(
                    "UPDATE workflow_scheduler_alerts"
                    " SET claim_token = '', claim_until = 0"
                    " WHERE schedule_id = ? AND claim_token = ?",
                    (schedule_id, token))
                ok = cur.rowcount == 1
                conn.commit()
                return ok
            finally:
                conn.close()
    except Exception as e:
        logger.warning("[scheduler] 调度告警占位释放异常（%s）",
                       type(e).__name__)
        return False


def _post(url: str, body: bytes, timeout: float,
          headers: dict[str, str]) -> tuple[bool, str]:
    # 大小写不敏感地丢弃附加头中的 Content-Type，强制值不被覆盖（代码评审 P2-5）
    hdrs = {str(k): str(v) for k, v in (headers or {}).items()
            if str(k).lower() != "content-type"}
    hdrs["Content-Type"] = "application/json"
    try:
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers=hdrs)
        with _OPENER.open(req, timeout=timeout) as resp:
            code = getattr(resp, "status", None) or resp.getcode()
        if 200 <= int(code) < 300:
            return (True, f"status={code}")
        return (False, f"status={code}")
    except urllib.error.HTTPError as e:
        try:
            return (False, f"status={e.code}")
        finally:
            e.close()
    except Exception as e:
        return (False, type(e).__name__)


def deliver(snapshot: dict) -> bool:
    """占位 → _post（锁外）→ 成功提交 / 失败释放。"""
    try:
        sid = snapshot["schedule_id"]
        token = secrets.token_hex(8)
        lease = lease_seconds()
        window = int(snapshot.get("window_seconds", 0))
        if not _claim(sid, token, now=time.time(), lease=lease,
                      window_seconds=window):
            return False
        body = json.dumps(build_payload(snapshot),
                          ensure_ascii=False).encode("utf-8")
        timeout = float(config.SCHEDULER_ALERT_TIMEOUT)
        try:
            ok, detail = _post(config.SCHEDULER_ALERT_WEBHOOK, body, timeout,
                               _extra_headers())
        except Exception as e:
            ok, detail = False, type(e).__name__
        if ok:
            committed = _commit_success(
                sid, token, now=time.time(), streak=int(snapshot["streak"]),
                outcome=snapshot["outcome"], run_id=snapshot["run_id"])
            return bool(committed)
        _release(sid, token)
        logger.warning("[scheduler] 调度告警发送失败（%s，%s）", sid, detail)
        return False
    except Exception as e:
        logger.warning("[scheduler] 调度告警发送异常（%s）", type(e).__name__)
        return False


def _precheck() -> str:
    """配置/URL 检查：返回 webhook URL；关闭或非法返回空串。"""
    url = (config.SCHEDULER_ALERT_WEBHOOK or "").strip()
    if not url:
        return ""
    if not _valid_url(url):
        _warn_once("url", "[scheduler] 调度告警 webhook url 非法（需 http/https 且主机有效），已禁用告警")
        return ""
    return url


def on_failure(schedule_id: str, *, outcome: str = "", reason: str = "",
               run_id: str = "", creator: str = "") -> bool:
    """同步版（不建线程）：配置/URL → capture → 阈值 → deliver。"""
    try:
        if not _precheck():
            return False
        snap = capture(schedule_id, outcome=outcome, reason=reason,
                       run_id=run_id, creator=creator)
        if snap is None:
            return False
        if snap["streak"] < int(config.SCHEDULER_ALERT_THRESHOLD):
            return False
        return deliver(snap)
    except Exception as e:
        logger.warning("[scheduler] 调度告警处理异常（%s）", type(e).__name__)
        return False


def _run_delivery(snapshot: dict) -> None:
    try:
        deliver(snapshot)
    except Exception as e:
        logger.warning("[scheduler] 调度告警发送异常（%s）", type(e).__name__)
    finally:
        _INFLIGHT.release()
        with _THREADS_LOCK:
            _THREADS.discard(threading.current_thread())


def notify_failure(schedule_id: str, *, outcome: str = "", reason: str = "",
                   run_id: str = "", creator: str = "") -> bool:
    """异步派发（返回是否已派发，不代表已送达）；调用方线程只做一次短 DB 读。"""
    try:
        if not _precheck():
            return False
        snap = capture(schedule_id, outcome=outcome, reason=reason,
                       run_id=run_id, creator=creator)
        if snap is None:
            return False
        if snap["streak"] < int(config.SCHEDULER_ALERT_THRESHOLD):
            return False
        if not _INFLIGHT.acquire(blocking=False):
            logger.warning("[scheduler] 调度告警并发已满，跳过本次派发（%s）",
                           schedule_id)
            return False
        started = False
        try:
            with _THREADS_LOCK:
                thread = threading.Thread(target=_run_delivery, args=(snap,),
                                          name="sched-alert", daemon=True)
                _THREADS.add(thread)
                try:
                    thread.start()
                except Exception:
                    _THREADS.discard(thread)
                    raise
            started = True
            return True
        except Exception as e:
            logger.warning("[scheduler] 调度告警线程启动失败（%s）",
                           type(e).__name__)
            return False
        finally:
            if not started:
                _INFLIGHT.release()
    except Exception as e:
        logger.warning("[scheduler] 调度告警派发异常（%s）", type(e).__name__)
        return False


def wait_idle(timeout: float = 5.0) -> bool:
    """锁内拷贝线程集合、锁外 join；全部结束返回 True，超时 False。"""
    deadline = time.monotonic() + timeout
    with _THREADS_LOCK:
        threads = list(_THREADS)
    for thread in threads:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        thread.join(remaining)
        if thread.is_alive():
            return False
    return True
