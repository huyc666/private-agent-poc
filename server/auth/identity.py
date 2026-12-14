"""auth.identity: 认证开关、当前身份与 SSO 身份解析（v0.69）。"""
import ipaddress

from .. import config
from . import tokens, users


def _parse_proxy_allowlist() -> list:
    if not config.AUTH_PROXY_ALLOWED_IPS:
        return []
    try:
        return [
            ipaddress.ip_network(tok.strip(), strict=False)
            for tok in config.AUTH_PROXY_ALLOWED_IPS.split(",") if tok.strip()]
    except ValueError:
        return []


_allowed_proxy_nets: list = _parse_proxy_allowlist()


def enabled() -> bool:
    return config.AUTH_ENABLED


def current_role() -> str:
    from .. import usage

    identity = usage.current_identity.get()
    if identity is not None:
        return identity.role
    username = usage.current_user.get() or ""
    if not enabled() or not username or username == "anonymous":
        return "admin"
    return (users.user_by_name(username) or {}).get("role") or "user"


def current_department() -> str:
    from .. import usage

    identity = usage.current_identity.get()
    if identity is not None:
        return identity.department
    username = usage.current_user.get() or ""
    if not enabled() or not username or username == "anonymous":
        return ""
    return (users.user_by_name(username) or {}).get("department") or ""


def proxy_ip_allowed(remote_host: str | None) -> bool:
    if not _allowed_proxy_nets or not remote_host:
        return False
    try:
        ip = ipaddress.ip_address(remote_host)
    except ValueError:
        return False
    return any(ip in net for net in _allowed_proxy_nets)


def resolve_identity(bearer_token: str, header_user: str = "",
                     header_department: str = "") -> dict | None:
    """SSO 钩子：受信身份头优先，其次 Bearer 凭据（pak-/pat-）。"""
    if header_user:
        ident = users.user_by_name(header_user)
        if ident is not None and (header_department
                                  or config.AUTH_IDENTITY_DEPARTMENT_HEADER):
            ident["department"] = header_department.strip()[:64]
        return ident
    if bearer_token:
        return tokens.resolve_credential(bearer_token)
    return None
