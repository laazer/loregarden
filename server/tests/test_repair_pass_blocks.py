"""The invariant that catches a block outliving the repair turn that cleared it.

lg-carry-product-3308 AC4 / cases C10 and C8 of artifact
1fd72d91-d050-4682-b177-3271958b9f18.

The discriminator is the thing to get right, and the plan and the ui-design
stage both prescribed the wrong one: gating on the `Stage blocked — <stage>`
artifact being older than the repair run's `finished_at` names 3 false positives
of 5 over the live database, because an artifact title is a record of how a
block happened to be filed, not of the block. A block short enough to be stored
inline has no artifact at all. So the detector is keyed on the `classified_block`
orchestrator decision, which `block_classification.record_block` writes and
`test_block_settlement` forces every block path through.

Every decision here is seeded through `record_orchestrator_decision`, the real
writer, rather than by hand: `DomainEvent.type` is stored as
`OrchestratorDecision`, and a detector querying the snake_case spelling returns
zero silently — a gate that examined nothing, reading exactly like a clean
database.
"""

from __future__ import annotations

import ast
from pathlib import Path
from uuid import uuid4

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)

import pytest
from loregarden.models.domain import (
    BlockKind,
    DomainEvent,
    EventType,
    InvariantReentry,
    OrchestratorDecision,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.services import invariant_registry
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.source_ast import parse_path

STAGE = "implement"
OTHER_STAGE = "review"
SOURCE_ROOT = Path(__file__).resolve().parents[1] / "loregarden"


@pytest.fixture(name="blocked_ticket")
def blocked_ticket_fixture(db_session: Session) -> Ticket:
    """A ticket carrying a block on its cursor stage, by all three readings."""
    workspace = Workspace(
        slug=f"repair-pass-{uuid4()}", name="Repair pass", repo_path="/nonexistent/repair-pass"
    )
    db_session.add(workspace)
    db_session.commit()
    db_session.refresh(workspace)
    ticket = Ticket(
        external_id=f"repair-pass-{uuid4()}",
        workspace_id=workspace.id,
        title="Carries a block behind a passing repair",
        state=TicketState.BLOCKED,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key=STAGE,
        block_kind=BlockKind.WORK,
        blocking_issues="The 'implement' stage blocked and nothing cleared it.",
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    return ticket


def _invariant():
    """The registered invariant, imported on use rather than at module scope.

    The detector module is this ticket's to write, and a module-scope import of
    it would turn every test in this file into one collection error — including
    the C8 and C9 censuses, which do not need it and have something to say
    today. Each detector test still fails loudly, with the import error naming
    the module, until it exists.
    """
    from loregarden.services.repair_pass_blocks import (
        NO_BLOCK_OUTLIVES_A_PASSING_REPAIR as invariant,
    )

    return invariant


def _decide(
    session: Session, ticket: Ticket, decision: OrchestratorDecision, stage_key: str
) -> None:
    record_orchestrator_decision(
        session,
        ticket,
        decision=decision,
        stage_key=stage_key,
        reason=f"seeded {decision.value} on '{stage_key}' for the detector's test",
    )
    session.commit()


def _hits(session: Session) -> list[str]:
    return [violation.ticket_id for violation in _invariant().detect(session)]


# --------------------------------------------------------------------- C10


def test_the_detector_names_a_block_that_outlived_a_passing_repair(db_session, blocked_ticket):
    """C10, the half that matters: a detector proven only by returning [] over a
    clean fixture proves nothing. Seed the violation and require it is found."""
    _decide(db_session, blocked_ticket, OrchestratorDecision.CLASSIFIED_BLOCK, STAGE)
    _decide(db_session, blocked_ticket, OrchestratorDecision.REPAIRED, STAGE)

    assert _hits(db_session) == [blocked_ticket.id]


def test_a_later_classified_block_on_the_same_stage_is_a_fresh_re_block(db_session, blocked_ticket):
    """C10. lg-carry-product-831 and -3280 are both this: the repair pass did
    clear the block and something re-blocked seconds later. Nothing here may
    suppress a fresh refusal."""
    _decide(db_session, blocked_ticket, OrchestratorDecision.CLASSIFIED_BLOCK, STAGE)
    _decide(db_session, blocked_ticket, OrchestratorDecision.REPAIRED, STAGE)
    _decide(db_session, blocked_ticket, OrchestratorDecision.CLASSIFIED_BLOCK, STAGE)

    assert _hits(db_session) == []


def test_a_later_classified_block_on_another_stage_does_not_excuse_this_one(
    db_session, blocked_ticket
):
    """C10. A re-block of a *different* stage says nothing about the stage the
    repair passed. Kills the mutation that drops `stage_key` from the second
    half of the predicate and matches any later block on the ticket."""
    _decide(db_session, blocked_ticket, OrchestratorDecision.CLASSIFIED_BLOCK, STAGE)
    _decide(db_session, blocked_ticket, OrchestratorDecision.REPAIRED, STAGE)
    _decide(db_session, blocked_ticket, OrchestratorDecision.CLASSIFIED_BLOCK, OTHER_STAGE)

    assert _hits(db_session) == [blocked_ticket.id]


def test_a_repaired_decision_on_another_stage_is_not_this_ticket_s_cursor(
    db_session, blocked_ticket
):
    """A repair that passed on a stage the ticket has since left says nothing
    about the block on the stage it is parked at now."""
    _decide(db_session, blocked_ticket, OrchestratorDecision.CLASSIFIED_BLOCK, STAGE)
    _decide(db_session, blocked_ticket, OrchestratorDecision.REPAIRED, OTHER_STAGE)

    assert _hits(db_session) == []


@pytest.mark.parametrize(
    ("field", "value"),
    [("state", TicketState.IN_PROGRESS), ("blocking_issues", ""), ("block_kind", None)],
)
def test_a_ticket_carrying_only_part_of_a_block_is_still_a_candidate(
    db_session, blocked_ticket, field: str, value
):
    """The candidate set is `state blocked OR blocking_issues set OR block_kind
    set`, because the three go out of step: that is the whole defect. A detector
    that ANDs them names nothing on a ticket whose state was derived back to
    in_progress while its block text stayed — which is the live shape."""
    setattr(blocked_ticket, field, value)
    db_session.add(blocked_ticket)
    db_session.commit()
    _decide(db_session, blocked_ticket, OrchestratorDecision.CLASSIFIED_BLOCK, STAGE)
    _decide(db_session, blocked_ticket, OrchestratorDecision.REPAIRED, STAGE)

    assert _hits(db_session) == [blocked_ticket.id]


def test_a_ticket_carrying_no_block_at_all_is_not_named(db_session, blocked_ticket):
    """The ordinary outcome of a working repair pass, which must stay silent."""
    blocked_ticket.state = TicketState.IN_PROGRESS
    blocked_ticket.blocking_issues = ""
    blocked_ticket.block_kind = None
    db_session.add(blocked_ticket)
    db_session.commit()
    _decide(db_session, blocked_ticket, OrchestratorDecision.REPAIRED, STAGE)

    assert _hits(db_session) == []


def test_both_tickets_in_the_bad_state_are_named_not_just_the_first(db_session, blocked_ticket):
    """Break pass. Kills the mutation that returns the first violation it finds
    (an early `return [violation]`, or a `.first()` where the query wants
    `.all()`): every test above has exactly one candidate in the database, so a
    detector that stops at one passes all of them and under-reports the backlog
    it exists to size."""
    second = Ticket(
        external_id=f"repair-pass-second-{uuid4()}",
        workspace_id=blocked_ticket.workspace_id,
        title="A second ticket in the same bad state",
        state=TicketState.BLOCKED,
        work_item_type=WorkItemType.TASK,
        workflow_stage_key=STAGE,
        block_kind=BlockKind.WORK,
        blocking_issues="The 'implement' stage blocked and nothing cleared it either.",
    )
    db_session.add(second)
    db_session.commit()
    db_session.refresh(second)
    for subject in (blocked_ticket, second):
        _decide(db_session, subject, OrchestratorDecision.CLASSIFIED_BLOCK, STAGE)
        _decide(db_session, subject, OrchestratorDecision.REPAIRED, STAGE)

    assert set(_hits(db_session)) == {blocked_ticket.id, second.id}


def test_a_candidate_with_no_cursor_stage_at_all_is_not_named(db_session, blocked_ticket):
    """Break pass. `Ticket.workflow_stage_key` defaults to `""`, so a candidate
    parked at no stage is a real shape, and a detector that compares
    `decision.stage_key == ticket.workflow_stage_key` without asking whether the
    cursor exists matches any decision stored with an empty stage key. Asserted
    as "not named" rather than "does not crash": a ticket at no stage has no
    stage a repair could have passed on, so there is nothing here to settle."""
    blocked_ticket.workflow_stage_key = ""
    db_session.add(blocked_ticket)
    db_session.commit()
    _decide(db_session, blocked_ticket, OrchestratorDecision.CLASSIFIED_BLOCK, "")
    _decide(db_session, blocked_ticket, OrchestratorDecision.REPAIRED, "")

    assert _hits(db_session) == []


def test_the_detector_reads_the_same_database_the_same_way_twice(db_session, blocked_ticket):
    """Break pass. The detector runs on the reconcile timer, and a DEFECT
    re-entry writes a finding each time it fires: a detector whose result
    depends on row order or on a read it mutates would report a violation that
    appears and disappears on alternate sweeps, which reads as flapping rather
    than as a bug. Two reads with no write between them must agree."""
    _decide(db_session, blocked_ticket, OrchestratorDecision.CLASSIFIED_BLOCK, STAGE)
    _decide(db_session, blocked_ticket, OrchestratorDecision.REPAIRED, STAGE)

    assert _hits(db_session) == _hits(db_session) == [blocked_ticket.id]


def test_a_block_with_no_repair_behind_it_is_not_named(db_session, blocked_ticket):
    """A correctly blocked ticket. Over the live database 114 of 119 candidates
    are this, so a detector that skips the `repaired` half reports them all."""
    _decide(db_session, blocked_ticket, OrchestratorDecision.CLASSIFIED_BLOCK, STAGE)

    assert _hits(db_session) == []


def test_the_decisions_the_detector_reads_are_stored_under_the_writer_s_own_casing(
    db_session, blocked_ticket
):
    """The silent-zero hazard, pinned as a fact rather than a comment: the rows
    exist under `OrchestratorDecision`, so a query spelling the type
    `orchestrator_decision` returns zero and reads as a clean database."""
    _decide(db_session, blocked_ticket, OrchestratorDecision.REPAIRED, STAGE)

    types = db_session.exec(
        select(DomainEvent.type).where(DomainEvent.ticket_id == blocked_ticket.id)
    ).all()
    assert EventType.ORCHESTRATOR_DECISION in types
    assert "orchestrator_decision" not in [str(t) for t in types]


# ---------------------------------------------------------- registration


def test_the_invariant_is_registered_as_a_defect_with_the_name_the_criterion_names():
    """AC4 names the invariant by name; `reconciliation.PERIODIC_STEPS` picks it
    up from `INVARIANTS` and `pr_fix_coverage_check` reads it through the
    import, so a detector written and not registered runs nowhere."""
    invariant = _invariant()
    assert invariant.name == "no_block_outlives_a_passing_repair"
    assert invariant.reentry is InvariantReentry.DEFECT
    assert invariant in invariant_registry.INVARIANTS
    assert invariant.ticket == "lg-carry-product-3308"


def test_the_invariant_names_a_guard_test_that_exists():
    """A `prevented_by` pointer is a claim too: the first record of one hazard in
    this family named a test that was never written."""
    prevented_by = _invariant().prevented_by
    path, _, name = prevented_by.partition("::")
    guard = OWN_CHECKOUT_ROOT / path
    assert guard.is_file(), prevented_by
    assert f"def {name}(" in guard.read_text(), prevented_by


# ----------------------------------------------------------------- C8


#: Every place the control plane accepts a repair run's pass, with the
#: behavioural test that proves that place leaves no block behind. A site added
#: later and not entered here fails `test_every_settlement_site_is_proven`,
#: which is the point: the guard is against the class, not against one path.
SETTLEMENT_SITES: dict[str, str] = {
    "services/runs/run_completion.py::_note_repair_if_it_was_one": (
        "server/tests/test_block_repair_clears_the_block.py"
        "::test_a_passing_repair_leaves_the_ticket_carrying_no_block"
    ),
}


def _calls_of(tree: ast.Module, callee: str) -> list[str]:
    """The enclosing function of each call to ``callee`` in one module."""
    found: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, _FUNCTION_NODES):
            continue
        for inner in ast.walk(node):
            if not isinstance(inner, ast.Call):
                continue
            func = inner.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name == callee:
                found.append(node.name)
                break
    return found


def settlement_sites_in(root: Path) -> set[str]:
    """`path::function` for every caller of `record_repair_outcome` under ``root``."""
    sites: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        if path.name == "block_repair.py":
            continue  # its definition, not a settlement of a pass
        for function in _calls_of(parse_path(path), "record_repair_outcome"):
            sites.add(f"{path.relative_to(root.parent).relative_to('loregarden')}::{function}")
    return sites


def test_every_settlement_site_is_proven():
    """C8. Enumerated from the tree, not from the narrative: a count is evidence
    about today, an enumeration is evidence about the next writer."""
    assert settlement_sites_in(SOURCE_ROOT) == set(SETTLEMENT_SITES)


def test_each_named_settlement_site_points_at_a_test_that_exists():
    repo = OWN_CHECKOUT_ROOT
    for site, proof in SETTLEMENT_SITES.items():
        path, _, name = proof.partition("::")
        guard = repo / path
        assert guard.is_file(), f"{site} names {proof}, which is not a file"
        assert f"def {name}(" in guard.read_text(), f"{site} names {proof}, which has no such test"


def test_this_census_can_fail(tmp_path):
    """A census that cannot redden is worse than none. A second acceptor of a
    repair pass, added anywhere, must show up here."""
    (tmp_path / "loregarden").mkdir()
    (tmp_path / "loregarden" / "second_acceptor.py").write_text(
        "def settle_a_repair(session, ticket, run):\n"
        "    record_repair_outcome(session, ticket, run, summary='')\n"
    )

    assert settlement_sites_in(tmp_path / "loregarden") == {"second_acceptor.py::settle_a_repair"}


# ----------------------------------------------------------------- C9


def test_this_change_adds_no_blocking_issues_writer_and_amends_the_one_it_reaches():
    """C9. Every writer is in the census, whose own test pins the count, and the `_advance_clean_exit` entry's `why` —
    which reads `the OUTLIVES_ITS_STAGE arm, not a re-entry` — says which arm now
    closes the decision card, rather than leaving the EXEMPT_STATUS reason stale.
    """
    from tests.test_blocking_issues_writer_census import CENSUS, writers_in
    from tests.test_blocking_issues_writer_census import SOURCE_ROOT as CENSUS_ROOT

    assert sum(writers_in(CENSUS_ROOT).values()) == sum(w.count for w in CENSUS.values())
    why = CENSUS["services/runs/run_completion.py::_advance_clean_exit"].why
    assert "repair" in why, why


# ---------------------------------------------------------------- C10


#: Every place the control plane arms a repair turn, with the behavioural test
#: that proves a pass from that turn settles a block only when its stage
#: carried one. An armer added later and not entered here fails
#: `test_every_armer_of_a_repair_turn_is_proven`: the gate is against the class
#: of armers, not against the one the defect was first read in.
#:
#: Spec gap, flagged at test-design and widened here deliberately: criterion C10
#: names two armers, `block_repair.offer_repair` and
#: `landing._offer_landing_repair`. `ci_autofix_dispatch.dispatch_ci_fix` is a
#: third, arming the same pin through the same `arm_repair_turn` on a reopened
#: done ticket's terminal stage — behind no classified block, so it is the same
#: shape as the landing resolver and the same false `repaired` decision.
ARMERS: dict[str, str] = {
    "services/block_repair.py::offer_repair": (
        "server/tests/test_block_repair_clears_the_block.py"
        "::test_a_passing_repair_leaves_the_ticket_carrying_no_block"
    ),
    "services/landing.py::_offer_landing_repair": (
        "server/tests/test_block_repair_clears_the_block.py"
        "::test_a_repair_pass_behind_no_block_settles_nothing"
    ),
    "services/ci_autofix_dispatch.py::dispatch_ci_fix": (
        "server/tests/test_block_repair_clears_the_block.py"
        "::test_a_repair_pass_behind_no_block_settles_nothing"
    ),
    # A fourth, added by lg-carry-product-3506: a tree publish refused for a
    # stale fix-coverage pointer arms the owning ticket's terminal stage. A done
    # ticket is settled, so `stranded_resolver_tickets` excludes it and the
    # periodic sweep never serves the pin — the refusal starts or queues the
    # orchestration itself, which is what the named test proves.
    "services/publish_refusal.py::_arm": (
        "server/tests/test_publish_refusal.py"
        "::test_the_armed_turn_is_taken_up_rather_than_left_standing"
    ),
}


def armers_in(root: Path) -> set[str]:
    """`path::function` for every caller of `arm_repair_turn` under ``root``."""
    armers: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        if path.name == "repair_brief.py":
            continue  # its definition, not an arming
        for function in _calls_of(parse_path(path), "arm_repair_turn"):
            armers.add(f"{path.relative_to(root.parent).relative_to('loregarden')}::{function}")
    return armers


def test_every_armer_of_a_repair_turn_is_proven():
    """C10. Enumerated from the tree: `arm_repair_turn` is the only way to pin
    the repair agent, so its callers are the armers, whatever anyone listed."""
    assert armers_in(SOURCE_ROOT) == set(ARMERS)


def test_each_named_armer_points_at_a_test_that_exists():
    repo = OWN_CHECKOUT_ROOT
    for armer, proof in ARMERS.items():
        path, _, name = proof.partition("::")
        guard = repo / path
        assert guard.is_file(), f"{armer} names {proof}, which is not a file"
        assert f"def {name}(" in guard.read_text(), f"{armer} names {proof}, which has no such test"


def test_this_armer_census_can_fail(tmp_path):
    """A census that cannot redden is worse than none."""
    (tmp_path / "loregarden").mkdir()
    (tmp_path / "loregarden" / "fourth_armer.py").write_text(
        "def offer_a_turn(session, ticket):\n"
        "    arm_repair_turn(session, ticket, stage_key='implement', brief='')\n"
    )

    assert armers_in(tmp_path / "loregarden") == {"fourth_armer.py::offer_a_turn"}
