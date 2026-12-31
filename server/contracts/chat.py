"""Discriminated contracts for the public ``data:`` SSE event payloads."""
from typing import Annotated, Any, Literal, Union, get_args

from pydantic import Field, TypeAdapter

from .common import ContractModel


class ChatSessionEvent(ContractModel):
    type: Literal["session"]
    session_id: str


class ChatReasoningEvent(ContractModel):
    type: Literal["reasoning"]
    content: str


class ChatTokenEvent(ContractModel):
    type: Literal["token"]
    content: str


class ChatToolEvent(ContractModel):
    type: Literal["tool"]
    status: str
    name: str
    result: str | None = None


class ChatProgressEvent(ContractModel):
    type: Literal["progress"]
    instance_id: str | None = None
    definition: str | None = None
    step: str | None = None
    step_index: int | None = None
    total_steps: int | None = None
    status: str | None = None
    detail: str | None = None


class ChatCitationsEvent(ContractModel):
    type: Literal["citations"]
    citations: list[dict[str, Any]]


class ChatUiCardEvent(ContractModel):
    type: Literal["ui_card"]
    card: dict[str, Any]


class ChatApprovalRequiredEvent(ContractModel):
    type: Literal["approval_required"]
    approval_id: str
    tool: str
    args: dict[str, Any]


class ChatApprovalPendingEvent(ContractModel):
    type: Literal["approval_pending"]
    approval_id: str
    tool: str


class ChatDoneEvent(ContractModel):
    type: Literal["done"]
    usage: dict[str, Any] | None = None


class ChatErrorEvent(ContractModel):
    type: Literal["error"]
    content: str
    code: str | None = None


ChatEvent = Annotated[Union[
    ChatSessionEvent, ChatReasoningEvent, ChatTokenEvent, ChatToolEvent,
    ChatProgressEvent, ChatCitationsEvent, ChatUiCardEvent,
    ChatApprovalRequiredEvent, ChatApprovalPendingEvent, ChatDoneEvent,
    ChatErrorEvent,
], Field(discriminator="type")]

CHAT_EVENT_MODELS = (
    ChatSessionEvent, ChatReasoningEvent, ChatTokenEvent, ChatToolEvent,
    ChatProgressEvent, ChatCitationsEvent, ChatUiCardEvent,
    ChatApprovalRequiredEvent, ChatApprovalPendingEvent, ChatDoneEvent,
    ChatErrorEvent,
)
CHAT_EVENT_ADAPTER = TypeAdapter(ChatEvent)
CHAT_SSE_OPENAPI = {
    "x-error-codes": [
        "database_unavailable", "quota_exceeded",
        "model_admission_unavailable", "model_admission_timeout",
        "model_admission_invalid_kind", "model_timeout", "turn_timeout",
    ],
    "responses": {
        "200": {
            "description": "SSE stream; each event is encoded as one data line followed by a blank line.",
            "content": {
                "text/event-stream": {
                    "schema": {
                        "discriminator": {
                            "propertyName": "type",
                            "mapping": {
                                get_args(model.model_fields["type"].annotation)[0]:
                                    f"#/components/schemas/{model.__name__}"
                                for model in CHAT_EVENT_MODELS
                            },
                        },
                        "oneOf": [
                            {"$ref": f"#/components/schemas/{model.__name__}"}
                            for model in CHAT_EVENT_MODELS
                        ],
                    }
                }
            },
        },
        **{
            str(status): {
                "description": "Error response",
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/ErrorResponse"}
                    }
                },
            }
            for status in (401, 403, 413, 429, 503)
        },
    },
    "x-sse-framing": "data: <JSON>\\n\\n; no named event field",
    "x-sse-events": [
        get_args(model.model_fields["type"].annotation)[0]
        for model in CHAT_EVENT_MODELS
    ],
}


def validate_event_json(raw: str | bytes) -> ContractModel:
    return CHAT_EVENT_ADAPTER.validate_json(raw)
