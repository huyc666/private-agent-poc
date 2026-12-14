"""server.auth 兼容 facade（v0.69）；重导出既有符号并转发 monkeypatch。"""
import hashlib
import hmac
import importlib
import ipaddress
import logging
import secrets
import sqlite3
import sys
import threading
import time
import types
from pathlib import Path

from .. import audit, config, db
from .schema import (
    MIN_PASSWORD_LEN, ROLES, _PBKDF2_ITERATIONS, _connect, _db_path,
    _ensure_schema, _hash, _lock, _users_lock, generate_key,
)
from .users import (
    _hash_password, _verify_password, add_user, bootstrap_admin,
    department_map, list_users, revoke_user, rotate_user, set_department,
    set_password, set_role, user_by_name,
)
from .tokens import (
    _issue_token, logout, resolve_credential, resolve_key, resolve_token,
)
from .directory import sync_directory_user, sync_directory_users
from .identity import (
    _allowed_proxy_nets, _parse_proxy_allowlist, current_department,
    current_role, enabled, proxy_ip_allowed, resolve_identity,
)
from .login import (
    LOGIN_LOCK_SECONDS, LOGIN_MAX_FAILS, _LOGIN_FAILS_MAX, _login_lock, login,
)

logger = logging.getLogger("server.auth")

_OWNERS = {
    "MIN_PASSWORD_LEN": "schema",
    "ROLES": "schema",
    "_PBKDF2_ITERATIONS": "schema",
    "_connect": "schema",
    "_db_path": "schema",
    "_ensure_schema": "schema",
    "_hash": "schema",
    "_hash_password": "users",
    "_lock": "schema",
    "_users_lock": "schema",
    "_verify_password": "users",
    "generate_key": "schema",
    "add_user": "users",
    "bootstrap_admin": "users",
    "department_map": "users",
    "list_users": "users",
    "revoke_user": "users",
    "rotate_user": "users",
    "set_department": "users",
    "set_password": "users",
    "set_role": "users",
    "user_by_name": "users",
    "_issue_token": "tokens",
    "logout": "tokens",
    "resolve_credential": "tokens",
    "resolve_key": "tokens",
    "resolve_token": "tokens",
    "sync_directory_user": "directory",
    "sync_directory_users": "directory",
    "_allowed_proxy_nets": "identity",
    "_parse_proxy_allowlist": "identity",
    "current_department": "identity",
    "current_role": "identity",
    "enabled": "identity",
    "proxy_ip_allowed": "identity",
    "resolve_identity": "identity",
    "LOGIN_LOCK_SECONDS": "login",
    "LOGIN_MAX_FAILS": "login",
    "_LOGIN_FAILS_MAX": "login",
    "_login_lock": "login",
    "login": "login",
}

_MODULES = ("schema", "users", "tokens", "directory", "identity", "login")


class _FacadeModule(types.ModuleType):
    def __getattribute__(self, name):
        owners = types.ModuleType.__getattribute__(self, "_OWNERS")
        owner = owners.get(name)
        if owner:
            mod = importlib.import_module(f"server.auth.{owner}")
            return getattr(mod, name)
        return types.ModuleType.__getattribute__(self, name)

    def __setattr__(self, name, value):
        owner = _OWNERS.get(name)
        if owner:
            mod = importlib.import_module(f"server.auth.{owner}")
            setattr(mod, name, value)
        elif not name.startswith("__"):
            for mod_name in _MODULES:
                mod = importlib.import_module(f"server.auth.{mod_name}")
                if name in vars(mod):
                    setattr(mod, name, value)
        super().__setattr__(name, value)


from . import identity as _identity_owner
_identity_owner._allowed_proxy_nets = _identity_owner._parse_proxy_allowlist()

sys.modules[__name__].__class__ = _FacadeModule
