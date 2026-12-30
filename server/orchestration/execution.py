"""orchestration.execution: 从 server/orchestration.py 等价拆出。"""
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
from langchain_core.runnables import Runnable
from langchain_core.tools import StructuredTool

from .. import (audit, auth, config, custom_tools, db, file_assets,
                instance, packs, sessions, tools_builtin, usage)
from ..state import STATE

logger = logging.getLogger(__name__)

import server.orchestration.attachments as _attachments
import server.orchestration.constants as _constants
import server.orchestration.definitions as _definitions
import server.orchestration.human_tasks as _human_tasks
import server.orchestration.instances as _instances
import server.orchestration.tools as _tools

class _GuardedLLM(Runnable):
    """每次模型调用前重设身份快照并校验代际（含 bind_tools 后的运行链）。"""

    def __init__(self, inner, ctx: "_Context"):
        self._inner = inner
        self._ctx = ctx

    def invoke(self, input, config=None, **kwargs):
        self._ctx.before_model_call()
        return self._inner.invoke(input, config=config, **kwargs)

    async def ainvoke(self, input, config=None, **kwargs):
        self._ctx.before_model_call()
        return await self._inner.ainvoke(input, config=config, **kwargs)

    def bind_tools(self, tools, **kwargs):
        return _GuardedLLM(self._inner.bind_tools(tools, **kwargs), self._ctx)

    def __getattr__(self, name):
        return getattr(self._inner, name)

class _Context:
    def __init__(self, *, identity, session_id, generation, run_id):
        self.identity = identity
        self.session_id = session_id
        self.generation = generation
        self.run_id = run_id
        self.calls = 0

    def bind(self):
        _tools._bind_identity(self.identity, self.session_id, self.run_id)

    def check_fence(self):
        if self.generation is None or not self.session_id:
            return
        if not sessions.fence_ok(self.session_id, self.generation):
            raise _constants._FenceAbort("会话已被删除或代际已变更，编排中止")

    def before_model_call(self):
        self.bind()
        self.check_fence()
        self.take_call()

    def take_call(self):
        if self.calls >= _constants.MAX_MODEL_CALLS:
            raise _constants._BudgetAbort(f"编排模型调用次数已达上限（{_constants.MAX_MODEL_CALLS}），已中止")
        self.calls += 1

def _system_prompt(role: dict, identity: usage.Identity) -> str:
    prompt = str(role.get("prompt") or "")
    try:
        fragments = packs.prompt_fragments(
            identity.role, identity.department) if identity.role else ""
    except Exception as e:
        logger.error(f"[orchestration] 注入包提示片段失败: {e}")
        fragments = ""
    if fragments:
        return f"{prompt}\n\n{fragments}"
    return prompt

def _empty_output_note(ref: str) -> str:
    """空产出显式标记（5.2）：下游可区分「上游无产出」与「未引用上游」。"""
    return f"【上游步骤 {ref} 输出为空】（没有可用产出，请基于其余信息继续）"

def _step_messages(role: dict, identity: usage.Identity, task: str,
                   outputs: dict, inputs: list, extra: str = "") -> list:
    user = f"总任务：{task}"
    for ref in inputs or []:
        text = outputs.get(ref)
        if isinstance(text, str) and text.strip():
            user += f"\n\n【上游步骤 {ref} 输出】\n{text}"
        else:
            user += f"\n\n{_empty_output_note(ref)}"
    if extra:
        user += f"\n\n{extra}"
    return [SystemMessage(content=_system_prompt(role, identity)),
            HumanMessage(content=user)]

def _parse_fanout(text: str, limit: int, task: str) -> list[str]:
    m = re.search(r"\[.*\]", text or "", re.DOTALL)
    if m:
        try:
            qs = json.loads(m.group(0))
            if isinstance(qs, list):
                out = [str(q).strip() for q in qs if str(q).strip()]
                if out:
                    return out[:limit]
        except json.JSONDecodeError:
            pass
    lines = [l.strip(" \t-•*0123456789.、") for l in (text or "").splitlines()]
    lines = [l for l in lines if len(l) > 4]
    return lines[:limit] or [task]

def _content_of(response) -> str:
    text = getattr(response, "content", response)
    if not isinstance(text, str):
        text = str(text)
    return text

async def _run_direct(ctx: _Context, llm, messages: list) -> str:
    guarded = _GuardedLLM(llm, ctx)
    resp = await guarded.ainvoke(messages, config={"tags": [_constants.ORCH_TAG]})
    return _content_of(resp)

async def _run_react(ctx: _Context, llm, tools: list, messages: list) -> str:
    from langgraph.prebuilt import create_react_agent

    agent = create_react_agent(_GuardedLLM(llm, ctx), tools)
    result = await agent.ainvoke(
        {"messages": messages},
        config={"recursion_limit": _constants.WORKER_TOOL_ROUNDS * 2 + 2,
                "tags": [_constants.ORCH_TAG, _constants.WORKER_TAG]},
    )
    return _content_of(result["messages"][-1])

def _failure(definition: dict, hash_value: str, *, error: str,
             failed_step: str = "", outputs: dict | None = None,
             findings: list | None = None, subtasks: list | None = None,
             aborted: bool = False, rejected: bool = False) -> dict:
    return {
        "ok": False,
        "name": definition.get("name", "") if isinstance(definition, dict) else "",
        "version": str(definition.get("version", "1")) if isinstance(definition, dict) else "",
        "hash": hash_value,
        "outputs": outputs or {},
        "findings": findings or [],
        "subtasks": subtasks or [],
        "summary": "",
        "completed": False,
        "failed_step": failed_step,
        "error": error,
        "aborted": aborted,
        "rejected": rejected,
    }

async def execute(definition: dict, task: str, *, identity: usage.Identity,
                  session_id: str = "", generation: int | None = None,
                  run_id: str | None = None, llm=None, on_progress=None,
                  params: dict | None = None,
                  attachments: list[dict] | None = None,
                  instance_id: str | None = None) -> dict:
    """执行一份定义。所有失败都以结构化结果返回，不抛裸异常。

    on_progress（4.1）：可选异步回调，关键字参数 (step, step_index,
    total_steps, status, detail)，在每步（含并行步骤整体与 aggregate）的
    start/end/fail 时点调用；回调异常只记日志，绝不影响执行结果。
    """
    if not isinstance(identity, usage.Identity):
        return _failure({}, "", error="编排需要显式身份快照，已拒绝")
    # 纯人工流程不执行任何工具代码：沙箱不可达不应挡住人工审批链路，
    # 仅当确有待执行的工具（非 human 角色声明了 tools）时才 fail-closed。
    needs_tools = isinstance(definition, dict) and any(
        isinstance(r, dict) and r.get("type") != "human" and r.get("tools")
        for r in (definition.get("roles") or []))
    if needs_tools and custom_tools.exec_mode() == "sandbox-down":
        return _failure(definition if isinstance(definition, dict) else {}, "",
                        error="沙箱不可达（fail-closed），编排未启动")

    errors = _definitions.validate_definition(definition) if isinstance(definition, dict) else ["定义必须是对象"]
    hash_value = _constants.definition_hash(definition) if isinstance(definition, dict) else ""
    if errors:
        return _failure(definition if isinstance(definition, dict) else {}, hash_value,
                        error="；".join(errors))

    use_llm = llm if llm is not None else STATE.llm
    if use_llm is None:
        return _failure(definition, hash_value, error="编排需要真实模型支持（当前为 Mock 模式）")

    ctx = _Context(identity=identity, session_id=session_id,
                   generation=generation,
                   run_id=run_id if run_id is not None else usage.current_run.get())
    ctx.bind()
    outputs: dict[str, str] = {}
    findings: list = []
    subtasks: list = []
    participants: set[str] = set()
    failed_step = ""
    total_steps = len(definition["steps"]) + (1 if definition.get("aggregate") else 0)

    async def _progress(step_id: str, index: int, status: str, detail: str = "",
                        *, assignees: list[str] | None = None,
                        decision: str | None = None,
                        actor: str | None = None,
                        step_detail: str | None = None,
                        step_status: str = ""):
        _instances.update_instance_step(
            instance_id, step_id,
            status=step_status or _instances._STEP_PROGRESS_STATUS.get(status, ""),
            decision=decision, actor=actor, assignees=assignees,
            detail=step_detail if step_detail is not None else detail)
        if on_progress is None:
            return
        try:
            await on_progress(step=step_id, step_index=index,
                              total_steps=total_steps, status=status, detail=detail)
        except Exception as e:
            logger.warning("[orchestration] 进度回调失败（%s），忽略",
                           type(e).__name__)

    try:
        for step_index, step in enumerate(definition["steps"], start=1):
            sid = step["id"]
            failed_step = sid
            ctx.check_fence()
            ctx.bind()
            await _progress(sid, step_index, "start")
            try:
                role = next(r for r in definition["roles"] if r["id"] == step["role"])
                inputs = step.get("inputs") or []
                # 人工节点：暂停流程，等待用户在对话中完成操作
                if role.get("type") == "human":
                    users = _human_tasks.resolve_user_mapping(
                        role["user_mapping"], identity.department or "")
                    if not users:
                        # 组织映射落空时由管理员兜底，避免流程静默卡死
                        from .. import auth
                        users = [u for u in auth.list_users()
                                 if u.get("role") == "admin"]
                        if users:
                            logger.warning(
                                "[orchestration] 角色「%s」用户映射无匹配，"
                                "改由管理员兜底（%s）", role["id"],
                                "、".join(u["username"] for u in users))
                    if not users:
                        return _failure(
                            definition, hash_value,
                            error=f"人工角色「{role['id']}」的用户映射无匹配用户")
                    step_desc = step.get("description", sid)
                    workflow_name = definition.get("name", "")
                    prior_steps = [
                        {"step_id": prev["id"],
                         "description": prev.get("description", prev["id"]),
                         "result": outputs.get(prev["id"], "")}
                        for prev in definition["steps"][:step_index - 1]
                        if str(outputs.get(prev["id"], "")).strip()
                    ]
                    task_id = _human_tasks.create_human_task(
                        step_id=sid, role_id=role["id"], users=users,
                        inputs=outputs, session_id=session_id,
                        step_description=step_desc,
                        workflow_name=workflow_name,
                        request=_attachments._request_display(
                            definition, params, task, focus=step_desc),
                        params=params,
                        prior_steps=prior_steps,
                        attachments=attachments,
                        instance_id=instance_id or "")
                    # 发送通知
                    from .. import notifications
                    for user in users:
                        notifications.create_workflow_task(
                            session_id=session_id,
                            task_id=task_id,
                            owner_id=user["username"],
                            step_description=step_desc,
                            workflow_name=workflow_name)
                    logger.info(
                        f"[orchestration] 人工任务「{task_id}」已创建，"
                        f"等待用户操作（{len(users)} 人）")
                    await _progress(
                        sid, step_index, "waiting",
                        detail=(f"等待 {('、'.join(u['username'] for u in users))}"
                                f" 在对话中处理：{step_desc}"),
                        assignees=[u["username"] for u in users])
                    result = await _human_tasks.wait_human_task(task_id, timeout=3600.0)
                    done_task = _human_tasks.get_human_task(task_id)
                    if done_task and done_task.get("completed_by"):
                        participants.add(done_task["completed_by"])
                    if done_task and done_task.get("decision") == "reject":
                        error = f"流程在步骤「{sid}」被驳回：{result}"
                        _instances.update_instance_step(
                            instance_id, sid, status="rejected",
                            decision="reject",
                            actor=done_task.get("completed_by", ""),
                            detail=result)
                        _human_tasks._notify_workflow_done(participants, session_id,
                                              workflow_name, "rejected", error)
                        return _failure(
                            definition, hash_value, error=error,
                            failed_step=sid, outputs=outputs,
                            findings=findings, subtasks=subtasks,
                            aborted=True, rejected=True)
                    outputs[sid] = result
                    decision = (done_task or {}).get("decision", "approve")
                    await _progress(
                        sid, step_index, "end",
                        actor=(done_task or {}).get("completed_by", ""),
                        decision=decision,
                        step_status=("approved" if decision == "approve"
                                     else "completed"),
                        step_detail=result)
                    continue
                tools = _tools.role_tools(definition, step["role"], identity)
                if step.get("mode", "single") == "parallel":
                    src = step["fanout"]["from"]
                    fanout_limit = int(step["fanout"].get("limit", _constants.GLOBAL_MAX_PARALLEL))
                    # fanout.limit 决定子任务数量；全局硬顶只约束同时执行数
                    parse_limit = fanout_limit
                    concurrency = min(fanout_limit,
                                      int(definition.get("max_parallel", _constants.GLOBAL_MAX_PARALLEL)),
                                      _constants.GLOBAL_MAX_PARALLEL)
                    src_text = outputs.get(src, "")
                    subtasks = _parse_fanout(src_text, parse_limit, task)
                    # 5.2：来源空产出退回 [task] 时给出可见标记（兜底语义不变）
                    fanout_note = ""
                    if (not (isinstance(src_text, str) and src_text.strip())
                            and src not in inputs):
                        fanout_note = _empty_output_note(src)
                    findings_for_step = await _run_parallel(
                        ctx, use_llm, tools, role, identity, task, outputs,
                        inputs, subtasks, concurrency, fanout_note)
                    findings.extend(findings_for_step)
                    outputs[sid] = "\n\n".join(
                        f"【子任务】{f['subtask']}\n【结果】{f['result']}"
                        for f in findings_for_step)
                else:
                    messages = _step_messages(role, identity, task, outputs, inputs)
                    if tools:
                        out = await _run_react(ctx, use_llm, tools, messages)
                    else:
                        out = await _run_direct(ctx, use_llm, messages)
                    outputs[sid] = out
            except Exception:
                await _progress(sid, step_index, "fail")
                raise
            await _progress(sid, step_index, "end",
                            step_detail=outputs.get(sid, ""))

        aggregate = definition.get("aggregate")
        if aggregate:
            failed_step = "aggregate"
            agg_index = len(definition["steps"]) + 1
            await _progress("aggregate", agg_index, "start")
            try:
                role = next(r for r in definition["roles"]
                            if r["id"] == aggregate["role"])
                if role.get("type") == "human":
                    # 全人工流程：汇总必须来自真实处理结果，不能让模型以
                    # 人工角色口吻补写结论（否则等于模型替人收尾）。
                    summary = "\n".join(
                        f"- {sid}：{str(outputs.get(sid, '')).strip()[:500]}"
                        for sid in (aggregate.get("inputs") or []))
                else:
                    tools = _tools.role_tools(definition, aggregate["role"], identity)
                    messages = _step_messages(role, identity, task, outputs,
                                              aggregate.get("inputs") or [])
                    if tools:
                        summary = await _run_react(ctx, use_llm, tools, messages)
                    else:
                        summary = await _run_direct(ctx, use_llm, messages)
            except Exception:
                await _progress("aggregate", agg_index, "fail")
                raise
            outputs["aggregate"] = summary
            await _progress("aggregate", agg_index, "end",
                            step_detail=summary)
        else:
            summary = outputs.get(definition["steps"][-1]["id"], "")
        summary = summary or "（整合结果为空）"
    except _constants._FenceAbort as e:
        _human_tasks._notify_workflow_done(participants, session_id,
                              definition.get("name", ""), "aborted", str(e))
        return _failure(definition, hash_value, error=str(e),
                        failed_step=failed_step, outputs=outputs,
                        findings=findings, subtasks=subtasks, aborted=True)
    except _constants._BudgetAbort as e:
        _human_tasks._notify_workflow_done(participants, session_id,
                              definition.get("name", ""), "failed", str(e))
        return _failure(definition, hash_value, error=str(e),
                        failed_step=failed_step, outputs=outputs,
                        findings=findings, subtasks=subtasks)
    except Exception as e:
        failed_step = failed_step or _current_step_id(definition, outputs)
        logger.error(f"[orchestration] 执行失败（定义 {definition.get('name')}）: {e}")
        _human_tasks._notify_workflow_done(participants, session_id,
                              definition.get("name", ""), "failed",
                              f"{type(e).__name__}: {e}")
        return _failure(definition, hash_value,
                        error=f"编排执行失败（{type(e).__name__}）",
                        failed_step=failed_step, outputs=outputs,
                        findings=findings, subtasks=subtasks)

    _human_tasks._notify_workflow_done(participants, session_id,
                          definition.get("name", ""), "completed", summary)
    return {
        "ok": True,
        "name": definition["name"],
        "version": str(definition.get("version", "1")),
        "hash": hash_value,
        "outputs": outputs,
        "findings": findings,
        "subtasks": subtasks,
        "summary": summary,
        "completed": True,
        "failed_step": "",
        "error": "",
        "aborted": False,
        "rejected": False,
    }

def _current_step_id(definition: dict, outputs: dict) -> str:
    for step in definition.get("steps") or []:
        if step.get("id") not in outputs:
            return step.get("id", "")
    return "aggregate"

async def _run_parallel(ctx: _Context, llm, tools: list, role: dict,
                        identity: usage.Identity, task: str, outputs: dict,
                        inputs: list, subtasks: list[str],
                        concurrency: int, notice: str = "") -> list:
    """阶段内并行；峰值受 semaphore（已按双重上限取 min）约束。"""
    if not subtasks:
        return []
    sem = asyncio.Semaphore(max(1, concurrency))
    tasks = []

    async def _one(sub: str) -> dict:
        async with sem:
            ctx.check_fence()
            ctx.bind()
            extra = f"你负责的子任务：{sub}"
            if notice:
                extra = f"{notice}\n{extra}"
            messages = _step_messages(role, identity, task, outputs, inputs,
                                      extra=extra)
            out = await _run_react(ctx, llm, tools, messages)
            return {"step": role.get("id", ""), "subtask": sub, "result": out}

    for sub in subtasks:
        tasks.append(asyncio.create_task(_one(sub)))
    try:
        return list(await asyncio.gather(*tasks))
    except Exception:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
