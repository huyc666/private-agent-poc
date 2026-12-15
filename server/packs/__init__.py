"""server.packs 兼容 facade（v0.72）；重导出既有符号并转发 monkeypatch。"""
import importlib
import logging
import os
import sys
import types

from .. import config, custom_tools, db, packsign, skills
from .store import (
    CORE_VERSION, KB_NAME_PATTERN, NAME_PATTERN, _check_core_version,
    _mark_shared_kb_tool_conflicts, _new_pack_info, _packs_dir, _parse_pack,
    _resolve_in_pack, _scan_cache, _version_tuple, invalidate_scan_cache,
    scan_packs,
)
from .registry import (
    _DISABLED_SCHEMA, _disabled, _disabled_db_connect, _env_enabled,
    _persist_disabled, _toggle_pack, disable_pack, enable_pack, enabled_packs,
    is_enabled, list_packs, load_disabled_packs,
)
from .loader import (
    _file_sig, _injected_env, _rel_key, effective_env, load_pack_tools,
    packs_signature, prompt_fragments, register_pack_skills,
)
from .scaffold import create_pack, delete_pack, sign_pack
from .spec_io import (
    SPEC_MAX_ENV_KEYS, SPEC_MAX_SKILLS, SPEC_MAX_TOOLS,
    _backfill_threshold_values, _infer_threshold_value, _is_legacy_pack_dir,
    _load_pack_models, _threshold_count, _threshold_number, is_legacy_pack,
    read_pack_as_spec, write_pack_from_spec,
)

logger = logging.getLogger("server.packs")

_OWNERS = {
    "CORE_VERSION": "store",
    "KB_NAME_PATTERN": "store",
    "NAME_PATTERN": "store",
    "_check_core_version": "store",
    "_mark_shared_kb_tool_conflicts": "store",
    "_new_pack_info": "store",
    "_packs_dir": "store",
    "_parse_pack": "store",
    "_resolve_in_pack": "store",
    "_scan_cache": "store",
    "_version_tuple": "store",
    "invalidate_scan_cache": "store",
    "scan_packs": "store",
    "_DISABLED_SCHEMA": "registry",
    "_disabled": "registry",
    "_disabled_db_connect": "registry",
    "_env_enabled": "registry",
    "_persist_disabled": "registry",
    "_toggle_pack": "registry",
    "disable_pack": "registry",
    "enable_pack": "registry",
    "enabled_packs": "registry",
    "is_enabled": "registry",
    "list_packs": "registry",
    "load_disabled_packs": "registry",
    "_file_sig": "loader",
    "_injected_env": "loader",
    "_rel_key": "loader",
    "effective_env": "loader",
    "load_pack_tools": "loader",
    "packs_signature": "loader",
    "prompt_fragments": "loader",
    "register_pack_skills": "loader",
    "create_pack": "scaffold",
    "delete_pack": "scaffold",
    "sign_pack": "scaffold",
    "SPEC_MAX_ENV_KEYS": "spec_io",
    "SPEC_MAX_SKILLS": "spec_io",
    "SPEC_MAX_TOOLS": "spec_io",
    "_backfill_threshold_values": "spec_io",
    "_infer_threshold_value": "spec_io",
    "_is_legacy_pack_dir": "spec_io",
    "_load_pack_models": "spec_io",
    "_threshold_count": "spec_io",
    "_threshold_number": "spec_io",
    "is_legacy_pack": "spec_io",
    "read_pack_as_spec": "spec_io",
    "write_pack_from_spec": "spec_io",
}

_MODULES = ("store", "registry", "loader", "scaffold", "spec_io")


class _FacadeModule(types.ModuleType):
    def __getattribute__(self, name):
        owners = types.ModuleType.__getattribute__(self, "_OWNERS")
        owner = owners.get(name)
        if owner:
            mod = importlib.import_module(f"server.packs.{owner}")
            return getattr(mod, name)
        return types.ModuleType.__getattribute__(self, name)

    def __setattr__(self, name, value):
        owner = _OWNERS.get(name)
        if owner:
            mod = importlib.import_module(f"server.packs.{owner}")
            setattr(mod, name, value)
        elif not name.startswith("__"):
            for mod_name in _MODULES:
                mod = importlib.import_module(f"server.packs.{mod_name}")
                if name in vars(mod):
                    setattr(mod, name, value)
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _FacadeModule
