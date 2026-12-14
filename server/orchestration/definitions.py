"""orchestration.definitions: 从 server/orchestration.py 等价拆出。"""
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
import server.orchestration.tools as _tools

def _abs_path_in(value) -> bool:
    if isinstance(value, str):
        return bool(_constants._ABS_PATH_RE.search(value))
    if isinstance(value, list):
        return any(_abs_path_in(v) for v in value)
    if isinstance(value, dict):
        return any(_abs_path_in(v) for v in value.values())
    return False

def _param_value_ok(ptype: str, value) -> bool:
    """参数值与声明类型是否匹配（bool 不是 int/float，严格区分）。"""
    if ptype == "string":
        return isinstance(value, str)
    if ptype == "int":
        return isinstance(value, int) and not isinstance(value, bool)
    if ptype == "float":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if ptype == "bool":
        return isinstance(value, bool)
    return False

def _validate_params_block(definition: dict, errors: list[str]) -> None:
    """校验 params/task_template（4.1）；错误追加进 errors。"""
    declared: set[str] = set()
    params = definition.get("params")
    if params is not None:
        if not isinstance(params, list) or not params:
            errors.append("params 必须是参数声明对象组成的非空列表")
        else:
            for i, p in enumerate(params):
                if not isinstance(p, dict):
                    errors.append(f"第 {i + 1} 个参数声明必须是对象")
                    continue
                unknown = sorted(set(p) - _constants._PARAM_KEYS)
                if unknown:
                    errors.append(f"参数声明包含未知字段：{', '.join(unknown)}")
                pname = p.get("name")
                label = pname if isinstance(pname, str) and pname else i + 1
                if not isinstance(pname, str) or not _constants._PARAM_NAME_RE.match(pname):
                    errors.append(f"参数名「{pname}」必须是 1~30 位小写字母/数字/"
                                  "下划线（slug）")
                elif pname in declared:
                    errors.append(f"参数名「{pname}」重复")
                else:
                    declared.add(pname)
                ptype = p.get("type", "string")
                if ptype not in _constants._PARAM_TYPES:
                    errors.append(f"参数「{label}」的类型非法"
                                  f"（仅 {'/'.join(_constants._PARAM_TYPES)}）")
                elif "default" in p and not _param_value_ok(ptype, p["default"]):
                    errors.append(f"参数「{label}」的 default 值与类型不符")
                elif ("default" in p and ptype == "string"
                      and len(p["default"]) > _constants.MAX_PARAM_VALUE_LEN):
                    errors.append(f"参数「{label}」的 default 超过 "
                                  f"{_constants.MAX_PARAM_VALUE_LEN} 字符上限")
                required = p.get("required", False)
                if not isinstance(required, bool):
                    errors.append(f"参数「{label}」的 required 必须是布尔值")
                desc = p.get("description")
                if desc is not None and not isinstance(desc, str):
                    errors.append(f"参数「{label}」的 description 必须是字符串")
    template = definition.get("task_template")
    if template is not None:
        if not isinstance(template, str) or not template.strip():
            errors.append("task_template 必须是非空字符串")
        else:
            for ref in sorted(set(_constants._TEMPLATE_REF_RE.findall(template))):
                if ref not in declared and ref not in _constants.RESERVED_TEMPLATE_VARS:
                    errors.append(f"task_template 引用了未声明参数「{ref}」")

def _unknown_fields(keys: set, label: str) -> str | None:
    """未知字段错误文案；混合类型键安全排序与字符串化（P2 整改，不抛异常）。"""
    unknown = sorted(keys, key=repr)
    if not unknown:
        return None
    names = ", ".join(k if isinstance(k, str) else repr(k) for k in unknown)
    return f"{label}包含未知字段：{names}"

def _validate_user_mapping(role_id: str, mapping: list) -> list[str]:
    """校验用户映射配置（人工角色专用）。
    部门+角色优先，可部门+用户名。返回错误列表（空=合法）。"""
    errors = []
    if not isinstance(mapping, list) or not mapping:
        errors.append(f"角色「{role_id}」的 user_mapping 必须是非空列表")
        return errors
    for i, item in enumerate(mapping):
        if not isinstance(item, dict):
            errors.append(f"角色「{role_id}」的 user_mapping 第 {i + 1} 项必须是对象")
            continue
        # 支持两种模式：role+department 或 username+department
        has_role = "role" in item
        has_username = "username" in item
        if not (has_role or has_username):
            errors.append(
                f"角色「{role_id}」的 user_mapping 第 {i + 1} 项缺少 role 或 username")
        if has_role and has_username:
            errors.append(
                f"角色「{role_id}」的 user_mapping 第 {i + 1} 项不能同时包含 role 和 username")
        if "department" in item and not isinstance(item["department"], str):
            errors.append(
                f"角色「{role_id}」的 user_mapping 第 {i + 1} 项 department 必须是字符串")
    return errors

def validate_definition(definition: dict) -> list[str]:
    """返回错误列表；空列表 = 可执行。错误文案不回显绝对路径。

    对任意 yaml.safe_load 结果保持 total：只返回错误，绝不抛异常（P2 整改）。
    """
    errors: list[str] = []
    if not isinstance(definition, dict):
        return ["定义必须是 YAML 对象"]

    err = _unknown_fields(set(definition) - _constants._TOP_KEYS, "定义")
    if err:
        errors.append(err)

    name = definition.get("name")
    if not isinstance(name, str) or not _constants._NAME_RE.match(name):
        errors.append("name 必须是 1~50 位小写字母/数字/连字符（slug）")

    version = definition.get("version", "1")
    if not isinstance(version, (str, int)) or not str(version).strip():
        errors.append("version 必须是非空字符串或数字")

    max_parallel = definition.get("max_parallel", _constants.GLOBAL_MAX_PARALLEL)
    if (not isinstance(max_parallel, int) or isinstance(max_parallel, bool)
            or max_parallel < 1):
        errors.append("max_parallel 必须是正整数")
    elif max_parallel > _constants.GLOBAL_MAX_PARALLEL:
        errors.append(f"max_parallel 超过全局上限 {_constants.GLOBAL_MAX_PARALLEL}")

    on_error = definition.get("on_error", "fail-fast")
    if on_error != "fail-fast":
        errors.append("on_error 仅支持 fail-fast（不自动重试）")

    _validate_params_block(definition, errors)

    roles = definition.get("roles")
    if not isinstance(roles, list) or not roles:
        errors.append("roles 必须是非空列表")
        roles = []
    elif len(roles) > _constants.MAX_ROLES:
        errors.append(f"角色数超过上限 {_constants.MAX_ROLES}")
    role_ids: set[str] = set()
    for i, role in enumerate(roles):
        if not isinstance(role, dict):
            errors.append(f"第 {i + 1} 个角色必须是对象")
            continue
        err = _unknown_fields(set(role) - _constants._ROLE_KEYS, "角色")
        if err:
            errors.append(err)
        rid = role.get("id")
        if not isinstance(rid, str) or not rid.strip():
            errors.append(f"第 {i + 1} 个角色缺少 id")
        elif rid in role_ids:
            errors.append(f"角色 id「{rid}」重复")
        else:
            role_ids.add(rid)
        # 人工角色扩展：type=human 时需要 user_mapping；type=llm（默认）时不需要
        role_type = role.get("type", "llm")
        if role_type not in ("llm", "human"):
            errors.append(f"角色「{rid or i + 1}」的 type 必须是 llm/human")
        if role_type == "human":
            user_mapping = role.get("user_mapping")
            if user_mapping is None:
                errors.append(f"角色「{rid or i + 1}」是人工角色，缺少 user_mapping")
            else:
                errors.extend(_validate_user_mapping(rid or str(i + 1), user_mapping))
        prompt = role.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            errors.append(f"角色「{rid or i + 1}」的 prompt 不能为空")
        elif len(prompt) > _constants.MAX_PROMPT_LEN:
            errors.append(f"角色「{rid or i + 1}」的 prompt 超过 {_constants.MAX_PROMPT_LEN} 字")
        tools = role.get("tools", [])
        if not isinstance(tools, list) or any(not isinstance(t, str) for t in tools):
            errors.append(f"角色「{rid or i + 1}」的 tools 必须是字符串列表")
            tools = []
        for tool_name in tools:
            if tool_name in _constants.FORBIDDEN_TOOL_NAMES:
                errors.append(f"角色「{rid or i + 1}」声明了危险工具「{tool_name}」，"
                              "编排禁止使用")
            elif tool_name not in _tools.available_tools():
                label = rid or i + 1
                if _tools._is_safe_tool_name(tool_name):
                    # 白名单内但运行态未加载：排查方向是启用包 / 连接 MCP，不是改定义
                    errors.append(f"角色「{label}」声明的工具「{tool_name}」已登记但当前"
                                  "不可用，请检查包是否启用或 MCP 是否连接")
                elif _tools._is_known_tool_name(tool_name):
                    errors.append(f"角色「{label}」声明了不在编排安全清单内的工具"
                                  f"「{tool_name}」，编排禁止使用")
                else:
                    errors.append(f"角色「{label}」声明的工具「{tool_name}」不存在，"
                                  "请检查名称")

    steps = definition.get("steps")
    if not isinstance(steps, list) or not steps:
        errors.append("steps 必须是非空列表")
        steps = []
    elif len(steps) > _constants.MAX_STEPS:
        errors.append(f"步骤数超过上限 {_constants.MAX_STEPS}")

    seen_steps: set[str] = set()
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            errors.append(f"第 {i + 1} 个步骤必须是对象")
            continue
        err = _unknown_fields(set(step) - _constants._STEP_KEYS, "步骤")
        if err:
            errors.append(err)
        sid = step.get("id")
        if not isinstance(sid, str) or not sid.strip():
            errors.append(f"第 {i + 1} 个步骤缺少 id")
        elif sid in seen_steps:
            errors.append(f"步骤 id「{sid}」重复")
        else:
            seen_steps.add(sid)
        role = step.get("role")
        if not isinstance(role, str) or role not in role_ids:
            errors.append(f"步骤「{sid or i + 1}」引用了未定义角色「{role}」")
        mode = step.get("mode", "single")
        if mode not in ("single", "parallel"):
            errors.append(f"步骤「{sid or i + 1}」的 mode 必须是 single/parallel")
        description = step.get("description")
        if description is not None and not isinstance(description, str):
            errors.append(f"步骤「{sid or i + 1}」的 description 必须是字符串")
        inputs = step.get("inputs", [])
        if not isinstance(inputs, list) or any(not isinstance(x, str) for x in inputs):
            errors.append(f"步骤「{sid or i + 1}」的 inputs 必须是字符串列表")
            inputs = []
        for ref in inputs:
            if ref not in seen_steps or ref == sid:
                errors.append(f"步骤「{sid or i + 1}」的 inputs 只能引用前序步骤，"
                              f"「{ref}」非法")
        fanout = step.get("fanout")
        if mode == "parallel":
            if not isinstance(fanout, dict):
                errors.append(f"并行步骤「{sid or i + 1}」缺少 fanout")
            else:
                src = fanout.get("from")
                if (not isinstance(src, str) or src not in seen_steps
                        or src == sid):
                    errors.append(f"步骤「{sid or i + 1}」的 fanout 只能引用前序步骤")
                limit = fanout.get("limit", _constants.GLOBAL_MAX_PARALLEL)
                if (not isinstance(limit, int) or isinstance(limit, bool)
                        or limit < 1 or limit > _constants.MAX_FANOUT_LIMIT):
                    errors.append(f"步骤「{sid or i + 1}」的 fanout.limit 必须在 "
                                  f"1~{_constants.MAX_FANOUT_LIMIT}")
        elif fanout is not None:
            errors.append(f"串行步骤「{sid or i + 1}」不应声明 fanout")

    aggregate = definition.get("aggregate")
    if aggregate is not None:
        if not isinstance(aggregate, dict):
            errors.append("aggregate 必须是对象")
        else:
            err = _unknown_fields(set(aggregate) - _constants._AGG_KEYS, "aggregate")
            if err:
                errors.append(err)
            agg_role = aggregate.get("role")
            if not isinstance(agg_role, str) or agg_role not in role_ids:
                errors.append(f"aggregate 引用了未定义角色「{agg_role}」")
            agg_inputs = aggregate.get("inputs", [])
            if (not isinstance(agg_inputs, list)
                    or any(not isinstance(x, str) for x in agg_inputs)):
                errors.append("aggregate.inputs 必须是字符串列表")
                agg_inputs = []
            for ref in agg_inputs:
                if ref not in seen_steps:
                    errors.append(f"aggregate.inputs 只能引用已声明步骤，「{ref}」非法")

    if _abs_path_in(definition):
        errors.append("定义文本包含绝对路径（已拒绝，错误信息不回显原路径）")
    return errors

def load_definition_text(text: str) -> dict:
    """从 YAML 文本加载定义；任何异常都转成结构化错误。"""
    try:
        data = yaml.safe_load(text)
    except Exception as e:
        return {"status": "error", "error": f"YAML 解析失败（{type(e).__name__}）",
                "definition": None, "hash": ""}
    if not isinstance(data, dict):
        return {"status": "error", "error": "定义必须是 YAML 对象",
                "definition": None, "hash": ""}
    try:
        errors = validate_definition(data)
    except Exception as e:
        # 结构化兜底：validate_definition 应对任意 safe_load 结果保持 total，
        # 此为最后防线，不替代逐字段类型校验（P2 整改）
        errors = [f"定义校验异常（{type(e).__name__}）"]
    if errors:
        # 错误分支不计算内容哈希：畸形定义（如混合类型键）无法安全排序序列化
        return {"status": "error", "error": "；".join(errors),
                "definition": data, "hash": ""}
    return {"status": "ok", "error": "", "definition": data,
            "hash": _constants.definition_hash(data)}

def load_definition(path) -> dict:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except Exception as e:
        return {"status": "error", "error": f"读取定义失败（{type(e).__name__}）",
                "definition": None, "hash": ""}
    return load_definition_text(text)

def _target_dir(scope: str | None) -> Path:
    if scope is None:
        return Path(config.ORCHESTRATIONS_DIR)
    return Path(config.PERSONAL_ORCHESTRATIONS_DIR) / scope

def save_definition(definition: dict, scope: str | None = None) -> str:
    """纯落盘（存储层不做审批）；scope=None 为全局定义。"""
    target = _target_dir(scope)
    target.mkdir(parents=True, exist_ok=True)
    path = target / f"{definition['name']}.yaml"
    tmp = path.with_suffix(".yaml.tmp")
    tmp.write_text(yaml.safe_dump(definition, allow_unicode=True,
                                  sort_keys=False), encoding="utf-8")
    os.replace(tmp, path)
    return str(path)

def resolve_definition(name: str, identity: usage.Identity) -> dict:
    """按发起者可见范围解析定义文件：个人定义优先，其次全局。"""
    if not isinstance(name, str) or not _constants._NAME_RE.match(name):
        return {"status": "error", "error": "定义名不合法", "path": ""}
    if identity.role == "user" and auth.enabled() and identity.username \
            and identity.username != "anonymous":
        scope = config.user_scope(identity.username)
        personal = Path(config.PERSONAL_ORCHESTRATIONS_DIR) / scope / f"{name}.yaml"
        if personal.exists():
            return {"status": "ok", "error": "", "path": str(personal)}
    global_path = Path(config.ORCHESTRATIONS_DIR) / f"{name}.yaml"
    if global_path.exists():
        return {"status": "ok", "error": "", "path": str(global_path)}
    return {"status": "error", "error": f"编排定义「{name}」不存在或无权限", "path": ""}

def _identity_from_context() -> usage.Identity:
    snapshot = usage.current_identity.get()
    if isinstance(snapshot, usage.Identity):
        return snapshot
    # 非对话路径的一次性入口快照（之后全程显式下传，不再查表重建）
    role = auth.current_role()
    dept = auth.current_department()
    return usage.Identity(
        username=usage.current_user.get() or "anonymous",
        role=role, department=dept,
        auth_source="open" if not auth.enabled() else "local")

def render_task_template(template: str, values: dict) -> str:
    """单遍字面替换 {{参数名}}；不递归展开、不求值（唯一允许的模板例外）。"""
    return _constants._TEMPLATE_REF_RE.sub(
        lambda m: str(values.get(m.group(1), m.group(0))), template)

def _resolve_trigger_params(definition: dict,
                            params: dict | None) -> tuple[dict, str]:
    """触发参数校验：返回 (渲染值字典, 错误文案)；成功时错误为空串。

    缺必填/未知参数/类型不符/超长一律拒绝（fail-closed，不创建实例行）。
    """
    declared = definition.get("params") or []
    provided = {} if params is None else params  # falsy 非字典不得归一为 {}
    if not isinstance(provided, dict):
        return {}, "params 必须是参数名到值的对象"
    values: dict = {}
    for p in declared:
        name = p.get("name")
        if not isinstance(name, str):
            continue
        ptype = p.get("type", "string")
        if name in provided:
            value = provided[name]
            if not _param_value_ok(ptype, value):
                return {}, f"参数「{name}」类型不符（期望 {ptype}）"
            values[name] = value
        elif p.get("required"):
            return {}, f"缺少必填参数「{name}」"
        else:
            values[name] = p.get("default", "")
    # 长度上限对最终值统一生效：显式值与默认值同口径（防成本放大）
    for name, value in values.items():
        if isinstance(value, str) and len(value) > _constants.MAX_PARAM_VALUE_LEN:
            return {}, f"参数「{name}」的值超过 {_constants.MAX_PARAM_VALUE_LEN} 字符上限"
    unknown = sorted(set(provided) - set(values))
    if unknown:
        return {}, f"未知参数：{', '.join(unknown)}"
    return values, ""

def _write_scope(identity: usage.Identity) -> str | None:
    if identity.role == "user" and auth.enabled() and identity.username \
            and identity.username != "anonymous":
        return config.user_scope(identity.username)
    return None

async def create_orchestration(content: str, overwrite: bool = False) -> str:
    """创建编排定义：个人域自助；全局域走审批（职责分离沿用 v0.17.41）。"""
    loaded = load_definition_text(content)
    if loaded["status"] != "ok":
        return f"创建失败：{loaded['error']}"
    definition = loaded["definition"]
    name = definition["name"]
    identity = _identity_from_context()
    scope = _write_scope(identity)
    path = _target_dir(scope) / f"{name}.yaml"
    if path.exists() and not overwrite:
        return f"创建失败：编排定义「{name}」已存在（如需覆盖请显式确认）"

    def _do_write() -> str:
        # 审批窗口内可能已有同名文件；overwrite=False 时再次检查，避免静默覆盖
        if path.exists() and not overwrite:
            return f"创建失败：编排定义「{name}」已存在（如需覆盖请显式确认）"
        saved = save_definition(definition, scope)
        where = "个人域" if scope else "全局"
        return f"已创建{where}编排定义「{name}」（版本 {definition.get('version', '1')}）：{saved}"

    if scope is not None:
        return _do_write()
    # 全局定义审批门（graph 外/拒绝/异常一律 fail-closed，不落盘）
    from .. import approval
    return approval.require_approval(
        "create_orchestration",
        {"name": name, "version": str(definition.get("version", "1")),
         "roles": len(definition.get("roles") or []),
         "steps": len(definition.get("steps") or [])},
        "编排定义创建", _do_write)
