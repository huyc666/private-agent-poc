"""知识库文档级可见范围规则（v0.94 / PLAN 19.6）。

纯标准库共享模块：控制台（server/）与知识库包工具
（packs/*/tools/search_*.py）共用同一份判定口径。
规则存放于 `<kb_dir>/doc_acl.json`，结构：
    {"version": 1, "docs": {"<doc>": {classification, allow_users,
                                      allow_roles, allow_departments}}}
无规则或损坏时按 fail-closed 处理（损坏规则文件 → 整库拒绝）。
"""
from __future__ import annotations

import contextlib
import contextvars
import json
import os
import tempfile
from pathlib import Path

ACL_FILENAME = "doc_acl.json"
CLASSIFICATIONS = ("inherit", "public", "internal", "confidential", "secret")
RULE_FIELDS = ("classification", "allow_users", "allow_roles", "allow_departments")

_LIST_FIELDS = ("allow_users", "allow_roles", "allow_departments")
_MAX_ITEMS = 200
_MAX_ITEM_LEN = 64
_IDENTITY: contextvars.ContextVar = contextvars.ContextVar(
    "kb_doc_acl_identity", default=None)


def _norm(value) -> str:
    if value is None:
        return ""
    return str(value).strip().casefold()


@contextlib.contextmanager
def identity_scope(username=None, role=None, department=None):
    """在对话工具执行期间携带检索人身份。"""
    token = _IDENTITY.set((username, role, "" if department is None else department))
    try:
        yield
    finally:
        _IDENTITY.reset(token)


def _clean_identity_value(value):
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def current_identity() -> tuple:
    """返回 (username, role, department)；ContextVar 优先，其次环境变量。"""
    ident = _IDENTITY.get()
    if ident is not None:
        return (
            _clean_identity_value(ident[0]),
            _clean_identity_value(ident[1]),
            str(ident[2] or ""),
        )
    username = os.environ.get("KB_ACTOR_USERNAME")
    role = os.environ.get("KB_ACTOR_ROLE")
    department = os.environ.get("KB_ACTOR_DEPARTMENT", "")
    return (
        _clean_identity_value(username),
        _clean_identity_value(role),
        str(department or ""),
    )


def identity_env() -> dict:
    username, role, department = current_identity()
    return {
        "KB_ACTOR_USERNAME": "" if username is None else str(username),
        "KB_ACTOR_ROLE": "" if role is None else str(role),
        "KB_ACTOR_DEPARTMENT": "" if department is None else str(department),
    }


def rules_path(kb_dir) -> Path:
    return Path(kb_dir) / ACL_FILENAME


def read_rules(kb_dir) -> tuple:
    """返回 (rules, error)：无文件 `({}, None)`；损坏 `({}, 原因)`。"""
    path = rules_path(kb_dir)
    if not path.is_file():
        return {}, None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {}, "规则文件不可读"
    if not isinstance(raw, dict):
        return {}, "规则文件结构非法"
    docs = raw.get("docs", {})
    if not isinstance(docs, dict):
        return {}, "规则文件结构非法"
    return docs, None


def load_snapshot(kb_dir) -> dict:
    rules, error = read_rules(kb_dir)
    if error:
        return {"version": 1, "docs": {}, "error": error}
    return {"version": 1, "docs": rules}


def doc_visible(rule, username=None, role=None, department=None) -> bool:
    if rule is None:
        return True
    if not isinstance(rule, dict):
        return False
    classification = rule.get("classification")
    if classification is None:
        classification = "inherit"
    if not isinstance(classification, str):
        return False
    classification = classification.strip().casefold()
    if classification not in CLASSIFICATIONS:
        return False
    allow = {}
    for field in _LIST_FIELDS:
        values = rule.get(field)
        if values is None:
            values = []
        if not isinstance(values, list):
            return False
        normalized = set()
        for item in values:
            if not isinstance(item, str):
                return False
            key = _norm(item)
            if key:
                normalized.add(key)
        allow[field] = normalized
    user_key = _norm(username)
    role_key = _norm(role)
    dept_key = _norm(department)
    is_admin = role_key == "admin"
    whitelisted = bool(
        (user_key and user_key in allow["allow_users"])
        or (role_key and role_key in allow["allow_roles"])
        or (dept_key and dept_key in allow["allow_departments"])
    )
    has_whitelist = any(allow[field] for field in _LIST_FIELDS)
    if classification in ("inherit", "public"):
        if has_whitelist and not is_admin:
            return whitelisted
        return True
    if classification == "internal":
        if not (user_key or role_key):
            return False
        if has_whitelist and not is_admin:
            return whitelisted
        return True
    if classification == "confidential":
        if is_admin:
            return True
        return whitelisted
    return whitelisted


def is_doc_allowed(kb_dir, doc, username=None, role=None, department=None) -> bool:
    rules, error = read_rules(kb_dir)
    if error:
        return False
    return doc_visible(rules.get(doc), username, role, department)


def split_docs(kb_dir, docs, username=None, role=None, department=None) -> tuple:
    rules, error = read_rules(kb_dir)
    allowed: list = []
    denied: list = []
    for doc in docs:
        if error or not doc_visible(rules.get(doc), username, role, department):
            denied.append(doc)
        else:
            allowed.append(doc)
    return allowed, denied


def _normalize_list(values, field: str) -> list:
    if values is None:
        return []
    if isinstance(values, (str, bytes)) or not isinstance(values, (list, tuple)):
        raise ValueError(f"{field} 必须是列表")
    result: list = []
    seen = set()
    for item in values:
        if not isinstance(item, str):
            raise ValueError(f"{field} 必须为字符串列表")
        text = item.strip().casefold()
        if not text:
            continue
        if len(text) > _MAX_ITEM_LEN:
            raise ValueError(f"{field} 单项长度不能超过 {_MAX_ITEM_LEN}")
        if text in seen:
            continue
        seen.add(text)
        result.append(text)
        if len(result) > _MAX_ITEMS:
            raise ValueError(f"{field} 条目不能超过 {_MAX_ITEMS}")
    return result


def validate_rule(classification="inherit", allow_users=None, allow_roles=None,
                  allow_departments=None) -> dict:
    if classification is None:
        classification = "inherit"
    if not isinstance(classification, str):
        raise ValueError("密级不合法")
    classification = classification.strip().casefold()
    if classification not in CLASSIFICATIONS:
        raise ValueError(f"密级不合法：{classification}")
    return {
        "classification": classification,
        "allow_users": _normalize_list(allow_users, "allow_users"),
        "allow_roles": _normalize_list(allow_roles, "allow_roles"),
        "allow_departments": _normalize_list(allow_departments, "allow_departments"),
    }


def _write_snapshot(kb_dir, docs: dict) -> None:
    directory = Path(kb_dir)
    directory.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(
        {"version": 1, "docs": docs}, ensure_ascii=False, indent=2, sort_keys=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=".doc_acl.", suffix=".tmp", dir=str(directory))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_name, rules_path(directory))
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def write_rule(kb_dir, doc, rule, actor: str = "") -> dict:
    """写入/删除单篇文档规则；空规则或 None 表示删除；规则文件损坏时重建。"""
    name = str(doc or "").strip()
    if not name:
        raise ValueError("文档名不能为空")
    snapshot = load_snapshot(kb_dir)
    docs = dict(snapshot.get("docs") or {})
    if rule is None or (isinstance(rule, dict) and not rule):
        docs.pop(name, None)
    else:
        if not isinstance(rule, dict):
            raise ValueError("规则必须是对象")
        normalized = validate_rule(
            rule.get("classification", "inherit"),
            rule.get("allow_users"),
            rule.get("allow_roles"),
            rule.get("allow_departments"),
        )
        docs[name] = normalized
    _write_snapshot(kb_dir, docs)
    return {"version": 1, "docs": docs}
