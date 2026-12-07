"""`loregarden_record_ux_answers`: a ticket's answers for its PR's user-facing surfaces section.

The answers are validated by the rules the "PR UX section" check applies, so a
bad one is refused when it is recorded rather than found in CI on the tree's PR
(`services.ux_answers`, `services.tree_ux_section`).
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError
from sqlmodel import Session

from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tool_schemas import (
    boolean_prop,
    string_list_prop,
    string_prop,
    tool_schema,
)
from loregarden.models.domain import ArtifactKind
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.ux_answers import UxAnswers

_ANSWER_FIELDS = ("question", "action", "real_data", "no_change_reason")

#: The decided sections. Passed through when present rather than defaulted to
#: "", because an absent section and an empty one are different claims and
#: `missing_ux_answers` reads the difference.
_SECTION_FIELDS = (
    "state_copy",
    "error_state",
    "thresholds",
    "tie_breaks",
    "accepted_limits",
    "holds",
    "primary_target",
    "related_targets",
    "mode",
    "signature_move",
    "standard_components",
    "global_system_effect",
    "global_system_note",
)

_STATE_COPY = {
    "type": "object",
    "properties": {
        "state": string_prop("loading, empty, error, in_flight or keyboard."),
        "copy": string_prop("The words on screen in this state, verbatim."),
        "live_controls": string_list_prop(
            'Which controls stay usable in this state. Say it explicitly — "nothing is '
            'interactive while loading" is an answer, an empty list is not.'
        ),
    },
    "required": ["state", "copy", "live_controls"],
}

_ERROR_STATE = {
    "type": "object",
    "properties": {
        "draft_survives": boolean_prop("The operator's draft survives the error."),
        "retry_offered": boolean_prop("A retry is offered."),
        "dismissible": boolean_prop("The error can be dismissed."),
        "recovery_destination": string_prop(
            "Where the control goes when the cause has a known recovery — the exact "
            "destination it opens, named."
        ),
    },
    "required": ["draft_survives", "retry_offered", "dismissible"],
}

_THRESHOLD = {
    "type": "object",
    "properties": {
        "name": string_prop("What this number is, e.g. 'desktop viewport width'."),
        "value": string_prop("The number, with its unit."),
        "rejected_alternative": string_prop("The alternative this value beat."),
        "why": string_prop("Why it beat it."),
    },
    "required": ["name", "value", "rejected_alternative", "why"],
}

UX_ANSWERS_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.RECORD_UX_ANSWERS,
        "description": (
            "Record what a ticket's user-facing change is for, for the 'User-facing surfaces' "
            "section of the PR that ships it, and what the design stage DECIDED. The three "
            "answers: the question the surface answers for the "
            "operator, the action it leads to, and what it showed on real data (with a number), "
            "or no_change_reason when nobody can see the change. Required for any ticket that "
            "changes client/src/pages or client/src/components: the tree's PR is assembled "
            "from these and fails its UX check without them. It also records the files the design "
            "governs (primary_target), the surface's mode, and how far its authority over "
            "the global design system reaches. Validated on write; the latest "
            "record wins."
        ),
        "inputSchema": tool_schema(
            properties={
                "ticket_id": string_prop("Ticket UUID or external id."),
                "question": string_prop(
                    "One sentence from the operator's side: what this surface answers for them."
                ),
                "action": string_prop("The link, button or filter they use next."),
                "real_data": string_prop(
                    "What it showed on real data (task sandbox), with at least one measured number."
                ),
                "no_change_reason": string_prop(
                    "Instead of the three: why nobody can see this change (20+ characters)."
                ),
                "state_copy": {"type": "array", "items": _STATE_COPY},
                "error_state": _ERROR_STATE,
                "thresholds": {"type": "array", "items": _THRESHOLD},
                "tie_breaks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "choice": string_prop("The choice made."),
                            "asymmetry": string_prop("The asymmetry that decided it."),
                        },
                        "required": ["choice", "asymmetry"],
                    },
                },
                "accepted_limits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "boundary": string_prop("A boundary the design does not claim."),
                            "reason": string_prop("Why it does not claim it."),
                        },
                        "required": ["boundary", "reason"],
                    },
                },
                "holds": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "person": string_prop("Who must establish the fact."),
                            "act": string_prop("What they do."),
                            "reason": string_prop("Why no automated check can reach it."),
                        },
                        "required": ["person", "act", "reason"],
                    },
                },
                "primary_target": string_prop(
                    "The repo-relative source file this design governs, e.g. "
                    "client/src/pages/Review.tsx. It need not exist on disk yet."
                ),
                "related_targets": string_list_prop(
                    "The other repo-relative files it governs. A second surface goes here: "
                    "there is one surface record per ticket."
                ),
                "mode": string_prop(
                    "What the surface is for: persuade, operate, read or experience. There is "
                    "no default, because the same instruction inverts across them."
                ),
                "signature_move": string_list_prop(
                    "On an operate surface: the ONE move that is this surface's own. The mode "
                    "lends type, palette, density and one signature move — never the layout, "
                    "the navigation model or the controls."
                ),
                "standard_components": string_list_prop(
                    "On an operate surface: the platform components it is built from."
                ),
                "global_system_effect": string_prop(
                    "scoped_adaptation or changes_global_system. Silence is not either answer."
                ),
                "global_system_note": string_prop(
                    "The bound in words (20+ characters): who approved it, against which "
                    "revision, and how far the decision reaches."
                ),
            },
            required=["ticket_id"],
        ),
    }
]


def _record_ux_answers(session: Session, arguments: dict[str, Any]) -> str:
    svc = OrchestrationCallbackService(session)
    ticket = svc.resolve_ticket(ticket_id=arguments["ticket_id"])
    try:
        answers = UxAnswers.model_validate(
            {name: arguments.get(name) or "" for name in _ANSWER_FIELDS}
            | {name: arguments[name] for name in _SECTION_FIELDS if name in arguments}
        )
    except ValidationError as exc:
        reasons = "; ".join(str(error["msg"]) for error in exc.errors())
        raise ValueError(f"UX answers for {ticket.external_id} not recorded: {reasons}") from exc
    artifact = svc.attach_artifact(
        ticket,
        kind=ArtifactKind.UX_ANSWERS,
        title="UX answers",
        # `exclude_none`: an optional section nobody decided is ABSENT, not null.
        # A stored `"built_surface": null` would read as the design stage having
        # answered the lane's half of the record, which is the one thing its door
        # must not be able to say.
        content=answers.model_dump(mode="json", by_alias=True, exclude_none=True),
    )
    return json.dumps(
        {"ok": True, "artifact_id": artifact.id, "ticket": ticket.external_id}, indent=2
    )


#: Registered in `tool_registry.EXTENDED_TOOLS`, not `execute_tool`'s chain.
HANDLERS = {McpTool.RECORD_UX_ANSWERS.value: _record_ux_answers}
