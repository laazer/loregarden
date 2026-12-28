"""The initiative's outcome roll-up, and the reading no effort count travels without.

Ticket `lg-carry-product-896` · spec `9ccf9540` R6 and R7 (acceptance criteria 3
and 6). The record itself is in `test_wrong_result_record.py`, the prohibition in
`test_wrong_result_not_a_transition.py`, and the panel that renders this payload
in `client/src/components/initiatives/plan/__tests__/InitiativeOutcome.test.tsx`.

Two sentences are under test, and they fail in opposite directions.

**AC3:** "what has this initiative completed that turned out to be wrong?" — and
the way that answer goes wrong is by reading HIGH: a record filed on a ticket
outside the plan graph, counted anyway, gives the operator a number that looks
right and is not. R6.1 is the single most valuable test in the file.

**AC6:** "is this falling friction count progress or abandonment?" — and the way
THAT answer goes wrong is by reading well: with nothing recorded, every
difference is zero, every signal is flat, and a naive rule says `progress` for
exactly the reason the dogfood log did. R7.2 is the test that makes the
deliverable true rather than merely green, and today's live reading really is
`not_enough_data` (0 wrong results in both windows), so that is the state the
instrument ships in.

Three mechanical notes:

- The windowed cases PLANT rows with an explicit `first_seen_at` rather than
  filing through the tool, because the tool has no clock parameter: it stamps
  `utcnow()`, and a window test cannot reach yesterday through it. The
  roll-up's row and group assertions use the real tool, so the planted rows
  are never the only path exercised.
- The nine-cell grid drives `read_outcome` directly. It is a pure function of
  two count objects, and building 18 differently-aged databases to reach the
  same nine cells would be slower and would test the clock instead of the rule.
  One integration test then asserts the plan view's own reading equals
  `read_outcome` of its own counts, which is what "no second derivation" means.
- `abandoned` is read from `TICKET_STATE_CHANGED` events, not from
  `Ticket.state`: the criterion says tickets that ENTERED `wont_do` or `parked`
  WITHIN each window, and a parked ticket has no `resolved_at` to date it by.
"""

from __future__ import annotations

import ast
import json
from datetime import datetime, timedelta

import pytest
from loregarden.models.domain import DomainEvent, EventType, Ticket, TicketState
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.friction_enums import FrictionExit, FrictionRole
from loregarden.models.domain.friction_tables import FrictionEvidence, FrictionLoop
from loregarden.models.domain.initiative_schemas import (
    InitiativePlanView,
    OutcomeRollUp,
    OutcomeWindowCounts,
)
from loregarden.models.domain.wrong_result_enums import DiscoveredBy, OutcomeReading
from loregarden.models.domain.wrong_result_tables import WrongResult
from loregarden.services.initiative_forecast import WINDOW_DAYS
from loregarden.services.initiative_plan_service import plan_view
from loregarden.services.wrong_result.rollup import read_outcome
from loregarden.testing.factories import make_ticket
from sqlmodel import Session
from tests.source_ast import PACKAGE, parse_source
from tests.test_wrong_result_record import file_wrong_result
from tests.wrong_result_helpers import (  # noqa: F401 - fixtures by name
    THE_CRITERION,
    completed_leaf,
    initiative_fixture,
    milestone_fixture,
    other_workspace_fixture,
    outside_ticket_fixture,
    settle,
    ticket_fixture,
    workspace_fixture,
)

PACKAGE_DIR = PACKAGE / "services" / "wrong_result"

#: Distinct statements, one per case. The statement IS the identity.
A_DEFECT = "the suite exited 0 after collecting no tests at all"
B_DEFECT = "the stage exited 0 having written no report, and the workflow advanced"
C_DEFECT = "all four criteria were recorded met and three implement rounds followed"


def outcome(session: Session, initiative: Ticket) -> OutcomeRollUp:
    """The roll-up as the plan view carries it — the seam AC3 names, not a private read."""
    return plan_view(session, initiative.id, now=utcnow()).outcome


def counts(
    *, friction: int = 0, wrong: int = 0, uncovered: int = 0, abandoned: int = 0
) -> OutcomeWindowCounts:
    return OutcomeWindowCounts(
        friction_records=friction,
        wrong_results=wrong,
        uncovered_by_any_criterion=uncovered,
        abandoned=abandoned,
    )


def plant(
    session: Session,
    ticket: Ticket,
    statement: str,
    *,
    ago: timedelta | None = None,
    at: datetime | None = None,
    criterion: str = "",
) -> WrongResult:
    """A stored wrong result dated ``ago`` (or at an exact ``at``).

    ``at`` exists for the tie-break case: two rows "the same age" built from two
    `utcnow()` calls differ by microseconds, and a timestamp-only order would
    then pass the total-order test without any tie-break at all.
    """
    at = at if at is not None else utcnow() - (ago or timedelta(0))
    row = WrongResult(
        result_key=f"{ticket.id}:{statement}",
        ticket_id=ticket.id,
        what_was_wrong=statement,
        completed_by="control_plane",
        criterion=criterion,
        discovered_by=DiscoveredBy.LATER_TICKET,
        how_discovered="a later ticket on the same tree hit it and traced it back",
        could_a_check_have_caught_it=True,
        first_seen_at=at,
        last_seen_at=at,
    )
    session.add(row)
    session.commit()
    return row


def plant_friction_filing(session: Session, ticket: Ticket, loop: str, *, ago: timedelta) -> None:
    """One friction filing dated ``ago`` — the EFFORT count AC6 pairs the outcome with."""
    row = FrictionLoop(
        loop_key=f"loop:{loop}",
        loop=loop,
        role=FrictionRole.RETRY,
        proposed_exit=FrictionExit.MECHANICAL_CHECK,
        outside_judge="the gate's own exit status on a rerun of the same commit",
        improvement_metric="gate reruns per stage transition",
        proposed_owner_workspace="loregarden",
        actionable=True,
    )
    session.add(row)
    session.flush()
    session.add(
        FrictionEvidence(
            loop_id=row.id,
            ticket_id=ticket.id,
            what_was_manual="re-ran the same workspace gate by hand after the boundary failed it",
            created_at=utcnow() - ago,
        )
    )
    session.commit()


def abandon(session: Session, ticket: Ticket, *, ago: timedelta, state: str = "wont_do") -> None:
    """A state change into ``state`` dated ``ago``, as `ticket_state_service` writes it."""
    session.add(
        DomainEvent(
            type=EventType.TICKET_STATE_CHANGED,
            workspace_id=ticket.workspace_id,
            ticket_id=ticket.id,
            payload_json=json.dumps({"state": state, "actor": "operator"}),
            created_at=utcnow() - ago,
        )
    )
    session.commit()


#: Inside the current window, inside the previous one, and before both.
IN_WINDOW = timedelta(days=2)
PRIOR_WINDOW = timedelta(days=WINDOW_DAYS + 2)
LONG_AGO = timedelta(days=WINDOW_DAYS * 4)


# =========================================================================== #
# R6 — the initiative's own reporting reaches it (AC3)
# =========================================================================== #


def test_the_rollup_rides_the_plan_view_rather_than_a_second_read_tool():
    """R6. One field on `InitiativePlanView`, the way friction and done_ledger are.

    A second read tool would be a second answer to "what does this initiative
    look like", and the two would drift. Asserted on the schema so a build that
    adds `loregarden_get_wrong_results` instead goes red here rather than passing
    with the panel reading something the MCP caller cannot see.
    """
    assert "outcome" in InitiativePlanView.model_fields
    assert InitiativePlanView.model_fields["outcome"].annotation is OutcomeRollUp


def test_the_rollup_is_not_optional_so_no_caller_can_read_a_count_without_it():
    """R7 / AC6. "Every effort count travels with an outcome signal" is structural.

    If `outcome` were nullable or defaulted, the friction count would still be
    on the payload and a transport could return it with the outcome absent —
    which is exactly the pairing the criterion forbids.
    """
    assert InitiativePlanView.model_fields["outcome"].is_required()
    assert OutcomeRollUp.model_fields["reading"].is_required(), (
        "a defaulted reading is a word nobody decided, which is the signal this ticket replaces"
    )


def test_a_record_on_a_ticket_outside_the_plan_graph_does_not_appear(
    db_session, initiative, ticket, outside_ticket
):
    """R6.1 / risk 3. The number that READS HIGH and looks right.

    One record inside the graph and one outside it, so a build that counts every
    row still returns a row here and the count alone would not catch it.
    """
    file_wrong_result(db_session, ticket, what_was_wrong=A_DEFECT)
    file_wrong_result(db_session, outside_ticket, what_was_wrong=B_DEFECT)

    view = outcome(db_session, initiative)

    assert [row.what_was_wrong for group in view.groups for row in group.results] == [A_DEFECT]
    assert view.total_results == 1


def test_the_count_equals_the_rows_across_more_than_one_workspace(
    db_session, initiative, milestone, ticket, workspace, other_workspace
):
    """R6.2. A denominator the rows can never reach never reads 1:1.

    The graph here holds work in two workspaces, because grouping is by
    workspace and a single-workspace fixture cannot tell a per-group count from
    a total.
    """
    elsewhere = completed_leaf(db_session, other_workspace, milestone, "tin-outcome-t-1")
    settle(db_session, elsewhere)
    file_wrong_result(db_session, ticket, what_was_wrong=A_DEFECT)
    file_wrong_result(db_session, elsewhere, what_was_wrong=B_DEFECT)

    view = outcome(db_session, initiative)

    assert sum(len(group.results) for group in view.groups) == view.total_results == 2
    assert all(group.result_count == len(group.results) for group in view.groups)
    assert {group.workspace_slug for group in view.groups} == {
        workspace.slug,
        other_workspace.slug,
    }


def test_a_row_is_grouped_by_the_workspace_of_the_ticket_that_owns_the_fix(
    db_session, initiative, milestone, other_workspace
):
    """AC9. "Grouped by the workspace that owns the fix".

    Unlike a friction loop, a wrong result carries no proposed owner: the defect
    is in work a particular ticket delivered, so the workspace that owns the fix
    is that ticket's workspace. The ui-design stage's measured ceiling (~145 rows
    in 4 groups, from the plan graph's 4 workspaces) is that reading, and the
    grouping matches the Friction tab one arrow key away.
    """
    elsewhere = completed_leaf(db_session, other_workspace, milestone, "tin-outcome-t-2")
    settle(db_session, elsewhere)

    file_wrong_result(db_session, elsewhere, what_was_wrong=A_DEFECT)

    view = outcome(db_session, initiative)
    assert [group.workspace_slug for group in view.groups] == [other_workspace.slug]


def test_the_order_is_total_so_two_polls_cannot_disagree(db_session, initiative, ticket):
    """R6.3. The panel polls this every 30 seconds.

    An order that falls through to whatever SQLite returned makes rows move
    while the operator is reading them. Two rows sharing `first_seen_at` are the
    case a timestamp-only order cannot decide, so the tie-break is asserted
    directly, and the same read twice is asserted identical.
    """
    same_moment = utcnow() - timedelta(days=3)
    plant(db_session, ticket, A_DEFECT, at=same_moment)
    plant(db_session, ticket, B_DEFECT, at=same_moment)
    plant(db_session, ticket, C_DEFECT, ago=timedelta(days=1))

    first = outcome(db_session, initiative)
    second = outcome(db_session, initiative)

    rows = [row for group in first.groups for row in group.results]
    assert [row.what_was_wrong for row in rows][0] == C_DEFECT, "newest first"
    tied = [row for row in rows if row.what_was_wrong in {A_DEFECT, B_DEFECT}]
    assert [row.result_key for row in tied] == sorted(row.result_key for row in tied)
    assert [row.result_key for group in second.groups for row in group.results] == [
        row.result_key for row in rows
    ]


def test_a_row_carries_every_answer_the_criterion_asks_it_to_name(db_session, initiative, ticket):
    """AC3 / AC9. The row is what the operator reads; a missing field is a blank cell.

    Asserted field by field rather than by model shape, because a field present
    on the schema and never populated renders identically to one that is absent.
    """
    file_wrong_result(db_session, ticket, what_was_wrong=A_DEFECT)

    (row,) = [row for group in outcome(db_session, initiative).groups for row in group.results]
    assert row.ticket_external_id == ticket.external_id
    assert row.what_was_wrong == A_DEFECT
    assert row.criterion == THE_CRITERION
    assert row.completed_by == "run:run_fb479e"
    assert row.discovered_by is DiscoveredBy.LATER_TEST
    assert row.how_discovered
    assert row.could_a_check_have_caught_it is True
    assert isinstance(row.first_seen_at, datetime)
    assert row.result_key


def test_a_blank_criterion_reads_back_as_blank_and_is_counted_as_uncovered(
    db_session, initiative, ticket
):
    """R2.3's read half / AC9. The blank is ACCEPTED at the write and RESOLVED at the read.

    A write boundary loosened without its matching use site records rows nobody
    can read back. The panel turns `""` into "No criterion covered it"; the
    server's job is to leave it blank and count it, never to invent a word.
    """
    file_wrong_result(db_session, ticket, what_was_wrong=A_DEFECT, criterion="")
    file_wrong_result(db_session, ticket, what_was_wrong=B_DEFECT, criterion=THE_CRITERION)

    view = outcome(db_session, initiative)

    rows = {row.what_was_wrong: row.criterion for group in view.groups for row in group.results}
    assert rows == {A_DEFECT: "", B_DEFECT: THE_CRITERION}
    assert view.uncovered_by_any_criterion == 1


def test_no_zero_is_suppressed_when_nothing_has_been_filed(db_session, initiative):
    """R6 constraint / AC10. The band renders in every state, the empty one included.

    An absent count and a zero count render the same way in a template that
    tests truthiness, and the empty state is the one this surface ships in.
    """
    view = outcome(db_session, initiative)

    assert view.groups == []
    assert view.total_results == 0
    assert view.uncovered_by_any_criterion == 0
    assert view.window_days == WINDOW_DAYS
    assert view.current.wrong_results == 0 and view.previous.wrong_results == 0
    assert view.reading is OutcomeReading.NOT_ENOUGH_DATA


def test_the_plan_graph_scope_is_imported_from_friction_rather_than_respelled():
    """R6.4 / risk 3. Two spellings of one scope is how a count and its list disagree.

    `ticket_ids_in_plan_graph` has a docstring saying why outside prerequisites
    are someone else's plan. A local walk over `ctx.graph.nodes` would look
    identical and would include them.
    """
    sources = {
        path.name: path.read_text(encoding="utf-8") for path in sorted(PACKAGE_DIR.rglob("*.py"))
    }
    joined = "".join(sources.values())

    assert "ticket_ids_in_plan_graph" in joined
    assert "services.friction.rollup" in joined
    walkers = {name: text for name, text in sources.items() if "graph.nodes" in text}
    assert walkers == {}, f"a second graph walk beside the imported scope: {sorted(walkers)}"


# =========================================================================== #
# R7 — no effort count travels alone (AC6)
# =========================================================================== #


def test_the_window_is_read_from_the_forecast_constant_by_import():
    """R7.6. Asserted against the constant, never against the literal 21.

    The plan page already prints that window for pace. Restating the number here
    gives the page two counts over silently different spans, and nothing on
    screen says which. A test written against `== 21` would pass under exactly
    that defect.
    """
    sources = {path: path.read_text(encoding="utf-8") for path in sorted(PACKAGE_DIR.rglob("*.py"))}
    joined = "".join(sources.values())

    assert "WINDOW_DAYS" in joined
    assert "initiative_forecast" in joined
    # On the parsed CONSTANTS, not on the text: the module's own prose may name
    # the measured window, and a text search would refuse the sentence that
    # tells the next reader what the imported number is.
    literals = {
        path.name
        for path, text in sources.items()
        for node in ast.walk(parse_source(text))
        if isinstance(node, ast.Constant) and node.value is not True and node.value == WINDOW_DAYS
    }
    assert literals == set(), f"the window restated as a literal in {sorted(literals)}"


def test_outcome_reading_has_exactly_three_members_and_no_fourth():
    """R7.3. The members ARE the three words the panel prints.

    A fourth member needs a fourth word decided with it; added without one, the
    panel renders an enum value at an operator, or falls through to a default
    nobody chose — which is the unfalsifiable signal this ticket replaces.
    """
    assert tuple(member.value for member in OutcomeReading) == (
        "progress",
        "may_be_measuring_abandonment",
        "not_enough_data",
    )


@pytest.mark.parametrize("effort", ["fell", "flat", "rose"])
@pytest.mark.parametrize("signal", ["better", "flat", "worse"])
def test_the_full_grid_of_effort_against_outcome(effort, signal):
    """R7.1. All nine combinations, each read off the rule rather than off a table.

    The rule names one case: the effort count FELL and the outcome signal is flat
    or worse => `may_be_measuring_abandonment`. Everything else with data in both
    windows is `progress`, because the vocabulary has exactly three members and
    no default — including (effort rose, outcome worse), which gets the same word
    as real improvement. That cell is a spec gap, reported as one, and pinned
    here so a later member is a deliberate change rather than a surprise.

    Both windows carry wrong results, or `not_enough_data` would swallow the grid
    and eight of these nine cases would assert nothing.
    """
    previous = counts(friction=10, wrong=5, uncovered=3, abandoned=4)
    friction = {"fell": 6, "flat": 10, "rose": 14}[effort]
    # "Better" moves every signal the right way at once; the one-signal case is
    # the test below, which is where an AND-shaped implementation dies.
    moved = {
        "better": {"wrong": 3, "uncovered": 1, "abandoned": 2},
        "flat": {"wrong": 5, "uncovered": 3, "abandoned": 4},
        "worse": {"wrong": 7, "uncovered": 5, "abandoned": 6},
    }[signal]
    current = counts(friction=friction, **moved)

    expected = (
        OutcomeReading.MAY_BE_MEASURING_ABANDONMENT
        if effort == "fell" and signal in {"flat", "worse"}
        else OutcomeReading.PROGRESS
    )
    assert read_outcome(current, previous) == expected


@pytest.mark.parametrize(
    "moved",
    [
        {"wrong": 5, "uncovered": 1, "abandoned": 2},
        {"wrong": 3, "uncovered": 3, "abandoned": 2},
        {"wrong": 3, "uncovered": 1, "abandoned": 6},
    ],
)
def test_one_signal_failing_to_improve_is_enough_to_name_abandonment(moved):
    """R7's rule is a DISJUNCTION, and this is the mutation the grid above cannot kill.

    "Wrong results not down, OR uncovered not down, OR abandoned up." An
    implementation that requires all three to be flat-or-worse passes every cell
    of the nine-cell grid, because that grid moves the three signals together.
    Each case here improves two signals and holds the third still.
    """
    previous = counts(friction=10, wrong=5, uncovered=3, abandoned=4)

    assert (
        read_outcome(counts(friction=6, **moved), previous)
        is OutcomeReading.MAY_BE_MEASURING_ABANDONMENT
    )


@pytest.mark.parametrize(
    ("current_wrong", "previous_wrong"),
    [(0, 0), (0, 4), (4, 0)],
)
def test_an_empty_outcome_signal_in_either_window_is_never_progress(current_wrong, previous_wrong):
    """R7.2 / risk 1 — the highest-severity risk on this ticket.

    With nothing recorded, every difference is zero, every signal is flat, and a
    falling friction count reads as success for exactly the reason the dogfood
    log did: the instrument reports progress because it cannot see anything. A
    zero numerator with nothing behind it never reads as progress, and the
    falling-effort case is included so the abandonment branch cannot pre-empt
    the answer either.
    """
    previous = counts(friction=10, wrong=previous_wrong, abandoned=3)
    current = counts(friction=2, wrong=current_wrong, abandoned=3)

    assert read_outcome(current, previous) is OutcomeReading.NOT_ENOUGH_DATA


def test_the_reading_carries_the_numbers_that_produced_it(
    db_session, initiative, ticket, workspace, milestone
):
    """R7.4 / AC10. The word never appears without the arithmetic.

    Both windows, both counts, the abandoned pair and the window length, on the
    same object — so the panel prints them beside the word rather than deriving
    anything of its own.
    """
    plant(db_session, ticket, A_DEFECT, ago=IN_WINDOW)
    plant(db_session, ticket, B_DEFECT, ago=PRIOR_WINDOW, criterion=THE_CRITERION)
    plant_friction_filing(db_session, ticket, "a loop filed this window", ago=IN_WINDOW)
    dropped = completed_leaf(
        db_session, workspace, milestone, "lg-outcome-dropped-1", state=TicketState.WONT_DO
    )
    abandon(db_session, dropped, ago=IN_WINDOW)

    view = outcome(db_session, initiative)

    assert view.window_days == WINDOW_DAYS
    assert view.current.wrong_results == 1 and view.previous.wrong_results == 1
    assert view.current.uncovered_by_any_criterion == 1
    assert view.previous.uncovered_by_any_criterion == 0
    assert view.current.friction_records == 1 and view.previous.friction_records == 0
    assert view.current.abandoned == 1 and view.previous.abandoned == 0


def test_a_record_older_than_both_windows_is_in_neither_count(db_session, initiative, ticket):
    """R7. The windows are bounded at BOTH ends.

    A `previous` window implemented as "everything before the current one" makes
    the comparison a lifetime total against three weeks, and the effort count
    then falls every single window by construction.
    """
    plant(db_session, ticket, A_DEFECT, ago=LONG_AGO)

    view = outcome(db_session, initiative)

    assert view.total_results == 1, "the table lists every record, whatever its age"
    assert view.current.wrong_results == 0 and view.previous.wrong_results == 0


def test_an_abandonment_outside_the_plan_graph_is_not_this_initiative_s(
    db_session, initiative, ticket, workspace
):
    """R7 / R6.1 again, on the other count. The scope is the plan graph, for all four."""
    stranger = make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="lg-outcome-stranger-1",
        title="A ticket under no initiative at all",
        state=TicketState.WONT_DO,
    )
    abandon(db_session, stranger, ago=IN_WINDOW)

    assert outcome(db_session, initiative).current.abandoned == 0


def test_a_parked_ticket_counts_as_abandoned_and_dates_from_the_event(
    db_session, initiative, workspace, milestone
):
    """R7 constraint. `wont_do` OR `parked`, by when it ENTERED the state.

    A parked ticket has no `resolved_at`, so an implementation that dates
    abandonment from the ticket row cannot see it at all — and parked is the
    state a person owes, which is what abandonment looks like here.
    """
    parked = completed_leaf(
        db_session, workspace, milestone, "lg-outcome-parked-1", state=TicketState.PARKED
    )
    abandon(db_session, parked, ago=PRIOR_WINDOW, state="parked")

    view = outcome(db_session, initiative)

    assert view.previous.abandoned == 1
    assert view.current.abandoned == 0


def test_the_lifetime_friction_total_is_not_redefined_by_the_windowed_counts(
    db_session, initiative, ticket
):
    """R7.5 / out of scope. `FrictionRollUp.total_loops` is a LIFETIME count.

    The existing Friction tab and its tests read it. The windowed counts are
    ADDED beside it, never substituted: a build that windows `total_loops`
    would make the neighbouring tab's number shrink for no reason the operator
    can see.
    """
    plant_friction_filing(db_session, ticket, "a loop filed long ago", ago=LONG_AGO)

    view = plan_view(db_session, initiative.id, now=utcnow())

    assert view.friction.total_loops == 1
    assert view.outcome.current.friction_records == 0
    assert view.outcome.previous.friction_records == 0


def test_the_plan_view_s_reading_is_read_outcome_of_its_own_counts(
    db_session, initiative, ticket, workspace, milestone
):
    """R7 constraint. The reading is computed ONCE, beside friction and done_ledger.

    A second derivation — in the service, in the API layer, or in the client —
    is a second answer to one number, and the two disagree on the day the rule
    changes. Checked by recomputing from the payload's own counts.
    """
    plant(db_session, ticket, A_DEFECT, ago=IN_WINDOW)
    plant(db_session, ticket, B_DEFECT, ago=PRIOR_WINDOW)
    plant(db_session, ticket, C_DEFECT, ago=PRIOR_WINDOW)
    plant_friction_filing(db_session, ticket, "a loop filed long ago", ago=PRIOR_WINDOW)

    view = outcome(db_session, initiative)

    assert view.reading == read_outcome(view.current, view.previous)


def test_the_rollup_defines_no_outcome_reading_of_its_own_in_the_client_or_the_api():
    """R7 constraint / AC12. The client prints the server's word and derives none.

    Asserted on the server source here; the client half is the jest suite's
    "no second derivation" test. A module that imports `OutcomeReading` and then
    compares counts itself is what this refuses.
    """
    offenders = []
    for source in sorted(PACKAGE.rglob("*.py")):
        relative = source.relative_to(PACKAGE).as_posix()
        if relative.startswith("services/wrong_result/") or "wrong_result_enums" in relative:
            continue
        text = source.read_text(encoding="utf-8")
        if "OutcomeReading." in text:
            offenders.append(relative)

    assert offenders == [], f"a second place decides the reading: {offenders}"


def test_the_outcome_package_reads_the_record_and_not_the_other_way_round():
    """R1 / R6. The rollup is a READER of the table; nothing writes from it.

    A rollup that could write would make a read of the plan page mutate the
    rows it reports, which is how a polled surface comes to grow its own data.
    """
    tree = parse_source((PACKAGE_DIR / "rollup.py").read_text(encoding="utf-8"))
    calls = {
        node.func.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }

    assert not calls & {"add", "commit", "delete", "flush"}


def test_groups_are_ordered_by_count_then_slug_so_headings_do_not_swap(
    db_session, initiative, milestone, ticket, workspace, other_workspace
):
    """R6.3 for the GROUPS, not only the rows.

    The row order being total is no use if the headings above them reorder
    between two 30-second polls. Two groups of different sizes, so a build that
    sorts by slug alone and one that sorts by count are told apart — which a
    one-group or an equal-sized fixture cannot do.
    """
    elsewhere = completed_leaf(db_session, other_workspace, milestone, "tin-outcome-order-1")
    settle(db_session, elsewhere)
    file_wrong_result(db_session, elsewhere, what_was_wrong=A_DEFECT)
    file_wrong_result(db_session, elsewhere, what_was_wrong=B_DEFECT)
    file_wrong_result(db_session, ticket, what_was_wrong=C_DEFECT)

    view = outcome(db_session, initiative)

    # The LARGER group is the alphabetically LATER slug on purpose: with
    # `tinkercg` holding two and `loregarden` one, count-descending and
    # slug-ascending disagree, and a build that sorts by slug alone is told
    # apart. The other arrangement passes under both rules and proves neither.
    assert workspace.slug < other_workspace.slug
    assert [group.workspace_slug for group in view.groups] == [
        other_workspace.slug,
        workspace.slug,
    ]
    assert [group.result_count for group in view.groups] == [2, 1]


def test_the_table_s_uncovered_count_is_lifetime_while_the_window_s_is_windowed(
    db_session, initiative, ticket
):
    """R6 / R7. Two counts of the same thing over two spans, and both are needed.

    The top-level count is what the uncovered-only filter narrows against — the
    table lists every record whatever its age, so a windowed denominator there
    would announce "2 of 1". The windowed pair is what the reading is computed
    from. A build that uses one number for both passes whichever test files its
    records inside the window, which is most of them.
    """
    plant(db_session, ticket, A_DEFECT, ago=LONG_AGO, criterion="")
    plant(db_session, ticket, B_DEFECT, ago=IN_WINDOW, criterion="")

    view = outcome(db_session, initiative)

    assert view.total_results == 2
    assert view.uncovered_by_any_criterion == 2
    assert view.current.uncovered_by_any_criterion == 1
    assert view.previous.uncovered_by_any_criterion == 0


def test_an_unchanged_abandoned_count_is_not_a_signal_that_failed_to_improve():
    """R7's rule says abandoned **up**, and this is the mutation that reads it as "not down".

    **The mutation this kills.** `current.abandoned > previous.abandoned` is one
    character away from `>=`, and nothing killed it: the nine-cell grid moves all
    three signals together, so its "better" cell has abandonment falling, and the
    disjunction test above moves abandonment up in the only case it holds the
    other two still. A flat abandonment count with both wrong-result signals
    genuinely improving is the one shape that separates the two operators.

    It is also the shape the instrument will actually meet. Abandonment is rare
    and lumpy — the ui-design stage measured 27 this window against 3 before —
    so "unchanged" is the normal reading, and under `>=` every genuinely
    improving window with a steady abandonment count would be reported to the
    operator as possible abandonment. A verdict that cries wolf on the good case
    is not a weaker instrument; it is one nobody reads.
    """
    previous = counts(friction=10, wrong=5, uncovered=3, abandoned=4)
    current = counts(friction=6, wrong=3, uncovered=1, abandoned=4)

    assert read_outcome(current, previous) is OutcomeReading.PROGRESS


def test_a_record_at_the_window_boundary_is_counted_in_exactly_one_window(
    db_session, initiative, ticket
):
    """R7. The two windows PARTITION the 42 days: no row counted twice, none dropped.

    **The two mutations this kills**, both one character wide and both invisible
    to every other test in this file, which dates its rows two days inside a
    window:

    * `since <= at` weakened to `since < at` — the row at the instant the current
      window opens falls out of current, and out of previous too, because
      previous ends exclusively at the same instant. The record vanishes from the
      arithmetic while still appearing in the table, so the band's numbers stop
      adding up to the rows beneath them.
    * `at < until` widened to `at <= until` — the same row is counted in BOTH
      windows. That is worse than dropping it: a record on the boundary makes
      `previous` larger, so the wrong-result signal reads as "not down" and a
      genuinely improving window is reported as possible abandonment.

    Asserted as a partition rather than as a side, because which end is closed is
    the implementation's choice and the criterion does not name one. What the
    criterion does require is that a window and "the window before it" are two
    windows, which is false if a row can be in two or in neither.
    """
    now = utcnow()
    at_the_edge = now - timedelta(days=WINDOW_DAYS)
    plant(db_session, ticket, A_DEFECT, at=at_the_edge)
    plant(db_session, ticket, B_DEFECT, at=at_the_edge - timedelta(days=WINDOW_DAYS))

    view = plan_view(db_session, initiative.id, now=now).outcome

    assert view.total_results == 2
    assert view.current.wrong_results + view.previous.wrong_results == 2, (
        "a row on a window boundary was counted twice or dropped from both windows"
    )


def test_a_defect_first_seen_before_both_windows_is_not_pulled_in_by_a_recurrence(
    db_session, initiative, ticket
):
    """R6/R7. The windows are dated by `first_seen_at` — the column the table prints.

    **The mutation this kills.** `last_seen_at` sits one line away and is the
    field a recurrence advances, so windowing on it is the natural slip. Every
    other windowed test here plants a row whose two timestamps are equal, so the
    slip changes nothing anywhere else in the file.

    Under it, an old defect re-filed today enters the current window, and the
    count stops meaning "wrong results this initiative discovered in this window"
    — the quantity AC6 pairs the friction count against. Worse, it inflates
    `current` relative to `previous` on exactly the evidence that the pipeline is
    now FINDING its old defects, so improving visibility would read as a falling
    outcome signal.

    Reported as a spec gap: R7 does not say which timestamp dates the window, and
    `first_seen_at` is the answer taken here because it is the one the panel's
    "First seen" column prints, so the band's arithmetic and the table's dates
    are read off one field.
    """
    long_ago = utcnow() - LONG_AGO
    row = plant(db_session, ticket, A_DEFECT, at=long_ago)
    row.last_seen_at = utcnow()
    db_session.add(row)
    db_session.commit()

    view = outcome(db_session, initiative)

    assert view.total_results == 1, "the table lists it whatever its age"
    assert view.current.wrong_results == 0, "a recurrence pulled an old defect into the window"
    assert view.previous.wrong_results == 0
