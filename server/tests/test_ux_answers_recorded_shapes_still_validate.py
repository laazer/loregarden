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

import ast
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from loregarden.models.domain import Artifact, ArtifactKind, InvariantReentry, Ticket
from loregarden.services import ux_answers as ux_answers_module
from loregarden.services import ux_answers_revisions
from loregarden.services.invariant_registry import INVARIANTS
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
    """R9 of lg-carry-product-2709, kept, and R2 of lg-carry-product-3026.

    **Rewritten in place by lg-carry-product-3026, not deleted.** It used to put
    the broken row OLDER than a valid one and require the read to raise — which
    is the exact inverse of R1, the behaviour this ticket removes. Left as it
    was, it would stay green against the validate-every-row read and so report
    that a fix which never landed had landed.

    The rule R9 states survives unchanged for the row actually RETURNED: the
    latest row is the broken one here, so the read still raises, and the message
    still names THAT row rather than a row that validates fine — otherwise
    whoever reads the hold is sent to the wrong artifact and the corrupt one
    stays unfound.
    """
    older_and_valid = _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_EARLY)
    broken = _store(db_session, ticket, {"not_a_field": "forbidden"}, created_at=_LATE)

    with pytest.raises(ValueError) as caught:
        latest_ux_answers(db_session, ticket)

    message = str(caught.value)
    assert broken.id in message, message
    assert older_and_valid.id not in message, message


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


# ---- lg-carry-product-3026: the read is lazy, and the remedy is executable -----------
#
# One historically-invalid row must not block four readers. `latest_ux_answers`
# ranks candidates on the RAW `revision` read out of `content_json`, then
# `created_at`, and validates ONLY the row it returns. The rank key therefore
# runs over rows the model refuses, and a rank key that raises simply moves the
# outage one layer down — which is what the malformed-shape pass below is for.
#
# `raw_revision` is the plan's name for the one reader of that raw field (the
# plan wrote `_raw_revision`; `py_organization_check`'s private-import rule
# refuses a second module importing an underscored name and names promotion as
# the fix, so the shared reader is public)
# (`ux_answers.py`, imported by `ux_answers_revisions.py`). Reached through the
# MODULE rather than imported at the top of this file on purpose: a top-level
# `from … import raw_revision` would make this whole module uncollectable while
# the implementation is still red, and the module's job is to be the guard that
# runs before, during and after.


def _store_raw(session: Session, ticket: Ticket, content_json: str, *, created_at: datetime):
    """A stored row whose `content_json` is an arbitrary string.

    `_store` serialises a dict, so it cannot express the two shapes that break a
    rank key hardest: a body that is not JSON at all, and JSON that is not an
    object. Both are reachable — `content_json` is a free-text column and
    nothing on the table constrains it.
    """
    artifact = Artifact(
        ticket_id=ticket.id,
        kind=ArtifactKind.UX_ANSWERS,
        title="UX answers",
        content_json=content_json,
        created_at=created_at,
    )
    session.add(artifact)
    session.commit()
    return artifact


#: A fourth malformed body the three in `MALFORMED_BODIES` miss. Strictly valid
#: JSON (RFC 8259 number syntax), a JSON object, and a `revision` that is not an
#: integer — exactly R3's third clause — but `json.loads` turns `1e400` into
#: `float('inf')` and `int(inf)` raises `OverflowError`, which is an
#: `ArithmeticError` and not a `ValueError`, so `raw_revision`'s
#: `except (ValueError, TypeError, AttributeError)` does not catch it. `Infinity`
#: and `-1e400` are the same hole; `NaN` happens to land on `ValueError`.
#:
#: It escapes further than the raise this ticket removed: every catch site
#: (`ux_answers._sent_back`, `visual_qa_result` 590/595/723, `tree_ux_section`,
#: `workspace_readiness`) catches `ValueError`, so an `OverflowError` passes
#: straight through all four readers AND through both reconcile detectors.
AN_OVERFLOWING_REVISION = json.dumps(A_STORED_UI_OUTPUT)[:-1] + ', "revision": 1e400}'


#: The bodies R3 names, each one a different way the rank key used to raise or
#: invent: `json.loads` throwing, `.get` on a list, `int()` on a non-number, and
#: `int()` on a number too large for a C int. The fourth is the one every
#: enumerate-the-exceptions reading of totality misses.
MALFORMED_BODIES = [
    pytest.param("not JSON at all", id="not-json"),
    pytest.param(json.dumps(["a", "list", "is", "not", "an", "object"]), id="json-not-an-object"),
    pytest.param(json.dumps(A_STORED_UI_OUTPUT | {"revision": "later"}), id="non-integer-revision"),
    pytest.param(AN_OVERFLOWING_REVISION, id="revision-that-overflows-an-int"),
]


# ---- R1: an older row that no longer validates does not block the newer one ----------


def test_an_older_row_that_no_longer_validates_does_not_block_the_newer_one(
    db_session: Session, ticket: Ticket
):
    """R1, and the test that must go RED against the read at `ux_answers.py:683`
    as it stands at bc9a104e3.

    That read validates every stored row before taking the max, so one row
    written under a looser model raises for ever — on four readers, over
    append-only history nobody can repair. The newer row validates; it is the
    answer.
    """
    _store(db_session, ticket, {"not_a_field": "forbidden"}, created_at=_EARLY)
    _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_LATE)

    latest = latest_ux_answers(db_session, ticket)

    assert latest is not None
    assert latest.question == A_STORED_UI_OUTPUT["question"]


def test_the_winner_is_picked_byraw_revision_not_by_position_among_the_valid_rows(
    db_session: Session, ticket: Ticket
):
    """The mutation R1 alone does not kill: "validate every row, drop the ones
    that fail, max over what is left".

    That passes the test above, and it quietly re-ranks the record. Here the
    valid rows disagree with each other on revision, and the invalid row sits
    between them in time, so a reader that filters-then-maxes on `created_at`
    returns the revision-1 row. `(raw revision, created_at)` returns revision 3.
    """
    _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 3}, created_at=_EARLY)
    _store(db_session, ticket, {"not_a_field": "forbidden", "revision": 2}, created_at=_EARLY)
    _store(
        db_session,
        ticket,
        A_STORED_UI_OUTPUT | {"revision": 1, "question": "the lower revision?"},
        created_at=_LATE,
    )

    assert latest_ux_answers(db_session, ticket).revision == 3


def test_an_older_invalid_row_on_the_same_ticket_does_not_raise_even_when_it_is_the_only_other(
    db_session: Session, ticket: Ticket
):
    """R1 at its smallest: two rows, one of each. Kept separate from the shape
    above so a failure says which half broke."""
    _store(db_session, ticket, {"not_a_field": "forbidden"}, created_at=_EARLY)
    _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_LATE)

    assert latest_ux_answers(db_session, ticket) is not None


# ---- R2: the raise is kept for the row actually returned -----------------------------


def test_an_invalid_row_carrying_the_highestraw_revision_wins_and_raises(
    db_session: Session, ticket: Ticket
):
    """R2's other half, and the mutation that "skip the rows that do not
    validate" would survive.

    Skipping invalid rows passes every R1 test and silently returns a record the
    ticket superseded — a stale promise read as the current one. Ranking is on
    the RAW revision, so the invalid row wins here, and winning means it is the
    row returned, and the row returned is validated.
    """
    valid = _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 1}, created_at=_LATE)
    broken = _store(
        db_session, ticket, {"not_a_field": "forbidden", "revision": 5}, created_at=_EARLY
    )

    with pytest.raises(ValueError) as caught:
        latest_ux_answers(db_session, ticket)

    message = str(caught.value)
    assert broken.id in message, message
    assert valid.id not in message, message


def test_the_raise_still_names_the_ticket_and_says_the_record_no_longer_validates(
    db_session: Session, ticket: Ticket
):
    """The two holds in `services/visual_qa_result.py` embed this message and
    test for its substance, and `missing_ux_answers` turns it into a rework
    reason. R9's wording contract is not weakened by the lazy read."""
    _store(db_session, ticket, {"not_a_field": "forbidden"}, created_at=_LATE)

    with pytest.raises(ValueError) as caught:
        latest_ux_answers(db_session, ticket)

    message = str(caught.value)
    assert ticket.external_id in message, message
    assert "no longer validate" in message, message


# ---- R3: the rank key never raises ---------------------------------------------------


@pytest.mark.parametrize("body", MALFORMED_BODIES)
def test_a_malformed_row_older_than_a_valid_one_does_not_raise(
    db_session: Session, ticket: Ticket, body: str
):
    """R3, malformed row OLDER. The rank key reads this body and must answer 0
    rather than throw: a `json.loads` in a `max(key=…)` re-creates the outage one
    layer down, where no catch site is watching for it.
    """
    _store_raw(db_session, ticket, body, created_at=_EARLY)
    _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_LATE)

    latest = latest_ux_answers(db_session, ticket)

    assert latest is not None
    assert latest.question == A_STORED_UI_OUTPUT["question"]


@pytest.mark.parametrize("body", MALFORMED_BODIES)
def test_a_malformed_row_that_is_the_latest_raises_naming_that_row(
    db_session: Session, ticket: Ticket, body: str
):
    """R3, malformed row LATEST — the half that proves the rank key answered 0
    rather than the read swallowing the row.

    A reader that silently drops every row it cannot parse passes the pass above
    and returns the older record here, which is the stale-promise failure again.
    The malformed row ranks as revision 0 like the valid one, so `created_at`
    decides and the malformed row wins; winning means it is validated, and
    validation fails naming it.
    """
    valid = _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_EARLY)
    broken = _store_raw(db_session, ticket, body, created_at=_LATE)

    with pytest.raises(ValueError) as caught:
        latest_ux_answers(db_session, ticket)

    message = str(caught.value)
    assert broken.id in message, message
    assert valid.id not in message, message


@pytest.mark.parametrize("body", MALFORMED_BODIES)
def test_theraw_revision_reader_answers_zero_on_a_malformed_body(
    db_session: Session, ticket: Ticket, body: str
):
    """The helper on its own, so a failure says the rank key is wrong rather
    than the read. Pure and total: every body in the column has an answer."""
    artifact = _store_raw(db_session, ticket, body, created_at=_EARLY)

    assert ux_answers_module.raw_revision(artifact) == 0


def test_theraw_revision_reader_answers_the_stored_revision_on_a_good_row(
    db_session: Session, ticket: Ticket
):
    """The other direction: a reader hardcoded to 0 passes every malformed case
    above and flattens the whole ranking."""
    artifact = _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 7}, created_at=_EARLY)

    assert ux_answers_module.raw_revision(artifact) == 7


def test_theraw_revision_reader_answers_zero_on_a_row_carrying_no_revision(
    db_session: Session, ticket: Ticket
):
    """All 273 stored rows carry no `revision`, and the amendment's first write
    is `revision + 1`; a default of anything but 0 re-opens lg-carry-product-2709's
    shadowing."""
    artifact = _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_EARLY)

    assert ux_answers_module.raw_revision(artifact) == 0


# ---- R4: `next_ux_revision` validates nothing ----------------------------------------


def test_next_ux_revision_on_a_ticket_whose_only_row_does_not_validate_returns_an_integer(
    db_session: Session, ticket: Ticket
):
    """R4, and the half of lg-carry-product-3026 that makes R5 possible.

    `services/operations/ux_answers_operations.py:62` is the ONLY writer of a
    design output and it calls this. While it reads through `latest_ux_answers`,
    the act both held messages name — "re-record the design answers" — is
    refused by the record tool with the same `ValueError`, so the hold is
    unclearable and the lazy read alone is a half-fix with green tests.
    """
    _store(db_session, ticket, {"not_a_field": "forbidden"}, created_at=_LATE)

    assert ux_answers_module.next_ux_revision(db_session, ticket) == 1


@pytest.mark.parametrize(
    ("revision", "expected"),
    [(0, 1), (4, 5), (12, 13)],
    ids=["revision-0", "revision-4", "revision-12"],
)
def test_next_ux_revision_counts_past_an_unreadable_rowsraw_revision(
    db_session: Session, ticket: Ticket, revision: int, expected: int
):
    """ "One past the highest RAW revision", not "one past the highest valid
    revision" and not a constant.

    Returning 1 regardless passes the test above and writes a re-record that
    ties, or loses to, the unreadable row it is meant to supersede — which is
    `newest_design_output_is_read`'s state, entered by the remedy for this one.
    """
    _store(db_session, ticket, {"not_a_field": "forbidden", "revision": revision}, created_at=_LATE)

    assert ux_answers_module.next_ux_revision(db_session, ticket) == expected


def test_next_ux_revision_takes_the_highestraw_revision_not_the_latest_rows(
    db_session: Session, ticket: Ticket
):
    """`max(raw revision) + 1` over the ticket's rows, so a re-record is newer
    than every row stored, not merely newer than the one a reader ranks first."""
    _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 6}, created_at=_EARLY)
    _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 2}, created_at=_LATE)

    assert ux_answers_module.next_ux_revision(db_session, ticket) == 7


def test_next_ux_revision_is_zero_when_the_ticket_has_no_rows(db_session: Session, ticket: Ticket):
    """The first design output a ticket ever gets is revision 0, as all 273
    stored rows are."""
    assert ux_answers_module.next_ux_revision(db_session, ticket) == 0


@pytest.mark.parametrize("body", MALFORMED_BODIES)
def test_next_ux_revision_does_not_raise_on_a_malformed_body(
    db_session: Session, ticket: Ticket, body: str
):
    """R3 and R4 together: the writer's read goes through the same rank key, so
    a body it cannot parse must not refuse the re-record either."""
    _store_raw(db_session, ticket, body, created_at=_LATE)

    assert ux_answers_module.next_ux_revision(db_session, ticket) == 1


def test_next_ux_revision_counts_only_this_tickets_rows(db_session: Session, ticket: Ticket):
    """The `Artifact.ticket_id ==` clause, on the writer's side of the seam. A
    reader that scans the table hands every new design output in the database a
    revision taken from somebody else's ticket."""
    other = make_ticket(db_session, workspace_id=ticket.workspace_id, external_id="lg-ux-shape-4")
    _store(db_session, other, A_STORED_UI_OUTPUT | {"revision": 9}, created_at=_LATE)
    _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 1}, created_at=_EARLY)

    assert ux_answers_module.next_ux_revision(db_session, ticket) == 2


# ---- R6: one raw-revision reader, two sort keys ---------------------------------------


def _module_tree(module) -> ast.Module:
    return ast.parse(Path(module.__file__).read_text(encoding="utf-8"))


def test_ux_answers_revisions_defines_noraw_revision_reader_of_its_own():
    """R6. `ux_answers_revisions._revision` and the rank key this ticket adds
    answer one question — "what revision does this stored row claim" — and two
    copies of it is the exact drift this ticket is made of. The copy in
    `ux_answers_revisions` is REPLACED by the one in `ux_answers`, not left
    beside it.
    """
    defined = {
        node.name
        for node in ast.walk(_module_tree(ux_answers_revisions))
        if isinstance(node, ast.FunctionDef)
    }

    assert "_revision" not in defined, (
        "`ux_answers_revisions._revision` still exists; R6 replaces it with "
        "`ux_answers.raw_revision` rather than keeping a second copy"
    )


def test_ux_answers_revisions_imports_the_reader_from_ux_answers():
    """The other half: removing `_revision` and inlining `json.loads(...)` at
    each call site satisfies the test above and leaves three copies."""
    imported = {
        alias.name
        for node in ast.walk(_module_tree(ux_answers_revisions))
        if isinstance(node, ast.ImportFrom) and node.module == "loregarden.services.ux_answers"
        for alias in node.names
    }

    assert "raw_revision" in imported, imported


def test_ux_answers_does_not_import_ux_answers_revisions():
    """No cycle. The dependency runs one way, and R6 says which way."""
    imported_modules = {
        node.module
        for node in ast.walk(_module_tree(ux_answers_module))
        if isinstance(node, ast.ImportFrom) and node.module
    }

    assert "loregarden.services.ux_answers_revisions" not in imported_modules


def test_shadowed_still_ranks_created_at_before_revision(db_session: Session, ticket: Ticket):
    """R6's "share the reader, never the sort key".

    `_shadowed` exists to detect that `created_at` and `revision` disagree, so
    ranking it `(revision, created_at)` — the order `latest_ux_answers` uses —
    makes it blind by construction: the highest-revision row becomes "newest" and
    nothing is ever below it. These two rows disagree on purpose.
    """
    _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 5}, created_at=_EARLY)
    _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 1}, created_at=_LATE)

    found = ux_answers_revisions._shadowed(db_session)

    assert ticket.id in found, "a (revision, created_at) rank here reports nothing at all"
    assert found[ticket.id].highest_revision == 5


# ---- R8: re-entry is detected ---------------------------------------------------------

INVARIANT_NAME = "latest_ux_answers_is_readable"


def _readable_invariant():
    found = [invariant for invariant in INVARIANTS if invariant.name == INVARIANT_NAME]
    assert found, (
        f"{INVARIANT_NAME!r} is not in `services/invariant_registry.INVARIANTS`; "
        "R8 registers it there so the reconcile pass runs it"
    )
    return found[0]


def test_the_readability_invariant_is_registered():
    """R8. `test_invariants.py` then carries the rest of the contract for free:
    scheduled exactly once, ticket named by external id, repair convergence."""
    assert _readable_invariant().ticket == "lg-carry-product-3026"


def test_the_readability_invariant_is_report_only_and_says_what_a_person_does():
    """Artifacts are append-only and no agent act can remove a bad row, so there
    is no repair to write: only the design agent re-recording clears it. A
    repair that returned a count nobody could act on would be the sweep shape
    `services/invariants.py` exists to replace."""
    invariant = _readable_invariant()

    assert invariant.repair is None
    assert invariant.report_only
    assert invariant.unrepaired_action.strip()


def test_the_readability_invariant_treats_re_entry_as_expected():
    """EXPECTED, not DEFECT: a validator tightening the way lg-carry-product-885
    did enters this state legitimately, over rows written years earlier. Filing
    it as a broken guard would escalate a bug at the first ticket every time the
    model gets stricter."""
    invariant = _readable_invariant()

    assert invariant.reentry is InvariantReentry.EXPECTED
    assert invariant.expected_because.strip()


def test_the_detector_reports_a_ticket_whose_latest_row_does_not_validate(
    db_session: Session, ticket: Ticket
):
    """R8's detector. This is the ONLY shape of the state that still holds a
    reader once R1 has landed — an invalid row that is not the latest is read
    past and harms nobody."""
    broken = _store(db_session, ticket, {"not_a_field": "forbidden"}, created_at=_LATE)
    _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_EARLY)

    violations = _readable_invariant().detect(db_session)

    assert [violation.ticket_id for violation in violations] == [ticket.id]
    assert broken.id in violations[0].detail, violations[0].detail


def test_the_detector_reports_nothing_when_a_valid_row_sits_above_an_invalid_one(
    db_session: Session, ticket: Ticket
):
    """The pair. A detector written as "any row on the ticket fails" reports all
    32 multi-row tickets the moment one validator tightens, and reports them for
    ever, because nothing can repair a row R1 already reads past."""
    _store(db_session, ticket, {"not_a_field": "forbidden"}, created_at=_EARLY)
    _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_LATE)

    assert _readable_invariant().detect(db_session) == []


def test_the_detector_reports_nothing_for_a_ticket_whose_rows_all_validate(
    db_session: Session, ticket: Ticket
):
    """The live baseline, as a test: 0 of 273 stored rows fail the model today
    (read-only, 2026-12-09), so a detector that fires on the healthy shape would
    file 100-odd findings on its first pass."""
    _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_EARLY)
    _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 1}, created_at=_LATE)

    assert _readable_invariant().detect(db_session) == []


def test_the_detector_discriminates_between_two_tickets_in_one_pass(
    db_session: Session, ticket: Ticket
):
    """Both halves in one call, because the detector scans the whole table: a
    per-ticket check that is right alone can still report the wrong subject when
    rows from two tickets are grouped."""
    healthy = make_ticket(db_session, workspace_id=ticket.workspace_id, external_id="lg-ux-shape-5")
    _store(db_session, healthy, {"not_a_field": "forbidden"}, created_at=_EARLY)
    _store(db_session, healthy, A_STORED_UI_OUTPUT, created_at=_LATE)
    _store(db_session, ticket, {"not_a_field": "forbidden"}, created_at=_LATE)

    violations = _readable_invariant().detect(db_session)

    assert [violation.ticket_id for violation in violations] == [ticket.id]


@pytest.mark.parametrize("body", MALFORMED_BODIES)
def test_the_detector_reports_a_latest_row_whose_body_is_malformed(
    db_session: Session, ticket: Ticket, body: str
):
    """A body the rank key reads as revision 0 is still unreadable when it wins,
    and still holds the four readers. A detector built on `model_validate` alone
    over parsed JSON would crash on the first two of these rather than report
    them."""
    _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_EARLY)
    _store_raw(db_session, ticket, body, created_at=_LATE)

    assert [violation.ticket_id for violation in _readable_invariant().detect(db_session)] == [
        ticket.id
    ]


# ---- R3: the rank key never raises — the shape `int()` answers with OverflowError ----

# `AN_OVERFLOWING_REVISION` is defined beside `MALFORMED_BODIES` above, because
# R3's own parametrised pass runs over it as the fourth body.


def test_theraw_revision_reader_answers_zero_on_a_revision_that_overflows_an_int(
    db_session: Session, ticket: Ticket
):
    """R3, stated as the helper's contract: every body in the column has an
    answer. A `revision` of `1e400` claims no readable integer, so it claims 0."""
    artifact = _store_raw(db_session, ticket, AN_OVERFLOWING_REVISION, created_at=_EARLY)

    assert ux_answers_module.raw_revision(artifact) == 0


def test_an_overflowing_revision_older_than_a_valid_row_does_not_block_the_read(
    db_session: Session, ticket: Ticket
):
    """R1 + R3. The outage the lazy read removed, back one layer down and worse:
    `OverflowError` is not a `ValueError`, so no catch site holds it."""
    _store_raw(db_session, ticket, AN_OVERFLOWING_REVISION, created_at=_EARLY)
    _store(db_session, ticket, A_STORED_UI_OUTPUT, created_at=_LATE)

    latest = latest_ux_answers(db_session, ticket)

    assert latest is not None
    assert latest.question == A_STORED_UI_OUTPUT["question"]


def test_next_ux_revision_does_not_raise_on_a_revision_that_overflows_an_int(
    db_session: Session, ticket: Ticket
):
    """R4. The only writer of a design output calls this, so a raise here is the
    remedy both held messages name being refused again."""
    _store_raw(db_session, ticket, AN_OVERFLOWING_REVISION, created_at=_EARLY)

    assert ux_answers_module.next_ux_revision(db_session, ticket) == 1


def test_the_readability_detector_does_not_raise_on_a_revision_that_overflows_an_int(
    db_session: Session, ticket: Ticket
):
    """R8. The detector ranks before it validates, so the rank key's hole lands
    on the reconcile timer, where the pass dies instead of reporting."""
    _store_raw(db_session, ticket, AN_OVERFLOWING_REVISION, created_at=_LATE)

    assert [violation.ticket_id for violation in _readable_invariant().detect(db_session)] == [
        ticket.id
    ]


def test_the_shadow_detector_does_not_raise_on_a_revision_that_overflows_an_int(
    db_session: Session, ticket: Ticket
):
    """R6 + R9. `_shadowed` ranks through the same shared reader, so the same
    body kills `newest_design_output_is_read`'s detector on the same pass."""
    _store_raw(db_session, ticket, AN_OVERFLOWING_REVISION, created_at=_LATE)
    _store(db_session, ticket, A_STORED_UI_OUTPUT | {"revision": 3}, created_at=_EARLY)

    violations = ux_answers_revisions.shadowed_design_outputs(db_session)

    assert [violation.ticket_id for violation in violations] == [ticket.id]


# ---- R3: the rank key answers 0 for EVERY non-integer revision, not just the ---------
#          one shape that happens to raise
#
# The five `1e400` tests above pin the shape that RAISES, which is the outage.
# They do not pin R3's clause, and a fix that only widens `raw_revision`'s
# `except` tuple passes all five and leaves this red. `int()` is a coercion, not
# a read: it truncates a float, parses a numeric string and counts a bool, so
# three more bodies that carry "a non-integer `revision`" in R3's own words rank
# at a number the row never claimed. Only reading the value and answering 0
# unless it IS an int closes the clause — the same move that closes `1e400`,
# which is why this test sits beside them rather than in a follow-up.


NON_INTEGER_REVISIONS = [
    pytest.param(2.7, 2, id="float-is-truncated-to-2"),
    pytest.param("3", 3, id="numeric-string-is-parsed-as-3"),
    pytest.param(True, 1, id="bool-is-counted-as-1"),
]


@pytest.mark.parametrize(("stored", "coerced"), NON_INTEGER_REVISIONS)
def test_theraw_revision_reader_answers_zero_on_every_non_integer_revision(
    db_session: Session, ticket: Ticket, stored: object, coerced: int
):
    """R3's third clause as a contract over the whole domain.

    Each `coerced` is what `int()` answers today: a number the stored row never
    claimed. A row claiming no readable integer claims 0, so the model's refusal
    of it is reported by the row losing the ranking or by `_validated` naming
    it — never by the ranking inventing a revision for it.
    """
    artifact = _store_raw(
        db_session,
        ticket,
        json.dumps(A_STORED_UI_OUTPUT | {"revision": stored}),
        created_at=_EARLY,
    )

    assert ux_answers_module.raw_revision(artifact) != coerced, (
        "`int()` coerces rather than reads: a non-integer revision must answer 0, "
        "not the number coercion invents for it"
    )
    assert ux_answers_module.raw_revision(artifact) == 0
