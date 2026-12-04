"""系统错误日志查询（PLAN 6.9）：admin 专属。

只读按日日志文件（logs/pap-YYYYMMDD.log），不做写入；解析与过滤逻辑全部
在 server.errorlog，端点只负责鉴权、参数收敛与线程池调度。
"""
import asyncio
from typing import Any

from fastapi import APIRouter, Request

from server import errorlog
from server.webdeps import _admin_guard

router = APIRouter()


@router.get("/api/admin/logs")
async def admin_logs(request: Request, level: str = "", since: int = 0,
                     until: int = 0, q: str = "", page: int = 1,
                     size: int = 50) -> Any:
    """查询系统日志（PLAN 6.9）：level 为最低级别（如 ERROR），since/until
    为毫秒时间戳，q 为关键字（大小写不敏感子串），page/size 分页
    （size 收敛 [1,200]）。拒绝路径复用 _admin_guard。"""
    if err := _admin_guard(request):
        return err
    return await asyncio.to_thread(errorlog.query, level, since, until, q,
                                   page, size)
