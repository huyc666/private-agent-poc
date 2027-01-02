"""知识库管理用例/存储/检索/授权/导入（v0.108 / PLAN 24.5 拆分为包）。

对外保留原有 ``server.kb_admin`` 命名空间：所有既有公开名与外部引用的
私有名在本模块显式重导出，调用方与 ``monkeypatch.setattr(kb_admin, ...)``
锚点不需要改动。
"""
from __future__ import annotations

import logging

from server.kb_admin.acl import (
    _doc_acl_doc, _doc_acl_lib, clear_doc_acl, get_doc_acl, set_doc_acl)
from server.kb_admin.audit_trail import audit_action
from server.kb_admin.common import (
    DOC_EXTS, MAX_DOC_NAME, MAX_IMPORT_BYTES, MAX_IMPORT_ENTRIES, RESERVED_NAMES,
    SCOPE_KEYS, VALID_ROLES, KbAdminError, KB_NAME_RE, _library_dir, _lock_for,
    _REBUILD_LOCKS, _REBUILD_LOCKS_GUARD, _SEARCH_TOPN, _RRF_K, _SNIPPET_MAX,
    _UNSET, _WIN_BAD_NAME, _WIN_RESERVED, kb_home, safe_doc_name, valid_kb_name)
from server.kb_admin.importer import _import_rel_name, _zip_entry_name, import_zip
from server.kb_admin.maintenance import (
    _best_effort_rebuild, apply_pack_scope, create_library_with_owner,
    delete_document_and_reindex, import_archive, rebuild_with_audit,
    upload_document)
from server.kb_admin.retrieval import (
    _VEC_WARNED, _doc_chunks_pg, _open_index, _parse_anchor,
    _preview_channels_pg, _preview_channels_sqlite, _query_vector, _snippet,
    _warn_vec_error, doc_chunk_counts, doc_chunks, search_preview)
from server.kb_admin.scope import (
    _ACTOR_DENIED, _access_report, _actor_recall_denied, _scope_of, _yaml_scalar,
    set_yaml_list, update_pack_scope, validate_scope, visible_libraries)
from server.kb_admin.store import (
    _doc_list, _index_backend, _index_state_pg, _library_dirs, _meta_view,
    _pg_connect, _read_meta, _to_int, create_library, delete_document,
    index_state, list_libraries, rebuild_library, save_document)

logger = logging.getLogger("server.kb_admin")
