"""Approval list and decision response contracts."""

from .common import ContractModel


class ApprovalRecord(ContractModel):
    aid: str
    tool: str
    args: str
    status: str
    created: float | None = None
    decided: float | None = None
    user_id: str | None = None
    session_id: str | None = None
    decided_by: str | None = None
    worker_id: str | None = None
    executed_at: float | None = None
    resume_state: str | None = None


class ApprovalListResponse(ContractModel):
    approvals: list[ApprovalRecord]


class ApprovalDecisionResponse(ContractModel):
    ok: bool
    error: str | None = None
