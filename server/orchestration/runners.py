"""orchestration.runners: 从 server/orchestration.py 等价拆出。"""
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

import server.orchestration.attachments as _attachments
import server.orchestration.constants as _constants
import server.orchestration.definitions as _definitions
import server.orchestration.execution as _execution
import server.orchestration.instances as _instances

async def run_orchestration(name: str, task: str = "",
                            params: dict | None = None,
                            attachments: list | None = None) -> str:
    """按已创建的编排定义执行一次多角色流程（工具入口，4.1 起支持参数）。"""
    if STATE.llm is None:
        return "多角色编排需要真实模型支持（当前为 Mock 模式）"
    identity = _definitions._identity_from_context()
    resolved = _definitions.resolve_definition(name, identity)
    if resolved["status"] != "ok":
        return f"编排未执行：{resolved['error']}"
    loaded = _definitions.load_definition(resolved["path"])
    if loaded["status"] != "ok":
        return f"编排未执行：定义校验失败（{loaded['error']}）"
    definition = loaded["definition"]
    values, perr = _definitions._resolve_trigger_params(definition, params)
    if perr:
        return f"编排未执行：{perr}"
    task_attachments = _attachments._prepare_attachments(
        attachments, identity,
        extra_refs=_attachments._collect_attachment_refs(task, values))
    template = definition.get("task_template")
    if task and task.strip():
        final_task = task  # 显式任务优先于模板
    elif isinstance(template, str) and template.strip():
        final_task = _definitions.render_task_template(template, values)
    else:
        return "编排未执行：需要提供任务描述（task），或定义包含 task_template"
    instance_id = _instances.create_instance_row(definition, identity, values, loaded["hash"])

    async def _emit_progress(*, step: str, step_index: int, total_steps: int,
                             status: str, detail: str = "") -> None:
        # 尽力而为：脱离 runnable 上下文（如直接调用/测试路径）时吞掉异常
        try:
            await adispatch_custom_event(_constants.WF_PROGRESS_EVENT, {
                "instance_id": instance_id or "",
                "definition": definition.get("name", ""),
                "step": step, "step_index": step_index,
                "total_steps": total_steps, "status": status, "detail": detail})
        except Exception as e:
            logger.debug("[orchestration] 进度事件发送失败（%s），忽略",
                         type(e).__name__)

    task_token = usage.current_task.set(instance_id or "")
    try:
        if any(r.get("type") == "human"
               for r in (definition.get("roles") or [])):
            # 含人工节点：不能阻塞发起人的对话流（一步可能等数小时）。
            # 后台执行，进度与结果通过待办/通知触达各处理人。
            async def _background() -> None:
                token = usage.current_task.set(instance_id or "")
                try:
                    result = await _execution.execute(
                        definition, final_task, identity=identity,
                        session_id=usage.current_session.get(),
                        generation=usage.current_generation.get(),
                        run_id=usage.current_run.get(), llm=STATE.llm,
                        params=values, attachments=task_attachments,
                        instance_id=instance_id)
                except Exception:
                    logger.exception("[orchestration] 后台流程执行异常 name=%s",
                                     definition.get("name"))
                    _instances.finish_instance_row(instance_id, status="failed")
                    return
                finally:
                    usage.current_task.reset(token)
                _finish_from_result(result, instance_id)

            asyncio.create_task(_background())
            return (f"流程已启动：{definition.get('name')}"
                    f"（实例 {instance_id or '未登记'}）。"
                    "该流程含人工节点，已按步骤通知处理人；"
                    "处理人在对话中回复即可推进，全部结束后会通知相关人员。")
        result = await _execution.execute(
            definition, final_task, identity=identity,
            session_id=usage.current_session.get(),
            generation=usage.current_generation.get(),
            run_id=usage.current_run.get(), llm=STATE.llm,
            on_progress=_emit_progress, params=values,
            attachments=task_attachments, instance_id=instance_id)
    finally:
        usage.current_task.reset(task_token)
    return _finish_from_result(result, instance_id)

def _finish_from_result(result: dict, instance_id: str | None) -> str:
    """回写实例终局并生成用户文案（手动/自动触发共用）。"""
    if result["ok"]:
        _instances.finish_instance_row(instance_id, status="completed",
                            outputs=result.get("outputs"),
                            summary=result.get("summary", ""))
    else:
        aborted = bool(result.get("aborted"))
        rejected = bool(result.get("rejected"))
        _instances.finish_instance_row(
            instance_id,
            status=("rejected" if rejected
                    else ("aborted" if aborted else "failed")),
            failed_step=result.get("failed_step", ""),
            error=result.get("error", ""),
            # AC7：栅栏中止无产出留存——中止前的部分产出也不回写实例
            outputs=None if aborted else result.get("outputs"),
            summary="" if aborted else result.get("summary", ""))
    suffix = f"\n实例 ID：{instance_id}" if instance_id else ""
    if not result["ok"]:
        if result.get("rejected"):
            return f"{result.get('error') or '流程已被驳回'}" + suffix
        step = f"步骤「{result['failed_step']}」" if result["failed_step"] else ""
        return f"多角色编排执行失败{step}（{result['error']}）" + suffix
    return (f"多角色编排完成：定义「{result['name']}」（v{result['version']}），"
            f"{len(result['outputs'])} 个产出节点，"
            f"{len(result['findings'])} 个并行子任务。\n"
            f"子任务清单：{json.dumps(result['subtasks'], ensure_ascii=False)}\n\n"
            f"{result['summary']}" + suffix)

async def run_triggered(name: str, params: dict, identity: usage.Identity, *,
                        trigger_source: str = "scheduled",
                        schedule_id: str = "", trigger_id: str = "",
                        planned_at: float | None = None,
                        event: dict | None = None,
                        run_id: str | None = None) -> str:
    """自动触发执行入口（4.2）：复用 run_orchestration 语义。

    与手动触发的差异：身份显式下传（触发时重解析的创建者当前身份）、
    session_id=""/generation=None（check_fence 对空会话直接跳过，自动实例
    不绑会话删除生命周期，无栅栏 aborted 路径）、无进度事件（无 SSE 监听）。
    event 仅允许白名单变量（event_path/event_id/event_uploader）参与模板渲染，
    不写入 params/实例 params_json（历史可复现）。每次执行独立 run_id（调用方
    下传或自生成），实例行与执行上下文同源（计量/日志/实例可串联）；终态
    查询与取消补偿按 run_id 精确定位（P2-1）。
    """
    if not isinstance(identity, usage.Identity):
        return "自动触发未执行：身份无效"
    if STATE.llm is None:
        return "自动触发未执行：需要真实模型支持（当前为 Mock 模式）"
    resolved = _definitions.resolve_definition(name, identity)
    if resolved["status"] != "ok":
        return f"自动触发未执行：{resolved['error']}"
    loaded = _definitions.load_definition(resolved["path"])
    if loaded["status"] != "ok":
        return f"自动触发未执行：定义校验失败（{loaded['error']}）"
    definition = loaded["definition"]
    values, perr = _definitions._resolve_trigger_params(definition, params)
    if perr:
        return f"自动触发未执行：{perr}"
    template = definition.get("task_template")
    if not (isinstance(template, str) and template.strip()):
        return "自动触发未执行：定义缺少 task_template"
    render_values = dict(values)
    if isinstance(event, dict):
        for key in _constants.RESERVED_TEMPLATE_VARS:
            if key in event:
                render_values[key] = str(event[key])
    final_task = _definitions.render_task_template(template, render_values)
    rid = run_id or ("wfr-" + secrets.token_hex(6))
    instance_id = _instances.create_instance_row(
        definition, identity, values, loaded["hash"],
        trigger_source=trigger_source, schedule_id=schedule_id,
        trigger_id=trigger_id, planned_at=planned_at,
        session_id="", run_id=rid)
    task_token = usage.current_task.set(instance_id or "")
    try:
        result = await _execution.execute(definition, final_task, identity=identity,
                                session_id="", generation=None, run_id=rid,
                                llm=STATE.llm, params=values,
                                instance_id=instance_id)
    finally:
        usage.current_task.reset(task_token)
    return _finish_from_result(result, instance_id)

def _format_params_line(params) -> str:
    if not isinstance(params, list):
        return ""
    parts = []
    for p in params:
        if not isinstance(p, dict):
            continue
        seg = f"{p.get('name', '?')}（{p.get('type', 'string')}"
        if p.get("required"):
            seg += "，必填"
        if "default" in p:
            seg += f"，默认：{p['default']}"
        parts.append(seg + "）")
    return "；".join(parts)

def list_orchestrations() -> str:
    """列举当前身份可见的编排定义（名称/版本/描述/参数声明/归属）。

    可见性：user = 本人个人定义 + 全局；approver/admin = 全局 + 全部个人；
    开放模式 = 仅全局（与 list_custom_tools 同口径）。
    """
    identity = _definitions._identity_from_context()
    show_all_personal = False
    personal_scope: str | None = None
    if auth.enabled():
        if identity.role in ("approver", "admin"):
            show_all_personal = True
        elif identity.role == "user" and identity.username \
                and identity.username != "anonymous":
            personal_scope = config.user_scope(identity.username)

    entries: list[tuple[str, dict]] = []  # (归属标签, 定义)
    # 列举只展示可执行定义（load_definition 校验通过）：语法或语义无效均跳过
    for path in sorted(Path(config.ORCHESTRATIONS_DIR).glob("*.yaml")):
        loaded = _definitions.load_definition(path)
        if loaded["status"] == "ok":
            entries.append(("全局", loaded["definition"]))
    personal_root = Path(config.PERSONAL_ORCHESTRATIONS_DIR)
    if show_all_personal and personal_root.exists():
        for sub in sorted(personal_root.iterdir()):
            if not sub.is_dir():
                continue
            for path in sorted(sub.glob("*.yaml")):
                loaded = _definitions.load_definition(path)
                if loaded["status"] == "ok":
                    entries.append((f"个人（{sub.name}）", loaded["definition"]))
    elif personal_scope:
        sub = personal_root / personal_scope
        if sub.exists():
            for path in sorted(sub.glob("*.yaml")):
                loaded = _definitions.load_definition(path)
                if loaded["status"] == "ok":
                    entries.append((f"个人（{personal_scope}）",
                                    loaded["definition"]))

    if not entries:
        return "当前没有可用的编排定义（可用 create_orchestration 工具创建）。"
    lines = []
    for scope_label, data in entries:
        name = data.get("name", "?")
        version = data.get("version", "1")
        desc = data.get("description") or ""
        line = f"- {name}（v{version}，{scope_label}）"
        if desc:
            line += f"：{desc}"
        if data.get("params"):
            line += f"\n  参数：{_format_params_line(data.get('params'))}"
        lines.append(line)
    return "\n".join(lines)

def list_workflow_instances(definition_name: str = "", limit: int = 20) -> str:
    """按身份查流程实例历史（user 仅本人；approver/admin 与开放模式全部）。"""
    identity = _definitions._identity_from_context()
    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 20
    limit = max(1, min(limit, 100))
    try:
        with _instances._WF_LOCK:
            conn = _instances._wf_connect()
            try:
                _instances._wf_ensure_schema(conn)
                conn.row_factory = sqlite3.Row
                where: list[str] = []
                args: list = []
                if definition_name:
                    where.append("definition_name = ?")
                    args.append(definition_name)
                if auth.enabled() and identity.role == "user":
                    where.append("initiator = ?")
                    args.append(identity.username or "")
                sql = "SELECT * FROM workflow_instances"
                if where:
                    sql += " WHERE " + " AND ".join(where)
                sql += " ORDER BY started_at DESC LIMIT ?"
                args.append(limit)
                rows = conn.execute(sql, args).fetchall()
            finally:
                conn.close()
    except Exception as e:
        logger.error("[orchestration] 实例历史查询失败（%s）", type(e).__name__)
        return "流程实例查询失败，请稍后重试"
    if not rows:
        return "暂无流程实例历史。"
    lines = []
    for r in rows:
        started = time.strftime("%Y-%m-%d %H:%M", time.localtime(r["started_at"]))
        line = (f"- {r['instance_id']} {r['definition_name']}"
                f"（v{r['definition_version']}）[{r['status']}]"
                f" 发起者：{r['initiator']} 开始：{started}")
        if r["trigger_source"] != "manual":
            line += f" 触发：{r['trigger_source']}"
        lines.append(line)
    return "\n".join(lines)
