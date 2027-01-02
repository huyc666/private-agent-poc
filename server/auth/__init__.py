"""server.auth 兼容 facade（v0.69）；重导出既有符号并转发 monkeypatch。"""

from .._facade import install_facade

import logging

from .. import audit, config, db

logger = logging.getLogger("server.auth")

EXPORTS: dict[str, tuple[str, ...]] = {
    "schema": (
        "MIN_PASSWORD_LEN", "ROLES", "_PBKDF2_ITERATIONS", "_connect", "_db_path",
        "_ensure_schema", "_hash", "_lock", "_users_lock", "generate_key",
    ),
    "users": (
        "_hash_password", "_verify_password", "add_user", "bootstrap_admin", "department_map",
        "list_users", "revoke_user", "rotate_user", "set_department", "set_password", "set_role",
        "user_by_name",
    ),
    "tokens": (
        "_issue_token", "logout", "resolve_credential", "resolve_key", "resolve_token",
    ),
    "directory": (
        "sync_directory_user", "sync_directory_users",
    ),
    "identity": (
        "_allowed_proxy_nets", "_parse_proxy_allowlist", "current_department", "current_role",
        "enabled", "proxy_ip_allowed", "resolve_identity",
    ),
    "login": (
        "LOGIN_LOCK_SECONDS", "LOGIN_MAX_FAILS", "_LOGIN_FAILS_MAX", "_login_lock", "login",
    ),
}

install_facade(__name__, EXPORTS)

from . import identity as _identity_owner
_identity_owner._allowed_proxy_nets = _identity_owner._parse_proxy_allowlist()
