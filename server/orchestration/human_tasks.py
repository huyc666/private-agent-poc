"""orchestration.human_tasks: 从 server/orchestration.py 等价拆出。"""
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

_HUMAN_TASKS: dict[str, dict] = {}

_HUMAN_TASKS_LOCK = threading.Lock()

_APPLICANT_DEPARTMENT_TOKENS = ("申请人所在部门", "申请人部门", "所在部门")

def resolve_user_mapping(mapping: list, applicant_department: str = "") -> list[dict]:
    """按用户映射配置解析目标用户列表。
    部门+角色优先，可部门+用户名。department 为空（或缺省）表示不限部门，
    即该角色/用户名在所有部门下的用户都命中。
    department 写「申请人所在部门」时取发起人部门（制度文档常见表述）。
    返回 [{"username": ..., "role": ..., "department": ...}]。"""
    from .. import auth
    users = []
    for item in mapping:
        department = item.get("department", "")
        if department in _APPLICANT_DEPARTMENT_TOKENS:
            department = applicant_department
        if "role" in item:
            role = item["role"]
            # 按角色+部门查询用户
            all_users = auth.list_users()
            candidates = [
                u for u in all_users
                if u["role"] == role
                and (not department or u.get("department", "") == department)
            ]
            users.extend(candidates)
        elif "username" in item:
            username = item["username"]
            # 按用户名查询（可带部门校验）
            all_users = auth.list_users()
            for user in all_users:
                if user["username"] != username:
                    continue
                if department and user.get("department", "") != department:
                    continue
                users.append(user)
                break
    # 去重（同一用户可能被多个映射规则命中）
    seen = set()
    unique = []
    for u in users:
        if u["username"] not in seen:
            seen.add(u["username"])
            unique.append(u)
    return unique

def create_human_task(step_id: str, role_id: str, users: list[dict],
                      inputs: dict, session_id: str,
                      step_description: str = "",
                      workflow_name: str = "",
                      request: str = "",
                      params: dict | None = None,
                      prior_steps: list[dict] | None = None,
                      attachments: list[dict] | None = None,
                      instance_id: str = "") -> str:
    """创建人工任务，返回 task_id。
    任务状态机：pending → completed / cancelled。

    request/params/prior_steps/attachments 是处理人审核时可见的「申请单到
    当前进度」：本次申请正文、发起参数、当前步骤之前已经产生的步骤产出，
    以及申请人上传/生成的申请材料。只保留展示所需的摘要，避免把完整内部
    上下文塞进待办接口。
    """
    import secrets
    task_id = f"tsk-{secrets.token_hex(6)}"
    with _HUMAN_TASKS_LOCK:
        _HUMAN_TASKS[task_id] = {
            "step_id": step_id,
            "role_id": role_id,
            "users": users,
            "inputs": inputs,
            "session_id": session_id,
            "step_description": step_description or step_id,
            "workflow_name": workflow_name,
            "request": _attachments._clip_display(request, 6000),
            "params": _attachments._clip_params(params),
            "prior_steps": _attachments._clip_prior_steps(prior_steps),
            "attachments": _attachments._clip_attachments(attachments),
            "instance_id": instance_id or "",
            "status": "pending",
            "created_at": time.time(),
            "completed_at": None,
            "result": None,
            "decision": "",
        }
    return task_id

def get_human_task(task_id: str) -> dict | None:
    """获取人工任务（按 task_id）。"""
    with _HUMAN_TASKS_LOCK:
        return _HUMAN_TASKS.get(task_id)

def complete_human_task(task_id: str, result: str,
                        decision: str = "approve",
                        completed_by: str = "") -> bool:
    """完成人工任务（用户在对话中提交结果）。
    返回是否成功（任务不存在或已完成返回 False）。"""
    with _HUMAN_TASKS_LOCK:
        task = _HUMAN_TASKS.get(task_id)
        if task is None or task["status"] != "pending":
            return False
        task["status"] = "completed"
        task["completed_at"] = time.time()
        task["result"] = result
        task["decision"] = decision
        task["completed_by"] = completed_by
        return True

def cancel_human_task(task_id: str) -> bool:
    """取消人工任务（流程中止/超时）。"""
    with _HUMAN_TASKS_LOCK:
        task = _HUMAN_TASKS.get(task_id)
        if task is None or task["status"] != "pending":
            return False
        task["status"] = "cancelled"
        task["completed_at"] = time.time()
        return True

async def wait_human_task(task_id: str, timeout: float = 3600.0) -> str:
    """等待人工任务完成（阻塞轮询，超时抛 _Abort）。
    轮询间隔 1 秒，超时默认 1 小时（可配置）。"""
    import asyncio
    elapsed = 0.0
    interval = 1.0
    while elapsed < timeout:
        task = get_human_task(task_id)
        if task is None:
            raise _constants._Abort(f"人工任务「{task_id}」不存在")
        if task["status"] == "completed":
            return task["result"]
        if task["status"] == "cancelled":
            raise _constants._Abort(f"人工任务「{task_id}」已取消")
        await asyncio.sleep(interval)
        elapsed += interval
    raise _constants._Abort(f"人工任务「{task_id}」等待超时（{timeout} 秒）")

def _workflow_participants(participants: set[str], session_id: str) -> list[str]:
    """流程相关人：实际完成人工步骤的用户 + 发起会话的归属用户。"""
    names = {n for n in participants if n and n != "anonymous"}
    if session_id:
        try:
            from .. import sessions as _sessions
            meta = _sessions.get_meta(session_id)
            if meta and meta.get("owner_id"):
                names.add(meta["owner_id"])
        except Exception:
            logger.debug("[orchestration] 流程发起人解析失败，忽略")
    return sorted(names)

def _notify_workflow_done(participants: set[str], session_id: str,
                          workflow_name: str, status: str,
                          summary: str = "") -> None:
    """流程结束通知各方（旁路失败不影响执行结果）。"""
    try:
        from .. import notifications
        for username in _workflow_participants(participants, session_id):
            notifications.create_workflow_result(
                session_id=session_id, owner_id=username,
                workflow_name=workflow_name, status=status,
                summary=summary)
    except Exception:
        logger.warning("[orchestration] 流程结束通知发送失败，结果不受影响")
