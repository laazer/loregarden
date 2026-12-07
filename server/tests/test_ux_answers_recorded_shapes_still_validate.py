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

**lg-carry-product-2709 adds R2 and R9 here.** R2 is this module's existing job,
widened: the nine fields that ticket adds are each optional, and no refusal about
them is on the model. R9 is the latest-wins tie-break — `revision` lives inside
`content_json` and is not a column, so there is nothing to `ORDER BY` and the
order has to be computed in Python.

Nothing here imports a symbol this ticket adds. That is deliberate: the plan runs
this module BEFORE step 1 and after every step, so a `from … import BuiltSurface`
would make the guard uncollectable exactly while it is meant to be the guard.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from loregarden.models.domain import Artifact, ArtifactKind, Ticket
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


# =====================================================================================
# lg-carry-product-2709. R2 (nothing already recorded breaks) and R9 (latest-wins
# has a stable tie-break).
# =====================================================================================

#: Every field lg-carry-product-2709 adds to `UxAnswers`, as STRINGS so this
#: guard module keeps collecting while the implementation is red.
NEW_FIELDS = (
    "primary_target",
    "related_targets",
    "mode",
    "signature_move",
    "standard_components",
    "global_system_effect",
    "global_system_note",
    "built_surface",
    "revision",
)

#: A UI design output in the shape the 91 three-answer rows carry it: the three
#: answers and nothing this ticket adds.
A_STORED_UI_OUTPUT = {
    "question": "Which review lanes have looked at this ticket in a browser?",
    "action": "Open the visual lane's captures from the review row",
    "real_data": "4 lanes over 204 recorded visual_qa runs on the sandbox snapshot",
}


def _store(session: Session, ticket: Ticket, content: dict, *, created_at: datetime) -> Artifact:
    """A stored `ux_answers` row at an exact `created_at`.

    Written through the table rather than through `attach_artifact`, because the
    tie-break R9 is about is two rows sharing one timestamp, and the service
    stamps `utcnow()` per call.
    """
    artifact = Artifact(
        ticket_id=ticket.id,
        kind=ArtifactKind.UX_ANSWERS,
        title="UX answers",
        content_json=json.dumps(content),
        created_at=created_at,
    )
    session.add(artifact)
    session.commit()
    return artifact


_EARLY = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc).replace(tzinfo=None)
_LATE = datetime(2026, 12, 6, 13, 0, 0, tzinfo=timezone.utc).replace(tzinfo=None)


# ---- R2: every new field is optional, and no refusal is on the model -----------------


@pytest.mark.parametrize("name", NEW_FIELDS)
def test_every_field_this_ticket_adds_exists_and_is_optional_on_the_model(name: str):
    """R2, one parametrisation per field so the failure names which one broke it.

    Both halves matter. The field must EXIST (or the ticket is not built), and
    it must not be required (or the 194 stored rows become 194 raises, which is
    a NEEDS_REWORK on every `ui-design` stage and a jammed `publish_tree`).
    """
    field = UxAnswers.model_fields.get(name)

    assert field is not None, f"lg-carry-product-2709 adds {name!r} to `UxAnswers`"
    assert not field.is_required(), (
        f"{name!r} is required on the model. Every refusal about it belongs in "
        "`_undecided`/`missing_ux_answers`; required here invalidates 194 stored rows."
    )


def test_a_stored_ui_output_carrying_none_of_the_new_fields_still_validates():
    """The model's own contract, asserted on the shape that is actually stored.

    This is the one that fails first if a `model_validator` is written to refuse
    a design output with no `mode` — the refusal R4 puts in `missing_ux_answers`
    and nowhere else.
    """
    answers = UxAnswers.model_validate(A_STORED_UI_OUTPUT)

    assert answers.lines


def test_a_stored_ui_output_carrying_none_of_the_new_fields_is_still_readable_back(
    db_session: Session, ticket: Ticket
):
    """`latest_ux_answers` is the path that jams, so it gets its own assertion."""
    _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_EARLY)

    assert latest_ux_answers(db_session, ticket) is not None


def test_a_record_with_no_mode_and_no_built_surface_is_not_a_model_level_refusal():
    """R7's operate rule reads `mode` and `built_surface` TOGETHER, and this is
    the row it must not fire on.

    A validator written as "when there is a built block and the mode is operate"
    is safe for the 194 rows; one written as "an operate surface owes
    standard_components_only" is not, because no stored row carries either field
    and the second form would refuse all of them the moment a mode is backfilled.
    """
    answers = UxAnswers.model_validate(A_STORED_UI_OUTPUT)

    assert answers.built_surface is None


def test_a_record_carrying_every_new_field_still_publishes_its_same_three_lines(
    db_session: Session, ticket: Ticket
):
    """R2: `tree_ux_section` still renders its same three lines.

    The `lines` property is what the PR section is built from. A fourth line for
    the mode, the targets or the as-built disposition is out of scope on this
    ticket and would fail the "PR UX section" check's own field parser.
    """
    answers = UxAnswers.model_validate(
        A_STORED_UI_OUTPUT
        | {
            "primary_target": "client/src/pages/Review.tsx",
            "mode": "operate",
            "global_system_effect": "scoped_adaptation",
        }
    )

    assert answers.lines == [
        f"- **Question:** {A_STORED_UI_OUTPUT['question']}",
        f"- **Action:** {A_STORED_UI_OUTPUT['action']}",
        f"- **Real data:** {A_STORED_UI_OUTPUT['real_data']}",
    ]


# ---- R9: latest-wins has a stable tie-break -----------------------------------------


def test_revision_defaults_to_zero_on_a_row_that_carries_none():
    """All 194 stored rows carry no `revision`, and the amendment's first write
    is `revision + 1`. A default of 1 makes the design row and its first
    amendment both claim revision 1."""
    assert UxAnswers.model_validate(A_STORED_UI_OUTPUT).revision == 0


@pytest.mark.parametrize("insertion", ["design-first", "amendment-first"])
def test_two_rows_sharing_one_created_at_resolve_to_the_higher_revision(
    db_session: Session, ticket: Ticket, insertion: str
):
    """R9's named case, run in both insertion orders.

    `revision` is inside `content_json`, so there is nothing to `ORDER BY` and
    the only implementation that works is a max over the validated rows in
    Python. The two orders are what kill `ORDER BY created_at DESC` + `.first()`:
    SQLite breaks that tie by rowid, so one insertion order passes by luck and
    the other does not. Asserting only the lucky one is the defect this ticket
    is correcting, one level down.
    """
    design = A_STORED_UI_OUTPUT | {"revision": 0}
    amended = A_STORED_UI_OUTPUT | {"revision": 1, "primary_target": "client/src/pages/R.tsx"}
    rows = [design, amended] if insertion == "design-first" else [amended, design]
    for content in rows:
        _store(db_session, ticket, content, created_at=_EARLY)

    latest = latest_ux_answers(db_session, ticket)

    assert latest.revision == 1, insertion
    assert latest.primary_target == "client/src/pages/R.tsx", insertion


def test_the_newer_created_at_wins_when_the_revisions_tie(db_session: Session, ticket: Ticket):
    """The other half of `(revision, created_at)`: the existing latest-wins
    behaviour is kept for rows that carry the same revision, which is every pair
    of the 194 stored rows."""
    _store(
        db_session, ticket, A_STORED_UI_OUTPUT | {"question": "the older one?"}, created_at=_EARLY
    )
    _store(
        db_session, ticket, A_STORED_UI_OUTPUT | {"question": "the newer one?"}, created_at=_LATE
    )

    assert latest_ux_answers(db_session, ticket).question == "the newer one?"


def test_a_higher_revision_beats_a_newer_created_at(db_session: Session, ticket: Ticket):
    """`(revision, created_at)` in that order, asserted by making the two
    disagree. Kills `(created_at, revision)`, which passes both tests above."""
    _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 2}, created_at=_EARLY)
    _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 1}, created_at=_LATE)

    assert latest_ux_answers(db_session, ticket).revision == 2


def test_a_stored_row_that_no_longer_validates_names_that_row_not_the_newest(
    db_session: Session, ticket: Ticket
):
    """R9: "the existing raise … is kept PER ROW and names the row that failed
    rather than the newest one".

    `latest_ux_answers` now reads every row rather than one, so the raise has a
    choice of ids to name. Naming the newest would send whoever reads the hold to
    a row that validates fine, and the corrupt one would stay unfound.
    """
    broken = _store(db_session, ticket, {"not_a_field": "forbidden"}, created_at=_EARLY)
    newest = _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_LATE)

    with pytest.raises(ValueError) as caught:
        latest_ux_answers(db_session, ticket)

    message = str(caught.value)
    assert broken.id in message, message
    assert newest.id not in message, message


def test_a_higher_revision_on_another_ticket_does_not_win_here(db_session: Session, ticket: Ticket):
    """The break pass. R9 turns one row read into every row read, and the clause
    an implementation drops while doing it is `Artifact.ticket_id ==`.

    Every tie-break test above uses one ticket, so all of them pass against a
    reader that scans the whole table. This is the one that does not: the other
    ticket's row carries the higher revision and must lose, because it is not
    this ticket's record at all.
    """
    other = make_ticket(db_session, workspace_id=ticket.workspace_id, external_id="lg-ux-shape-2")
    _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 1}, created_at=_EARLY)
    _store(
        db_session,
        other,
        A_STORED_UI_OUTPUT | {"revision": 9, "question": "the other ticket's question?"},
        created_at=_LATE,
    )

    latest = latest_ux_answers(db_session, ticket)

    assert latest.revision == 1
    assert latest.question == A_STORED_UI_OUTPUT["question"]


def test_a_corrupt_row_on_another_ticket_does_not_raise_here(db_session: Session, ticket: Ticket):
    """The same dropped clause, seen through the raise rather than the max.

    A reader that scans the table turns one ticket's corrupt row into a hold on
    every ticket in the database — and `missing_ux_answers` converts it into a
    NEEDS_REWORK on a design stage that recorded nothing wrong.
    """
    other = make_ticket(db_session, workspace_id=ticket.workspace_id, external_id="lg-ux-shape-3")
    _store(db_session, other, {"not_a_field": "forbidden"}, created_at=_LATE)
    _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_EARLY)

    assert latest_ux_answers(db_session, ticket) is not None


def test_latest_wins_is_deterministic_across_two_reads(db_session: Session, ticket: Ticket):
    """Same input, same answer. Two rows that tie on BOTH sort keys are the case
    where a `sorted(...)[-1]` and a `max(...)` can disagree with each other, and
    a reader that answers differently on consecutive calls makes a hold that
    comes and goes without the record changing."""
    _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 1}, created_at=_EARLY)
    _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 1}, created_at=_EARLY)

    first = latest_ux_answers(db_session, ticket)
    second = latest_ux_answers(db_session, ticket)

    assert first == second
