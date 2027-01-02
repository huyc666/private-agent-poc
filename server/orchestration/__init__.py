"""server.orchestration 兼容 facade（v0.68）；仅重导出，不含业务逻辑。"""

from .._facade import install_facade

from .constants import asyncio, hashlib, json, logging, os, re, secrets, sqlite3, threading, time, Path, yaml, adispatch_custom_event, HumanMessage, SystemMessage, StructuredTool, audit, auth, config, custom_tools, db, file_assets, instance, packs, sessions, tools_builtin, usage, logger

EXPORTS: dict[str, tuple[str, ...]] = {
    "constants": (
        "ATTACHMENT_PREVIEW_CHARS", "DRAFT_TOOL_ALLOWLIST", "FORBIDDEN_TOOL_NAMES",
        "GLOBAL_MAX_PARALLEL", "INSTANCE_ERROR_TRUNCATE", "INSTANCE_OUTPUT_TRUNCATE",
        "INSTANCE_SUMMARY_TRUNCATE", "MAX_DOC_CHARS", "MAX_DRAFTS_PER_SCOPE",
        "MAX_DRAFT_YAML_BYTES", "MAX_FANOUT_LIMIT", "MAX_GENERATION_NOTES", "MAX_MODEL_CALLS",
        "MAX_PARAM_VALUE_LEN", "MAX_PROMPT_LEN", "MAX_REQUIREMENTS_CHARS", "MAX_ROLES",
        "MAX_STEPS", "MAX_TASK_ATTACHMENTS", "ORCH_TAG", "RESERVED_TEMPLATE_VARS",
        "SAFE_BUILTIN_TOOL_NAMES", "SAFE_MCP_TOOL_NAMES", "SAFE_PACK_TOOL_NAMES",
        "STEP_DETAIL_TRUNCATE", "WF_PROGRESS_EVENT", "WORKER_TAG", "WORKER_TOOL_ROUNDS",
        "_ABS_PATH_RE", "_AGG_KEYS", "_Abort", "_BudgetAbort", "_DRAFT_ID_RE", "_FenceAbort",
        "_NAME_RE", "_PARAM_KEYS", "_PARAM_NAME_RE", "_PARAM_TYPES", "_ROLE_KEYS", "_STEP_KEYS",
        "_TEMPLATE_REF_RE", "_TOP_KEYS", "definition_hash", "STATE",
    ),
    "human_tasks": (
        "_APPLICANT_DEPARTMENT_TOKENS", "_HUMAN_TASKS", "_HUMAN_TASKS_LOCK",
        "_notify_workflow_done", "_workflow_participants", "cancel_human_task",
        "complete_human_task", "create_human_task", "get_human_task", "resolve_user_mapping",
        "wait_human_task",
    ),
    "attachments": (
        "_ATTACHMENT_REF_RE", "_PROCESS_LABEL_HINTS", "_attachment_scope", "_clip_attachments",
        "_clip_display", "_clip_params", "_clip_prior_steps", "_collect_attachment_refs",
        "_display_value", "_hint_in_focus", "_prepare_attachments", "_read_upload_attachment",
        "_request_display",
    ),
    "tools": (
        "_CACHE_LOCK", "_CACHE_MAX", "_TOOL_CACHE", "_bind_identity", "_builtin_tool",
        "_deny_text", "_is_known_tool_name", "_is_safe_tool_name", "_known_builtin_tool_names",
        "_known_pack_tool_names", "_pack_tool_meta", "_registry_signature", "available_tools",
        "execution_guard", "role_tools", "tools_for_role", "visible_tool_names",
    ),
    "drafts": (
        "_CONFIRM_DONE", "_CONFIRM_DONE_LOCK", "_CONFIRM_DONE_MAX", "_CONFIRM_DONE_TTL",
        "_DRAFT_DETAIL_FIELDS", "_DRAFT_SYSTEM_PROMPT", "_DRAFT_WRITE_LOCK", "_YAML_BLOCK_RE",
        "_do_confirm", "_do_discard", "_draft_detail_payload", "_draft_dir", "_draft_messages",
        "_draft_paths", "_draft_scope", "_draft_source_path", "_draft_summary",
        "_draft_whitelist_violations", "_drafts_root", "_find_draft", "_invoke_draft_llm",
        "_iter_draft_scopes", "_mark_confirm_done", "_pending_draft_count", "_read_draft_meta",
        "_resolve_doc_path", "_role_tools_matrix", "_split_draft_output",
        "_target_definition_path", "confirm_draft", "confirm_orchestration_draft", "discard_draft",
        "discard_orchestration_draft", "draft_orchestration_from_doc", "get_draft_detail",
        "list_drafts", "list_orchestration_drafts",
    ),
    "execution": (
        "_Context", "_GuardedLLM", "_content_of", "_current_step_id", "_empty_output_note",
        "_failure", "_parse_fanout", "_run_direct", "_run_parallel", "_run_react",
        "_step_messages", "_system_prompt", "execute",
    ),
    "instances": (
        "_INSTANCE_FLOW_SQL", "_STEP_PROGRESS_STATUS", "_WF_LOCK", "_flow_from_row",
        "_initial_step_states", "_new_instance_id", "_parse_step_states", "_wf_connect",
        "_wf_ensure_schema", "abort_instance_for_run", "can_view_instance_flow",
        "create_instance_row", "finish_instance_row", "get_instance_flow",
        "instance_status_for_run", "list_instance_flows", "update_instance_step",
    ),
    "definitions": (
        "_abs_path_in", "_identity_from_context", "_param_value_ok", "_resolve_trigger_params",
        "_target_dir", "_unknown_fields", "_validate_params_block", "_validate_user_mapping",
        "_write_scope", "create_orchestration", "load_definition", "load_definition_text",
        "render_task_template", "resolve_definition", "save_definition", "validate_definition",
    ),
    "runners": (
        "_finish_from_result", "_format_params_line", "list_orchestrations",
        "list_workflow_instances", "run_orchestration", "run_triggered",
    ),
}

install_facade(__name__, EXPORTS)
