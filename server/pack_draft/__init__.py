"""server.pack_draft 兼容 facade（v0.72）；重导出既有符号并转发 monkeypatch。"""
import importlib
import logging
import sys
import types

from .. import (
    approval, audit, auth, config, custom_tools, formula_eval, packs, usage,
)
from .text import _clip, _norm_ws, _normalize_formula, _normalize_spec_math
from .store import (
    DRAFT_ID_PATTERN, _draft_path, _drafts_dir, _drop_source_snapshot,
    _load_draft, _pending_count, _save_draft, cleanup_expired_drafts,
    list_drafts,
)
from .gaps import (
    _GAP_KIND_LABEL, _GAP_SEVERITY_LABEL, _ack_ids, _classify_gap,
    _confirmation_error, _ensure_gap_items, _gap_items_from_texts,
    _gap_kind_label, _gate_blockers, _gate_line, _has_legacy_thresholds,
    _make_gap_item, _rule_stats, _store_gap_ack, confirmation_state,
)
from .diff import (
    _base_spec_for, _change_word, _describe_spec_changes, _env_labels,
    _formula_items, _gate_risk_text, _number, _refresh_draft_change,
    _threshold_items, _threshold_rows, _unified, build_approval_summary,
    diff_pack_specs,
)
from .parsing import (
    _draft_doc_norm, _invoke_llm, _json_candidates, _metric_int,
    _parse_spec_output, _resolve_doc, _strip_json_block, _usage_from_response,
)
from .postprocess import (
    _BOOL_CONST_RE, _DEFERRED_STANDARD_RE, _PERCENT_RE,
    _backfill_percent_thresholds, _deferred_standard_gaps, _ensure_import,
    _ensure_tool_imports, _num_close, _pct_env_key, _postprocess_spec,
    _sentence_quote, _strip_boolean_exprs, _threshold_covered,
    _threshold_number, _tool_syntax_issues,
)
from .gates import (
    _eval_formula, gate_code, gate_formula, gate_sandbox, gate_structure,
    gate_traceability, run_gates,
)
from .generation import _GEN_SYSTEM, draft_pack_from_doc
from .review import (
    _env_consistency_issues, confirm_pack_draft, discard_pack_draft,
    preview_pack_draft, preview_text,
)
from .editing import (
    _FIELD_TOP_KEYS, _STRUCT_ITEM_ARRAYS, _STRUCT_SCALAR_ARRAYS,
    _STRUCT_TOP_ARRAYS, _add_spec_item, _edit_gaps, _remove_spec_item,
    _save_edited_spec, _set_spec_field, _structure_array, _structure_item_key,
    _sync_env_value_edits, edit_pack_draft, edit_pack_draft_fields,
)
from .console import (
    confirm_pack_draft_console, draft_detail, list_drafts_for, list_pack_drafts,
)

logger = logging.getLogger("server.pack_draft")

_OWNERS = {
    "_clip": "text",
    "_norm_ws": "text",
    "_normalize_formula": "text",
    "_normalize_spec_math": "text",
    "DRAFT_ID_PATTERN": "store",
    "_draft_path": "store",
    "_drafts_dir": "store",
    "_drop_source_snapshot": "store",
    "_load_draft": "store",
    "_pending_count": "store",
    "_save_draft": "store",
    "cleanup_expired_drafts": "store",
    "list_drafts": "store",
    "_GAP_KIND_LABEL": "gaps",
    "_GAP_SEVERITY_LABEL": "gaps",
    "_ack_ids": "gaps",
    "_classify_gap": "gaps",
    "_confirmation_error": "gaps",
    "_ensure_gap_items": "gaps",
    "_gap_items_from_texts": "gaps",
    "_gap_kind_label": "gaps",
    "_gate_blockers": "gaps",
    "_gate_line": "gaps",
    "_has_legacy_thresholds": "gaps",
    "_make_gap_item": "gaps",
    "_rule_stats": "gaps",
    "_store_gap_ack": "gaps",
    "confirmation_state": "gaps",
    "_base_spec_for": "diff",
    "_change_word": "diff",
    "_describe_spec_changes": "diff",
    "_env_labels": "diff",
    "_formula_items": "diff",
    "_gate_risk_text": "diff",
    "_number": "diff",
    "_refresh_draft_change": "diff",
    "_threshold_items": "diff",
    "_threshold_rows": "diff",
    "_unified": "diff",
    "build_approval_summary": "diff",
    "diff_pack_specs": "diff",
    "_draft_doc_norm": "parsing",
    "_invoke_llm": "parsing",
    "_json_candidates": "parsing",
    "_metric_int": "parsing",
    "_parse_spec_output": "parsing",
    "_resolve_doc": "parsing",
    "_strip_json_block": "parsing",
    "_usage_from_response": "parsing",
    "_BOOL_CONST_RE": "postprocess",
    "_DEFERRED_STANDARD_RE": "postprocess",
    "_PERCENT_RE": "postprocess",
    "_backfill_percent_thresholds": "postprocess",
    "_deferred_standard_gaps": "postprocess",
    "_ensure_import": "postprocess",
    "_ensure_tool_imports": "postprocess",
    "_num_close": "postprocess",
    "_pct_env_key": "postprocess",
    "_postprocess_spec": "postprocess",
    "_sentence_quote": "postprocess",
    "_strip_boolean_exprs": "postprocess",
    "_threshold_covered": "postprocess",
    "_threshold_number": "postprocess",
    "_tool_syntax_issues": "postprocess",
    "_eval_formula": "gates",
    "gate_code": "gates",
    "gate_formula": "gates",
    "gate_sandbox": "gates",
    "gate_structure": "gates",
    "gate_traceability": "gates",
    "run_gates": "gates",
    "_GEN_SYSTEM": "generation",
    "draft_pack_from_doc": "generation",
    "_env_consistency_issues": "review",
    "confirm_pack_draft": "review",
    "discard_pack_draft": "review",
    "preview_pack_draft": "review",
    "preview_text": "review",
    "_FIELD_TOP_KEYS": "editing",
    "_STRUCT_ITEM_ARRAYS": "editing",
    "_STRUCT_SCALAR_ARRAYS": "editing",
    "_STRUCT_TOP_ARRAYS": "editing",
    "_add_spec_item": "editing",
    "_edit_gaps": "editing",
    "_remove_spec_item": "editing",
    "_save_edited_spec": "editing",
    "_set_spec_field": "editing",
    "_structure_array": "editing",
    "_structure_item_key": "editing",
    "_sync_env_value_edits": "editing",
    "edit_pack_draft": "editing",
    "edit_pack_draft_fields": "editing",
    "confirm_pack_draft_console": "console",
    "draft_detail": "console",
    "list_drafts_for": "console",
    "list_pack_drafts": "console",
}

_MODULES = (
    "text", "store", "gaps", "diff", "parsing", "postprocess", "gates",
    "generation", "review", "editing", "console",
)


class _FacadeModule(types.ModuleType):
    def __getattribute__(self, name):
        owners = types.ModuleType.__getattribute__(self, "_OWNERS")
        owner = owners.get(name)
        if owner:
            mod = importlib.import_module(f"server.pack_draft.{owner}")
            return getattr(mod, name)
        return types.ModuleType.__getattribute__(self, name)

    def __setattr__(self, name, value):
        owner = _OWNERS.get(name)
        if owner:
            mod = importlib.import_module(f"server.pack_draft.{owner}")
            setattr(mod, name, value)
        elif not name.startswith("__"):
            for mod_name in _MODULES:
                mod = importlib.import_module(f"server.pack_draft.{mod_name}")
                if name in vars(mod):
                    setattr(mod, name, value)
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _FacadeModule
