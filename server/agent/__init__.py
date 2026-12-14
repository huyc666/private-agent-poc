"""server.agent 兼容 facade（v0.68）；仅重导出。"""
import importlib
import sys
import types

from .checkpointer import (
    FencedCheckpointer, _delegate_async, _delegate_sync, _make_checkpointer,
    _open_postgres_checkpointer, close_checkpointer
)
from .compaction import (
    _est_tokens, _find_cut, _msg_text, _pre_model_hook,
    prepare_compaction
)
from .runtime import (
    _dynamic_prompt, _rebuild_graph, build_agent, load_mcp_tools,
    maybe_reload_custom_tools
)
from .state import (
    _COMPACT_CACHE_MAX, _SESSION_LOCKS_MAX, _SUMMARY_TMPL, _compact_cache,
    _reload_lock, _session_locks, session_lock
)
from .streaming import (
    _CITE_TAG, _INTERNAL_MODEL_TAGS, _WF_PROGRESS_FIELDS, _WF_PROGRESS_NAME,
    _extract_interrupt, parse_citations, stream_reply
)
from .state import _reload_lock, _session_locks, _SESSION_LOCKS_MAX, session_lock, _compact_cache, _COMPACT_CACHE_MAX, _SUMMARY_TMPL
from .checkpointer import _open_postgres_checkpointer, _make_checkpointer, FencedCheckpointer, close_checkpointer
from .compaction import _msg_text, _est_tokens, _find_cut, prepare_compaction, _pre_model_hook
from .runtime import load_mcp_tools, _rebuild_graph, _dynamic_prompt, build_agent, maybe_reload_custom_tools
from .streaming import _CITE_TAG, _WF_PROGRESS_NAME, _WF_PROGRESS_FIELDS, _INTERNAL_MODEL_TAGS, parse_citations, _extract_interrupt, stream_reply
from .state import STATE

_OWNERS = {
    "FencedCheckpointer": "checkpointer",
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
}

class _FacadeModule(types.ModuleType):
    def __getattribute__(self, name):
        owners = types.ModuleType.__getattribute__(self, '_OWNERS')
        owner = owners.get(name)
        if owner:
            mod = importlib.import_module(f"server.agent.{owner}")
            return getattr(mod, name)
        return types.ModuleType.__getattribute__(self, name)

    def __setattr__(self, name, value):
        owner = _OWNERS.get(name)
        if owner:
            mod = importlib.import_module(f"server.agent.{owner}")
            setattr(mod, name, value)
        elif not name.startswith('__'):
            for mod_name in ('checkpointer', 'compaction', 'runtime', 'state', 'streaming'):
                mod = importlib.import_module(f"server.agent.{mod_name}")
                if name in vars(mod):
                    setattr(mod, name, value)
        super().__setattr__(name, value)

sys.modules[__name__].__class__ = _FacadeModule
