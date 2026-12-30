"""按资源域拆分的路由（编码规范批 4）：端点实现自 server/main.py 原样搬迁，
装饰器路径/方法/依赖注入语义不变；server.main 经 register(app) 一次性挂载。"""


def register(app) -> None:
    """集中挂载各资源域路由。函数内延迟 import：规避脚本启动
    （python server/main.py）时 routes ↔ server.main 的循环导入。"""
    from . import (admin_users, approvals, auth, chat, connectors, files, kb,
                   kb_admin, logs, memories, orchestration_drafts, pack_drafts,
                   pack_market, packs as packs_routes, sessions, usage,
                   workflow_tasks, schedules, capacity_metrics as cm_routes)
    for m in (auth, admin_users, usage, files, sessions, kb, kb_admin,
              approvals, chat,
              memories, orchestration_drafts, pack_drafts, packs_routes,
              workflow_tasks, pack_market, connectors, logs, schedules, cm_routes):
        app.include_router(m.router)
