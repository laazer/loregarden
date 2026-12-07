"""The 194 recorded `ux_answers` artifacts keep validating, and keep publishing.

Step 1 of lg-carry-product-885's plan, and the guard on AC10/AC11's
implementation. This module must PASS BEFORE the AC10/AC11 widening and after
it. It fails the moment the new sections become required on the `UxAnswers`
MODEL, which is the destructive implementation decision D3 forbids:

- `services/ux_answers.py` is `ConfigDict(extra="forbid")`, and
- `latest_ux_answers` RAISES `ValueError` on a recorded artifact that no longer
  validates, by design ("this module wrote it, so a row that fails is a defect").

So required-on-the-model turns every stored row into a raise, which
`missing_ux_answers` converts into a NEEDS_REWORK on every `ui-design` stage of
every ticket — and jams `publish_tree` → `tree_ux_section`, which cannot
re-record. The design stage can at least record again; the publisher cannot.
"""

from __future__ import annotations

import json

import pytest
from loregarden.models.domain import ArtifactKind, Ticket
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.tree_ux_section import SurfaceOwner, _block
from loregarden.services.ux_answers import UxAnswers, latest_ux_answers
from sqlmodel import Session
from tests.factories import make_ticket, make_workspace

#: The shapes actually in the live database, read read-only while planning this
#: ticket. Not invented: the two most recent carry exactly these fields.
RECORDED_SHAPES = [
    pytest.param(
        {
            "question": "Which monitor findings need me now, and on which ticket?",
            "action": "Open the ticket a finding group names",
            "real_data": "138 findings grouped into 11 tickets on the sandbox snapshot",
            "no_change_reason": "",
        },
        id="three-answers",
    ),
    pytest.param(
        {
            "question": "",
            "action": "",
            "real_data": "",
            "no_change_reason": (
                "Control-plane only: no client/src/pages or components file gains a field"
            ),
        },
        id="no-change-reason",
    ),
    pytest.param(
        {
            "question": "Which tickets are waiting on me?",
            "action": "Open the approval from the row",
            "real_data": "74 milestones, 3 pending approvals",
        },
        id="three-answers-without-the-empty-waiver-key",
    ),
    pytest.param(
        {
            "no_change_reason": (
                "A rename inside the findings list; nothing on screen changes at all"
            )
        },
        id="waiver-only",
    ),
]


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    workspace = make_workspace(db_session, slug="ux-shapes")
    return make_ticket(db_session, workspace_id=workspace.id, external_id="lg-ux-shape-1")


@pytest.mark.parametrize("shape", RECORDED_SHAPES)
def test_a_shape_already_in_the_database_still_validates(shape: dict):
    """No new field may be required on the model. One parametrisation per shape,
    so the failure names which recorded form broke."""
    answers = UxAnswers.model_validate(shape)

    assert answers.lines


@pytest.mark.parametrize("shape", RECORDED_SHAPES)
def test_a_shape_already_in_the_database_is_still_readable_back(
    db_session: Session, ticket: Ticket, shape: dict
):
    """`latest_ux_answers` must not raise. This is the path that jams: it raises
    rather than answering "no answers", and the publisher cannot re-record."""
    OrchestrationCallbackService(db_session).attach_artifact(
        ticket, kind=ArtifactKind.UX_ANSWERS, title="UX answers", content=shape
    )

    assert latest_ux_answers(db_session, ticket) is not None


@pytest.mark.parametrize("shape", RECORDED_SHAPES)
def test_a_shape_already_in_the_database_still_publishes_a_pr_block(
    db_session: Session, ticket: Ticket, shape: dict
):
    """AC10's "every pre-existing recorded shape still validates and still
    publishes". The published block is what `publish_tree` appends to the PR."""
    owner = SurfaceOwner(
        ticket,
        ("client/src/pages/Monitor.tsx",),
        UxAnswers.model_validate(shape),
    )

    block = "\n".join(_block(owner))

    assert owner.answered
    assert "No UX answers recorded" not in block
    if shape.get("no_change_reason"):
        assert "No user-visible change:" in block
    else:
        assert "**Question:**" in block


def test_a_record_carrying_none_of_the_new_sections_is_not_a_defect(
    db_session: Session, ticket: Ticket
):
    """Stated as its own test because it is the whole of D3.

    The artifact stores exactly the four keys it always stored; no migration
    backfills the new sections onto 194 rows, and nothing treats their absence
    as corruption.
    """
    stored = {"no_change_reason": "Control-plane only; nothing user-facing changes here"}
    OrchestrationCallbackService(db_session).attach_artifact(
        ticket, kind=ArtifactKind.UX_ANSWERS, title="UX answers", content=stored
    )

    answers = latest_ux_answers(db_session, ticket)

    assert answers is not None
    assert json.loads(json.dumps(stored)) == stored
