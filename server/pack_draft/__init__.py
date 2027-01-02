"""server.pack_draft 兼容 facade（v0.72）；重导出既有符号并转发 monkeypatch。"""

from .._facade import install_facade

import logging

from .. import (
    approval, audit, auth, config, custom_tools, formula_eval, packs, usage,
)

logger = logging.getLogger("server.pack_draft")

EXPORTS: dict[str, tuple[str, ...]] = {
    "text": (
        "_clip", "_norm_ws", "_normalize_formula", "_normalize_spec_math",
    ),
    "store": (
        "DRAFT_ID_PATTERN", "_draft_path", "_drafts_dir", "_drop_source_snapshot", "_load_draft",
        "_pending_count", "_save_draft", "cleanup_expired_drafts", "list_drafts",
    ),
    "gaps": (
        "_GAP_KIND_LABEL", "_GAP_SEVERITY_LABEL", "_ack_ids", "_classify_gap",
        "_confirmation_error", "_ensure_gap_items", "_gap_items_from_texts", "_gap_kind_label",
        "_gate_blockers", "_gate_line", "_has_legacy_thresholds", "_make_gap_item", "_rule_stats",
        "_store_gap_ack", "confirmation_state",
    ),
    "diff": (
        "_base_spec_for", "_change_word", "_describe_spec_changes", "_env_labels",
        "_formula_items", "_gate_risk_text", "_number", "_refresh_draft_change",
        "_threshold_items", "_threshold_rows", "_unified", "build_approval_summary",
        "diff_pack_specs",
    ),
    "parsing": (
        "_draft_doc_norm", "_invoke_llm", "_json_candidates", "_metric_int", "_parse_spec_output",
        "_resolve_doc", "_strip_json_block", "_usage_from_response",
    ),
    "postprocess": (
        "_BOOL_CONST_RE", "_DEFERRED_STANDARD_RE", "_PERCENT_RE", "_backfill_percent_thresholds",
        "_deferred_standard_gaps", "_ensure_import", "_ensure_tool_imports", "_num_close",
        "_pct_env_key", "_postprocess_spec", "_sentence_quote", "_strip_boolean_exprs",
        "_threshold_covered", "_threshold_number", "_tool_syntax_issues",
    ),
    "gates": (
        "_eval_formula", "gate_code", "gate_formula", "gate_sandbox", "gate_structure",
        "gate_traceability", "run_gates",
    ),
    "generation": (
        "_GEN_SYSTEM", "draft_pack_from_doc",
    ),
    "review": (
        "_env_consistency_issues", "confirm_pack_draft", "discard_pack_draft",
        "preview_pack_draft", "preview_text",
    ),
    "editing": (
        "_FIELD_TOP_KEYS", "_STRUCT_ITEM_ARRAYS", "_STRUCT_SCALAR_ARRAYS", "_STRUCT_TOP_ARRAYS",
        "_add_spec_item", "_edit_gaps", "_remove_spec_item", "_save_edited_spec",
        "_set_spec_field", "_structure_array", "_structure_item_key", "_sync_env_value_edits",
        "edit_pack_draft", "edit_pack_draft_fields",
    ),
    "console": (
        "confirm_pack_draft_console", "draft_detail", "list_drafts_for", "list_pack_drafts",
    ),
}

install_facade(__name__, EXPORTS)
