"""24.7 公共接口与声明式兼容门面验收（v0.110）。

覆盖：声明式 EXPORTS 冻结映射、读委派活读、写转发 DeprecationWarning 与未声明名语义、
共享实现单点、测试补丁面 AST 守卫、独立导入、文档契约与无副作用导入。
"""
from __future__ import annotations

import ast
import importlib
import os
import re
import subprocess
import sys
import types
import warnings
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "server"
TESTS = ROOT / "tests"
PKGS = ("agent", "auth", "packs", "schedulers", "orchestration", "pack_draft")
UPPER_DEPS = ("server.routes", "server.main", "server.bootstrap")
REVERSE_DEPS = UPPER_DEPS + ("server.repositories",)

FROZEN: dict[str, dict[str, str]] = {
    "agent": {
        "FencedCheckpointer": "checkpointer",
        "STATE": "state",
        "_CITE_TAG": "streaming",
        "_COMPACT_CACHE_MAX": "state",
        "_INTERNAL_MODEL_TAGS": "streaming",
        "_SESSION_LOCKS_MAX": "state",
        "_SUMMARY_TMPL": "state",
        "_WF_PROGRESS_FIELDS": "streaming",
        "_WF_PROGRESS_NAME": "streaming",
        "_compact_cache": "state",
        "_delegate_async": "checkpointer",
        "_delegate_sync": "checkpointer",
        "_dynamic_prompt": "runtime",
        "_est_tokens": "compaction",
        "_extract_interrupt": "streaming",
        "_find_cut": "compaction",
        "_make_checkpointer": "checkpointer",
        "_msg_text": "compaction",
        "_open_postgres_checkpointer": "checkpointer",
        "_pre_model_hook": "compaction",
        "_rebuild_graph": "runtime",
        "_reload_lock": "state",
        "_session_locks": "state",
        "build_agent": "runtime",
        "close_checkpointer": "checkpointer",
        "load_mcp_tools": "runtime",
        "maybe_reload_custom_tools": "runtime",
        "parse_citations": "streaming",
        "prepare_compaction": "compaction",
        "session_lock": "state",
        "stream_reply": "streaming",
    },
    "auth": {
        "LOGIN_LOCK_SECONDS": "login",
        "LOGIN_MAX_FAILS": "login",
        "MIN_PASSWORD_LEN": "schema",
        "ROLES": "schema",
        "_LOGIN_FAILS_MAX": "login",
        "_PBKDF2_ITERATIONS": "schema",
        "_allowed_proxy_nets": "identity",
        "_connect": "schema",
        "_db_path": "schema",
        "_ensure_schema": "schema",
        "_hash": "schema",
        "_hash_password": "users",
        "_issue_token": "tokens",
        "_lock": "schema",
        "_login_lock": "login",
        "_parse_proxy_allowlist": "identity",
        "_users_lock": "schema",
        "_verify_password": "users",
        "add_user": "users",
        "bootstrap_admin": "users",
        "current_department": "identity",
        "current_role": "identity",
        "department_map": "users",
        "enabled": "identity",
        "generate_key": "schema",
        "list_users": "users",
        "login": "login",
        "logout": "tokens",
        "proxy_ip_allowed": "identity",
        "resolve_credential": "tokens",
        "resolve_identity": "identity",
        "resolve_key": "tokens",
        "resolve_token": "tokens",
        "revoke_user": "users",
        "rotate_user": "users",
        "set_department": "users",
        "set_password": "users",
        "set_role": "users",
        "sync_directory_user": "directory",
        "sync_directory_users": "directory",
        "user_by_name": "users",
    },
    "packs": {
        "CORE_VERSION": "store",
        "KB_NAME_PATTERN": "store",
        "NAME_PATTERN": "store",
        "SPEC_MAX_ENV_KEYS": "spec_io",
        "SPEC_MAX_SKILLS": "spec_io",
        "SPEC_MAX_TOOLS": "spec_io",
        "_DISABLED_SCHEMA": "registry",
        "_backfill_threshold_values": "spec_io",
        "_check_core_version": "store",
        "_disabled": "registry",
        "_disabled_db_connect": "registry",
        "_env_enabled": "registry",
        "_file_sig": "loader",
        "_infer_threshold_value": "spec_io",
        "_injected_env": "loader",
        "_is_legacy_pack_dir": "spec_io",
        "_load_pack_models": "spec_io",
        "_mark_shared_kb_tool_conflicts": "store",
        "_new_pack_info": "store",
        "_packs_dir": "store",
        "_parse_pack": "store",
        "_persist_disabled": "registry",
        "_rel_key": "loader",
        "_resolve_in_pack": "store",
        "_scan_cache": "store",
        "_threshold_count": "spec_io",
        "_threshold_number": "spec_io",
        "_toggle_pack": "registry",
        "_version_tuple": "store",
        "create_pack": "scaffold",
        "delete_pack": "scaffold",
        "disable_pack": "registry",
        "effective_env": "loader",
        "enable_pack": "registry",
        "enabled_packs": "registry",
        "invalidate_scan_cache": "store",
        "is_enabled": "registry",
        "is_legacy_pack": "spec_io",
        "list_packs": "registry",
        "load_disabled_packs": "registry",
        "load_pack_tools": "loader",
        "packs_signature": "loader",
        "prompt_fragments": "loader",
        "read_pack_as_spec": "spec_io",
        "register_pack_skills": "loader",
        "scan_packs": "store",
        "sign_pack": "scaffold",
        "write_pack_from_spec": "spec_io",
    },
    "schedulers": {
        "ATTEMPT_CAPACITY": "schema",
        "ATTEMPT_TRIM_RATIO": "schema",
        "MIN_INTERVAL_SECONDS": "schema",
        "RUN_LEASE_TTL": "schema",
        "SCHED_LOOP_INTERVAL": "schema",
        "STALE_RUNNING_GRACE": "schema",
        "_GATE": "runtime",
        "_GATE_LIMIT": "runtime",
        "_GATE_LOOP": "runtime",
        "_LOOP_TASK": "runtime",
        "_SCHED_LOCK": "schema",
        "_TASKS": "runtime",
        "_acquire_run": "claims",
        "_audit_failure": "claims",
        "_claim_common": "claims",
        "_connect": "schema",
        "_context_identity": "store",
        "_definition_dept_ok": "claims",
        "_dispatch": "runtime",
        "_ensure_columns": "schema",
        "_ensure_schema": "schema",
        "_event_vars": "claims",
        "_finish_attempt": "claims",
        "_fmt_ts": "store",
        "_gate": "runtime",
        "_has_legacy_stale": "claims",
        "_heartbeat_run": "claims",
        "_heartbeat_run_at": "claims",
        "_insert_attempt": "claims",
        "_job": "claims",
        "_load_for_claim": "claims",
        "_params_summary": "store",
        "_release_run": "claims",
        "_resolve_creator": "claims",
        "_run_gated": "runtime",
        "_task_done": "runtime",
        "_trim_attempts": "claims",
        "_visible_schedules": "store",
        "admin_list_attempts": "store",
        "admin_list_schedules": "store",
        "create_schedule": "store",
        "delete_schedule": "store",
        "dispatch_upload_event": "runtime",
        "execute_job": "executor",
        "is_running": "runtime",
        "list_schedules": "store",
        "list_trigger_attempts": "store",
        "multi_worker": "runtime",
        "on_file_uploaded": "claims",
        "process_due": "claims",
        "recover_orphaned_runs": "claims",
        "scheduler_loop": "runtime",
        "start_loop": "runtime",
        "stop_loop": "runtime",
        "sweep_stale_running": "claims",
    },
    "orchestration": {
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
        "STATE": "constants",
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
    },
    "pack_draft": {
        "DRAFT_ID_PATTERN": "store",
        "_BOOL_CONST_RE": "postprocess",
        "_DEFERRED_STANDARD_RE": "postprocess",
        "_FIELD_TOP_KEYS": "editing",
        "_GAP_KIND_LABEL": "gaps",
        "_GAP_SEVERITY_LABEL": "gaps",
        "_GEN_SYSTEM": "generation",
        "_PERCENT_RE": "postprocess",
        "_STRUCT_ITEM_ARRAYS": "editing",
        "_STRUCT_SCALAR_ARRAYS": "editing",
        "_STRUCT_TOP_ARRAYS": "editing",
        "_ack_ids": "gaps",
        "_add_spec_item": "editing",
        "_backfill_percent_thresholds": "postprocess",
        "_base_spec_for": "diff",
        "_change_word": "diff",
        "_classify_gap": "gaps",
        "_clip": "text",
        "_confirmation_error": "gaps",
        "_deferred_standard_gaps": "postprocess",
        "_describe_spec_changes": "diff",
        "_draft_doc_norm": "parsing",
        "_draft_path": "store",
        "_drafts_dir": "store",
        "_drop_source_snapshot": "store",
        "_edit_gaps": "editing",
        "_ensure_gap_items": "gaps",
        "_ensure_import": "postprocess",
        "_ensure_tool_imports": "postprocess",
        "_env_consistency_issues": "review",
        "_env_labels": "diff",
        "_eval_formula": "gates",
        "_formula_items": "diff",
        "_gap_items_from_texts": "gaps",
        "_gap_kind_label": "gaps",
        "_gate_blockers": "gaps",
        "_gate_line": "gaps",
        "_gate_risk_text": "diff",
        "_has_legacy_thresholds": "gaps",
        "_invoke_llm": "parsing",
        "_json_candidates": "parsing",
        "_load_draft": "store",
        "_make_gap_item": "gaps",
        "_metric_int": "parsing",
        "_norm_ws": "text",
        "_normalize_formula": "text",
        "_normalize_spec_math": "text",
        "_num_close": "postprocess",
        "_number": "diff",
        "_parse_spec_output": "parsing",
        "_pct_env_key": "postprocess",
        "_pending_count": "store",
        "_postprocess_spec": "postprocess",
        "_refresh_draft_change": "diff",
        "_remove_spec_item": "editing",
        "_resolve_doc": "parsing",
        "_rule_stats": "gaps",
        "_save_draft": "store",
        "_save_edited_spec": "editing",
        "_sentence_quote": "postprocess",
        "_set_spec_field": "editing",
        "_store_gap_ack": "gaps",
        "_strip_boolean_exprs": "postprocess",
        "_strip_json_block": "parsing",
        "_structure_array": "editing",
        "_structure_item_key": "editing",
        "_sync_env_value_edits": "editing",
        "_threshold_covered": "postprocess",
        "_threshold_items": "diff",
        "_threshold_number": "postprocess",
        "_threshold_rows": "diff",
        "_tool_syntax_issues": "postprocess",
        "_unified": "diff",
        "_usage_from_response": "parsing",
        "build_approval_summary": "diff",
        "cleanup_expired_drafts": "store",
        "confirm_pack_draft": "review",
        "confirm_pack_draft_console": "console",
        "confirmation_state": "gaps",
        "diff_pack_specs": "diff",
        "discard_pack_draft": "review",
        "draft_detail": "console",
        "draft_pack_from_doc": "generation",
        "edit_pack_draft": "editing",
        "edit_pack_draft_fields": "editing",
        "gate_code": "gates",
        "gate_formula": "gates",
        "gate_sandbox": "gates",
        "gate_structure": "gates",
        "gate_traceability": "gates",
        "list_drafts": "store",
        "list_drafts_for": "console",
        "list_pack_drafts": "console",
        "preview_pack_draft": "review",
        "preview_text": "review",
        "run_gates": "gates",
    },
}

EXPECTED_COUNTS = {pkg: len(FROZEN[pkg]) for pkg in PKGS}

REPRESENTATIVE = [
    ("agent", "stream_reply"),
    ("auth", "enabled"),
    ("packs", "list_packs"),
    ("schedulers", "start_loop"),
    ("orchestration", "execute"),
    ("pack_draft", "run_gates"),
]


def _submodules(pkg: str) -> set[str]:
    return {p.stem for p in (SERVER / pkg).glob("*.py") if p.stem != "__init__"}


def _owner_module(pkg: str, name: str):
    return importlib.import_module(f"server.{pkg}.{FROZEN[pkg][name]}")


def _subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
    return env


def _pkg_alias_map(tree: ast.AST) -> dict[str, str]:
    alias: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                parts = a.name.split(".")
                if len(parts) == 2 and parts[0] == "server" and parts[1] in PKGS:
                    alias[a.asname or parts[1]] = parts[1]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "server":
            for a in node.names:
                if a.name in PKGS:
                    alias[a.asname or a.name] = a.name
    return alias


def _target_pkg(node: ast.AST, alias: dict[str, str]) -> str | None:
    if isinstance(node, ast.Name) and node.id in alias:
        return alias[node.id]
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "server"
        and node.attr in PKGS
    ):
        return node.attr
    return None


def _facade_helper_map(tree: ast.AST) -> dict[str, str]:
    """无参 helper 返回某 facade（如 `def _sched(): from server import schedulers; return schedulers`）。"""
    helper: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef) or node.args.args or node.args.kwonlyargs:
            continue
        pkg = None
        for sub in ast.walk(node):
            if isinstance(sub, ast.ImportFrom) and sub.level == 0 and sub.module == "server":
                for a in sub.names:
                    if a.name in PKGS:
                        pkg = a.name
        if pkg is None:
            continue
        for sub in ast.walk(node):
            if isinstance(sub, ast.Return) and isinstance(sub.value, ast.Name) and sub.value.id == pkg:
                helper[node.name] = pkg
                break
    return helper


def _alias_with_helpers(tree: ast.AST) -> dict[str, str]:
    alias = _pkg_alias_map(tree)
    helper = _facade_helper_map(tree)
    if helper:
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                fn = node.value.func
                hname = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
                if hname in helper:
                    for t in node.targets:
                        if isinstance(t, ast.Name):
                            alias[t.id] = helper[hname]
    return alias


def _chain_pkg(node: ast.AST) -> str | None:
    """别的模块对象上的 facade 引用（如 `pack_draft.auth`、`routes.pack_draft`）。"""
    if isinstance(node, ast.Attribute) and node.attr in PKGS:
        return node.attr
    return None


def _facade_write_sites(tree: ast.AST) -> list[tuple[int, str]]:
    alias = _alias_with_helpers(tree)
    sites: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
            if name in {"setattr", "delattr"} and node.args:
                target_pkg = _target_pkg(node.args[0], alias)
                if target_pkg is None:
                    chain_pkg = _chain_pkg(node.args[0])
                    attr = node.args[1] if len(node.args) > 1 else None
                    if chain_pkg and isinstance(attr, ast.Constant) and isinstance(attr.value, str) and attr.value in FROZEN[chain_pkg]:
                        target_pkg = chain_pkg
                if target_pkg:
                    sites.append((node.lineno, f"{name}({ast.unparse(node.args[0])})"))
            elif (
                isinstance(fn, ast.Attribute)
                and fn.attr == "object"
                and isinstance(fn.value, ast.Attribute)
                and fn.value.attr == "patch"
                and node.args
                and _target_pkg(node.args[0], alias)
            ):
                sites.append((node.lineno, f"patch.object({ast.unparse(node.args[0])})"))
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Attribute) and _target_pkg(t.value, alias):
                    sites.append((node.lineno, f"{ast.unparse(t.value)}.{t.attr} = ..."))
                elif isinstance(t, ast.Attribute) and _chain_pkg(t.value) in PKGS and t.attr in FROZEN[_chain_pkg(t.value)]:
                    sites.append((node.lineno, f"{ast.unparse(t)} = ..."))
    return sites


@pytest.mark.parametrize("pkg", PKGS)
def test_exports_frozen_owners_match_snapshot(pkg):
    mod = importlib.import_module(f"server.{pkg}")
    assert mod._OWNERS == FROZEN[pkg], f"{pkg}._OWNERS 与改前快照不一致"
    assert set(mod._EXPORTS) == set(mod.EXPORTS) == _submodules(pkg), pkg
    assert {k: tuple(v) for k, v in mod.EXPORTS.items()} == dict(mod._EXPORTS), pkg


@pytest.mark.parametrize("pkg", PKGS)
def test_exports_all_names_and_identity(pkg):
    mod = importlib.import_module(f"server.{pkg}")
    assert mod.__all__ == sorted(n for n in mod._OWNERS if not n.startswith("_")), pkg
    for name, owner in mod._OWNERS.items():
        owner_mod = importlib.import_module(f"server.{pkg}.{owner}")
        assert getattr(mod, name) is getattr(owner_mod, name), f"{pkg}.{name} -> {owner}"


def test_exports_cover_every_submodule_and_validate():
    for pkg in PKGS:
        mod = importlib.import_module(f"server.{pkg}")
        assert set(mod.EXPORTS) == _submodules(pkg), pkg
        for owner, names in mod.EXPORTS.items():
            assert names, f"{pkg}.{owner} 没有任何声明名"
            assert all(isinstance(n, str) and n for n in names), (pkg, owner)

    from server._facade import CompatFacadeModule, install_facade

    root_name = "_probe_facade_pkg"
    keys = (root_name, f"{root_name}.a", f"{root_name}.b")
    saved = {k: sys.modules[k] for k in keys if k in sys.modules}
    root = types.ModuleType(root_name)
    sub_a = types.ModuleType(f"{root_name}.a")
    sub_a.x = object()
    sub_b = types.ModuleType(f"{root_name}.b")
    sub_b.x = sub_a.x
    sys.modules[root_name] = root
    sys.modules[f"{root_name}.a"] = sub_a
    sys.modules[f"{root_name}.b"] = sub_b
    try:
        install_facade(root_name, {"a": ("x",)})
        assert isinstance(root, CompatFacadeModule)
        assert root._OWNERS == {"x": "a"}
        assert root.__all__ == ["x"]
        with pytest.raises(ValueError):
            install_facade(root_name, {"a": ("x",), "b": ("x",)})
        with pytest.raises(AttributeError):
            install_facade(root_name, {"a": ("x",), "b": ("missing_name",)})
    finally:
        for k in keys:
            sys.modules.pop(k, None)
        sys.modules.update(saved)


@pytest.mark.parametrize("pkg,name", REPRESENTATIVE)
def test_read_delegation_is_live(pkg, name):
    mod = importlib.import_module(f"server.{pkg}")
    owner_mod = _owner_module(pkg, name)
    orig = getattr(owner_mod, name)
    marker = object()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            setattr(owner_mod, name, marker)
            assert getattr(mod, name) is marker
    finally:
        setattr(owner_mod, name, orig)
    assert getattr(mod, name) is orig
    if pkg in ("agent", "orchestration"):
        assert mod.STATE is importlib.import_module(f"server.{pkg}.{FROZEN[pkg]['STATE']}").STATE


@pytest.mark.parametrize("pkg,name", REPRESENTATIVE)
def test_write_forwarding_warns_and_reaches_owner(pkg, name):
    mod = importlib.import_module(f"server.{pkg}")
    owner = FROZEN[pkg][name]
    owner_mod = importlib.import_module(f"server.{pkg}.{owner}")
    orig = getattr(owner_mod, name)
    marker = object()
    try:
        with pytest.warns(DeprecationWarning) as rec:
            setattr(mod, name, marker)
        message = str(rec[0].message)
        assert "[24.7 弃用]" in message
        assert "将在 v0.111 移除" in message
        assert f"server.{pkg} 上写入 {name}" in message
        assert f"请改为直接补丁 server.{pkg}.{owner}.{name}" in message
        assert Path(rec[0].filename).resolve() == Path(__file__).resolve(), "stacklevel 应指向调用点"
        assert getattr(owner_mod, name) is marker
        assert getattr(mod, name) is marker
    finally:
        setattr(owner_mod, name, orig)
        mod.__dict__[name] = orig
    assert getattr(mod, name) is orig


def test_write_direct_attr_assignment_warns():
    mod = importlib.import_module("server.packs")
    owner_mod = importlib.import_module("server.packs.registry")
    name = "list_packs"
    orig = getattr(owner_mod, name)
    marker = object()
    try:
        with pytest.warns(DeprecationWarning, match=r"将在 v0\.111 移除"):
            mod.list_packs = marker
        assert getattr(owner_mod, name) is marker
        assert getattr(mod, name) is marker
    finally:
        setattr(owner_mod, name, orig)
        mod.__dict__[name] = orig


def test_undeclared_write_does_not_propagate():
    for pkg in PKGS:
        mod = importlib.import_module(f"server.{pkg}")
        assert not hasattr(mod, "_MODULES"), pkg
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            setattr(mod, "_probe_not_declared", 1)
        try:
            assert mod._probe_not_declared == 1
            assert "_probe_not_declared" in vars(mod)
            for owner in sorted(_submodules(pkg)):
                sub = importlib.import_module(f"server.{pkg}.{owner}")
                assert "_probe_not_declared" not in vars(sub), (pkg, owner)
        finally:
            mod.__dict__.pop("_probe_not_declared", None)
        assert not hasattr(mod, "_probe_not_declared"), pkg


def test_shared_implementation_is_single_source():
    facade_path = SERVER / "_facade.py"
    assert facade_path.is_file()
    source = facade_path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    top_defs = {
        n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    }
    assert {"CompatFacadeModule", "install_facade"} <= top_defs

    from server import _facade

    assert _facade.REMOVAL_VERSION == "v0.111"
    assert set(_facade.__all__) == {
        "CompatFacadeModule", "REMOVAL_VERSION", "WRITE_DEPRECATION", "install_facade",
    }
    assert issubclass(_facade.CompatFacadeModule, types.ModuleType)
    assert "[24.7 弃用]" in _facade.WRITE_DEPRECATION
    assert "{package}" in _facade.WRITE_DEPRECATION and "{name}" in _facade.WRITE_DEPRECATION
    assert "{owner_module}" in _facade.WRITE_DEPRECATION

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                assert a.name.split(".")[0] in sys.stdlib_module_names, f"_facade.py 非标准库导入: {a.name}"
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "_facade.py 不应有相对导入"
            assert (node.module or "").split(".")[0] in sys.stdlib_module_names, f"_facade.py 非标准库导入: {node.module}"

    banned = (
        "ModuleType)", "def __getattribute__", "def __setattr__", "_MODULES",
        "sys.modules[__name__].__class__", "_FacadeModule", "class CompatFacadeModule",
    )
    for pkg in PKGS:
        init_src = (SERVER / pkg / "__init__.py").read_text(encoding="utf-8")
        for bad in banned:
            assert bad not in init_src, f"server.{pkg}.__init__ 仍含 {bad!r}"
        assert "install_facade(__name__, EXPORTS)" in init_src, pkg
        assert "EXPORTS" in init_src, pkg

    defs = {"CompatFacadeModule": 0, "install_facade": 0}
    for path in SERVER.rglob("*.py"):
        t = ast.parse(path.read_text(encoding="utf-8"))
        for n in t.body:
            if isinstance(n, ast.ClassDef) and n.name == "CompatFacadeModule":
                defs["CompatFacadeModule"] += 1
            if isinstance(n, ast.FunctionDef) and n.name == "install_facade":
                defs["install_facade"] += 1
    assert defs == {"CompatFacadeModule": 1, "install_facade": 1}, defs


def test_reload_reinstalls_facade():
    for pkg in ("auth", "packs", "agent"):
        mod = importlib.import_module(f"server.{pkg}")
        importlib.reload(mod)
        assert type(mod).__name__ == "CompatFacadeModule", pkg
        assert mod._OWNERS == FROZEN[pkg], pkg
        assert mod.__all__ == sorted(n for n in mod._OWNERS if not n.startswith("_")), pkg
        assert set(mod._EXPORTS) == _submodules(pkg), pkg
        for name, owner in list(mod._OWNERS.items())[:5]:
            owner_mod = importlib.import_module(f"server.{pkg}.{owner}")
            assert getattr(mod, name) is getattr(owner_mod, name), (pkg, name)


@pytest.mark.parametrize("pkg", PKGS)
def test_packages_import_independently_without_reverse_deps(pkg):
    code = (
        "import sys\n"
        f"import server.{pkg}\n"
        f"bad = [m for m in {UPPER_DEPS!r} if m in sys.modules]\n"
        "assert not bad, bad\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True,
        timeout=180, env=_subprocess_env(),
    )
    assert proc.returncode == 0, proc.stderr
    for path in (SERVER / pkg).rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    assert not a.name.startswith(REVERSE_DEPS), (path.name, a.name)
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                assert not (node.module or "").startswith(REVERSE_DEPS), (path.name, node.module)


def test_tests_no_longer_patch_facades():
    offenders: list[str] = []
    self_path = Path(__file__).resolve()
    for path in sorted(TESTS.rglob("*.py")):
        if path.resolve() == self_path:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for lineno, what in _facade_write_sites(tree):
            offenders.append(f"{path.relative_to(ROOT)}:{lineno} {what}")
    assert not offenders, "测试仍直接写六包 facade（应补丁 owner 子模块）：\n" + "\n".join(offenders)


def test_no_string_patch_targets_on_facades():
    offenders: list[str] = []
    self_path = Path(__file__).resolve()
    for path in sorted(TESTS.rglob("*.py")):
        if path.resolve() == self_path:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else (fn.id if isinstance(fn, ast.Name) else "")
            if name not in {"setattr", "delattr", "patch"} or not node.args:
                continue
            arg0 = node.args[0]
            if isinstance(arg0, ast.Constant) and isinstance(arg0.value, str):
                target = arg0.value[len("server."):] if arg0.value.startswith("server.") else arg0.value
                parts = target.split(".")
                if len(parts) == 2 and parts[0] in PKGS and parts[1] in FROZEN[parts[0]]:
                    offenders.append(f"{path.relative_to(ROOT)}:{node.lineno} {arg0.value!r}")
    assert not offenders, "存在字符串式 facade 补丁目标：\n" + "\n".join(offenders)


def test_architecture_doc_lists_public_interfaces_and_deprecation():
    doc = (ROOT / "docs" / "ARCHITECTURE.md").read_text(encoding="utf-8")
    for token in (
        "公开接口与兼容层（24.7）", "server/_facade.py", "EXPORTS", "CompatFacadeModule",
        "install_facade", "DeprecationWarning", "v0.110", "v0.111", "_OWNERS", "__all__",
        "非契约静态入口", "弃用记录",
    ):
        assert token in doc, f"ARCHITECTURE.md 缺少 {token!r}"
    for pkg in PKGS:
        assert f"server.{pkg}" in doc or f"server/{pkg}" in doc, pkg
    declared: set[str] = set()
    for pkg in PKGS:
        declared |= set(getattr(importlib.import_module(f"server.{pkg}"), "__all__"))
    assert len(declared) == 175, len(declared)
    missing = sorted(
        n for n in declared
        if not re.search(rf"(?<![A-Za-z0-9_]){re.escape(n)}(?![A-Za-z0-9_])", doc)
    )
    assert not missing, f"ARCHITECTURE.md 公开名清单缺少 {len(missing)} 个：{missing[:20]}"


def test_facade_module_has_no_private_side_effects_on_import():
    counts = {pkg: EXPECTED_COUNTS[pkg] for pkg in PKGS}
    code = (
        "import importlib\n"
        "import warnings\n"
        "warnings.simplefilter('error', DeprecationWarning)\n"
        f"counts = {counts!r}\n"
        "for pkg, n in counts.items():\n"
        "    mod = importlib.import_module('server.' + pkg)\n"
        "    assert type(mod).__name__ == 'CompatFacadeModule', pkg\n"
        "    assert len(mod._OWNERS) == n, (pkg, len(mod._OWNERS))\n"
        "    assert {'_EXPORTS', '__all__', '_OWNERS'} <= set(vars(mod)), pkg\n"
        "    assert '_MODULES' not in vars(mod), pkg\n"
        "    for name in mod._OWNERS:\n"
        "        getattr(mod, name)\n"
        "print('ok')\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code], cwd=str(ROOT), capture_output=True, text=True,
        timeout=240, env=_subprocess_env(),
    )
    assert proc.returncode == 0, proc.stderr
    assert "ok" in proc.stdout
