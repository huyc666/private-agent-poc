"""健康、身份与登录响应契约。"""
from typing import Any

from .common import ContractModel


class Identity(ContractModel):
    username: str
    role: str
    department: str | None = None


class PublicHealthResponse(ContractModel):
    status: str
    auth_enabled: bool
    file_assets: str


class HealthResponse(PublicHealthResponse):
    state_db: str
    usage_db: str
    mode: str
    model: str
    llm_base_url: str
    tools: list[str]
    mcp_enabled: bool
    ldap_enabled: bool
    connectors_enabled: bool
    connectors: list[str]
    custom_tools_exec: str
    sandbox_auto_build: bool
    packs: list[dict[str, Any]]
    langfuse_enabled: bool
    langfuse_connected: bool
    pending_approvals: int | None
    identity: Identity | None = None


class LoginResponse(ContractModel):
    token: str
    expires_at: float
    identity: Identity
