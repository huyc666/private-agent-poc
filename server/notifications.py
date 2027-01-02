"""PLAN 8.4：admin 跨会话操作通知（spec：docs/specs/8.4-admin-session-notification.md）。

- 通知存储：session_notifications 表（SQLite/Postgres 双后端统一适配）
- 通知创建：admin 查看/介入他人会话时触发
- 通知查询：归属用户查询未读通知（按时间倒序）
- 通知已读：用户标记已读（不可删除，仅标记）
"""
import logging
import threading
import time

from . import audit, config, db
from .repositories import notifications as _repo

logger = logging.getLogger(__name__)

# schema 初始化（每进程、每个库路径只跑一次）
_schema_lock = threading.Lock()
_schema_ready_path: str | None = None


def init() -> None:
    """启动时建表（幂等）。"""
    global _schema_ready_path
    path = config.STATE_DB
    if _schema_ready_path == path:
        return
    with _schema_lock:
        if _schema_ready_path == path:
            return
        with db.transaction("state") as conn:
            db.ensure_sqlite_table(conn, "session_notifications")
        _schema_ready_path = path


def create(session_id: str, owner_id: str, admin_id: str, action: str) -> int:
    """创建通知。返回通知 ID。"""
    init()
    now = time.time()
    with db.transaction("state") as conn:
        return _repo.insert(
            conn, session_id=session_id, owner_id=owner_id,
            admin_id=admin_id, action=action, created_at=now)


def create_workflow_task(session_id: str, task_id: str, owner_id: str,
                         step_description: str, workflow_name: str) -> int:
    """创建流程任务通知。返回通知 ID。
    流程任务通知类型：workflow_task（区别于 admin_session_view）。"""
    action = f"workflow_task:{task_id}:{step_description}:{workflow_name}"
    return create(session_id, owner_id, "system", action)


def create_workflow_result(session_id: str, owner_id: str, workflow_name: str,
                           status: str, summary: str = "") -> int:
    """创建流程结束通知。status: completed / rejected / failed / aborted。"""
    action = f"workflow_result:{status}:{workflow_name}:{(summary or '')[:200]}"
    return create(session_id, owner_id, "system", action)


def mark_task_read(task_id: str, owner_id: str) -> int:
    """把某任务相关通知标记已读（用户完成任务后清理待办提醒）。返回条数。"""
    init()
    now = time.time()
    like = f"workflow_task:{task_id}:%"
    with db.transaction("state") as conn:
        return _repo.mark_task_read(
            conn, like=like, owner_id=owner_id, now=now)


def list_unread(session_id: str, owner_id: str) -> list[dict]:
    """查询会话的未读通知（按时间倒序）。"""
    init()
    with db.read("state") as conn:
        return _repo.list_unread(
            conn, session_id=session_id, owner_id=owner_id)


def mark_read(notification_id: int, owner_id: str) -> bool:
    """标记通知已读（仅归属用户可标记）。返回是否成功。"""
    init()
    now = time.time()
    with db.transaction("state") as conn:
        return _repo.mark_read(
            conn, notification_id=notification_id, owner_id=owner_id,
            now=now)
