"""A human gate shows the review kit the stage before it wrote.

blob-sprite-studio-189: visual review attached five screenshots and three
judgment steps, and the approval card showed neither. It asked, from the
workflow's fixed checklist, whether the loops of a one-frame style sheet slid,
and the ticket's chat agent told the operator images were "in chat above"
because it had read them itself.
"""

import json

import pytest
from fastapi.testclient import TestClient
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    Artifact,
    ArtifactKind,
    StageStatus,
    Ticket,
    WorkflowInstance,
    Workspace,
)
from loregarden.models.domain.chat_primitives import ReviewShotsPart
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.triage_service import build_gate_triage_sections
from loregarden.services.workflow_service import resolve_workspace_stages
from loregarden.services.workflow_state import set_stage_status
from pydantic import ValidationError
from sqlmodel import Session, select

SHOT_ID = "9325d8f1ddf8464b9d645b2e8fc82569.png"

STEP = {
    "action": "Open the hive-office screenshot and look at the three tiny people.",
    "expect": "You can tell the three builds apart at office size.",
    "wrong_if": "They smear into one blob or float off the floor.",
    "judges": "look",
    "why_person": "Readability at a glance is a person's judgment.",
}


@pytest.fixture
def gated_ticket(client: TestClient, db_session: Session) -> Ticket:
    """A ticket parked at its playtest human gate."""
    assert (
        client.post(
            "/api/workspaces",
            json={"slug": "kit-test", "name": "Kit Test", "workflow_template_slug": "blobert-tdd"},
        ).status_code
        == 201
    )
    resp = client.post(
        "/api/tickets",
        json={
            "workspace_slug": "kit-test",
            "title": "Sprite batch: lock the office style",
            "work_item_type": "milestone",
            "description": "Produce one approved style sheet.",
            "acceptance_criteria": ["One style sheet is approved"],
        },
    )
    assert resp.status_code == 201, resp.text
    ticket = db_session.get(Ticket, resp.json()["id"])
    assert ticket is not None
    instance = db_session.exec(
        select(WorkflowInstance).where(WorkflowInstance.ticket_id == ticket.id)
    ).one()
    workspace = db_session.get(Workspace, ticket.workspace_id)
    _, stages = resolve_workspace_stages(db_session, workspace)
    ticket.workflow_stage_key = "ac_gate"
    set_stage_status(ticket, instance, stages, "ac_gate", StageStatus.DONE)
    db_session.add(ticket)
    db_session.add(instance)
    db_session.commit()
    OrchestrationService(db_session).enter_human_gate(ticket, stage_key="playtest")
    db_session.refresh(ticket)
    return ticket


def _attach_kit(db_session: Session, ticket: Ticket, review: dict) -> None:
    db_session.add(
        Artifact(
            ticket_id=ticket.id,
            kind=ArtifactKind.EVIDENCE,
            title="Visual review",
            evidence_kind="real_surface",
            content_json=json.dumps({"review": review}),
        )
    )
    db_session.commit()


def _gate_view(client: TestClient, ticket: Ticket) -> dict:
    resp = client.get("/api/inbox/approvals", params={"ticket_id": ticket.id})
    assert resp.status_code == 200
    return next(a for a in resp.json() if a["stage_key"] == "playtest")


def test_gate_view_carries_the_kit_and_asks_its_steps(
    client: TestClient, db_session: Session, gated_ticket: Ticket
):
    _attach_kit(
        db_session,
        gated_ticket,
        {"steps": [STEP], "screenshots": [{"capture_id": SHOT_ID, "caption": "Office preview"}]},
    )

    view = _gate_view(client, gated_ticket)

    assert view["review_kit"]["screenshots"] == [
        {"capture_id": SHOT_ID, "caption": "Office preview", "scene": ""}
    ]
    assert view["checklist"] == [
        "Open the hive-office screenshot and look at the three tiny people. "
        "Expect: You can tell the three builds apart at office size. "
        "Wrong if: They smear into one blob or float off the floor."
    ]


def test_gate_without_a_kit_keeps_the_stage_checklist(client: TestClient, gated_ticket: Ticket):
    view = _gate_view(client, gated_ticket)

    assert view["review_kit"] is None
    assert any("Play it and judge" in item for item in view["checklist"])


def test_screenshots_without_steps_leave_the_stage_checklist(
    client: TestClient, db_session: Session, gated_ticket: Ticket
):
    _attach_kit(
        db_session,
        gated_ticket,
        {
            "nothing_to_judge": "Every claim is covered by the sprite check and its pytest run.",
            "screenshots": [{"capture_id": SHOT_ID}],
        },
    )

    view = _gate_view(client, gated_ticket)

    assert view["review_kit"]["screenshots"][0]["capture_id"] == SHOT_ID
    assert any("Play it and judge" in item for item in view["checklist"])


def _ask(db_session: Session, ticket: Ticket, kind: ApprovalKind, checklist: list[str]) -> str:
    approval = Approval(
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        kind=kind,
        title="Decision needed",
        stage_key="generate",
        impact="Approve the canonical draft v0002 before any action sheets?",
        checklist_json=json.dumps(checklist),
    )
    db_session.add(approval)
    db_session.commit()
    return approval.id


def _view(client: TestClient, ticket: Ticket, approval_id: str) -> dict:
    resp = client.get("/api/inbox/approvals", params={"ticket_id": ticket.id})
    assert resp.status_code == 200
    return next(a for a in resp.json() if a["id"] == approval_id)


@pytest.mark.parametrize(
    "kind",
    [ApprovalKind.BLOCK_DECISION, ApprovalKind.OPERATOR_QUESTION, ApprovalKind.CLI_QUESTION],
)
def test_a_decision_question_shows_the_kit_and_its_steps(
    client: TestClient, db_session: Session, gated_ticket: Ticket, kind: ApprovalKind
):
    """blob-sprite-studio-190: "approve canonical v0002?" named evidence dacae282
    in prose, and the card showed no picture of what was being approved."""
    _attach_kit(
        db_session,
        gated_ticket,
        {"steps": [STEP], "screenshots": [{"capture_id": SHOT_ID, "caption": "Canonical v0002"}]},
    )
    approval_id = _ask(db_session, gated_ticket, kind, [])

    view = _view(client, gated_ticket, approval_id)

    assert view["review_kit"]["screenshots"][0]["capture_id"] == SHOT_ID
    assert view["checklist"][0].startswith("Open the hive-office screenshot")


def test_a_human_action_shows_the_kit_and_keeps_its_findings(
    client: TestClient, db_session: Session, gated_ticket: Ticket
):
    _attach_kit(
        db_session, gated_ticket, {"steps": [STEP], "screenshots": [{"capture_id": SHOT_ID}]}
    )
    approval_id = _ask(db_session, gated_ticket, ApprovalKind.HUMAN_ACTION, ["Rotate the key"])

    view = _view(client, gated_ticket, approval_id)

    assert view["review_kit"]["screenshots"][0]["capture_id"] == SHOT_ID
    assert view["checklist"] == ["Rotate the key"]


@pytest.mark.parametrize("kind", [ApprovalKind.CLI_PERMISSION, ApprovalKind.STAGE_PARK])
def test_a_permission_or_park_carries_no_kit(
    client: TestClient, db_session: Session, gated_ticket: Ticket, kind: ApprovalKind
):
    _attach_kit(
        db_session, gated_ticket, {"steps": [STEP], "screenshots": [{"capture_id": SHOT_ID}]}
    )
    approval_id = _ask(db_session, gated_ticket, kind, [])

    view = _view(client, gated_ticket, approval_id)

    assert view["review_kit"] is None
    assert view["checklist"] == []


def test_triage_gate_context_names_the_captures_and_the_card(
    db_session: Session, gated_ticket: Ticket
):
    _attach_kit(
        db_session,
        gated_ticket,
        {"steps": [STEP], "screenshots": [{"capture_id": SHOT_ID, "caption": "Office preview"}]},
    )

    prompt = "\n".join(build_gate_triage_sections(db_session, gated_ticket))

    assert f"capture_id `{SHOT_ID}`: Office preview" in prompt
    card = prompt.split("Show them with `", 1)[1].split("`", 1)[0]
    shown = json.loads(card.replace("…", SHOT_ID))
    assert ReviewShotsPart.model_validate(shown).ticket_id == gated_ticket.id
    assert "You can tell the three builds apart" in prompt


@pytest.mark.parametrize(
    ("ticket_id", "capture_id"),
    [
        ("1ea947ed-5a75-4e26-82f9-6d79c680e720", "../../etc/passwd"),
        ("1ea947ed-5a75-4e26-82f9-6d79c680e720", "/Users/x/style.png"),
        ("blob-sprite-studio-189", SHOT_ID),
    ],
)
def test_review_shots_names_only_stored_captures(ticket_id: str, capture_id: str):
    with pytest.raises(ValidationError):
        ReviewShotsPart.model_validate(
            {"ticket_id": ticket_id, "shots": [{"capture_id": capture_id}]}
        )
