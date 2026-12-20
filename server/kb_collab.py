"""共享知识库协作流业务层（v0.86 / PLAN 18.2）。

覆盖建库建 owner、邀请/申请/负责人转让三类直接审批的提交与决议、
成员列表/移除，以及审批列表的可见性辅助。
本模块不 import 任何路由层；状态写入经由 approval 状态机与 kb_members 成员表。
"""
from __future__ import annotations

import json
import logging
import sqlite3
import time

from . import approval, audit, config, db, kb_admin, kb_members, usage

logger = logging.getLogger("server.kb_collab")

KB_APPROVAL_TOOLS = ("kb_join_request", "kb_invite", "kb_owner_transfer")
KB_DECISION_ACTIONS = {
    ("kb_join_request", True): "知识库成员加入",
    ("kb_join_request", False): "知识库申请驳回",
    ("kb_invite", True): "知识库成员加入",
    ("kb_invite", False): "知识库邀请拒绝",
    ("kb_owner_transfer", True): "知识库负责人转让完成",
    ("kb_owner_transfer", False): "知识库负责人转让驳回",
}
KB_MAX_PENDING_PER_LIBRARY = 50

MEMBER_DENY = "知识库不存在或无权操作"
_OWNER_ROLE_MSG = "角色仅支持 viewer 或 editor（owner 仅可经负责人转让产生）"
_GRANT_ROLE_MSG = "角色仅支持 viewer 或 editor"
_BAD_TARGET_MSG = "目标用户不存在或已停用"
_TOO_MANY_MSG = "该知识库待处理审批过多，请先处理"

_COLS = ("aid, tool, args, status, created, decided, user_id, session_id,"
         " decided_by, worker_id, executed_at, resume_state")


# ------------------------------------------------------------------ helpers

def _actor_role(actor: str) -> str:
    """尽力取操作者全局角色：优先当前身份快照，其次用户表，兜底 user。"""
    try:
        ident = usage.current_identity.get()
        if (ident is not None
                and getattr(ident, "username", "") == actor
                and getattr(ident, "role", "")):
            return ident.role
    except Exception:
        pass
    try:
        from . import auth
        user = auth.user_by_name(actor)
        if user and user.get("role"):
            return user["role"]
    except Exception:
        pass
    return "user"


def _safe_audit(actor: str, role: str, action: str, target: str = "",
                detail: str = "") -> None:
    try:
        audit.log(actor, role, action, target=target, detail=detail)
    except Exception as exc:  # best-effort: 审计失败不影响已提交状态
        logger.warning("[kb-collab] audit failed: %s", type(exc).__name__)


def _fetch_one(conn, sql: str, params: tuple = ()):
    conn.row_factory = sqlite3.Row
    row = db.execute(conn, sql, params).fetchone()
    return dict(row) if row is not None else None


def _fetch_all(conn, sql: str, params: tuple = ()) -> list[dict]:
    conn.row_factory = sqlite3.Row
    return [dict(r) for r in db.execute(conn, sql, params).fetchall()]


def _parse_args(raw) -> dict:
    try:
        args = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    return args if isinstance(args, dict) else {}


def _library_dir_exists(kb: str) -> bool:
    if not kb or not kb_admin.valid_kb_name(kb):
        return False
    try:
        return (kb_admin.kb_home() / kb).is_dir()
    except Exception:
        return False


def _fetch_member(conn, kb: str, username: str):
    return _fetch_one(
        conn,
        "SELECT kb, username, role, status, invited_by, created, updated"
        " FROM kb_members WHERE kb = ? AND username = ?",
        (kb, username))


def _is_active_owner_row(row) -> bool:
    return bool(row and row.get("role") == "owner"
                and row.get("status") == kb_members.STATUS_ACTIVE)


def _prepare_tx(conn) -> None:
    approval._ensure_schema(conn)
    kb_members._ensure_schema(conn)
    if not db.is_postgres(conn):
        conn.isolation_level = None
    db.execute(conn, "BEGIN IMMEDIATE")


def _pending_kb_rows(conn, kb: str, cutoff: float) -> list[dict]:
    """未过期 pending 的同库 kb_* 审批（附 `args_obj` 解析结果）。"""
    rows = _fetch_all(
        conn,
        f"SELECT {_COLS} FROM approvals WHERE status = 'pending'"
        " AND created > ? AND tool IN"
        " ('kb_join_request', 'kb_invite', 'kb_owner_transfer')"
        " ORDER BY created DESC",
        (cutoff,))
    out: list[dict] = []
    for row in rows:
        args = _parse_args(row.get("args"))
        if args.get("kb") != kb:
            continue
        row["args_obj"] = args
        out.append(row)
    return out


def _clamp_limit(limit) -> int:
    try:
        value = int(limit)
    except (TypeError, ValueError):
        value = 0
    return min(value if value > 0 else 50, 200)


def _read_pending_kb_rows() -> list[dict]:
    conn = approval._connect()
    try:
        approval._ensure_schema(conn)
        cutoff = time.time() - config.APPROVAL_TTL
        return _fetch_all(
            conn,
            f"SELECT {_COLS} FROM approvals WHERE status = 'pending'"
            " AND created > ? AND tool IN"
            " ('kb_join_request', 'kb_invite', 'kb_owner_transfer')"
            " ORDER BY created DESC",
            (cutoff,))
    finally:
        conn.close()


# ------------------------------------------------------------------ 写路径

def create_shared_library(name: str, username: str) -> str:
    kb = (name or "").strip().lower()
    kb_admin.create_library(kb)
    try:
        kb_members.register_owner(kb, username)
    except Exception:
        try:
            lib_dir = kb_admin.kb_home() / kb
            if lib_dir.is_dir():
                lib_dir.rmdir()
        except OSError:
            pass
        raise
    _safe_audit(username, _actor_role(username), "新建知识库", kb,
                f"owner={username}")
    return f"知识库「{kb}」已创建，你是负责人（owner）"


def submit_join(name: str, username: str, role: str = "viewer") -> str:
    kb = (name or "").strip().lower()
    if not _library_dir_exists(kb):
        return MEMBER_DENY
    if role not in kb_members.GRANTABLE_ROLES:
        return _GRANT_ROLE_MSG
    now = time.time()
    cutoff = now - config.APPROVAL_TTL
    with approval._lock:
        conn = approval._connect()
        try:
            _prepare_tx(conn)
            existing = _fetch_member(conn, kb, username)
            if existing and existing.get("status") == kb_members.STATUS_ACTIVE:
                conn.rollback()
                return "你已是该知识库成员"
            pending = _pending_kb_rows(conn, kb, cutoff)
            for row in pending:
                if (row.get("tool") == "kb_join_request"
                        and row["args_obj"].get("username") == username):
                    conn.rollback()
                    return "已有待审批申请"
            for row in pending:
                if (row.get("tool") == "kb_invite"
                        and row["args_obj"].get("username") == username):
                    conn.rollback()
                    return "已有待确认邀请，请直接确认或拒绝"
            if len(pending) >= KB_MAX_PENDING_PER_LIBRARY:
                conn.rollback()
                return _TOO_MANY_MSG
            aid = approval.create_direct_approval(
                "kb_join_request",
                {"kb": kb, "username": username, "role": role},
                user_id=username, session_id="", conn=conn)
            if not aid:
                conn.rollback()
                return MEMBER_DENY
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()
    _safe_audit(username, _actor_role(username), "知识库申请提交", kb,
                f"{username}:{role}")
    return f"已提交加入知识库「{kb}」的申请（{role}），等待审批"


def submit_invite(name: str, actor: str, target: str,
                  role: str = "viewer") -> str:
    kb = (name or "").strip().lower()
    if not _library_dir_exists(kb):
        return MEMBER_DENY
    try:
        from . import auth
        target_user = auth.user_by_name(target) if target else None
    except Exception:
        target_user = None
    now = time.time()
    cutoff = now - config.APPROVAL_TTL
    with approval._lock:
        conn = approval._connect()
        try:
            _prepare_tx(conn)
            owner_row = _fetch_member(conn, kb, actor)
            if not _is_active_owner_row(owner_row):
                conn.rollback()
                return MEMBER_DENY
            if role == "owner":
                conn.rollback()
                return _OWNER_ROLE_MSG
            if role not in kb_members.GRANTABLE_ROLES:
                conn.rollback()
                return _GRANT_ROLE_MSG
            if not target or target == actor or not target_user:
                conn.rollback()
                return _BAD_TARGET_MSG
            existing = _fetch_member(conn, kb, target)
            if existing and existing.get("status") == kb_members.STATUS_ACTIVE:
                conn.rollback()
                return "该用户已是知识库成员"
            pending = _pending_kb_rows(conn, kb, cutoff)
            for row in pending:
                if (row.get("tool") == "kb_invite"
                        and row["args_obj"].get("username") == target):
                    conn.rollback()
                    return "已有待确认邀请"
            for row in pending:
                if (row.get("tool") == "kb_join_request"
                        and row["args_obj"].get("username") == target):
                    conn.rollback()
                    return "该用户已有待审批的加入申请，请先处理该申请"
            if len(pending) >= KB_MAX_PENDING_PER_LIBRARY:
                conn.rollback()
                return _TOO_MANY_MSG
            aid = approval.create_direct_approval(
                "kb_invite",
                {"kb": kb, "username": target, "role": role,
                 "invited_by": actor},
                user_id=actor, session_id="", conn=conn)
            if not aid:
                conn.rollback()
                return MEMBER_DENY
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()
    _safe_audit(actor, _actor_role(actor), "知识库邀请发出", kb,
                f"{target}:{role}")
    return f"已向 {target} 发出邀请（{role}），等待对方确认"


def submit_transfer(name: str, actor: str, target: str) -> str:
    kb = (name or "").strip().lower()
    if not _library_dir_exists(kb):
        return MEMBER_DENY
    now = time.time()
    cutoff = now - config.APPROVAL_TTL
    with approval._lock:
        conn = approval._connect()
        try:
            _prepare_tx(conn)
            owner_row = _fetch_member(conn, kb, actor)
            if not _is_active_owner_row(owner_row):
                conn.rollback()
                return MEMBER_DENY
            if not target or target == actor:
                conn.rollback()
                return "目标用户须为知识库现有成员"
            dst = _fetch_member(conn, kb, target)
            if not dst or dst.get("status") != kb_members.STATUS_ACTIVE:
                conn.rollback()
                return "目标用户须为知识库现有成员"
            pending = _pending_kb_rows(conn, kb, cutoff)
            for row in pending:
                if row.get("tool") == "kb_owner_transfer":
                    conn.rollback()
                    return "已有待确认的负责人转让"
            aid = approval.create_direct_approval(
                "kb_owner_transfer",
                {"kb": kb, "from": actor, "to": target},
                user_id=actor, session_id="", conn=conn)
            if not aid:
                conn.rollback()
                return MEMBER_DENY
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()
    _safe_audit(actor, _actor_role(actor), "知识库负责人转让发起", kb,
                f"{actor}->{target}")
    return f"已发起负责人转让：{actor} → {target}，等待受让人确认"


def remove_member(name: str, actor: str, actor_role: str,
                  target: str) -> str:
    kb = (name or "").strip().lower()
    if not _library_dir_exists(kb):
        return MEMBER_DENY
    now = time.time()
    closed: list[str] = []
    with approval._lock:
        conn = approval._connect()
        try:
            _prepare_tx(conn)
            if actor_role != "admin":
                caller = _fetch_member(conn, kb, actor)
                if not _is_active_owner_row(caller):
                    conn.rollback()
                    return MEMBER_DENY
            row = _fetch_member(conn, kb, target)
            if not row or row.get("status") != kb_members.STATUS_ACTIVE:
                conn.rollback()
                return "该用户不是知识库成员"
            if row.get("role") == "owner":
                conn.rollback()
                return "知识库负责人不可移除，请先转让负责人"
            # v0.86 锁顺序统一：先锁/改 approvals（关停待决审批），再改 kb_members，
            # 与 decide_kb_approval（先 approvals FOR UPDATE 再 apply_membership）一致，
            # 避免 PG 多进程同时移除成员与批准审批时出现反向锁序死锁。
            closed = kb_members.close_pending_for(conn, kb, target, now)
            if not kb_members.deactivate(conn, kb, target):
                conn.rollback()
                return "该用户不是知识库成员"
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()
    _safe_audit(actor, actor_role, "知识库成员移除", kb, target)
    for aid in closed:
        _safe_audit("system", "system", "知识库审批失效", kb,
                    f"aid={aid};reason=member_removed")
    return f"已将 {target} 移出知识库「{kb}」"


def list_members(name: str, actor: str, actor_role: str):
    """返回 active 成员列表（dict）；越权/库不存在返回 MEMBER_DENY 字符串。"""
    kb = (name or "").strip().lower()
    if not _library_dir_exists(kb):
        return MEMBER_DENY
    if actor_role not in ("admin", "approver"):
        row = kb_members.get_member(kb, actor)
        if not _is_active_owner_row(row):
            return MEMBER_DENY
    return kb_members.list_members(kb)


# ------------------------------------------------------------------ 决议

def allowed_to_decide(tool: str, args, username: str, role: str) -> bool:
    if not username or not isinstance(args, dict):
        return False
    if tool == "kb_join_request":
        applicant = args.get("username") or ""
        if applicant and username == applicant:
            return False
        if role in ("admin", "approver"):
            return True
        kb = args.get("kb") or ""
        if not kb:
            return False
        try:
            return kb_members.is_active_owner(kb, username)
        except Exception:
            return False
    if tool == "kb_invite":
        return username == (args.get("username") or "")
    if tool == "kb_owner_transfer":
        return username == (args.get("to") or "")
    return False


def apply_membership(conn, tool: str, args, decider: str,
                     now: float) -> bool:
    if not isinstance(args, dict):
        return False
    kb = args.get("kb") or ""
    if not kb or not kb_admin.valid_kb_name(kb):
        return False
    if tool in ("kb_join_request", "kb_invite"):
        username = args.get("username") or ""
        role = args.get("role") or ""
        if not username or role not in kb_members.GRANTABLE_ROLES:
            return False
        if tool == "kb_invite":
            actor = args.get("invited_by") or decider
        else:
            actor = decider
        return kb_members.activate(conn, kb, username, role, actor)
    if tool == "kb_owner_transfer":
        from_user = args.get("from") or ""
        to_user = args.get("to") or ""
        if not from_user or not to_user or from_user == to_user:
            return False
        src = _fetch_member(conn, kb, from_user)
        dst = _fetch_member(conn, kb, to_user)
        if not _is_active_owner_row(src):
            return False
        if not dst or dst.get("status") != kb_members.STATUS_ACTIVE:
            return False
        return kb_members.transfer_ownership(conn, kb, from_user, to_user)
    return False


def _audit_semantic(aid: str, audit_plan, username: str, role: str) -> None:
    if not audit_plan:
        return
    kind = audit_plan[0]
    if kind == "invalidate":
        args = audit_plan[1]
        reason = audit_plan[2]
        kb = args.get("kb") if isinstance(args, dict) else ""
        _safe_audit("system", "system", "知识库审批失效", kb or "",
                    f"aid={aid};reason={reason}")
        return
    if kind != "decision":
        return
    _, tool, args, approve = audit_plan
    if not isinstance(args, dict):
        args = {}
    kb = args.get("kb") or ""
    action = KB_DECISION_ACTIONS.get((tool, bool(approve)))
    if not action:
        return
    if tool in ("kb_join_request", "kb_invite"):
        detail = f"{args.get('username', '')}:{args.get('role', '')}"
        if approve:
            detail += ";via=apply" if tool == "kb_join_request" else ";via=invite"
    else:
        detail = f"{args.get('from', '')}->{args.get('to', '')}"
    _safe_audit(username, role, action, kb, detail)


def decide_kb_approval(aid: str, approve: bool, username: str,
                       role: str) -> str:
    if not username:
        return "forbidden"
    now = time.time()
    result = "not_found"
    audit_plan = None
    with approval._lock:
        conn = approval._connect()
        try:
            approval._ensure_schema(conn)
            if not db.is_postgres(conn):
                conn.isolation_level = None
            db.execute(conn, "BEGIN IMMEDIATE")
            kb_members._ensure_schema(conn)
            sql = ("SELECT aid, tool, args, status, user_id, created"
                   " FROM approvals WHERE aid = ?")
            if db.is_postgres(conn):
                sql += " FOR UPDATE"
            row = _fetch_one(conn, sql, (aid,))
            if (row is None or row.get("tool") not in KB_APPROVAL_TOOLS
                    or row.get("status") != "pending"):
                conn.rollback()
            else:
                args = _parse_args(row.get("args"))
                initiator = row.get("user_id") or ""
                if row.get("created", 0) <= now - config.APPROVAL_TTL:
                    db.execute(
                        conn,
                        "UPDATE approvals SET status = 'expired', decided = ?"
                        " WHERE aid = ? AND status = 'pending'",
                        (now, aid))
                    conn.commit()
                    audit_plan = ("invalidate", args, "expired")
                elif initiator and initiator != "anonymous" and username == initiator:
                    conn.rollback()
                    result = "forbidden"
                elif not allowed_to_decide(row["tool"], args, username, role):
                    conn.rollback()
                    result = "forbidden"
                elif approve and not apply_membership(
                        conn, row["tool"], args, username, now):
                    db.execute(
                        conn,
                        "UPDATE approvals SET status = 'rejected', decided = ?,"
                        " decided_by = 'system' WHERE aid = ? AND status = 'pending'",
                        (now, aid))
                    conn.commit()
                    result = "not_applicable"
                    audit_plan = ("invalidate", args, "not_applicable")
                else:
                    cur = db.execute(
                        conn,
                        "UPDATE approvals SET status = ?, decided = ?,"
                        " decided_by = ?, executed_at = ?"
                        " WHERE aid = ? AND status = 'pending'",
                        ("approved" if approve else "rejected", now, username,
                         now if approve else None, aid))
                    if cur.rowcount <= 0:
                        conn.rollback()
                    else:
                        conn.commit()
                        result = "ok"
                        audit_plan = ("decision", row["tool"], args, approve)
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            conn.close()
    if audit_plan is not None:
        _audit_semantic(aid, audit_plan, username, role)
    return result


# ------------------------------------------------------------------ 列表读

def list_decidable_for(username: str, limit: int = 50,
                       role: str | None = None) -> list[dict]:
    if not username:
        return []
    limit = _clamp_limit(limit)
    if role is None:
        role = _actor_role(username)
    out: list[dict] = []
    for row in _read_pending_kb_rows():
        args = _parse_args(row.get("args"))
        if not allowed_to_decide(row.get("tool"), args, username, role):
            continue
        out.append(row)
    return out[:limit]


def list_my_pending(username: str, role: str, limit: int = 50) -> list[dict]:
    if not username:
        return []
    limit = _clamp_limit(limit)
    out: list[dict] = []
    for row in _read_pending_kb_rows():
        args = _parse_args(row.get("args"))
        initiator = row.get("user_id") or ""
        if initiator == username:
            out.append(row)
            continue
        if allowed_to_decide(row.get("tool"), args, username, role):
            out.append(row)
    return out[:limit]
