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
            "never as a green. Validated on write; the latest record wins."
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
            },
            required=["ticket_id"],
        ),
    }
]


def _record_visual_qa_result(session: Session, arguments: dict[str, Any]) -> str:
    svc = OrchestrationCallbackService(session)
    ticket = svc.resolve_ticket(ticket_id=arguments["ticket_id"])
    payload = {name: arguments[name] for name in _RECORD_FIELDS if name in arguments}
    try:
        result = VisualQaResult.model_validate(payload)
    except ValidationError as exc:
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


#: Registered in `tool_registry.EXTENDED_TOOLS`, not `execute_tool`'s chain.
HANDLERS = {McpTool.RECORD_VISUAL_QA_RESULT.value: _record_visual_qa_result}
