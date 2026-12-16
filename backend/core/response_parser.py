from typing import Any, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, Field, ValidationError


# The same provider-supported schema is used in the app and live comparison.
REPLY_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "properties": {"summary": {"type": "string"},
                   "findings": {"type": "array", "items": {"type": "string"}},
                   "next_step": {"type": "string"}},
    "required": ["summary", "findings", "next_step"],
}


class Artifact(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    type: Literal["chart", "kpi", "table", "insight", "statistics", "data_quality", "cleaning_result", "text"]
    title: str
    description: str = ""
    data: dict[str, Any]


class ReplyText(BaseModel):
    summary: str = Field(min_length=1, max_length=1800)
    findings: list[str] = Field(default_factory=list, max_length=8)
    next_step: str = Field(default="", max_length=700)


class ChatReply(ReplyText):
    message_id: str = Field(default_factory=lambda: str(uuid4()))
    session_id: str
    mode: Literal["openai", "local"]
    model: str | None = None
    artifacts: list[Artifact]
    steps: list[str]
    usage: dict[str, int] = Field(default_factory=dict)
    provenance: dict[str, Any] = Field(default_factory=dict)


def parse_reply(content):
    try:
        return ReplyText.model_validate_json(content or "{}")
    except ValidationError as exc:
        raise HTTPException(502, "The analyst returned an unreadable response. Try asking a more specific question.") from exc
