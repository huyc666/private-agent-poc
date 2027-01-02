"""server.packs 兼容 facade（v0.72）；重导出既有符号并转发 monkeypatch。"""

from .._facade import install_facade

import logging
import os

from .. import config, custom_tools, db, packsign, skills

logger = logging.getLogger("server.packs")

EXPORTS: dict[str, tuple[str, ...]] = {
    "store": (
        "CORE_VERSION", "KB_NAME_PATTERN", "NAME_PATTERN", "_check_core_version",
        "_mark_shared_kb_tool_conflicts", "_new_pack_info", "_packs_dir", "_parse_pack",
        "_resolve_in_pack", "_scan_cache", "_version_tuple", "invalidate_scan_cache", "scan_packs",
    ),
    "registry": (
        "_DISABLED_SCHEMA", "_disabled", "_disabled_db_connect", "_env_enabled",
        "_persist_disabled", "_toggle_pack", "disable_pack", "enable_pack", "enabled_packs",
        "is_enabled", "list_packs", "load_disabled_packs",
    ),
    "loader": (
        "_file_sig", "_injected_env", "_rel_key", "effective_env", "load_pack_tools",
        "packs_signature", "prompt_fragments", "register_pack_skills",
    ),
    "scaffold": (
        "create_pack", "delete_pack", "sign_pack",
    ),
    "spec_io": (
        "SPEC_MAX_ENV_KEYS", "SPEC_MAX_SKILLS", "SPEC_MAX_TOOLS", "_backfill_threshold_values",
        "_infer_threshold_value", "_is_legacy_pack_dir", "_load_pack_models", "_threshold_count",
        "_threshold_number", "is_legacy_pack", "read_pack_as_spec", "write_pack_from_spec",
    ),
}

install_facade(__name__, EXPORTS)
