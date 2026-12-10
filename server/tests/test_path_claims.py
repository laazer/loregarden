"""Sibling tickets claiming the same files: the typed result, and the worlds it tells apart.

Covers spec `d06b6aa6` R1 (the result types and their construction invariants),
R2 (a drop recorded at the branch that drops it), R3 (logging parity across
every drop site) and R4 (eight worlds, eight answers, instead of one `[]`).

The defect under repair: `sibling_overlaps` returned a bare `list`, so "no
sibling claims these files" and "there was nothing to compare" were the same
value — and 123 of the 339 newest-per-ticket plan artifacts this code reads
name no readable file (2026-12-07, read-only).
"""

from __future__ import annotations

import json
import logging
from unittest import mock

import pytest
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.agents.plan_context import ARTIFACT_KIND as PLAN_KIND
from loregarden.agents.sibling_claims_context import (
    HEADING,
    MAX_SIBLINGS,
    build_sibling_claims_context,
)
from loregarden.models.domain import (
    AgentRun,
    Artifact,
    MemoryBriefingAssembly,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.path_claim_enums import (
    ClaimDropReason,
    ClaimOutcome,
    PathClaimSource,
)
from loregarden.services.path_claims import (
    ClaimsRead,
    OverlapRead,
    PathClaim,
    SiblingOverlap,
    sibling_overlaps,
    ticket_claims,
)
from loregarden.services.seed import seed_database
from loregarden.services.workspace_paths import resolve_agent_context_dir
from loregarden.testing.factories import make_artifact, make_ticket, make_workspace
from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool

LAND = "server/loregarden/services/land_ticket.py"

#: Serena's drop reasons (oraios/serena, pass AH). They have no producer in
#: this tree, so shipping them would be a vocabulary nothing can emit (AC2).
SERENA_REASONS = ("outside_repository", "absent_from_disk", "ignored_path")


@pytest.fixture
def session():
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with Session(engine) as s:
        yield s


@pytest.fixture
def tree(session):
    """A milestone with a feature holding two tasks, and a second milestone."""
    ws = make_workspace(session)
    root = make_ticket(
        session, workspace_id=ws.id, external_id="m-1", work_item_type=WorkItemType.MILESTONE
    )
    feature = make_ticket(
        session,
        workspace_id=ws.id,
        external_id="f-2",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=root.id,
    )
    task = _task(session, ws, "t-3", feature)
    sibling = _task(session, ws, "t-4", feature)
    other_root = make_ticket(
        session, workspace_id=ws.id, external_id="m-9", work_item_type=WorkItemType.MILESTONE
    )
    return {
        "ws": ws,
        "root": root,
        "feature": feature,
        "task": task,
        "sibling": sibling,
        "other_root": other_root,
    }


def _task(session: Session, ws: Workspace, external_id: str, parent: Ticket) -> Ticket:
    return make_ticket(
        session,
        workspace_id=ws.id,
        external_id=external_id,
        parent_ticket_id=parent.id,
        state=TicketState.IN_PROGRESS,
    )


_RUNS = iter(range(1, 10_000))


def _changed(session: Session, ticket: Ticket, *paths: str, raw: str | None = None) -> None:
    session.add(
        AgentRun(
            run_code=f"run-{ticket.external_id}-{next(_RUNS)}",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="backend_implementer",
            stage_key="implement",
            changed_paths_json=raw if raw is not None else json.dumps(list(paths)),
            changed_paths_recorded_at=utcnow(),
        )
    )
    session.commit()


def _plan(session: Session, ticket: Ticket, modules_touched: object) -> None:
    make_artifact(
        session,
        ticket_id=ticket.id,
        kind=PLAN_KIND,
        title="Plan",
        content={"approach": "x", "modules_touched": modules_touched},
    )


def _plan_without_modules_touched(session: Session, ticket: Ticket) -> None:
    """The commonest live shape: a plan with no `modules_touched` key at all.

    99 of the 123 operative plans that name no readable file (2026-12-07).
    """
    make_artifact(
        session, ticket_id=ticket.id, kind=PLAN_KIND, title="Plan", content={"approach": "x"}
    )


def _plan_raw(session: Session, ticket: Ticket, content_json: str) -> None:
    """A plan artifact whose stored body is not a usable plan object.

    `make_artifact` takes a dict and serialises it, so the two unreadable-content
    worlds (a JSON list, and bytes that are not JSON) are written directly.
    """
    session.add(
        Artifact(ticket_id=ticket.id, kind=PLAN_KIND, title="Plan", content_json=content_json)
    )
    session.commit()


# ===========================================================================
# R1 — the policy is the type: three members, and a verdict that cannot
# disagree with the rows it carries. No Session reaches these.
# ===========================================================================


def _ticket() -> Ticket:
    return Ticket(external_id="sib-x", title="A sibling", workspace_id="ws")


def _one_overlap() -> SiblingOverlap:
    return SiblingOverlap(
        sibling=_ticket(), shared=(PathClaim(path=LAND, source=PathClaimSource.PLANNED),)
    )


def _claims_read(**over) -> ClaimsRead:
    """A FOUND `ClaimsRead` with one claim, overridden field by field."""
    fields = {
        "claims": {LAND: PathClaimSource.PLANNED},
        "outcome": ClaimOutcome.FOUND,
        "drops": {},
    }
    return ClaimsRead(**(fields | over))


def _overlap_read(**over) -> OverlapRead:
    """A FOUND `OverlapRead` with one overlap, overridden field by field.

    Every field is passed explicitly: the invariants are the subject, not which
    fields happen to carry dataclass defaults.
    """
    fields = {
        "overlaps": (_one_overlap(),),
        "outcome": ClaimOutcome.FOUND,
        "drops": {},
        "ours": _claims_read(),
        "siblings_considered": 1,
        "siblings_contributing_no_claims": 0,
    }
    return OverlapRead(**(fields | over))


def test_claim_outcome_has_exactly_three_members():
    """R1.1. The guard against the wrong turn `RetrievalEmptiness` already took
    in this tree: widening the verdict to carry the cause, so that adding a
    cause widens what every consumer switches on."""
    assert len(ClaimOutcome) == 3
    assert {o.value for o in ClaimOutcome} == {"found", "empty", "unavailable"}


def test_the_drop_reasons_are_the_seven_measured_causes_and_not_serenas_three():
    """AC2. Serena's OUTSIDE_REPOSITORY / ABSENT_FROM_DISK / IGNORED_PATH have no
    producer in this tree; the seven here each have a site and a live count."""
    assert {r.value for r in ClaimDropReason} == {
        "plan_names_no_files",
        "plan_shape_unknown",
        "plan_is_count_summary",
        "plan_entry_names_no_path",
        "plan_content_unreadable",
        "run_paths_unreadable",
        "sibling_enumeration_failed",
    }
    assert not {r.value for r in ClaimDropReason} & set(SERENA_REASONS)


def test_found_with_no_rows_is_unconstructible():
    """R1.2. FOUND is a claim about rows; with none it is the confident lie."""
    with pytest.raises(ValueError):
        _overlap_read(overlaps=())
    with pytest.raises(ValueError):
        _claims_read(claims={})


@pytest.mark.parametrize("outcome", [ClaimOutcome.EMPTY, ClaimOutcome.UNAVAILABLE])
def test_rows_under_a_verdict_that_denies_them_are_unconstructible(outcome):
    """R1.2/R1.3. FOUND <=> non-empty, in both directions: rows may not travel
    under EMPTY either, or `if read.overlaps` and `read.outcome` disagree."""
    with pytest.raises(ValueError):
        _overlap_read(outcome=outcome, drops={ClaimDropReason.PLAN_SHAPE_UNKNOWN: 1})


def test_empty_carrying_drops_is_unconstructible():
    """R1.4, and the ticket's own criterion 1. This is the invariant that makes
    a zero trustworthy: if anything was dropped, the zero is UNAVAILABLE."""
    with pytest.raises(ValueError):
        _overlap_read(
            overlaps=(),
            outcome=ClaimOutcome.EMPTY,
            drops={ClaimDropReason.PLAN_NAMES_NO_FILES: 1},
        )
    with pytest.raises(ValueError):
        _claims_read(
            claims={},
            outcome=ClaimOutcome.EMPTY,
            drops={ClaimDropReason.PLAN_NAMES_NO_FILES: 1},
        )


def test_unavailable_with_nothing_wrong_to_report_is_unconstructible():
    """R1 invariant 3. UNAVAILABLE must carry its cause: either a drop reason or
    an uncounted sibling total. An UNAVAILABLE that says nothing is the same
    unexplained silence this ticket removes, with a new name on it."""
    with pytest.raises(ValueError):
        _overlap_read(overlaps=(), outcome=ClaimOutcome.UNAVAILABLE, drops={})


def test_empty_with_an_uncounted_sibling_total_is_unconstructible():
    """R1 invariant 2. EMPTY asserts a real zero, which nobody can assert
    without having counted the siblings it was compared against."""
    with pytest.raises(ValueError):
        _overlap_read(overlaps=(), outcome=ClaimOutcome.EMPTY, siblings_considered=None)


@pytest.mark.parametrize(
    "outcome", [ClaimOutcome.FOUND, ClaimOutcome.EMPTY, ClaimOutcome.UNAVAILABLE]
)
def test_a_drop_count_of_zero_is_unconstructible_under_every_outcome(outcome):
    """R1.5. A cause that did not fire is absent, never present-and-zero: a
    `{RUN_PATHS_UNREADABLE: 0}` entry renders as a disclosure of a drop that
    never happened, and `reason in drops` stops meaning anything."""
    rows = {} if outcome is not ClaimOutcome.FOUND else {"overlaps": (_one_overlap(),)}
    extra = {"siblings_considered": None} if outcome is ClaimOutcome.UNAVAILABLE else {}
    with pytest.raises(ValueError):
        _overlap_read(
            outcome=outcome,
            drops={ClaimDropReason.RUN_PATHS_UNREADABLE: 0},
            **({"overlaps": ()} | rows),
            **extra,
        )


def test_siblings_considered_zero_means_no_open_siblings_and_none_means_the_count_failed():
    """R1.6/R7.1. The two values are not interchangeable and the type keeps them
    apart: 0 constructs only with a counted zero, None only with UNAVAILABLE.

    0 means *this ticket has no open siblings* — a measured fact.
    None means *the sibling enumeration failed* — nothing was measured.
    """
    no_siblings = _overlap_read(
        overlaps=(),
        outcome=ClaimOutcome.EMPTY,
        siblings_considered=0,
        siblings_contributing_no_claims=0,
    )
    assert no_siblings.siblings_considered == 0

    could_not_count = _overlap_read(
        overlaps=(),
        outcome=ClaimOutcome.UNAVAILABLE,
        drops={ClaimDropReason.SIBLING_ENUMERATION_FAILED: 1},
        siblings_considered=None,
        siblings_contributing_no_claims=None,
    )
    assert could_not_count.siblings_considered is None
    # A guessed zero may not wear UNAVAILABLE's clothes either way round.
    with pytest.raises(ValueError):
        _overlap_read(overlaps=(), outcome=ClaimOutcome.EMPTY, siblings_considered=None)


def test_the_drops_a_result_carries_are_not_the_callers_dict():
    """R1 risk 1. A `Mapping` field on a frozen dataclass is neither hashable nor
    deeply immutable; without a copy, one consumer mutates another's drops and
    the aggregate changes under a reader that already rendered it."""
    mine = {ClaimDropReason.PLAN_SHAPE_UNKNOWN: 1}
    read = _overlap_read(overlaps=(), outcome=ClaimOutcome.UNAVAILABLE, drops=mine)

    mine[ClaimDropReason.RUN_PATHS_UNREADABLE] = 7
    assert dict(read.drops) == {ClaimDropReason.PLAN_SHAPE_UNKNOWN: 1}
    with pytest.raises(TypeError):
        read.drops[ClaimDropReason.RUN_PATHS_UNREADABLE] = 7  # type: ignore[index]


# ===========================================================================
# R2 — every drop is recorded at the branch that drops it, with its cause
# ===========================================================================


def test_a_plan_that_names_no_file_at_all_drops_with_its_cause(session, tree):
    """R2.1. 99 of 123 live cases: no `modules_touched` key. Today this is the
    silent `plan.get("modules_touched", [])` that reads as independence."""
    _plan_without_modules_touched(session, tree["task"])

    read = ticket_claims(session, tree["task"])

    assert read.outcome is ClaimOutcome.UNAVAILABLE
    assert dict(read.drops) == {ClaimDropReason.PLAN_NAMES_NO_FILES: 1}


def test_an_empty_modules_touched_list_drops_as_naming_no_file(session, tree):
    """R2.1. 1 of the 123: the key is there and the list is empty."""
    _plan(session, tree["task"], [])

    read = ticket_claims(session, tree["task"])

    assert dict(read.drops) == {ClaimDropReason.PLAN_NAMES_NO_FILES: 1}


def test_a_plan_of_unknown_shape_and_a_count_summary_are_different_causes(session, tree):
    """R2.2. Both arms of the one `except ValidationError`, and the reason says
    which fired. One shared reason would make R3.2's parity test unwritable."""
    _plan(session, tree["task"], 42)
    unknown = ticket_claims(session, tree["task"])

    other = _task(session, tree["ws"], "t-counts", tree["feature"])
    _plan(session, other, {"new": 3, "edited": 10})
    summary = ticket_claims(session, other)

    assert dict(unknown.drops) == {ClaimDropReason.PLAN_SHAPE_UNKNOWN: 1}
    assert dict(summary.drops) == {ClaimDropReason.PLAN_IS_COUNT_SUMMARY: 1}


def test_a_plan_whose_every_entry_is_prose_drops_as_naming_no_path(session, tree):
    """R2.1. `_leading_path` returns "" for every entry; 8 live cases."""
    _plan(session, tree["task"], ["tests", "the approvals inbox", "docs"])

    read = ticket_claims(session, tree["task"])

    assert dict(read.drops) == {ClaimDropReason.PLAN_ENTRY_NAMES_NO_PATH: 1}


@pytest.mark.parametrize(
    "content_json",
    ['["server/a.py"]', "{}", "{not json"],
    ids=["a_json_list", "an_empty_object", "not_json_at_all"],
)
def test_a_plan_artifact_whose_content_is_unreadable_drops_with_its_cause(
    session, tree, content_json
):
    """R2.1, and the test that forces `plan_context` to separate two values that
    are `None` today: *no plan yet* and *every plan unreadable*."""
    _plan_raw(session, tree["task"], content_json)

    read = ticket_claims(session, tree["task"])

    assert read.outcome is ClaimOutcome.UNAVAILABLE
    assert dict(read.drops) == {ClaimDropReason.PLAN_CONTENT_UNREADABLE: 1}


def test_an_unreadable_changed_paths_row_drops_while_the_other_runs_answer(session, tree):
    """R2.1. 0 of 4,001 live runs: counted and logged, with no repair built —
    and a reviewer should not argue one in (spec R2, plan risk 7)."""
    _changed(session, tree["task"], raw="{not json")
    _changed(session, tree["task"], LAND)

    read = ticket_claims(session, tree["task"])

    assert read.outcome is ClaimOutcome.FOUND
    assert read.claims == {LAND: PathClaimSource.OBSERVED}
    assert dict(read.drops) == {ClaimDropReason.RUN_PATHS_UNREADABLE: 1}


def test_a_failing_sibling_enumeration_drops_with_its_cause(session, tree):
    """R2.1. The one UNAVAILABLE world with no plan-shaped cause, and the reason
    `siblings_considered is None` has something to carry."""
    _changed(session, tree["task"], LAND)

    with mock.patch(
        "loregarden.services.path_claims.subtree_root", side_effect=RuntimeError("no root")
    ):
        read = sibling_overlaps(session, tree["task"])

    assert read.outcome is ClaimOutcome.UNAVAILABLE
    assert dict(read.drops) == {ClaimDropReason.SIBLING_ENUMERATION_FAILED: 1}
    assert read.siblings_considered is None


def test_two_siblings_dropping_differently_carry_both_reasons_once_each(session, tree):
    """R2.3. The drops are per-cause counts, not a boolean and not a total."""
    ws, feature = tree["ws"], tree["feature"]
    _changed(session, tree["task"], LAND)
    _plan(session, tree["sibling"], 42)
    _plan(session, _task(session, ws, "t-prose", feature), ["tests"])

    read = sibling_overlaps(session, tree["task"])

    assert dict(read.drops) == {
        ClaimDropReason.PLAN_SHAPE_UNKNOWN: 1,
        ClaimDropReason.PLAN_ENTRY_NAMES_NO_PATH: 1,
    }


def test_two_siblings_dropping_for_one_reason_sum_to_two(session, tree):
    """R2.3. Summed across siblings, not deduplicated to a set of reasons: the
    share R9 discloses is "N of M siblings", which a set cannot answer."""
    ws, feature = tree["ws"], tree["feature"]
    _changed(session, tree["task"], LAND)
    _plan(session, tree["sibling"], 42)
    _plan(session, _task(session, ws, "t-second", feature), 42)

    read = sibling_overlaps(session, tree["task"])

    assert dict(read.drops) == {ClaimDropReason.PLAN_SHAPE_UNKNOWN: 2}


def test_our_own_drops_stay_on_ours_and_never_join_the_sibling_total(session, tree):
    """R2's highest-cost ambiguity, as a test. `_planned_paths` runs once per
    candidate sibling AND once for us; conflating the two makes R9's caveat
    count this ticket's own missing plan as a sibling's."""
    _changed(session, tree["task"], raw="{not json")
    _changed(session, tree["task"], LAND)
    _plan(session, tree["sibling"], 42)

    read = sibling_overlaps(session, tree["task"])

    assert dict(read.ours.drops) == {ClaimDropReason.RUN_PATHS_UNREADABLE: 1}
    assert dict(read.drops) == {ClaimDropReason.PLAN_SHAPE_UNKNOWN: 1}
    assert ClaimDropReason.RUN_PATHS_UNREADABLE not in read.drops


def test_a_no_diff_ticket_drops_nothing_because_it_claims_nothing_here(session, tree):
    """R2.4. A declared non-write is not a failed read. lg-carry-product-887's
    "server/loregarden/ — UNTOUCHED" read as a claim on every server file."""
    task = tree["task"]
    task.no_diff_reason = "The deliverable is another repository."
    session.add(task)
    session.commit()
    _plan(session, task, ["server/loregarden/ — UNTOUCHED"])

    read = ticket_claims(session, task)
    overlaps = sibling_overlaps(session, task)

    assert read.outcome is ClaimOutcome.EMPTY
    assert dict(read.drops) == {}
    assert overlaps.outcome is ClaimOutcome.EMPTY
    assert dict(overlaps.drops) == {}


def test_an_initiative_has_no_siblings_and_that_zero_is_measured(session, tree):
    """R2.5. An initiative roots no landing tree, so nothing lands beside it:
    0 siblings considered is a fact here, not a failure to count."""
    initiative = make_ticket(
        session, workspace_id=None, external_id="i-1", work_item_type=WorkItemType.INITIATIVE
    )
    session.add(
        AgentRun(
            run_code="run-i",
            ticket_id=initiative.id,
            workspace_id=tree["ws"].id,
            agent_id="planner",
            stage_key="plan",
            changed_paths_json=json.dumps([LAND]),
            changed_paths_recorded_at=utcnow(),
        )
    )
    session.commit()

    read = sibling_overlaps(session, initiative)

    assert read.outcome is ClaimOutcome.EMPTY
    assert dict(read.drops) == {}
    assert read.siblings_considered == 0
    assert read.overlaps == ()


def test_a_sibling_with_no_plan_yet_is_not_a_drop_but_is_counted_as_contributing_nothing(
    session, tree
):
    """R2 assumption, and the UX record's tie-break. A sibling that has not
    reached the plan stage is legitimate, so no cause fired — but from the
    operator's side the comparison still happened against nothing, so it is
    counted, and R9 discloses the share."""
    _changed(session, tree["task"], LAND)

    read = sibling_overlaps(session, tree["task"])

    assert read.outcome is ClaimOutcome.EMPTY
    assert dict(read.drops) == {}
    assert read.siblings_considered == 1
    assert read.siblings_contributing_no_claims == 1


# ===========================================================================
# R3 — every drop site logs, at warning or above, naming the ticket
# ===========================================================================


def _warnings(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.levelno >= logging.WARNING]


def _drop_once(session: Session, ticket: Ticket, reason: ClaimDropReason) -> None:
    """Set ``ticket`` up so exactly ``reason`` fires, once."""
    if reason is ClaimDropReason.PLAN_NAMES_NO_FILES:
        _plan_without_modules_touched(session, ticket)
    elif reason is ClaimDropReason.PLAN_SHAPE_UNKNOWN:
        _plan(session, ticket, 42)
    elif reason is ClaimDropReason.PLAN_IS_COUNT_SUMMARY:
        _plan(session, ticket, {"new": 3, "edited": 10})
    elif reason is ClaimDropReason.PLAN_ENTRY_NAMES_NO_PATH:
        _plan(session, ticket, ["tests"])
    elif reason is ClaimDropReason.PLAN_CONTENT_UNREADABLE:
        _plan_raw(session, ticket, '["server/a.py"]')
    elif reason is ClaimDropReason.RUN_PATHS_UNREADABLE:
        _changed(session, ticket, raw="{not json")
    else:
        raise AssertionError(f"no fixture for {reason}")


@pytest.mark.parametrize(
    "reason",
    [r for r in ClaimDropReason if r is not ClaimDropReason.SIBLING_ENUMERATION_FAILED],
    ids=lambda r: r.value,
)
def test_every_drop_site_emits_exactly_one_warning_naming_the_ticket(session, tree, caplog, reason):
    """R3.1. `debug`/`info` is below the default handler level, so a failure
    reported there is reported nowhere (CLAUDE.md). One record, not one per
    dropped path, and the ticket named so the line is actionable."""
    _drop_once(session, tree["task"], reason)

    with caplog.at_level(logging.WARNING):
        read = ticket_claims(session, tree["task"])

    assert reason in read.drops
    [record] = _warnings(caplog)
    assert tree["task"].external_id in record.getMessage()


def test_a_failing_sibling_enumeration_emits_exactly_one_warning_naming_the_ticket(
    session, tree, caplog
):
    """R3.1, for the one cause that is not a plan or a run row."""
    _changed(session, tree["task"], LAND)

    with (
        caplog.at_level(logging.WARNING),
        mock.patch(
            "loregarden.services.path_claims.subtree_root", side_effect=RuntimeError("no root")
        ),
    ):
        sibling_overlaps(session, tree["task"])

    [record] = _warnings(caplog)
    assert tree["task"].external_id in record.getMessage()


@pytest.mark.parametrize("modules_touched", [{"new": 3}, 42], ids=["a_count_summary", "an_integer"])
def test_the_two_validation_error_arms_are_indistinguishable_in_whether_they_log(
    session, tree, caplog, modules_touched
):
    """R3.2 — parity. This is the in-tree instance of "two overrides of one
    normaliser may not differ in whether they log": today 79 cases log and
    480+ do not, from inside the one `except ValidationError`.

    A later change that re-silences one arm fails a test whose name says why.
    """
    _plan(session, tree["task"], modules_touched)

    with caplog.at_level(logging.WARNING):
        ticket_claims(session, tree["task"])

    [record] = _warnings(caplog)
    assert record.levelno == logging.WARNING
    assert tree["task"].external_id in record.getMessage()


def test_a_drop_affecting_forty_paths_emits_one_record_and_not_forty(session, tree, caplog):
    """R3.3. One record per drop, not per dropped path: 40 lines in the log for
    one unreadable plan trains every reader to filter the message out."""
    _plan(session, tree["task"], [f"entry {n}" for n in range(40)])

    with caplog.at_level(logging.WARNING):
        read = ticket_claims(session, tree["task"])

    assert dict(read.drops) == {ClaimDropReason.PLAN_ENTRY_NAMES_NO_PATH: 1}
    assert len(_warnings(caplog)) == 1


# ===========================================================================
# R4 — the eight worlds, each pinned to its outcome
# ===========================================================================


def test_world_a_sharing_a_claimed_path_is_found(session, tree):
    """R4.1 row 1."""
    _changed(session, tree["task"], LAND, "server/a.py")
    _changed(session, tree["sibling"], LAND, "server/b.py")

    read = sibling_overlaps(session, tree["task"])

    assert read.outcome is ClaimOutcome.FOUND
    [overlap] = read.overlaps
    assert overlap.sibling.id == tree["sibling"].id
    assert [(c.path, c.source) for c in overlap.shared] == [(LAND, PathClaimSource.OBSERVED)]


def test_world_b_claims_on_both_sides_and_no_shared_file_is_a_trustworthy_zero(session, tree):
    """R4.1 row 2. The only zero this seam is allowed to call EMPTY: both sides
    were read, nothing was dropped, and the files genuinely do not meet."""
    _changed(session, tree["task"], LAND)
    _changed(session, tree["sibling"], "server/elsewhere.py")

    read = sibling_overlaps(session, tree["task"])

    assert read.outcome is ClaimOutcome.EMPTY
    assert dict(read.drops) == {}
    assert read.siblings_considered == 1
    assert read.siblings_contributing_no_claims == 0


def test_world_c_no_plan_artifact_and_nothing_changed_is_empty(session, tree):
    """R4.1 row 3. Genuinely nothing to compare; today's early `return []` is
    the right answer and this keeps it."""
    _changed(session, tree["sibling"], LAND)

    read = sibling_overlaps(session, tree["task"])

    assert read.outcome is ClaimOutcome.EMPTY
    assert dict(read.drops) == {}
    assert read.overlaps == ()
    # Not asserted as 0 or as a count: whether a ticket that claims nothing
    # enumerates its siblings at all is the implementer's call (spec gap G1).
    assert read.siblings_considered is not None


def test_world_d_a_no_diff_ticket_is_empty_not_unavailable(session, tree):
    """R4.1 row 4. It has declared that its branch writes nothing here."""
    task = tree["task"]
    task.no_diff_reason = "Control-plane state only."
    session.add(task)
    session.commit()
    _plan(session, task, ["server/loregarden/ — UNTOUCHED"])
    _changed(session, tree["sibling"], LAND)

    read = sibling_overlaps(session, task)

    assert read.outcome is ClaimOutcome.EMPTY
    assert dict(read.drops) == {}


def test_world_e_a_plan_that_named_no_readable_file_is_unavailable(session, tree):
    """R4.1 row 5 — today's bug, and 123 of 339 operative plans. The old answer
    was `[]`, which every consumer read as independence."""
    _plan_without_modules_touched(session, tree["task"])
    _changed(session, tree["sibling"], LAND)

    read = sibling_overlaps(session, tree["task"])

    assert read.outcome is ClaimOutcome.UNAVAILABLE
    assert dict(read.drops) == {ClaimDropReason.PLAN_NAMES_NO_FILES: 1}
    assert read.overlaps == ()


def test_world_f_an_overlap_found_beside_a_dropped_sibling_is_found_and_partial(session, tree):
    """R4.1 row 6, first half. The answer is partial, not absent: FOUND may
    carry drops, and R9 is what discloses them."""
    ws, feature = tree["ws"], tree["feature"]
    _changed(session, tree["task"], LAND)
    _changed(session, tree["sibling"], LAND)
    _plan(session, _task(session, ws, "t-dropped", feature), 42)

    read = sibling_overlaps(session, tree["task"])

    assert read.outcome is ClaimOutcome.FOUND
    assert [o.sibling.id for o in read.overlaps] == [tree["sibling"].id]
    assert dict(read.drops) == {ClaimDropReason.PLAN_SHAPE_UNKNOWN: 1}


def test_world_f_no_overlap_found_beside_a_dropped_sibling_is_unavailable_not_empty(session, tree):
    """R4.1 row 6, second half — and the one place this test file corrects the
    spec (gap G2). R4's table offers "FOUND or EMPTY" here, but R1.4 and the
    ticket's criterion 1 make EMPTY-carrying-drops unconstructible, and they
    are the binding text. A zero computed with a sibling unread is exactly the
    untrustworthy zero this ticket exists to remove, so it is UNAVAILABLE."""
    _changed(session, tree["task"], LAND)
    _plan(session, tree["sibling"], 42)

    read = sibling_overlaps(session, tree["task"])

    assert read.outcome is ClaimOutcome.UNAVAILABLE
    assert dict(read.drops) == {ClaimDropReason.PLAN_SHAPE_UNKNOWN: 1}


def test_world_g_a_failing_sibling_enumeration_is_unavailable_with_no_guessed_count(session, tree):
    """R4.1 row 7, with R7's distinction attached."""
    _changed(session, tree["task"], LAND)

    with mock.patch(
        "loregarden.services.path_claims.descendants_by_root", side_effect=RuntimeError("boom")
    ):
        read = sibling_overlaps(session, tree["task"])

    assert read.outcome is ClaimOutcome.UNAVAILABLE
    assert dict(read.drops) == {ClaimDropReason.SIBLING_ENUMERATION_FAILED: 1}
    assert read.siblings_considered is None
    assert read.siblings_contributing_no_claims is None


def test_world_h_a_read_that_fails_anywhere_else_is_unavailable_not_an_empty_list(session, tree):
    """R4.1 row 8. Today two consumers turn this into `[]` and then take the
    consequential action; the seam itself now answers UNAVAILABLE."""
    _changed(session, tree["task"], LAND)
    _changed(session, tree["sibling"], LAND)

    def busy_for_the_sibling_batch(_session, ticket_ids):
        # Our own claims read fine; the read of the siblings' is what fails,
        # whatever order the implementer batches them in.
        if set(ticket_ids) - {tree["task"].id}:
            raise RuntimeError("the database is busy")
        return {}

    with mock.patch(
        "loregarden.services.path_claims._declared_paths", side_effect=busy_for_the_sibling_batch
    ):
        read = sibling_overlaps(session, tree["task"])

    assert read.outcome is ClaimOutcome.UNAVAILABLE
    assert read.overlaps == ()
    assert ClaimDropReason.SIBLING_ENUMERATION_FAILED in read.drops


# ===========================================================================
# Behaviour that already held, migrated to the typed result (R4.3)
# ===========================================================================


def test_annotated_plan_entries_are_read_as_their_leading_path(session, tree):
    _plan(session, tree["task"], [f"{LAND} — AC7's repair step", "client/x.tsx (new)", "tests"])
    _plan(session, tree["sibling"], [f"./{LAND}:363"])

    read = ticket_claims(session, tree["task"])

    assert read.claims == {
        LAND: PathClaimSource.PLANNED,
        "client/x.tsx": PathClaimSource.PLANNED,
    }
    # One of the three entries names no path, but two do, so nothing was lost.
    assert dict(read.drops) == {}
    [overlap] = sibling_overlaps(session, tree["task"]).overlaps
    assert overlap.shared[0].source is PathClaimSource.PLANNED


def test_a_changed_path_outranks_the_same_planned_path(session, tree):
    _plan(session, tree["task"], [LAND])
    _changed(session, tree["task"], LAND)

    assert ticket_claims(session, tree["task"]).claims == {LAND: PathClaimSource.OBSERVED}


@pytest.mark.parametrize(
    "close",
    [
        lambda t: setattr(t, "landed_sha", "abc123"),
        lambda t: setattr(t, "state", TicketState.DONE),
        lambda t: setattr(t, "state", TicketState.WONT_DO),
    ],
    ids=["landed", "done", "wont_do"],
)
def test_a_landed_or_closed_sibling_claims_nothing(session, tree, close):
    _changed(session, tree["task"], LAND)
    _changed(session, tree["sibling"], LAND)
    close(tree["sibling"])
    session.add(tree["sibling"])
    session.commit()

    read = sibling_overlaps(session, tree["task"])

    assert read.overlaps == ()
    # It is out of the comparison entirely, not a sibling that contributed none.
    assert read.outcome is ClaimOutcome.EMPTY
    assert read.siblings_considered == 0


def test_ancestors_descendants_and_other_trees_are_not_siblings(session, tree):
    ws = tree["ws"]
    child = _task(session, ws, "t-5", tree["task"])
    elsewhere = _task(session, ws, "t-6", tree["other_root"])
    for ticket in (tree["task"], tree["feature"], tree["root"], child, elsewhere):
        _changed(session, ticket, LAND)

    read = sibling_overlaps(session, tree["task"])

    assert read.overlaps == ()
    assert read.outcome is ClaimOutcome.EMPTY


def test_a_cousin_in_the_same_landing_tree_is_a_sibling(session, tree):
    ws = tree["ws"]
    other_feature = make_ticket(
        session,
        workspace_id=ws.id,
        external_id="f-7",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=tree["root"].id,
    )
    cousin = _task(session, ws, "t-8", other_feature)
    _changed(session, tree["task"], LAND)
    _changed(session, cousin, LAND)

    assert [o.sibling.id for o in sibling_overlaps(session, tree["task"]).overlaps] == [cousin.id]


def test_a_split_parent_is_not_a_sibling_but_its_children_are(session, tree):
    ws = tree["ws"]
    split = make_ticket(
        session,
        workspace_id=ws.id,
        external_id="f-7",
        work_item_type=WorkItemType.FEATURE,
        parent_ticket_id=tree["root"].id,
        state=TicketState.IN_PROGRESS,
    )
    child = _task(session, ws, "t-8", split)
    _changed(session, tree["task"], LAND)
    _plan(session, split, [LAND])
    _changed(session, child, LAND)

    assert [o.sibling.id for o in sibling_overlaps(session, tree["task"]).overlaps] == [child.id]


def test_a_directory_claim_overlaps_a_file_beneath_it(session, tree):
    _changed(session, tree["task"], LAND)
    _plan(session, tree["sibling"], ["server/loregarden/services/"])

    [overlap] = sibling_overlaps(session, tree["task"]).overlaps
    assert overlap.shared[0].path == "server/loregarden/services/"


def test_a_no_diff_ticket_claims_what_it_changes_even_so(session, tree):
    task = tree["task"]
    task.no_diff_reason = "The deliverable is another repository."
    session.add(task)
    session.commit()
    _plan(session, task, ["server/loregarden/ — UNTOUCHED"])

    _changed(session, task, LAND)  # a fact outranks the declaration

    assert ticket_claims(session, task).claims == {LAND: PathClaimSource.OBSERVED}


def test_the_block_names_each_sibling_and_caps_the_list(session, tree):
    ws = tree["ws"]
    _changed(session, tree["task"], LAND)
    for n in range(MAX_SIBLINGS + 1):
        _changed(session, _task(session, ws, f"s-{n:02}", tree["feature"]), LAND)

    body = build_sibling_claims_context(session, tree["task"])

    assert "s-00" in body and f"s-{MAX_SIBLINGS - 1:02}" in body
    assert f"s-{MAX_SIBLINGS:02}" not in body
    assert f"`{LAND}`" in body


def _prompt(session: Session, ticket: Ticket) -> str:
    workspace = session.get(Workspace, ticket.workspace_id)
    run = AgentRun(
        run_code="run_claims",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="spec",
        stage_key="implement",
    )
    executor = CliAgentExecutor(session)
    return executor._build_prompt(
        ticket,
        run,
        {"role_file": "agents/9_static_qa/static_qa_v1.md"},
        resolve_agent_context_dir(workspace),
        workspace,
        executor._resolve_stage_def(ticket, run),
        assembly_source=MemoryBriefingAssembly.DISPATCH,
    )


def test_a_stage_prompt_carries_the_sibling_block_only_when_siblings_overlap(session):
    seed_database(session)
    ticket = session.exec(
        select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
    ).first()
    root = make_ticket(
        session,
        workspace_id=ticket.workspace_id,
        external_id="m-claims",
        work_item_type=WorkItemType.MILESTONE,
    )
    ticket.parent_ticket_id = root.id
    session.add(ticket)
    session.commit()
    sibling = make_ticket(
        session,
        workspace_id=ticket.workspace_id,
        external_id="t-sibling",
        parent_ticket_id=root.id,
        state=TicketState.IN_PROGRESS,
    )
    _changed(session, ticket, LAND)
    _changed(session, sibling, "server/elsewhere.py")

    assert HEADING not in _prompt(session, ticket)

    _changed(session, sibling, LAND)
    prompt = _prompt(session, ticket)
    assert HEADING in prompt
    assert "t-sibling" in prompt.split(HEADING, 1)[1]
