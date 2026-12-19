"""调度管理查询（v0.83，PLAN P17.2）：admin 专属只读端点。

只读调度列表（含最近尝试与连续失败计数）与单个调度的触发尝试明细；
登记/删除仍走对话工具（tools_admin），端点只负责鉴权与线程池调度。
"""
import asyncio
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from server import schedulers
from server.webdeps import _admin_guard

router = APIRouter()


@router.get("/api/admin/schedules")
async def admin_schedules(request: Request) -> Any:
    """调度列表 + 最近尝试 + 连续失败计数（admin only）。"""
    if err := _admin_guard(request):
        return err
    return await asyncio.to_thread(schedulers.admin_list_schedules)


@router.get("/api/admin/schedules/{schedule_id}/attempts")
async def admin_schedule_attempts(request: Request, schedule_id: str,
                                  limit: int = 100) -> Any:
    """单个调度的触发尝试明细（admin only）；调度不存在返回 404。"""
    if err := _admin_guard(request):
        return err
    data = await asyncio.to_thread(schedulers.admin_list_attempts,
                                   schedule_id, limit)
    if data is None:
        return JSONResponse({"error": "调度不存在"}, status_code=404)
    return data
