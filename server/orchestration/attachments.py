"""orchestration.attachments: 从 server/orchestration.py 等价拆出。"""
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

import server.orchestration.constants as _constants

def _clip_display(value, limit: int) -> str:
    """人工任务展示文本截断（保留开头，标记截断）。"""
    text = "" if value is None else str(value)
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（内容过长，已截断）"

def _clip_params(params: dict | None) -> dict:
    if not isinstance(params, dict):
        return {}
    result = {}
    for key, value in params.items():
        if isinstance(value, (bool, int, float)) or value is None:
            result[str(key)] = value
        else:
            result[str(key)] = _clip_display(value, 1000)
    return result

def _clip_prior_steps(prior_steps: list[dict] | None) -> list[dict]:
    if not isinstance(prior_steps, list):
        return []
    result = []
    for item in prior_steps[:20]:
        if not isinstance(item, dict):
            continue
        result.append({
            "step_id": str(item.get("step_id") or ""),
            "description": _clip_display(item.get("description") or "", 500),
            "result": _clip_display(item.get("result") or "", 4000),
        })
    return result

def _clip_attachments(attachments: list[dict] | None) -> list[dict]:
    """裁剪人工任务附件：只保留展示字段，限制数量与预览长度。"""
    if not isinstance(attachments, list):
        return []
    result = []
    for item in attachments[:_constants.MAX_TASK_ATTACHMENTS]:
        if not isinstance(item, dict):
            continue
        name = _clip_display(item.get("name") or "", 160)
        path = _clip_display(item.get("path") or "", 300)
        url = _clip_display(item.get("url") or "", 500)
        text = _clip_display(item.get("text") or "", _constants.ATTACHMENT_PREVIEW_CHARS)
        if not (name or path or url):
            continue
        try:
            chars = int(item.get("chars") or 0)
        except (TypeError, ValueError):
            chars = 0
        result.append({
            "name": name,
            "path": path,
            "url": url,
            "text": text,
            "chars": max(chars, len(text)),
            "truncated": bool(item.get("truncated")),
        })
    return result

_ATTACHMENT_REF_RE = re.compile(
    r"(?:/api/files/|uploads/|outputs/)[^\s，。；、)」』）`*\"'（(<>{}]+")

def _collect_attachment_refs(*sources) -> list[str]:
    """从任务描述/参数值里提取文件引用，供未显式传 attachments 的旧调用兜底。"""
    refs = []
    seen = set()

    def _visit(value):
        if isinstance(value, dict):
            for v in value.values():
                _visit(v)
            return
        if isinstance(value, (list, tuple)):
            for v in value:
                _visit(v)
            return
        if not isinstance(value, str):
            return
        for match in _ATTACHMENT_REF_RE.finditer(value):
            ref = match.group(0).rstrip(".,;:!?")
            if ref and ref not in seen:
                seen.add(ref)
                refs.append(ref)

    for source in sources:
        _visit(source)
    return refs[:_constants.MAX_TASK_ATTACHMENTS]

def _attachment_scope(identity: usage.Identity) -> str:
    if not auth.enabled() or not identity.username or identity.username == "anonymous":
        return "shared"
    return config.user_scope(identity.username)

def _read_upload_attachment(rel: str, scope: str) -> dict | None:
    """读取本域上传文档的文本预览；跨域/路径穿越一律忽略。"""
    raw = (rel or "").replace("\\", "/").strip()
    if raw.startswith("uploads/"):
        raw = raw[len("uploads/"):]
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if len(parts) != 2 or parts[0] != scope or ".." in parts:
        return None
    name = parts[1]
    try:
        target = file_assets.logical_to_physical(f"uploads/{scope}/{name}")
    except (file_assets.AssetPathError, file_assets.AssetStorageError):
        return None
    if not target.is_file() and name.lower().endswith(".docx"):
        # 上传端点把 docx 正文提取为 <原名>.docx.md，附件路径仍按原文件名传入。
        target = target.with_name(name + ".md")
    if not target.is_file():
        return None
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        logger.warning("[orchestration] 无法读取人工任务附件 %s", name)
        return None
    display = name[:-3] if name.lower().endswith(".docx.md") else name
    return {
        "name": display,
        "path": f"uploads/{scope}/{name}",
        "text": text[:_constants.ATTACHMENT_PREVIEW_CHARS],
        "chars": len(text),
        "truncated": len(text) > _constants.ATTACHMENT_PREVIEW_CHARS,
    }

def _prepare_attachments(raw: list | str | None, identity: usage.Identity,
                         extra_refs: list[str] | None = None) -> list[dict]:
    """规范化人工任务附件：上传文档附正文预览，模型产出附下载链接。

    仅允许申请人本域（或开放模式 shared）的上传文档；跨域引用直接丢弃，
    防止个人流程把他人 uploads 内容带入审批卡片。
    """
    scope = _attachment_scope(identity)
    result = []
    seen = set()
    if isinstance(raw, str):
        raw = [raw]

    def _add(item):
        if len(result) >= _constants.MAX_TASK_ATTACHMENTS:
            return
        ref = ""
        if isinstance(item, dict):
            ref = str(item.get("path") or item.get("url") or "")
        elif isinstance(item, str):
            ref = item
        ref = ref.replace("\\", "/").strip(
            " \t\r\n\"'“”‘’《》<>[]()（）")
        if not ref or ref in seen:
            return
        seen.add(ref)
        if ref.startswith("/api/files/"):
            result.append({
                "name": ref.rsplit("/", 1)[-1],
                "path": "",
                "url": ref,
                "text": "",
                "chars": 0,
                "truncated": False,
            })
            return
        if ref.startswith("outputs/"):
            rel = ref[len("outputs/"):]
            result.append({
                "name": rel.rsplit("/", 1)[-1],
                "path": ref,
                "url": f"/api/files/{rel}",
                "text": "",
                "chars": 0,
                "truncated": False,
            })
            return
        if ref.startswith("uploads/"):
            doc = _read_upload_attachment(ref, scope)
            if doc:
                result.append(doc)
            return
        # 模型常把上传端点返回的 scope/文件名 原样传入，或只给文件名；
        # 这里按当前用户域补齐，仍然只读本域文件。
        candidate = ref.lstrip("./")
        parts = [p for p in candidate.split("/") if p not in ("", ".")]
        if len(parts) == 1:
            candidate = f"{scope}/{parts[0]}"
        elif len(parts) == 2 and parts[0] == scope:
            candidate = f"{parts[0]}/{parts[1]}"
        else:
            return
        doc = _read_upload_attachment(f"uploads/{candidate}", scope)
        if doc:
            result.append(doc)

    for entry in (raw or []):
        _add(entry)
    for ref in (extra_refs or []):
        _add(ref)
    return result

def _display_value(value) -> str:
    if isinstance(value, bool):
        return "是" if value else "否"
    text = "" if value is None else str(value).strip()
    return text if text else "（未提供）"

_PROCESS_LABEL_HINTS = re.compile(
    r"审批|比价|供应商|发票|预估金额|采购完成|报销|付款|同月类似|时限")

def _hint_in_focus(hint: str, focus: str) -> bool:
    # “不予报销”不是报销提交动作，需同时出现“提交”才展示报销日期。
    if hint == "报销":
        return "报销" in focus and "提交" in focus
    return hint in focus

def _request_display(definition: dict, values: dict | None,
                     task: str = "", focus: str = "") -> str:
    """把 task_template 渲染成处理人可直接阅读的申请内容。

    只依赖模板中「标签：{{参数}}」的字面结构，不执行模板/表达式；找不到
    模板时退回原始 task，保证任何定义都有可展示内容。
    """
    template = definition.get("task_template") if isinstance(definition, dict) else ""
    if not isinstance(template, str) or not template.strip():
        return task or ""
    params = values if isinstance(values, dict) else {}
    lines = []
    hide_unproduced = bool(focus) and "汇总" not in focus
    for match in re.finditer(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}", template):
        name = match.group(1)
        if name not in params:
            continue
        start = max(template.rfind("；", 0, match.start()),
                    template.rfind(";", 0, match.start()),
                    template.rfind("\n", 0, match.start()),
                    template.rfind("。", 0, match.start())) + 1
        label = template[start:match.start()].strip().rstrip("：:").strip()
        if "：" in label:
            label = label.rsplit("：", 1)[-1].strip()
        if not label or len(label) > 30:
            label = name
        # 申请单模板可能同时列出后续步骤才产生的结论。当前步骤描述里
        # 没提到这些结论时先不展示，避免把默认值（如 approved=false）
        # 误当成已经审核过的结果。
        if hide_unproduced:
            hints = _PROCESS_LABEL_HINTS.findall(label)
            if hints and not any(_hint_in_focus(hint, focus)
                                 for hint in hints):
                continue
        lines.append(f"{label}：{_display_value(params.get(name))}")
    return "\n".join(lines) if lines else (task or "")
