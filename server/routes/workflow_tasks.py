"""人工任务端点：查询 / 完成 / 取消（流程节点人工操作）。

- 任务创建：流程执行到人工节点时自动创建（orchestration.py）
- 任务查询：用户查询待办任务列表
- 任务完成：用户在对话中提交操作结果（结构化输入）
- 任务取消：流程中止 / 超时自动取消
"""
import logging

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from server import auth, orchestration as orch, sessions

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/workflow-tasks", tags=["workflow-tasks"])


def _user_guard(request: Request) -> JSONResponse | None:
    """人工任务端点统一守卫：开放模式无用户体系，任务无法映射到人。"""
    if not auth.enabled():
        return JSONResponse(
            {"error": "开放模式无用户体系，人工任务不可用"}, status_code=400)
    if request.state.user is None:
        return JSONResponse({"error": "unauthorized"}, status_code=401)
    return None


@router.get("/pending")
async def list_pending_tasks(request: Request):
    """查询当前用户的待办人工任务列表。
    返回 [{task_id, instance_id, step_id, role_id, step_description,
    workflow_name, created_at, assigned, request, params, prior_steps,
    attachments}]。
    request/params/prior_steps/attachments 用于在处理人的对话里直接展示
    「申请单到当前进度」。"""
    if err := _user_guard(request):
        return err
    user = request.state.user
    username = user["username"]
    is_admin = (user.get("role") or "") == "admin"
    tasks = []
    with orch._HUMAN_TASKS_LOCK:
        for task_id, task in orch._HUMAN_TASKS.items():
            if task["status"] != "pending":
                continue
            assigned = any(u["username"] == username for u in task["users"])
            # admin 可看到全部待办（管理视角），assigned 区分是否本人任务
            if not (assigned or is_admin):
                continue
            tasks.append({
                "task_id": task_id,
                "instance_id": task.get("instance_id", ""),
                "step_id": task["step_id"],
                "role_id": task["role_id"],
                "session_id": task["session_id"],
                "step_description": task.get("step_description", ""),
                "workflow_name": task.get("workflow_name", ""),
                "created_at": task["created_at"],
                "assigned": assigned,
                "request": task.get("request", ""),
                "params": task.get("params", {}),
                "prior_steps": task.get("prior_steps", []),
                "attachments": task.get("attachments", []),
            })
    return {"tasks": tasks}


@router.get("/instances")
async def list_instances(request: Request, limit: int = 50):
    """列出当前用户参与过（或发起/admin 可见）的流程实例。"""
    if err := _user_guard(request):
        return err
    user = request.state.user
    flows = orch.list_instance_flows(
        user["username"], user.get("role") or "", limit=limit)
    return {"instances": flows}


@router.get("/instances/{instance_id}")
async def get_instance(instance_id: str, request: Request):
    """查看单个流程实例的节点处理情况（发起人/参与者/admin）。"""
    if err := _user_guard(request):
        return err
    user = request.state.user
    flow = orch.get_instance_flow(instance_id)
    if flow is None:
        raise HTTPException(status_code=404, detail="流程实例不存在")
    if not orch.can_view_instance_flow(
            flow, user["username"], user.get("role") or ""):
        raise HTTPException(status_code=403, detail="无权查看该流程实例")
    return flow


@router.post("/{task_id}/complete")
async def complete_task(task_id: str, result: dict, request: Request):
    """完成人工任务（用户在对话中提交操作结果）。
    result 格式：{"action": "approve" | "reject" | "submit",
                  "comment": "审批意见（可选）",
                  "attachments": ["file1", "file2"]（可选）}"""
    if err := _user_guard(request):
        return err
    user = request.state.user
    username = user["username"]
    is_admin = (user.get("role") or "") == "admin"
    task = orch.get_human_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task["status"] != "pending":
        raise HTTPException(status_code=400, detail="任务已完成或已取消")
    # 检查当前用户是否有权限完成该任务
    authorized = is_admin or any(u["username"] == username for u in task["users"])
    if not authorized:
        raise HTTPException(status_code=403, detail="无权限完成该任务")
    # 解析结构化输入
    action = result.get("action", "")
    if action not in ("approve", "reject", "submit"):
        raise HTTPException(status_code=400, detail="action 必须是 approve/reject/submit")
    comment = result.get("comment", "")
    attachments = result.get("attachments", [])
    # 组装结果文本
    parts = [f"操作：{action}"]
    if comment:
        parts.append(f"意见：{comment}")
    if attachments:
        parts.append(f"附件：{', '.join(attachments)}")
    result_text = "\n".join(parts)
    # 完成任务
    success = orch.complete_human_task(task_id, result_text, decision=action,
                                       completed_by=username)
    if not success:
        raise HTTPException(status_code=400, detail="任务已完成或已取消")
    from server import notifications
    notifications.mark_task_read(task_id, username)
    return {"status": "completed", "task_id": task_id}


@router.post("/{task_id}/cancel")
async def cancel_task(task_id: str, request: Request):
    """取消人工任务（仅流程发起者或 admin 可取消）。"""
    if err := _user_guard(request):
        return err
    user = request.state.user
    username = user["username"]
    role = user["role"]
    task = orch.get_human_task(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    if task["status"] != "pending":
        raise HTTPException(status_code=400, detail="任务已完成或已取消")
    owner_id = ""
    meta = sessions.get_meta(task["session_id"])
    if meta is not None:
        owner_id = meta.get("owner_id") or ""
    if role != "admin" and username != owner_id:
        raise HTTPException(status_code=403, detail="仅流程发起者或 admin 可取消任务")
    success = orch.cancel_human_task(task_id)
    if not success:
        raise HTTPException(status_code=400, detail="任务已完成或已取消")
    return {"status": "cancelled", "task_id": task_id}
