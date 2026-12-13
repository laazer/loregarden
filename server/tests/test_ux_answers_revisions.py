"""`newest_design_output_is_read`: finding and repairing a shadowed design output."""

from __future__ import annotations

import json
from datetime import datetime
from typing import NamedTuple

import pytest
from loregarden.agents.registry import UI_DESIGN_AGENT_ID
from loregarden.mcp.tool_ids import McpTool
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import Artifact, ArtifactKind, Ticket
from loregarden.services import ux_answers_revisions
from loregarden.services.artifact_write import write_artifact
from loregarden.services.invariants import Violation, run_invariant
from loregarden.services.ux_answers import (
    BuiltSurface,
    amend_with_built_surface,
    latest_ux_answers,
    missing_ux_answers,
)
from loregarden.services.ux_answers_readability import (
    LATEST_UX_ANSWERS_IS_READABLE,
    unreadable_latest_records,
)
from loregarden.services.ux_answers_revisions import (
    NEWEST_DESIGN_OUTPUT_IS_READ,
    restore_newest_design_output,
    shadowed_design_outputs,
)
from sqlmodel import Session, select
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


# =====================================================================================
# R9 / R10 of lg-carry-product-3026 — the repair is as total as the detector this
# ticket widened.
#
# lg-carry-product-3228, amended into this ticket by the scope round of 2026-12-09.
# R6 replaced this module's own `int(json.loads(...)["revision"])` with the TOTAL
# `ux_answers.raw_revision`. That is right for the rank key, and R3 required it. But
# `_shadowed` is also the input to a REPAIR, and `restore_newest_design_output`
# re-reads the same body with a bare `json.loads(...)` and then assigns
# `content["revision"] = …`:
#
#   - a body that is not JSON        -> `json.JSONDecodeError`
#   - a body that is JSON but a list -> `TypeError: list indices must be integers`
#
# Before this ticket the malformed row raised inside the DETECTOR and
# `newest_design_output_is_read` reported and repaired nothing. Now the detector
# succeeds — a newest row that is malformed ranks at raw revision 0, so an older row
# carrying revision >= 1 reports it as shadowed — and the raise moved into the repair,
# which is strictly worse: `run_invariant` writes the `INVARIANT_REENTERED` finding
# BEFORE calling `repair` (`services/invariants.py:213-240`), so a DEFECT re-entry is
# escalated for a state that then never gets repaired, with earlier tickets' repair
# rows already appended to the session. It is live reconcile-pass code
# (`reconciliation.PERIODIC_STEPS`), not a test path.
#
# The seam R9 chose: `_shadowed` EXCLUDES any ticket whose newest row is not a
# readable JSON object, and `latest_ux_answers_is_readable` — this ticket's own
# report-only invariant, whose `unrepaired_action` names the only act that clears
# them — owns them. R9 requires the exclusion to be a HANDOVER and not a silent skip,
# which is why every test below asserts BOTH sides.
# =====================================================================================

#: Written through the table rather than through `write_artifact`, because these
#: tests turn on which row is newest and the service stamps `utcnow()` per call.
_EARLY = datetime(2026, 12, 6, 12, 0, 0)
_MIDDLE = datetime(2026, 12, 6, 12, 30, 0)
_LATE = datetime(2026, 12, 6, 13, 0, 0)

#: A body the model accepts, so a test's OTHER row is never the thing under test.
_A_VALID_BODY = {"no_change_reason": REASON}


def _raw_row(session: Session, ticket: Ticket, content_json: str, *, created_at: datetime):
    """A stored `ux_answers` row whose `content_json` is an arbitrary string.

    `_row` serialises a dict, so it cannot express the shapes that break the
    repair: a body that is not JSON at all, and JSON that is not an object. Both
    are reachable — `content_json` is a free-text column and nothing on the
    table constrains it.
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


def _json_row(session: Session, ticket: Ticket, content: dict, *, created_at: datetime):
    return _raw_row(session, ticket, json.dumps(content), created_at=created_at)


#: The two bodies lg-carry-product-3228 reproduced, each naming the exception the
#: repair raises on it today.
UNREADABLE_BODIES = [
    pytest.param("not JSON at all", id="not-json"),
    pytest.param(json.dumps(["a", "list", "is", "not", "an", "object"]), id="json-not-an-object"),
]

#: The same class, past the two the criterion names. Every JSON body that is not an
#: object fails `content["revision"] = …` the same way, so the exclusion has to be
#: written against "not a readable JSON object" rather than against those two shapes.
#: An exclusion special-casing `JSONDecodeError` and `list` passes the pair above and
#: still raises `TypeError` on a bare string, a number or `null`.
WIDER_UNREADABLE_BODIES = [
    *UNREADABLE_BODIES,
    pytest.param(json.dumps("a bare JSON string"), id="json-string"),
    pytest.param(json.dumps(7), id="json-number"),
    pytest.param(json.dumps(None), id="json-null"),
    pytest.param("   ", id="whitespace-only"),
]

#: Bodies that ARE readable JSON objects and so must stay in the repair's hands.
#: `json.loads(content_json or "{}")` answers `{}` for the empty string, and the
#: repair copies `{}` forward with its `revision` moved, which is a complete repair.
READABLE_EMPTY_BODIES = [
    pytest.param("{}", id="empty-object"),
    pytest.param("", id="empty-string-reads-as-an-empty-object"),
]


def _shadowing_ticket(session: Session, slug: str, external_id: str) -> Ticket:
    workspace = make_workspace(session, slug=slug)
    return make_ticket(session, workspace_id=workspace.id, external_id=external_id)


def _shadowed_by(session: Session, ticket: Ticket, newest_body: str) -> Artifact:
    """`_shadowed`'s own shape, with `newest_body` as the newest row.

    The older row carries revision 1 while the newest ranks 0, which is exactly
    the `(created_at)` / `(revision)` disagreement `_shadowed` exists to detect.
    """
    _json_row(session, ticket, _A_VALID_BODY | {"revision": 1}, created_at=_EARLY)
    return _raw_row(session, ticket, newest_body, created_at=_LATE)


# ---- R9: the exclusion, and the handover ---------------------------------------------


@pytest.mark.parametrize("body", UNREADABLE_BODIES)
def test_a_pass_over_an_unreadable_newest_record_completes_without_raising(
    db_session: Session, body: str
):
    """R9's literal reproduction of lg-carry-product-3228, and the test that must
    go RED against b6975f4aa with `JSONDecodeError` and `TypeError` respectively.

    One pass is `detect` then `repair`, in the order `run_invariant` calls them.
    The detector is already total (R6 gave it `raw_revision`); the repair is not.
    """
    ticket = _shadowing_ticket(db_session, "ux-3228-pass", "lg-ux-3228-pass")
    _shadowed_by(db_session, ticket, body)

    violations = shadowed_design_outputs(db_session)

    restore_newest_design_output(db_session, violations)


@pytest.mark.parametrize("body", WIDER_UNREADABLE_BODIES)
def test_an_unreadable_newest_record_is_never_handed_to_the_repair(db_session: Session, body: str):
    """R9's first half. `restore_newest_design_output` copies the body verbatim
    and moves only `revision`, so a body it cannot index must never reach it —
    and the place to stop it is the DETECTOR, which is where this ticket widened
    the input. Excluding it inside the repair instead passes the test above and
    leaves `shadowed_design_outputs` reporting a violation nothing will ever
    clear, on every pass, for ever.

    Called twice: the answer is a function of the stored rows, so a second pass
    must say the same thing.
    """
    ticket = _shadowing_ticket(db_session, "ux-3228-detect", "lg-ux-3228-detect")
    _shadowed_by(db_session, ticket, body)

    first = shadowed_design_outputs(db_session)
    second = shadowed_design_outputs(db_session)

    assert [v.subject_id for v in first] == [], (
        "a ticket whose newest record is not a readable JSON object must leave "
        "`newest_design_output_is_read`, because its repair cannot copy that body forward"
    )
    assert [v.subject_id for v in second] == []
    assert ticket.id not in ux_answers_revisions._shadowed(db_session)


@pytest.mark.parametrize("body", WIDER_UNREADABLE_BODIES)
def test_an_unreadable_newest_record_is_handed_to_the_readability_invariant(
    db_session: Session, body: str
):
    """R9's second half — the exclusion is a HANDOVER, not a silent skip.

    This is the assertion that kills the obvious implementation: add the
    exclusion to `_shadowed`, run the neighbouring suite, ship. That leaves the
    row reported by nobody, which is the same outcome as the raise it replaced
    minus the traceback. `latest_ux_answers_is_readable` is report-only and its
    `unrepaired_action` names the one act that clears it, so it is the owner —
    and because the two detectors rank rows by DIFFERENT keys on purpose (R6),
    taking ownership is a real change to `unreadable_latest_records`, not a
    consequence of the exclusion.
    """
    ticket = _shadowing_ticket(db_session, "ux-3228-handover", "lg-ux-3228-handover")
    newest = _shadowed_by(db_session, ticket, body)

    violations = unreadable_latest_records(db_session)

    assert [v.subject_id for v in violations] == [ticket.id], (
        "the ticket `newest_design_output_is_read` just let go of must be reported by "
        "`latest_ux_answers_is_readable`, or the exclusion loses it"
    )
    assert newest.id in violations[0].detail, violations[0].detail
    assert violations[0].ticket_id == ticket.id


@pytest.mark.parametrize("body", UNREADABLE_BODIES)
def test_the_excluded_ticket_gains_no_row_from_a_repair_pass(db_session: Session, body: str):
    """The repair must not "handle" the body by appending a second unreadable row.

    Copying an unreadable body forward was considered and rejected for R9: it
    satisfies every no-raise assertion and leaves the ticket in the same state
    with one more row in it, every pass, growing an append-only table.
    """
    ticket = _shadowing_ticket(db_session, "ux-3228-no-write", "lg-ux-3228-no-write")
    _shadowed_by(db_session, ticket, body)
    before = len(_rows_of(db_session, ticket))

    restore_newest_design_output(db_session, shadowed_design_outputs(db_session))

    assert len(_rows_of(db_session, ticket)) == before


def _rows_of(session: Session, ticket: Ticket) -> list[Artifact]:
    return list(
        session.exec(
            select(Artifact).where(
                Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.UX_ANSWERS
            )
        ).all()
    )


# ---- R9, break pass: the exclusion is about READABILITY, not about VALIDITY ----------


def test_a_newest_record_the_model_refuses_but_can_still_be_read_is_repaired(
    db_session: Session,
):
    """The mutation R9's own tests do not kill: excluding every ticket whose
    newest row fails `UxAnswers.model_validate`.

    That is a one-word change from the criterion's wording and it abandons the
    repair on the shape lg-carry-product-885's tightening actually produces — a
    perfectly readable JSON object that the model has since stopped accepting.
    `restore_newest_design_output` copies the body verbatim and moves only
    `revision`, so such a row is repairable, and it is still shadowing a higher
    revision while it sits there.
    """
    ticket = _shadowing_ticket(db_session, "ux-3228-invalid", "lg-ux-3228-invalid")
    _shadowed_by(db_session, ticket, json.dumps({"not_a_field": "forbidden", "revision": 0}))

    violations = shadowed_design_outputs(db_session)

    assert [v.subject_id for v in violations] == [ticket.id]
    assert restore_newest_design_output(db_session, violations) == 1
    assert shadowed_design_outputs(db_session) == []


@pytest.mark.parametrize("body", READABLE_EMPTY_BODIES)
def test_a_newest_record_whose_body_is_an_empty_object_is_repaired(db_session: Session, body: str):
    """The boundary between the two sets, and the mutation that reads
    `content_json`'s TRUTHINESS instead of its shape.

    `json.loads(content_json or "{}")` answers `{}` for both of these, and `{}`
    takes `content["revision"] = …` without complaint, so both are repairable.
    An exclusion written as `if not artifact.content_json` drops the empty one
    and passes every unreadable-body test above.
    """
    ticket = _shadowing_ticket(db_session, "ux-3228-empty", "lg-ux-3228-empty")
    _shadowed_by(db_session, ticket, body)

    violations = shadowed_design_outputs(db_session)

    assert [v.subject_id for v in violations] == [ticket.id]
    assert restore_newest_design_output(db_session, violations) == 1
    assert shadowed_design_outputs(db_session) == []


def test_the_repairable_shape_is_still_reported_and_still_repaired(db_session: Session):
    """R9 must not be implemented by narrowing the detector to nothing. The
    original shape `newest_design_output_is_read` was built for — a readable
    design output re-recorded at revision 0 below an amendment — still reports
    and still repairs. `test_a_newest_record_below_an_older_revision_is_found_and_restored`
    covers it on wall-clock timestamps; this one pins it on exact ones, beside
    the exclusion it must survive.
    """
    ticket = _shadowing_ticket(db_session, "ux-3228-control", "lg-ux-3228-control")
    _shadowed_by(db_session, ticket, json.dumps(_A_VALID_BODY))

    violations = shadowed_design_outputs(db_session)

    assert [v.subject_id for v in violations] == [ticket.id]
    assert restore_newest_design_output(db_session, violations) == 1
    assert latest_ux_answers(db_session, ticket).revision == 2
    assert unreadable_latest_records(db_session) == []


def test_an_unreadable_row_that_is_not_the_newest_leaves_the_repair_alone(db_session: Session):
    """The mutation none of the tests above kills: excluding a ticket because
    ANY of its rows is unreadable, instead of because its NEWEST row is.

    R9 scopes the exclusion to "the newest `ux_answers` row", and every other
    test in this section gives the subject exactly two rows, so an exclusion
    written as `any(not readable(a) for a in artifacts)` passes all twelve R9
    cases and every control. Three rows separate the two readings: an unreadable
    row recorded BETWEEN a revision-3 amendment and a revision-0 re-record is
    not the newest, `restore_newest_design_output` never reads it, and the
    ticket is as repairable as the control above. The wider exclusion abandons
    it, and `latest_ux_answers_is_readable` does not own it either — its own
    latest row is readable — so the ticket would fall out of both invariants
    and shadow its design output for ever, which is the silent skip R9 forbids
    arriving by a different door.
    """
    ticket = _shadowing_ticket(db_session, "ux-3228-middle", "lg-ux-3228-middle")
    _json_row(db_session, ticket, _A_VALID_BODY | {"revision": 3}, created_at=_EARLY)
    _raw_row(db_session, ticket, "not JSON at all", created_at=_MIDDLE)
    _json_row(db_session, ticket, _A_VALID_BODY | {"revision": 0}, created_at=_LATE)

    violations = shadowed_design_outputs(db_session)

    assert [v.subject_id for v in violations] == [ticket.id]
    assert restore_newest_design_output(db_session, violations) == 1
    assert shadowed_design_outputs(db_session) == []
    assert latest_ux_answers(db_session, ticket).revision == 4
    assert unreadable_latest_records(db_session) == []


# ---- R10: no partial repair ----------------------------------------------------------


@pytest.mark.parametrize("order", ["unrepairable-first", "repairable-first"])
def test_a_pass_with_one_repairable_and_one_untouchable_repairs_one_and_counts_it(
    db_session: Session, order: str
):
    """R10. Two tickets in one pass: the repairable one is repaired, the one the
    repair must not touch is left, and the return value is 1 of 2.

    Both orders, because the failure lg-carry-product-3228 reported is
    order-dependent and only one order exposes it: the repair appends a row per
    violation, so a raise part-way through the loop leaves the EARLIER tickets'
    repair rows on the session, under a finding `run_invariant` already wrote
    saying the state was reported. A repair that stops at the first row it
    cannot read is a partial write with a clean-looking report over it.

    The untouchable ticket is passed in as a hand-built `Violation` on purpose:
    `detect` and `repair` are two calls, and `run_invariant` holds the list
    between them, so the repair must stay total over a violation its own re-read
    of `_shadowed` no longer recognises. That is also the only way to hand it a
    two-violation pass once R9's exclusion has landed.
    """
    workspace = make_workspace(db_session, slug="ux-3228-partial")
    repairable = make_ticket(
        db_session, workspace_id=workspace.id, external_id="lg-ux-3228-repairable"
    )
    untouchable = make_ticket(
        db_session, workspace_id=workspace.id, external_id="lg-ux-3228-untouchable"
    )
    _shadowed_by(db_session, repairable, json.dumps(_A_VALID_BODY))
    _shadowed_by(db_session, untouchable, "not JSON at all")
    untouchable_rows = len(_rows_of(db_session, untouchable))

    stale = Violation(
        subject_id=untouchable.id,
        ticket_id=untouchable.id,
        entered_at=_LATE,
        detail="carried over from an earlier pass, before the newest row went unreadable",
    )
    detected = shadowed_design_outputs(db_session)
    assert [v.subject_id for v in detected] == [repairable.id]
    violations = [stale, *detected] if order == "unrepairable-first" else [*detected, stale]

    repaired = restore_newest_design_output(db_session, violations)

    assert repaired == 1, (
        "a repair returning len(violations) reports work it did not do; "
        "`run_invariant` logs the shortfall and leaves the rest for the next pass"
    )
    assert repaired < len(violations)
    latest = latest_ux_answers(db_session, repairable)
    assert (latest.no_change_reason, latest.revision) == (REASON, 2), order
    assert len(_rows_of(db_session, untouchable)) == untouchable_rows, order


def test_a_pass_whose_every_violation_is_repairable_still_counts_all_of_them(
    db_session: Session,
):
    """The other direction, so R10 is not satisfied by a repair hardcoded to
    stop at one. Two repairable tickets in one pass return 2.
    """
    workspace = make_workspace(db_session, slug="ux-3228-both")
    first = make_ticket(db_session, workspace_id=workspace.id, external_id="lg-ux-3228-both-1")
    second = make_ticket(db_session, workspace_id=workspace.id, external_id="lg-ux-3228-both-2")
    _shadowed_by(db_session, first, json.dumps(_A_VALID_BODY))
    _shadowed_by(db_session, second, json.dumps(_A_VALID_BODY))

    violations = shadowed_design_outputs(db_session)

    assert {v.subject_id for v in violations} == {first.id, second.id}
    assert restore_newest_design_output(db_session, violations) == 2
    assert shadowed_design_outputs(db_session) == []


# ---- R9 + R10 on the live path: the reconcile pass, not the two functions -------------


def test_the_reconcile_pass_over_a_mixed_table_completes_and_repairs_what_it_can(
    db_session: Session,
):
    """`run_invariant` itself, over one table holding both shapes.

    The two functions passing in isolation is what "`tests/test_ux_answers_revisions.py`
    passes unchanged" already asserted, and it was not sufficient: this is live
    reconcile-pass code (`reconciliation.PERIODIC_STEPS`), and the failure is in
    the composition — report, then repair, with the list held between them. Both
    invariants are run here, in the order the pass runs them, so nothing is
    mocked and no catch site is simulated.
    """
    workspace = make_workspace(db_session, slug="ux-3228-reconcile")
    repairable = make_ticket(db_session, workspace_id=workspace.id, external_id="lg-ux-3228-rc-1")
    unreadable = make_ticket(db_session, workspace_id=workspace.id, external_id="lg-ux-3228-rc-2")
    _shadowed_by(db_session, repairable, json.dumps(_A_VALID_BODY))
    _shadowed_by(db_session, unreadable, "not JSON at all")

    shadow_check = run_invariant(db_session, NEWEST_DESIGN_OUTPUT_IS_READ)
    readable_check = run_invariant(db_session, LATEST_UX_ANSWERS_IS_READABLE)

    assert (shadow_check.found, shadow_check.repaired) == (1, 1), (
        "the pass sees only the ticket it can repair, and repairs it"
    )
    assert latest_ux_answers(db_session, repairable).revision == 2
    assert readable_check.found == 1, "the unreadable ticket is reported by the other invariant"
    assert readable_check.unrepaired == 1, (
        "report-only, so every pass reports it: nothing but a re-record clears it"
    )
