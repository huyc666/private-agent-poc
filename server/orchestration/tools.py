"""orchestration.tools: 从 server/orchestration.py 等价拆出。"""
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

_CACHE_LOCK = threading.Lock()

_TOOL_CACHE: dict[tuple, tuple] = {}

_CACHE_MAX = 256

def _pack_tool_meta() -> dict:
    meta: dict[str, dict] = {}
    try:
        for pack in packs.enabled_packs():
            for path in pack.get("tools") or []:
                stem = getattr(path, "stem", None) or Path(str(path)).stem
                # 与 packs.load_pack_tools 一致：重名工具先到先得，后到者被跳过
                if stem not in meta:
                    meta[stem] = pack
    except Exception:
        logger.error("[orchestration] 读取包元数据失败，按无包工具处理")
        return {}
    return meta

def _builtin_tool(name: str):
    func = {
        "read_text_file": tools_builtin.read_text_file,
        "list_uploaded_docs": tools_builtin.list_uploaded_docs,
        "save_output_file": tools_builtin.save_output_file,
    }[name]
    return StructuredTool.from_function(
        func=func, name=name, description=func.__doc__)

def available_tools() -> dict:
    """引擎安全工具清单的实际可用对象（每次调用按当前运行态构建）。"""
    out = {name: _builtin_tool(name) for name in _constants.SAFE_BUILTIN_TOOL_NAMES}
    meta = _pack_tool_meta()
    for name in _constants.SAFE_PACK_TOOL_NAMES:
        tool = STATE.pack_tools.get(name)
        if tool is not None and name in meta and name not in out:
            out[name] = tool
    for name in _constants.SAFE_MCP_TOOL_NAMES:
        if name in STATE.mcp_tools:
            out[name] = STATE.mcp_tools[name]
    return out

def _bind_identity(identity: usage.Identity, session_id: str | None = None,
                   run_id: str | None = None) -> None:
    usage.current_identity.set(identity)
    usage.current_user.set(identity.username or "anonymous")
    if session_id is not None:
        usage.current_session.set(session_id)
    if run_id is not None:
        usage.current_run.set(run_id)

def _deny_text(name: str) -> str:
    return (f"拒绝执行：工具「{name}」不在编排安全清单内（编排不得绕过审批门）")

def _is_safe_tool_name(name: str) -> bool:
    return (name in _constants.SAFE_BUILTIN_TOOL_NAMES or name in _constants.SAFE_PACK_TOOL_NAMES
            or name in _constants.SAFE_MCP_TOOL_NAMES)

def _known_builtin_tool_names() -> set[str]:
    """全部已登记内置工具名（含编排安全清单之外的管理类工具）。"""
    try:
        from .. import tools_admin
        names = set()
        for item in tools_admin.BUILTIN_TOOLS:
            name = getattr(item, "name", None) or getattr(item, "__name__", "")
            if name:
                names.add(name)
        return names
    except Exception as e:
        logger.warning("[orchestration] 读取内置工具清单失败（%s）", type(e).__name__)
        return set(_constants.SAFE_BUILTIN_TOOL_NAMES)

def _known_pack_tool_names() -> set[str]:
    """全部已声明包工具名（含未启用/未加载的包，用于区分“不存在”与“未加载”）。"""
    names = set(_pack_tool_meta())
    try:
        for pack in packs.scan_packs():
            for path in pack.get("tools") or []:
                stem = getattr(path, "stem", None) or Path(str(path)).stem
                if stem:
                    names.add(stem)
    except Exception as e:
        logger.warning("[orchestration] 读取包工具声明失败（%s）", type(e).__name__)
    return names

def _is_known_tool_name(name: str) -> bool:
    if name in STATE.mcp_tools or name in _constants.SAFE_MCP_TOOL_NAMES:
        return True
    return name in _known_builtin_tool_names() or name in _known_pack_tool_names()

def execution_guard(tool, identity: usage.Identity):
    """执行层兜底：危险工具直接拒绝；调用前重设发起者身份快照。"""
    if tool is None:
        return None

    def _guard_sync(*args, **kwargs):
        _bind_identity(identity)
        if tool.name in _constants.FORBIDDEN_TOOL_NAMES or not _is_safe_tool_name(tool.name):
            return _deny_text(tool.name)
        if tool.func is not None:
            return tool.func(*args, **kwargs)
        return _deny_text(tool.name)

    async def _guard_async(*args, **kwargs):
        _bind_identity(identity)
        if tool.name in _constants.FORBIDDEN_TOOL_NAMES or not _is_safe_tool_name(tool.name):
            return _deny_text(tool.name)
        if tool.coroutine is not None:
            return await tool.coroutine(*args, **kwargs)
        if tool.func is not None:
            return tool.func(*args, **kwargs)
        return _deny_text(tool.name)

    kwargs: dict = {"name": tool.name, "description": tool.description,
                    "args_schema": getattr(tool, "args_schema", None)}
    if tool.func is not None:
        kwargs["func"] = _guard_sync
    if tool.coroutine is not None:
        kwargs["coroutine"] = _guard_async
    return StructuredTool(**kwargs)

def visible_tool_names(identity: usage.Identity) -> set:
    """按身份可见的工具名唯一判定（4.3 P1-8）。

    装配层（tools_for_role）、草稿白名单验收与列表展示都只调用本函数，
    避免三处各写一套过滤条件造成漂移。
    """
    avail = available_tools()
    meta = _pack_tool_meta()
    out = set()
    for name in avail:
        if name in _constants.FORBIDDEN_TOOL_NAMES:
            continue
        pack = meta.get(name)
        if pack is not None and custom_tools.pack_scope_denied(
                pack.get("name", ""), pack.get("allowed_roles") or [],
                pack.get("allowed_departments") or [],
                role=identity.role, department=identity.department):
            continue
        out.add(name)
    return out

def tools_for_role(role: dict, identity: usage.Identity) -> list:
    """装配层：按发起者身份过滤角色声明的工具子集（绑定给模型之前）。"""
    if not isinstance(role, dict):
        return []
    avail = available_tools()
    visible = visible_tool_names(identity)
    out = []
    for name in role.get("tools") or []:
        if name not in visible:
            continue
        tool = avail.get(name)
        if tool is None:
            continue
        out.append(execution_guard(tool, identity))
    return out

def _registry_signature() -> tuple:
    meta = _pack_tool_meta()
    return (tuple(_constants.SAFE_PACK_TOOL_NAMES),
            tuple(sorted((name, pack.get("name", ""),
                          tuple(pack.get("allowed_roles") or []),
                          tuple(pack.get("allowed_departments") or []))
                         for name, pack in meta.items())))

def role_tools(definition: dict, role_id: str, identity: usage.Identity) -> list:
    """带缓存的角色工具集（键 = 定义 hash + 角色 id + 身份四元组，缓存只存工具名）。"""
    key = (_constants.definition_hash(definition), role_id, identity.username, identity.role,
           identity.department, identity.auth_source)
    sig = _registry_signature()
    with _CACHE_LOCK:
        cached = _TOOL_CACHE.get(key)
    if cached is not None and cached[0] == sig:
        names = cached[1]
    else:
        role = next((r for r in definition.get("roles") or []
                     if isinstance(r, dict) and r.get("id") == role_id), None)
        bound = tools_for_role(role or {}, identity) if role else []
        names = tuple(t.name for t in bound)
        with _CACHE_LOCK:
            if len(_TOOL_CACHE) >= _CACHE_MAX:
                _TOOL_CACHE.pop(next(iter(_TOOL_CACHE)))
            _TOOL_CACHE[key] = (sig, names)
    avail = available_tools()
    current_meta = _pack_tool_meta()
    out = []
    for name in names:
        tool = avail.get(name)
        if tool is None:
            continue
        pack = current_meta.get(name)
        if pack is not None and custom_tools.pack_scope_denied(
                pack.get("name", ""), pack.get("allowed_roles") or [],
                pack.get("allowed_departments") or [],
                role=identity.role, department=identity.department):
            continue
        out.append(execution_guard(tool, identity))
    return out
