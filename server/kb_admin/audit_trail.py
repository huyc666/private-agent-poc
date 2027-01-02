"""知识库管理：管理面审计包装（24.5 自 routes/kb_admin.py 迁入）。"""
from __future__ import annotations

import logging

from server import audit

logger = logging.getLogger("server.kb_admin")


def audit_action(operator: str, action: str, target: str, role: str = "",
                 detail: str = "") -> None:
    logger.info(f"[kb] {operator} {action} {target} {detail}".rstrip())
    try:
        audit.log(operator, role, action, target=target, detail=detail)
    except TypeError:
        # 兼容旧 audit.log 签名（无 detail 参数的环境）
        audit.log(operator, role, action, target=target)
