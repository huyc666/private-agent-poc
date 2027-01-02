"""知识库管理：文档级可见范围规则（24.5 自 kb_admin.py 拆分）。"""
from __future__ import annotations

import logging
from pathlib import Path

from server import kb_doc_acl
from server.kb_admin.common import (
    RESERVED_NAMES, KbAdminError, _library_dir, safe_doc_name)

logger = logging.getLogger("server.kb_admin")


def _doc_acl_lib(name: str) -> Path:
    lib_dir = _library_dir(name)
    if lib_dir is None:
        raise KbAdminError(f"知识库「{name}」不存在")
    return lib_dir


def _doc_acl_doc(raw: str) -> str:
    text = (raw or "").strip()
    if not text or "/" in text or "\\" in text or text in (".", "..") \
            or text.lower() in RESERVED_NAMES:
        raise KbAdminError("非法文档名")
    return safe_doc_name(text)


def get_doc_acl(name: str) -> dict:
    lib_dir = _doc_acl_lib(name)
    snapshot = kb_doc_acl.load_snapshot(lib_dir)
    rules = snapshot.get("docs") or {}
    docs = []
    for doc in sorted(rules):
        rule = rules.get(doc)
        if not isinstance(rule, dict):
            rule = {}
        classification = rule.get("classification") or "inherit"
        docs.append({
            "doc": doc,
            "classification": classification
            if isinstance(classification, str) else "inherit",
            "allow_users": [str(x) for x in rule.get("allow_users") or []]
            if isinstance(rule.get("allow_users"), list) else [],
            "allow_roles": [str(x) for x in rule.get("allow_roles") or []]
            if isinstance(rule.get("allow_roles"), list) else [],
            "allow_departments": [str(x) for x in rule.get("allow_departments") or []]
            if isinstance(rule.get("allow_departments"), list) else [],
        })
    result = {"kb": name, "rules": rules, "docs": docs}
    if snapshot.get("error"):
        result["error"] = snapshot["error"]
    return result


def set_doc_acl(name: str, doc: str, *, classification: str = "internal",
                allow_users=None, allow_roles=None,
                allow_departments=None) -> dict:
    lib_dir = _doc_acl_lib(name)
    safe = _doc_acl_doc(doc)
    try:
        rule = kb_doc_acl.validate_rule(
            classification, allow_users, allow_roles, allow_departments)
        kb_doc_acl.write_rule(lib_dir, safe, rule)
    except ValueError as exc:
        raise KbAdminError(str(exc)) from exc
    return {"doc": safe, "rule": rule}


def clear_doc_acl(name: str, doc: str) -> dict:
    lib_dir = _doc_acl_lib(name)
    safe = _doc_acl_doc(doc)
    try:
        kb_doc_acl.write_rule(lib_dir, safe, None)
    except ValueError as exc:
        raise KbAdminError(str(exc)) from exc
    return {"doc": safe, "removed": True}
