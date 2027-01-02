"""server.agent 兼容 facade（v0.68）；仅重导出。"""

from .._facade import install_facade

EXPORTS: dict[str, tuple[str, ...]] = {
    "checkpointer": (
        "FencedCheckpointer", "_delegate_async", "_delegate_sync", "_make_checkpointer",
        "_open_postgres_checkpointer", "close_checkpointer",
    ),
    "streaming": (
        "_CITE_TAG", "_INTERNAL_MODEL_TAGS", "_WF_PROGRESS_FIELDS", "_WF_PROGRESS_NAME",
        "_extract_interrupt", "parse_citations", "stream_reply",
    ),
    "state": (
        "_COMPACT_CACHE_MAX", "_SESSION_LOCKS_MAX", "_SUMMARY_TMPL", "_compact_cache",
        "_reload_lock", "_session_locks", "session_lock", "STATE",
    ),
    "runtime": (
        "_dynamic_prompt", "_rebuild_graph", "build_agent", "load_mcp_tools",
        "maybe_reload_custom_tools",
    ),
    "compaction": (
        "_est_tokens", "_find_cut", "_msg_text", "_pre_model_hook", "prepare_compaction",
    ),
}

install_facade(__name__, EXPORTS)
