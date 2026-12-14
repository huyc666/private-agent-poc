"""server.orchestration 兼容 facade（v0.68）；仅重导出，不含业务逻辑。"""
import importlib
import sys
import types

from .attachments import (
    _ATTACHMENT_REF_RE, _PROCESS_LABEL_HINTS, _attachment_scope, _clip_attachments, _clip_display,
    _clip_params, _clip_prior_steps, _collect_attachment_refs, _display_value, _hint_in_focus,
    _prepare_attachments, _read_upload_attachment, _request_display
)
from .constants import (
    ATTACHMENT_PREVIEW_CHARS, DRAFT_TOOL_ALLOWLIST, FORBIDDEN_TOOL_NAMES, GLOBAL_MAX_PARALLEL, INSTANCE_ERROR_TRUNCATE,
    INSTANCE_OUTPUT_TRUNCATE, INSTANCE_SUMMARY_TRUNCATE, MAX_DOC_CHARS, MAX_DRAFTS_PER_SCOPE, MAX_DRAFT_YAML_BYTES,
    MAX_FANOUT_LIMIT, MAX_GENERATION_NOTES, MAX_MODEL_CALLS, MAX_PARAM_VALUE_LEN, MAX_PROMPT_LEN,
    MAX_REQUIREMENTS_CHARS, MAX_ROLES, MAX_STEPS, MAX_TASK_ATTACHMENTS, ORCH_TAG,
    RESERVED_TEMPLATE_VARS, SAFE_BUILTIN_TOOL_NAMES, SAFE_MCP_TOOL_NAMES, SAFE_PACK_TOOL_NAMES, STEP_DETAIL_TRUNCATE,
    WF_PROGRESS_EVENT, WORKER_TAG, WORKER_TOOL_ROUNDS, _ABS_PATH_RE, _AGG_KEYS,
    _Abort, _BudgetAbort, _DRAFT_ID_RE, _FenceAbort, _NAME_RE,
    _PARAM_KEYS, _PARAM_NAME_RE, _PARAM_TYPES, _ROLE_KEYS, _STEP_KEYS,
    _TEMPLATE_REF_RE, _TOP_KEYS, definition_hash
)
from .definitions import (
    _abs_path_in, _identity_from_context, _param_value_ok, _resolve_trigger_params, _target_dir,
    _unknown_fields, _validate_params_block, _validate_user_mapping, _write_scope, create_orchestration,
    load_definition, load_definition_text, render_task_template, resolve_definition, save_definition,
    validate_definition
)
from .drafts import (
    _CONFIRM_DONE, _CONFIRM_DONE_LOCK, _CONFIRM_DONE_MAX, _CONFIRM_DONE_TTL, _DRAFT_DETAIL_FIELDS,
    _DRAFT_SYSTEM_PROMPT, _DRAFT_WRITE_LOCK, _YAML_BLOCK_RE, _do_confirm, _do_discard,
    _draft_detail_payload, _draft_dir, _draft_messages, _draft_paths, _draft_scope,
    _draft_source_path, _draft_summary, _draft_whitelist_violations, _drafts_root, _find_draft,
    _invoke_draft_llm, _iter_draft_scopes, _mark_confirm_done, _pending_draft_count, _read_draft_meta,
    _resolve_doc_path, _role_tools_matrix, _split_draft_output, _target_definition_path, confirm_draft,
    confirm_orchestration_draft, discard_draft, discard_orchestration_draft, draft_orchestration_from_doc, get_draft_detail,
    list_drafts, list_orchestration_drafts
)
from .execution import (
    _Context, _GuardedLLM, _content_of, _current_step_id, _empty_output_note,
    _failure, _parse_fanout, _run_direct, _run_parallel, _run_react,
    _step_messages, _system_prompt, execute
)
from .human_tasks import (
    _APPLICANT_DEPARTMENT_TOKENS, _HUMAN_TASKS, _HUMAN_TASKS_LOCK, _notify_workflow_done, _workflow_participants,
    cancel_human_task, complete_human_task, create_human_task, get_human_task, resolve_user_mapping,
    wait_human_task
)
from .instances import (
    _INSTANCE_FLOW_SQL, _STEP_PROGRESS_STATUS, _WF_LOCK, _flow_from_row, _initial_step_states,
    _new_instance_id, _parse_step_states, _wf_connect, _wf_ensure_schema, abort_instance_for_run,
    can_view_instance_flow, create_instance_row, finish_instance_row, get_instance_flow, instance_status_for_run,
    list_instance_flows, update_instance_step
)
from .runners import (
    _finish_from_result, _format_params_line, list_orchestrations, list_workflow_instances, run_orchestration,
    run_triggered
)
from .tools import (
    _CACHE_LOCK, _CACHE_MAX, _TOOL_CACHE, _bind_identity, _builtin_tool,
    _deny_text, _is_known_tool_name, _is_safe_tool_name, _known_builtin_tool_names, _known_pack_tool_names,
    _pack_tool_meta, _registry_signature, available_tools, execution_guard, role_tools,
    tools_for_role, visible_tool_names
)
from .constants import asyncio, hashlib, json, logging, os, re, secrets, sqlite3, threading, time, Path, yaml, adispatch_custom_event, HumanMessage, SystemMessage, StructuredTool, audit, auth, config, custom_tools, db, file_assets, instance, packs, sessions, tools_builtin, usage, STATE, logger

_OWNERS = {
    "ATTACHMENT_PREVIEW_CHARS": "constants",
    "DRAFT_TOOL_ALLOWLIST": "constants",
    "FORBIDDEN_TOOL_NAMES": "constants",
    "GLOBAL_MAX_PARALLEL": "constants",
    "INSTANCE_ERROR_TRUNCATE": "constants",
    "INSTANCE_OUTPUT_TRUNCATE": "constants",
    "INSTANCE_SUMMARY_TRUNCATE": "constants",
    "MAX_DOC_CHARS": "constants",
    "MAX_DRAFTS_PER_SCOPE": "constants",
    "MAX_DRAFT_YAML_BYTES": "constants",
    "MAX_FANOUT_LIMIT": "constants",
    "MAX_GENERATION_NOTES": "constants",
    "MAX_MODEL_CALLS": "constants",
    "MAX_PARAM_VALUE_LEN": "constants",
    "MAX_PROMPT_LEN": "constants",
    "MAX_REQUIREMENTS_CHARS": "constants",
    "MAX_ROLES": "constants",
    "MAX_STEPS": "constants",
    "MAX_TASK_ATTACHMENTS": "constants",
    "ORCH_TAG": "constants",
    "RESERVED_TEMPLATE_VARS": "constants",
    "SAFE_BUILTIN_TOOL_NAMES": "constants",
    "SAFE_MCP_TOOL_NAMES": "constants",
    "SAFE_PACK_TOOL_NAMES": "constants",
    "STEP_DETAIL_TRUNCATE": "constants",
    "WF_PROGRESS_EVENT": "constants",
    "WORKER_TAG": "constants",
    "WORKER_TOOL_ROUNDS": "constants",
    "_ABS_PATH_RE": "constants",
    "_AGG_KEYS": "constants",
    "_APPLICANT_DEPARTMENT_TOKENS": "human_tasks",
    "_ATTACHMENT_REF_RE": "attachments",
    "_Abort": "constants",
    "_BudgetAbort": "constants",
    "_CACHE_LOCK": "tools",
    "_CACHE_MAX": "tools",
    "_CONFIRM_DONE": "drafts",
    "_CONFIRM_DONE_LOCK": "drafts",
    "_CONFIRM_DONE_MAX": "drafts",
    "_CONFIRM_DONE_TTL": "drafts",
    "_Context": "execution",
    "_DRAFT_DETAIL_FIELDS": "drafts",
    "_DRAFT_ID_RE": "constants",
    "_DRAFT_SYSTEM_PROMPT": "drafts",
    "_DRAFT_WRITE_LOCK": "drafts",
    "_FenceAbort": "constants",
    "_GuardedLLM": "execution",
    "_HUMAN_TASKS": "human_tasks",
    "_HUMAN_TASKS_LOCK": "human_tasks",
    "_INSTANCE_FLOW_SQL": "instances",
    "_NAME_RE": "constants",
    "_PARAM_KEYS": "constants",
    "_PARAM_NAME_RE": "constants",
    "_PARAM_TYPES": "constants",
    "_PROCESS_LABEL_HINTS": "attachments",
    "_ROLE_KEYS": "constants",
    "_STEP_KEYS": "constants",
    "_STEP_PROGRESS_STATUS": "instances",
    "_TEMPLATE_REF_RE": "constants",
    "_TOOL_CACHE": "tools",
    "_TOP_KEYS": "constants",
    "_WF_LOCK": "instances",
    "_YAML_BLOCK_RE": "drafts",
    "_abs_path_in": "definitions",
    "_attachment_scope": "attachments",
    "_bind_identity": "tools",
    "_builtin_tool": "tools",
    "_clip_attachments": "attachments",
    "_clip_display": "attachments",
    "_clip_params": "attachments",
    "_clip_prior_steps": "attachments",
    "_collect_attachment_refs": "attachments",
    "_content_of": "execution",
    "_current_step_id": "execution",
    "_deny_text": "tools",
    "_display_value": "attachments",
    "_do_confirm": "drafts",
    "_do_discard": "drafts",
    "_draft_detail_payload": "drafts",
    "_draft_dir": "drafts",
    "_draft_messages": "drafts",
    "_draft_paths": "drafts",
    "_draft_scope": "drafts",
    "_draft_source_path": "drafts",
    "_draft_summary": "drafts",
    "_draft_whitelist_violations": "drafts",
    "_drafts_root": "drafts",
    "_empty_output_note": "execution",
    "_failure": "execution",
    "_find_draft": "drafts",
    "_finish_from_result": "runners",
    "_flow_from_row": "instances",
    "_format_params_line": "runners",
    "_hint_in_focus": "attachments",
    "_identity_from_context": "definitions",
    "_initial_step_states": "instances",
    "_invoke_draft_llm": "drafts",
    "_is_known_tool_name": "tools",
    "_is_safe_tool_name": "tools",
    "_iter_draft_scopes": "drafts",
    "_known_builtin_tool_names": "tools",
    "_known_pack_tool_names": "tools",
    "_mark_confirm_done": "drafts",
    "_new_instance_id": "instances",
    "_notify_workflow_done": "human_tasks",
    "_pack_tool_meta": "tools",
    "_param_value_ok": "definitions",
    "_parse_fanout": "execution",
    "_parse_step_states": "instances",
    "_pending_draft_count": "drafts",
    "_prepare_attachments": "attachments",
    "_read_draft_meta": "drafts",
    "_read_upload_attachment": "attachments",
    "_registry_signature": "tools",
    "_request_display": "attachments",
    "_resolve_doc_path": "drafts",
    "_resolve_trigger_params": "definitions",
    "_role_tools_matrix": "drafts",
    "_run_direct": "execution",
    "_run_parallel": "execution",
    "_run_react": "execution",
    "_split_draft_output": "drafts",
    "_step_messages": "execution",
    "_system_prompt": "execution",
    "_target_definition_path": "drafts",
    "_target_dir": "definitions",
    "_unknown_fields": "definitions",
    "_validate_params_block": "definitions",
    "_validate_user_mapping": "definitions",
    "_wf_connect": "instances",
    "_wf_ensure_schema": "instances",
    "_workflow_participants": "human_tasks",
    "_write_scope": "definitions",
    "abort_instance_for_run": "instances",
    "available_tools": "tools",
    "can_view_instance_flow": "instances",
    "cancel_human_task": "human_tasks",
    "complete_human_task": "human_tasks",
    "confirm_draft": "drafts",
    "confirm_orchestration_draft": "drafts",
    "create_human_task": "human_tasks",
    "create_instance_row": "instances",
    "create_orchestration": "definitions",
    "definition_hash": "constants",
    "discard_draft": "drafts",
    "discard_orchestration_draft": "drafts",
    "draft_orchestration_from_doc": "drafts",
    "execute": "execution",
    "execution_guard": "tools",
    "finish_instance_row": "instances",
    "get_draft_detail": "drafts",
    "get_human_task": "human_tasks",
    "get_instance_flow": "instances",
    "instance_status_for_run": "instances",
    "list_drafts": "drafts",
    "list_instance_flows": "instances",
    "list_orchestration_drafts": "drafts",
    "list_orchestrations": "runners",
    "list_workflow_instances": "runners",
    "load_definition": "definitions",
    "load_definition_text": "definitions",
    "render_task_template": "definitions",
    "resolve_definition": "definitions",
    "resolve_user_mapping": "human_tasks",
    "role_tools": "tools",
    "run_orchestration": "runners",
    "run_triggered": "runners",
    "save_definition": "definitions",
    "tools_for_role": "tools",
    "update_instance_step": "instances",
    "validate_definition": "definitions",
    "visible_tool_names": "tools",
    "wait_human_task": "human_tasks",
}

class _FacadeModule(types.ModuleType):
    def __getattribute__(self, name):
        owners = types.ModuleType.__getattribute__(self, "_OWNERS")
        owner = owners.get(name)
        if owner:
            mod = importlib.import_module(f"server.orchestration.{owner}")
            return getattr(mod, name)
        return types.ModuleType.__getattribute__(self, name)

    def __setattr__(self, name, value):
        owner = _OWNERS.get(name)
        if owner:
            mod = importlib.import_module(f"server.orchestration.{owner}")
            setattr(mod, name, value)
        elif not name.startswith('__'):
            for mod_name in (('attachments', 'constants', 'definitions', 'drafts', 'execution', 'human_tasks', 'instances', 'runners', 'tools')):
                mod = importlib.import_module(f"server.orchestration.{mod_name}")
                if name in vars(mod):
                    setattr(mod, name, value)
        super().__setattr__(name, value)

sys.modules[__name__].__class__ = _FacadeModule
