"""`newest_design_output_is_read`: finding and repairing a shadowed design output."""

from __future__ import annotations

import json
from typing import NamedTuple

import pytest
from loregarden.agents.registry import UI_DESIGN_AGENT_ID
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import Artifact, ArtifactKind, Ticket
from loregarden.services.artifact_write import write_artifact
from loregarden.services.ux_answers import (
    BuiltSurface,
    amend_with_built_surface,
    latest_ux_answers,
    missing_ux_answers,
)
from loregarden.services.ux_answers_revisions import (
    restore_newest_design_output,
    shadowed_design_outputs,
)
from sqlmodel import Session
from tests.factories import make_ticket, make_workspace

REASON = "Sprite-sheet data only; no page or component in this repo changes."


def _row(session, ticket, **content):
    write_artifact(
        session,
        ticket,
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.UX_ANSWERS,
            title="UX answers",
            content_json=json.dumps(content),
        ),
    )


def test_a_newest_record_below_an_older_revision_is_found_and_restored(db_session):
    """The rows blob-sprite-studio-224 held before the writer was guarded: an
    amendment at revision 3, then the design stage's re-record at revision 0."""
    workspace = make_workspace(db_session, slug="ux-revisions")
    ticket = make_ticket(db_session, workspace_id=workspace.id, external_id="ux-rev-1")
    _row(db_session, ticket, no_change_reason="An older answer, amended three times.", revision=3)
    _row(db_session, ticket, no_change_reason=REASON)
    assert latest_ux_answers(db_session, ticket).no_change_reason != REASON

    violations = shadowed_design_outputs(db_session)
    assert [v.subject_id for v in violations] == [ticket.id]

    assert restore_newest_design_output(db_session, violations) == 1
    latest = latest_ux_answers(db_session, ticket)
    assert (latest.no_change_reason, latest.revision) == (REASON, 4)
    assert shadowed_design_outputs(db_session) == []


def test_records_in_revision_order_are_not_a_violation(db_session):
    workspace = make_workspace(db_session, slug="ux-revisions-ok")
    ticket = make_ticket(db_session, workspace_id=workspace.id, external_id="ux-rev-2")
    _row(db_session, ticket, no_change_reason=REASON)
    _row(db_session, ticket, no_change_reason=REASON, revision=1)

    assert shadowed_design_outputs(db_session) == []


# ---- lg-carry-product-3025: a re-recorded design output outranks an earlier amendment ----
#
# Moved here from test_open_defect_repros.py when the writer started stamping
# `next_ux_revision`: before that, every design output was stored at revision 0
# and lost to any existing amendment, so the `ui-design` stage was refused on an
# omission it had already corrected.


class _ShadowedRecord(NamedTuple):
    session: Session
    ticket: Ticket
    corrected_target: str


_A_DESIGN_OUTPUT = {
    "question": "Which tickets need me now, and why?",
    "action": "Open the ticket the row names",
    "real_data": "2286 open work items on the sandbox snapshot",
    "state_copy": [
        {"state": "loading", "copy": "a skeleton of three rows", "live_controls": ["Cancel"]},
        {
            "state": "empty",
            "copy": "Nothing needs you; land a ticket to see one",
            "live_controls": ["nothing is interactive in the empty state"],
        },
        {"state": "error", "copy": "Could not load work items", "live_controls": ["Retry"]},
        {"state": "in_flight", "copy": "Saving...", "live_controls": ["Cancel"]},
        {
            "state": "keyboard",
            "copy": "Tab reaches the filter, Escape leaves",
            "live_controls": ["filter"],
        },
    ],
    "error_state": {
        "draft_survives": True,
        "retry_offered": True,
        "dismissible": True,
        "recovery_destination": "the Work items page",
    },
    "mode": "read",
    "global_system_effect": "scoped_adaptation",
    "global_system_note": "Scoped to this page; approved by the operator at revision 3.",
}


@pytest.fixture
def shadowed_design_output(db_session: Session) -> _ShadowedRecord:
    """Record a design output, amend it, then re-record the design output corrected."""
    workspace = make_workspace(db_session, slug="shadowed-ux")
    ticket = make_ticket(db_session, workspace_id=workspace.id, external_id="lg-shadowed-ux-1")

    def record(arguments: dict) -> None:
        execute_tool(db_session, McpTool.RECORD_UX_ANSWERS.value, arguments)

    corrected = "client/src/pages/WorkItems.tsx"

    # 1. The design stage records, with a primary_target `missing_ux_answers` refuses.
    record({"ticket_id": ticket.external_id, **_A_DESIGN_OUTPUT, "primary_target": "/wrong.tsx"})
    # 2. The visual lane amends that record: revision 1.
    amend_with_built_surface(
        db_session,
        ticket,
        BuiltSurface.model_validate(
            {
                "recorded_from": corrected,
                "measured_values": [{"name": "content max width", "value": "90rem"}],
                "disposition": "ship",
            }
        ),
    )
    # 3. Rerouted to ui-design, the design stage re-records with the target corrected.
    record({"ticket_id": ticket.external_id, **_A_DESIGN_OUTPUT, "primary_target": corrected})
    return _ShadowedRecord(db_session, ticket, corrected)


def test_a_rerecorded_design_output_outranks_an_earlier_amendment(
    shadowed_design_output: _ShadowedRecord,
) -> None:
    """The design stage's newest output is what `latest_ux_answers` returns."""
    session, ticket, corrected = shadowed_design_output
    latest = latest_ux_answers(session, ticket)
    assert latest is not None
    assert latest.primary_target == corrected


def test_missing_ux_answers_stops_refusing_a_corrected_design_output(
    shadowed_design_output: _ShadowedRecord,
) -> None:
    """A stage that did the right thing is not refused for the row it replaced."""
    session, ticket, _corrected = shadowed_design_output
    assert missing_ux_answers(session, ticket, agent_id=UI_DESIGN_AGENT_ID) == ""
