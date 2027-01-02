"""会话上下文压缩摘要持久化（v0.59.0）。

摘要原先是进程内 ``agent._compact_cache``，多节点部署时仅对生成它的节点
可见；请求漂移到另一节点后，旧历史会退化为纯窗口裁剪。本模块把摘要写入
STATE_DB，使同一会话在任意节点都能恢复同一份模型视野。

一致性口径：
- 摘要带 ``generation``，只允许当前会话代际写入（删除后旧代际 fail-closed）；
- 读取时过滤 tombstone 与版本不匹配行；
- 摘要可重建，DB 故障时调用方回退进程内缓存/纯窗口模式，不阻断对话。
"""
from __future__ import annotations

import threading
import time

from . import db, sessions
from .repositories import context_summaries as _repo

SUMMARY_VERSION = 1

_lock = threading.Lock()


def _ensure_schema(conn) -> None:
    sessions._ensure_schema(conn)
    db.ensure_sqlite_table(conn, "context_summaries")


def get(session_id: str) -> dict | None:
    """读取活跃会话的当前版本摘要；无记录/已删除/版本过期返回 None。"""
    with _lock:
        with db.read("state") as conn:
            _ensure_schema(conn)
            return _repo.get_summary(conn, session_id, SUMMARY_VERSION)


def save(session_id: str, summary: str, count: int,
         generation: int = 0) -> bool:
    """当前代际写入摘要；会话已删除或代际不符时 fail-closed 返回 False。"""
    text = (summary or "").strip()
    if not text:
        return False
    gen = int(generation or 0)
    cut = max(0, int(count))
    with _lock:
        with db.transaction("state", immediate=True) as conn:
            _ensure_schema(conn)
            meta = _repo.lock_session_generation(conn, session_id)
            if meta is None:
                if gen != 0:
                    return False
            elif meta[1] is not None or int(meta[0]) != gen:
                return False
            _repo.upsert_summary(
                conn, session_id=session_id, summary=text, count=cut,
                generation=gen, version=SUMMARY_VERSION, updated=time.time())
            return True


def delete(session_id: str) -> int:
    """物理删除会话摘要，返回删除行数。"""
    with _lock:
        with db.transaction("state") as conn:
            _ensure_schema(conn)
            return _repo.delete_summary(conn, session_id)
