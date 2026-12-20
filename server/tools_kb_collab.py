"""共享知识库协作流对话工具（v0.86 / PLAN 18.2）。

9 个内置工具：面向 FDE/业务用户在对话流内完成建库、申请加入、邀请、
成员查看/移除、负责人转让与审批查询/决议。身份统一取自
usage.current_identity（由请求层/编排层绑定）；未登录或匿名身份一律拒绝。
本模块不 import 任何路由层；错误信息不回显路径或底层异常文本。
"""
from __future__ import annotations

import logging

from . import approval, approval_worker, audit, kb_admin, kb_collab, usage

logger = logging.getLogger(__name__)

SHARED_LOGIN = "共享知识库协作需登录后使用（当前为开放模式或匿名身份）。"
EMPTY_MY_APPROVALS = "当前没有待处理的共享知识库审批"
EMPTY_LIBRARIES = "当前没有可见的知识库"
_TYPE_LABELS = {
    "kb_join_request": "加入申请",
    "kb_invite": "邀请",
    "kb_owner_transfer": "负责人转让",
}


def _identity():
    ident = usage.current_identity.get()
    if ident is None or not (getattr(ident, "username", "") or ""):
        return None
    return ident


def _unexpected(exc: Exception) -> str:
    return f"操作失败（{type(exc).__name__}），请稍后重试"


def _parse_args(raw) -> dict:
    import json
    try:
        args = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    return args if isinstance(args, dict) else {}


def kb_list_libraries() -> str:
    """列出当前身份可见的共享知识库（名称、文档数与说明）。"""
    ident = _identity()
    if ident is None:
        return SHARED_LOGIN
    try:
        data = kb_admin.visible_libraries(
            ident.role, getattr(ident, "department", "") or "",
            username=ident.username)
        libs = data.get("libraries") or []
        if not libs:
            return EMPTY_LIBRARIES
        lines = []
        for lib in libs:
            lines.append(
                f"{lib.get('name', '')}（文档数 {lib.get('doc_count', 0)}）"
                f"— {lib.get('description', '')}")
        return "\n".join(lines)
    except Exception as exc:
        return _unexpected(exc)


def kb_create_library(name: str) -> str:
    """新建共享知识库并将当前用户登记为负责人（owner）。"""
    ident = _identity()
    if ident is None:
        return SHARED_LOGIN
    try:
        return kb_collab.create_shared_library(
            (name or "").strip().lower(), ident.username)
    except kb_admin.KbAdminError as exc:
        return str(exc)
    except Exception as exc:
        return _unexpected(exc)


def kb_apply_join(name: str, role: str = "viewer") -> str:
    """申请加入共享知识库（role 仅支持 viewer 或 editor），由负责人审批。"""
    ident = _identity()
    if ident is None:
        return SHARED_LOGIN
    try:
        return kb_collab.submit_join(name, ident.username, role)
    except Exception as exc:
        return _unexpected(exc)


def kb_invite_member(name: str, username: str, role: str = "viewer") -> str:
    """邀请用户加入共享知识库（仅负责人；role 仅支持 viewer 或 editor）。"""
    ident = _identity()
    if ident is None:
        return SHARED_LOGIN
    try:
        return kb_collab.submit_invite(name, ident.username, username, role)
    except Exception as exc:
        return _unexpected(exc)


def kb_list_members(name: str) -> str:
    """列出共享知识库的 active 成员（负责人或管理员/审批人可用）。"""
    ident = _identity()
    if ident is None:
        return SHARED_LOGIN
    try:
        rows = kb_collab.list_members(name, ident.username, ident.role)
        if isinstance(rows, str):
            return rows
        return "\n".join(
            f"{row.get('username', '')} — {row.get('role', '')}"
            for row in rows)
    except Exception as exc:
        return _unexpected(exc)


def kb_remove_member(name: str, username: str) -> str:
    """将成员移出共享知识库（负责人或管理员；负责人不可移除）。"""
    ident = _identity()
    if ident is None:
        return SHARED_LOGIN
    try:
        return kb_collab.remove_member(
            name, ident.username, ident.role, username)
    except Exception as exc:
        return _unexpected(exc)


def kb_transfer_owner(name: str, username: str) -> str:
    """发起共享知识库负责人转让（仅负责人；受让人须为现有成员并确认）。"""
    ident = _identity()
    if ident is None:
        return SHARED_LOGIN
    try:
        return kb_collab.submit_transfer(name, ident.username, username)
    except Exception as exc:
        return _unexpected(exc)


def kb_list_my_approvals() -> str:
    """列出待我处理的共享知识库审批（含本人发起的待审批项）。"""
    ident = _identity()
    if ident is None:
        return SHARED_LOGIN
    try:
        rows = kb_collab.list_my_pending(ident.username, ident.role)
        if not rows:
            return EMPTY_MY_APPROVALS
        lines = []
        for row in rows:
            tool = row.get("tool", "")
            args = _parse_args(row.get("args"))
            kb = args.get("kb", "")
            if tool == "kb_owner_transfer":
                subject = f"{args.get('from', '')}->{args.get('to', '')}"
            else:
                subject = f"{args.get('username', '')}:{args.get('role', '')}"
            label = _TYPE_LABELS.get(tool, tool)
            lines.append(f"{row.get('aid', '')}｜{label}｜{kb}｜{subject}")
        return "\n".join(lines)
    except Exception as exc:
        return _unexpected(exc)


def kb_decide_request(approval_id: str, approve: bool) -> str:
    """通过或驳回一条共享知识库审批（仅对应负责人/受邀人/受让人可决议）。"""
    ident = _identity()
    if ident is None:
        return SHARED_LOGIN
    approve = bool(approve)
    try:
        result = approval.resolve(
            approval_id, approve, ident.username, ident.role)
        if result == "ok":
            try:
                audit.log(ident.username, ident.role,
                          "审批通过" if approve else "审批驳回",
                          target=approval_id)
            except Exception as exc:
                logger.warning("[kb-collab] audit failed: %s",
                               type(exc).__name__)
            if approve:
                try:
                    approval_worker.wake()
                except Exception as exc:
                    logger.warning("[kb-collab] wake failed: %s",
                                   type(exc).__name__)
            return "审批已通过" if approve else "审批已驳回"
        if result == "forbidden":
            return "无权处理该审批"
        if result == "not_applicable":
            return "该审批事项已失效，未生效"
        return "审批不存在或已处理"
    except Exception as exc:
        return _unexpected(exc)
