"""A skill as Agent Studio reads it: where it is used, what of it reaches an agent, and
its live text against its file. Not offered to agents, for the reason
`studio_role_file_operations.py` gives.
"""

from __future__ import annotations

from typing import Any

from loregarden.services.operations.spec import Caller, Effect, Operation, OperationId
from loregarden.services.operations.studio_role_file_operations import NOT_FOR_AGENTS
from loregarden.services.skill_usage import skill_usage
from loregarden.services.studio_service import StudioService
from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import Session


class NoArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SkillRef(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    slug: str = Field(min_length=1)
    """The skill."""


def _usage(session: Session, _args: NoArguments, _caller: Caller) -> list[dict[str, Any]]:
    return [usage.model_dump(mode="json") for usage in skill_usage(session)]


def _prompt(session: Session, args: SkillRef, _caller: Caller) -> dict[str, Any]:
    return StudioService(session).skill_prompt_text(args.slug).model_dump(mode="json")


def _compare(session: Session, args: SkillRef, _caller: Caller) -> dict[str, Any]:
    return StudioService(session).compare_skill_file(args.slug).model_dump(mode="json")


def _use(session: Session, args: SkillRef, _caller: Caller) -> dict[str, Any]:
    return StudioService(session).use_skill_file(args.slug).model_dump(mode="json")


STUDIO_SKILL_OPERATIONS = (
    Operation(
        id=OperationId.STUDIO_SKILL_USAGE,
        effect=Effect.READ,
        args=NoArguments,
        handler=_usage,
        unavailable_on=NOT_FOR_AGENTS,
    ),
    Operation(
        id=OperationId.STUDIO_SKILL_PROMPT,
        effect=Effect.READ,
        args=SkillRef,
        handler=_prompt,
        unavailable_on=NOT_FOR_AGENTS,
    ),
    Operation(
        id=OperationId.STUDIO_SKILL_FILE_COMPARE,
        effect=Effect.READ,
        args=SkillRef,
        handler=_compare,
        unavailable_on=NOT_FOR_AGENTS,
    ),
    Operation(
        id=OperationId.STUDIO_SKILL_FILE_USE,
        effect=Effect.WRITE,
        args=SkillRef,
        handler=_use,
        unavailable_on=NOT_FOR_AGENTS,
    ),
)
