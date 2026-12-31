"""跨领域复用的响应契约。"""
from typing import Any

from pydantic import BaseModel, ConfigDict


class ContractModel(BaseModel):
    model_config = ConfigDict(extra="allow")


class ErrorResponse(ContractModel):
    error: str


class OkResponse(ContractModel):
    ok: bool


JsonObject = dict[str, Any]
