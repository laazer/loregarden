"""`loregarden_record_visual_qa_result`: one visual review lane's structured verdict.

Validated on write, as `record_ux_answers` is. A record half-read now and refused
only when the verdict reads it back would send the stage that comes after this
one back for something this lane did; refusing it here tells the lane, in the
same turn, exactly which rule it broke (`services.visual_qa_result`).
"""

from __future__ import annotations

import json
from typing import Any

from pydantic import ValidationError
from sqlmodel import Session

from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tool_schemas import (
    boolean_prop,
    integer_prop,
    number_prop,
    string_list_prop,
    string_prop,
    tool_schema,
)
from loregarden.models.domain import ArtifactKind
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.ux_answers import BuiltSurface, amend_with_built_surface
from loregarden.services.visual_qa_result import VisualQaResult

#: Everything the record carries, so a field the model validates is a field the
#: lane can actually send. The two drifting apart is a lane told to record
#: something the tool will not accept.
_RECORD_FIELDS = (
    "workspace_slug",
    "instance_template",
    "outcome",
    "viewports",
    "reference",
    "implementation",
    "fidelity",
    "compared_regions",
    "severities",
    "accepted_differences",
    "console_errors",
    "baseline",
    "decided_copy_compared",
    "accepted_limits",
    "holds",
    "evidence_capture_ids",
    "not_captured",
)

_BUILT_SURFACE = {
    "type": "object",
    "properties": {
        "recorded_from": string_prop("The repo-relative file the surface was rendered from."),
        "measured_values": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": string_prop("What was measured, e.g. 'content max width'."),
                    "value": string_prop("What it measured, with its unit, e.g. '90rem'."),
                },
                "required": ["name", "value"],
            },
        },
        "disposition": string_prop("ship, ship_with_fixes or do_not_ship."),
        "requested_fixes": string_list_prop(
            "What must change. Required whenever the disposition is not `ship`."
        ),
        "standard_components_only": boolean_prop(
            "Whether the surface is built from the platform's standard components. Owed on an "
            "operate surface: a comp an engineer could not build from them is a picture of the "
            "tool, not the tool."
        ),
        "non_standard_found": string_list_prop(
            "What was found instead, named, whenever standard_components_only is false."
        ),
    },
    "required": ["recorded_from", "measured_values", "disposition"],
}

#: Everything this tool takes. An argument outside it is refused rather than
#: dropped: the lane amends the record a reader judges it by, so a design field
#: silently ignored here would read as accepted.
_KNOWN_ARGUMENTS = frozenset({"ticket_id", "built_surface", *_RECORD_FIELDS})

_VIEWPORT = {
    "type": "object",
    "properties": {
        "label": string_prop("What this viewport is, e.g. 'desktop'."),
        "width_css_px": integer_prop("Width in CSS pixels."),
        "height_css_px": integer_prop("Height in CSS pixels."),
    },
    "required": ["label", "width_css_px", "height_css_px"],
}

_CAPTURE = {
    "type": "object",
    "properties": {
        "capture_id": string_prop("The id the review-kit store returned. Never a path."),
        "width_device_px": integer_prop("Capture width in DEVICE pixels."),
        "height_device_px": integer_prop("Capture height in DEVICE pixels."),
        "density": number_prop("`window.devicePixelRatio` at capture time."),
    },
    "required": ["capture_id", "width_device_px", "height_device_px", "density"],
}

_SEVERITY = {
    "type": "object",
    "properties": {
        "severity": string_prop("p0, p1 or p2."),
        "count": integer_prop("How many were found. 0 means checked and none found."),
        "none_found": boolean_prop("Instead of a count: explicitly none at this severity."),
    },
    "required": ["severity"],
}

_BASELINE = {
    "type": "object",
    "properties": {
        "pre_existing_test_failures": integer_prop("Test failures already there."),
        "pre_existing_typecheck_failures": integer_prop("Typecheck failures already there."),
        "new_test_failures": integer_prop("Test failures this change introduced."),
        "new_typecheck_failures": integer_prop("Typecheck failures this change introduced."),
    },
    "required": [
        "pre_existing_test_failures",
        "pre_existing_typecheck_failures",
        "new_test_failures",
        "new_typecheck_failures",
    ],
}

VISUAL_QA_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.RECORD_VISUAL_QA_RESULT,
        "description": (
            "Record what a visual review lane compared, at what size, and what it found. The "
            "lane's claimed pass is held until a conforming record exists: state the viewports "
            "(one >= 1280 CSS px and one <= 430), both captures' dimensions in device pixels "
            "and their density (window.devicePixelRatio), a count or an explicit none at each "
            "severity, the accepted differences with reasons, console_errors (present even when "
            "empty), the baseline with pre-existing failures kept apart from new ones, and the "
            "capture_ids a review kit stored — never a filesystem path. When the workspace "
            "declares no instance template or runner, send outcome=not_captured with "
            "not_captured naming the slug and what is missing: that is reported as a non-pass, "
            "never as a green. On a ticket whose design output names a surface, send built_surface "
            "too: it amends that design record with what you measured and your one-word "
            "disposition, so the promise and the build sit at one address. This tool takes "
            "no design field — those are the design stage's. Validated on write; the "
            "latest record wins."
        ),
        "inputSchema": tool_schema(
            properties={
                "ticket_id": string_prop("Ticket UUID or external id."),
                "workspace_slug": string_prop("The TICKET'S workspace slug."),
                "instance_template": string_prop(
                    "The instance template driven, as <workspace>/<name>. Empty for a non-capture."
                ),
                "outcome": string_prop("pass, findings or not_captured."),
                "viewports": {"type": "array", "items": _VIEWPORT},
                "reference": _CAPTURE,
                "implementation": _CAPTURE,
                "fidelity": string_prop("full_page, bounded_regions or not_claimed."),
                "compared_regions": string_list_prop("What was compared, named."),
                "severities": {"type": "array", "items": _SEVERITY},
                "accepted_differences": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "region": string_prop("Where the accepted difference is."),
                            "reason": string_prop("Why it is accepted."),
                        },
                        "required": ["region", "reason"],
                    },
                },
                "console_errors": string_list_prop(
                    "Browser console errors seen. Send [] when there were none; omitting the "
                    "field is refused, because absent and empty are different claims."
                ),
                "baseline": _BASELINE,
                "decided_copy_compared": string_list_prop(
                    "The literal copy the design stage decided, which this lane compared against."
                ),
                "accepted_limits": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "limit": string_prop("The boundary the design accepted."),
                            "outcome": string_prop(
                                "accepted (the lane reached it) or not_reached (it did not, which "
                                "is neither a finding nor a pass)."
                            ),
                        },
                        "required": ["limit", "outcome"],
                    },
                },
                "holds": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "hold": string_prop("What is held for a person to establish."),
                            "person": string_prop("Who."),
                            "act": string_prop("What they do."),
                            "reason": string_prop("Why no automated check can reach it."),
                            "status": string_prop("outstanding."),
                        },
                        "required": ["hold", "person", "act", "reason"],
                    },
                },
                "evidence_capture_ids": string_list_prop(
                    "capture_ids a review kit stored for this ticket. Never a path."
                ),
                "not_captured": {
                    "type": "object",
                    "properties": {
                        "workspace_slug": string_prop("The workspace that could not be captured."),
                        "missing": string_list_prop("What it is missing, named."),
                    },
                    "required": ["workspace_slug", "missing"],
                },
                "built_surface": _BUILT_SURFACE,
            },
            required=["ticket_id"],
        ),
    }
]


def _record_visual_qa_result(session: Session, arguments: dict[str, Any]) -> str:
    svc = OrchestrationCallbackService(session)
    ticket = svc.resolve_ticket(ticket_id=arguments["ticket_id"])
    _refuse_foreign_arguments(ticket, arguments)
    payload = {name: arguments[name] for name in _RECORD_FIELDS if name in arguments}
    try:
        result = VisualQaResult.model_validate(payload)
        built = (
            BuiltSurface.model_validate(arguments["built_surface"])
            if arguments.get("built_surface") is not None
            else None
        )
    except ValidationError as exc:
        reasons = "; ".join(str(error["msg"]) for error in exc.errors())
        raise ValueError(
            f"Visual QA result for {ticket.external_id} not recorded: {reasons}"
        ) from exc
    # Amended before the verdict is stored, so a built block the surface record
    # refuses leaves neither row: the lane is told in the same turn, and nothing
    # reads a verdict whose amendment never landed.
    if built is not None:
        try:
            amend_with_built_surface(session, ticket, built)
        except ValidationError as exc:
            # The composed record refused it — the operate buildability rule
            # reads the design output's mode and this block together, so it can
            # only fail here. Shaped like every other refusal of this tool, or
            # the lane is handed a bare pydantic dump with no ticket in it.
            reasons = "; ".join(str(error["msg"]) for error in exc.errors())
            raise ValueError(
                f"Visual QA result for {ticket.external_id} not recorded: {reasons}"
            ) from exc
    artifact = svc.attach_artifact(
        ticket,
        kind=ArtifactKind.VISUAL_QA_RESULT,
        title="Visual QA result",
        content=result.model_dump(mode="json"),
    )
    return json.dumps(
        {"ok": True, "artifact_id": artifact.id, "ticket": ticket.external_id}, indent=2
    )


def _refuse_foreign_arguments(ticket, arguments: dict[str, Any]) -> None:
    """Refuse an argument this tool does not take, naming it.

    `ux_answers` is a writer-owned kind precisely so the agent a reader judges
    cannot mint the row that satisfies it. The lane legitimately writes that
    kind now, so what stands between it and editing the contract it reports on
    is that its door carries no design field — and a field dropped in silence
    is one the lane believes it recorded.
    """
    foreign = sorted(set(arguments) - _KNOWN_ARGUMENTS)
    if foreign:
        raise ValueError(
            f"Visual QA result for {ticket.external_id} not recorded: "
            f"{', '.join(foreign)} is not an argument of this tool. The as-built block is "
            "`built_surface`; every design field (the three answers, the targets, the mode, "
            "the signature move, the authority bound) belongs to the design stage and is "
            "written with `loregarden_record_ux_answers`."
        )


#: Registered in `tool_registry.EXTENDED_TOOLS`, not `execute_tool`'s chain.
HANDLERS = {McpTool.RECORD_VISUAL_QA_RESULT.value: _record_visual_qa_result}
