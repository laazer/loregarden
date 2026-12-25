"""Every writer that clears `blocking_issues`, classified — AC11 of lg-carry-product-3304.

`requeued_block_decisions` was keyed on the writer the finding was reported in:
`_superseded_by_a_requeue` ended in `requeued_since(...)`, so a path that clears
the block without writing a requeue record re-entered the exact state the
invariant is registered to catch and the detector could not see it. There are 28
such writers; the first census listed 4, reasoned out rather than grepped, and
the one it missed (`orchestration_run_start._prepare_stage_start`) clears the
field on *every* stage start.

So the class is held by an enumeration rather than by a guard per writer: a 29th
writer reddens `test_every_blocking_issues_writer_is_classified` until somebody
says which class it is in. A closer bolted onto each writer would mean a 29th
writer silently needs a 29th closer, which is the shape that produced the
finding.

The classification itself is artifact 1ee3fd1c-8912-4c54-97c7-1877292a33c1. Each
`CANNOT_*`/`EXEMPT_*` reason is a claim a reviewer checks by reading the named
function; the test checks only that every writer carries one, that the table has
no entry the tree no longer has, and that the exempt statuses are exactly the
ones the detector excludes.
"""

from __future__ import annotations

import ast
from pathlib import Path

from loregarden.models.domain import StageStatus

SOURCE_ROOT = Path(__file__).resolve().parents[1] / "loregarden"

#: The widened detector must report a card left behind by one of these.
REENTERED = "REENTERED"
#: The one writer that closes the card itself, because it knows the block is gone.
CLOSES_THE_CARD = "CLOSES_THE_CARD"
#: Reaches no ticket that can carry a `block_decision` raised by a block on a stage.
NO_CLASSIFIED_BLOCK = "NO_CLASSIFIED_BLOCK"
#: The stage lands in a status the spec decided is not a re-entry (DONE, AWAITING,
#: WONT_DO): the `OUTLIVES_ITS_STAGE` arm, where a real decision holds a later gate.
EXEMPT_STATUS = "EXEMPT_STATUS"
#: Reachable and NOT detectable, named rather than classified away.
NAMED_UNCOVERED = "NAMED_UNCOVERED"


class Writer:
    """One classified `blocking_issues = ""` site, keyed by its enclosing function."""

    def __init__(self, klass: str, count: int, lands_in: StageStatus | None, why: str) -> None:
        self.klass = klass
        self.count = count
        #: The status the card's stage holds once this writer's caller is done, or
        #: None when the writer touches no stage cursor the card could be keyed on.
        self.lands_in = lands_in
        self.why = why


#: Every writer under `server/loregarden/`, keyed `path::enclosing.function`, with
#: how many times it clears the field inside that function. Read at 86fea17e40.
CENSUS: dict[str, Writer] = {
    "agents/executors/bridge_scope_reroute.py::ScopeRerouteMixin._try_scope_reroute": Writer(
        REENTERED, 1, StageStatus.PENDING, "a scope reroute sets the stage PENDING, then clears"
    ),
    "services/approval_resolution.py::apply_park_resolution": Writer(
        REENTERED,
        2,
        StageStatus.PENDING,
        "an approved dispatch waiver and a sibling-overlap park rejected into a wait both "
        "set the stage PENDING, then clear",
    ),
    "services/approval_resolution.py::apply_gate_resolution": Writer(
        REENTERED,
        1,
        StageStatus.PENDING,
        "an approved REWORK_PAUSE clears before the status write (by design, see its "
        "comment) and the route then re-enters the stage",
    ),
    "services/builtin_orchestrator.py::BuiltinOrchestrator._recover_interrupted_stage": Writer(
        REENTERED, 1, StageStatus.PENDING, "a stage interrupted by a server restart goes PENDING"
    ),
    "services/exit_action_approvals.py::ExitActionApprovalMixin._reopen_stage_for_continuation": (
        Writer(REENTERED, 1, StageStatus.PENDING, "AWAITING -> PENDING to continue the stage")
    ),
    "services/orchestration_run_start.py::RunStartMixin.refresh_stage_retry_budget": Writer(
        REENTERED,
        1,
        StageStatus.PENDING,
        "the retry unblock AC11 names: a Continue / Re-run of a stage the breaker blocked",
    ),
    "services/orchestration_run_start.py::RunStartMixin._prepare_stage_start": Writer(
        REENTERED,
        1,
        StageStatus.RUNNING,
        "the writer AC11 names: EVERY stage start clears it unconditionally, 'Starting a "
        "stage is a fresh attempt', and the start then sets the stage RUNNING",
    ),
    "services/parallel_provider_refusal.py::moved_lanes_to_next_provider": Writer(
        REENTERED, 1, StageStatus.PENDING, "lanes moved to the next provider re-enter the stage"
    ),
    "services/runs/run_provider_recovery.py::settled_by_provider_fallback": Writer(
        REENTERED, 1, StageStatus.PENDING, "a provider failover re-enters the stage"
    ),
    "services/runs/run_provider_recovery.py::rearmed_for_transient_retry": Writer(
        REENTERED, 1, StageStatus.PENDING, "a transient retry re-arms the stage"
    ),
    "services/runs/run_completion.py::advance_stage_after_run": Writer(
        REENTERED, 1, StageStatus.PENDING, "a CANCELLED run: 'a stop is not a failure'"
    ),
    "services/runs/run_report_settlement.py::_hold_on_reported_prerequisites": Writer(
        REENTERED,
        1,
        StageStatus.PENDING,
        "a blocked_kind=tickets hold clears blocking_issues and block_kind, stage PENDING",
    ),
    "services/pull_request_park.py::park_on_reported_pull_requests": Writer(
        REENTERED,
        1,
        StageStatus.PENDING,
        "a blocked_kind=tickets wait on a pull request clears both, stage PENDING, ticket PARKED",
    ),
    "services/requeue.py::requeue_stage": Writer(
        CLOSES_THE_CARD,
        1,
        StageStatus.PENDING,
        "reads was_blocked before anything clears, and calls "
        "stale_stage_cards.close_decided_block_cards itself",
    ),
    "db/closed_workflow_guard.py::clear_closed_block": Writer(
        NO_CLASSIFIED_BLOCK,
        1,
        None,
        "clears only for a ticket in CLOSED_TICKET_STATES, whose pending cards close with it "
        "(close_stale_card in the same module, resolved_by 'closed-with-ticket')",
    ),
    "services/subtree_auto_run.py::mark_aggregator_done": Writer(
        NO_CLASSIFIED_BLOCK,
        1,
        None,
        "choose(DONE) + state_locked on an aggregator parent: the same closed-ticket route",
    ),
    "services/scope_round.py::decide_finding": Writer(
        NO_CLASSIFIED_BLOCK,
        1,
        None,
        "writes to the FINDING ticket, reopening it from wont_do; a finding carries no "
        "CLASSIFIED_BLOCK on a stage, so _raised_by_a_block is false for any card on it",
    ),
    "services/tickets/ticket_rollup.py::_note_own_work": Writer(
        NO_CLASSIFIED_BLOCK,
        1,
        None,
        "writes to the PARENT, clearing a derived rollup note rather than a classified "
        "block; the parent's own stage cursor is untouched",
    ),
    "services/tickets/ticket_state_service.py::_note_criteria_hold": Writer(
        NO_CLASSIFIED_BLOCK,
        1,
        None,
        "clears only its own 'Held from done: ' note, which it writes only when no other "
        "block is recorded, so a stage's classified block never shares the field with it",
    ),
    "services/orchestration_stage_lifecycle.py::StageLifecycleMixin.advance_stage": Writer(
        EXEMPT_STATUS, 1, StageStatus.DONE, "the pass route sets the card's stage DONE"
    ),
    "services/orchestration_stage_lifecycle.py::StageLifecycleMixin._finish_workflow": Writer(
        EXEMPT_STATUS, 1, StageStatus.DONE, "the terminal stage at land_before_done"
    ),
    "services/orchestration_stage_lifecycle.py::StageLifecycleMixin.finalize_stage": Writer(
        EXEMPT_STATUS,
        1,
        StageStatus.DONE,
        "clears only in the status == DONE arm; the BLOCKED arm writes a message instead",
    ),
    "services/orchestration_stage_lifecycle.py::StageLifecycleMixin._park_ticket_at_gate": Writer(
        EXEMPT_STATUS,
        2,
        StageStatus.AWAITING,
        "'opening the gate is a fresh attempt', before the status write and again after: "
        "AWAITING is the OUTLIVES_ITS_STAGE arm by construction (lg-code-knowledge-1342)",
    ),
    "services/workflow_routing.py::apply_stage_route": Writer(
        EXEMPT_STATUS,
        2,
        StageStatus.DONE,
        "both routes leave the card's own stage DONE: the reject route enters the rework "
        "target, the pass route moves the cursor to plan.to_key",
    ),
    "services/runs/run_completion.py::_advance_clean_exit": Writer(
        EXEMPT_STATUS,
        1,
        StageStatus.DONE,
        "the stage takes the run's outcome status: DONE, or AWAITING when the run created a "
        "gate approval; on a repair turn's clean pass its own arm "
        "(_note_repair_if_it_was_one) closes the decision card this clear answers, so the "
        "OUTLIVES_ITS_STAGE exemption is no longer what carries it",
    ),
    "services/unrun_gate_resume.py::_reopen_at_gate": Writer(
        EXEMPT_STATUS,
        1,
        StageStatus.DONE,
        "sets the stage DONE and clears blocking_issues and block_kind so the next drive "
        "runs the gate it owes; the gate then opens AWAITING, exempt either way",
    ),
    "services/workflow_service.py::WorkflowService.clear_ticket_workflow": Writer(
        NAMED_UNCOVERED,
        1,
        None,
        "deletes the instance and workflow_stage_key in the same breath, so a card raised on "
        "the old stage is invisible to ANY stage-keyed predicate, widened or not. Named "
        "rather than classified: tearing a workflow down answers every decision about it, "
        "and nothing says so. Its own ticket, not this one.",
    ),
}


def writers_in(root: Path) -> dict[str, int]:
    """Every `<x>.blocking_issues = ""` under ``root``, by `path::enclosing.function`.

    Walked from the source rather than from a stored list: a census that is itself
    a list is the census nobody re-checks, which is the defect this test is for.
    """
    found: dict[str, int] = {}
    for path in sorted(root.rglob("*.py")):
        source = path.read_text()
        if "blocking_issues" not in source:
            continue
        _collect(ast.parse(source), f"{path.relative_to(root)}", found)
    return found


def _collect(tree: ast.AST, path: str, found: dict[str, int], scope: tuple[str, ...] = ()) -> None:
    for node in ast.iter_child_nodes(tree):
        if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef):
            _collect(node, path, found, (*scope, node.name))
            continue
        if isinstance(node, ast.Assign) and _clears_blocking_issues(node):
            found[f"{path}::{'.'.join(scope)}"] = found.get(f"{path}::{'.'.join(scope)}", 0) + 1
        _collect(node, path, found, scope)


def _clears_blocking_issues(node: ast.Assign) -> bool:
    if not (isinstance(node.value, ast.Constant) and node.value.value == ""):
        return False
    return any(
        isinstance(target, ast.Attribute) and target.attr == "blocking_issues"
        for target in node.targets
    )


def test_every_blocking_issues_writer_is_classified():
    """AC11: a writer outside the census reddens, rather than being covered by a
    count of zero rows that nobody re-ran."""
    found = writers_in(SOURCE_ROOT)

    unclassified = sorted(set(found) - set(CENSUS))
    assert not unclassified, (
        "a writer clears `blocking_issues` and no class in this census says what happens to "
        f"a pending block_decision when it does: {unclassified}. Read the function, then add "
        f"it as REENTERED (the detector must catch it), {CLOSES_THE_CARD}, "
        f"{NO_CLASSIFIED_BLOCK}, {EXEMPT_STATUS} or {NAMED_UNCOVERED}, with a reason a "
        "reviewer can check against the line."
    )
    gone = sorted(set(CENSUS) - set(found))
    assert not gone, f"the census names writers the tree no longer has, so it is stale: {gone}"
    drifted = {k: (found[k], CENSUS[k].count) for k in found if found[k] != CENSUS[k].count}
    assert not drifted, (
        "a function gained or lost a clearing site, so its classification was made against a "
        f"different body than the one there now (found, classified): {drifted}"
    )


def test_the_census_counts_what_the_grep_counts():
    """Thirty sites, so a reader can check this against the artifact and
    against `grep -rn 'blocking_issues *= *\"\"' server/loregarden` by hand."""
    assert sum(writers_in(SOURCE_ROOT).values()) == 30
    assert sum(w.count for w in CENSUS.values()) == 30


def test_the_two_writers_ac11_names_are_the_detector_s_to_catch():
    """The restart path, by name: both sites in `orchestration_run_start`."""
    named = {k: v.klass for k, v in CENSUS.items() if "orchestration_run_start" in k}
    assert named == {
        "services/orchestration_run_start.py::RunStartMixin._prepare_stage_start": REENTERED,
        "services/orchestration_run_start.py::RunStartMixin.refresh_stage_retry_budget": REENTERED,
    }


def test_exactly_one_writer_closes_the_card_and_it_calls_the_closer():
    """A closer per writer is the shape AC11 rejects: 28 writers would mean 28
    closers, and a 29th writer would silently need a 29th."""
    closers = [k for k, v in CENSUS.items() if v.klass == CLOSES_THE_CARD]
    assert closers == ["services/requeue.py::requeue_stage"]
    assert "close_decided_block_cards" in (SOURCE_ROOT / "services" / "requeue.py").read_text()


def test_the_workflow_teardown_writer_is_named_rather_than_classified_away():
    """The spec's second judgment call: it is reachable and undetectable, and an
    unexplained writer must redden rather than read as covered."""
    uncovered = {k: v.why for k, v in CENSUS.items() if v.klass == NAMED_UNCOVERED}
    assert list(uncovered) == [
        "services/workflow_service.py::WorkflowService.clear_ticket_workflow"
    ]
    assert "invisible to ANY stage-keyed predicate" in uncovered[list(uncovered)[0]]


def test_a_writer_added_outside_the_census_reddens_this_test(tmp_path):
    """The census test must be able to fail. A test that cannot is worse than none,
    and this one's whole value is what it does when the tree changes."""
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "new_writer.py").write_text(
        "def unblock_everything(ticket):\n    ticket.blocking_issues = ''\n"
    )

    found = writers_in(tmp_path)

    assert found == {"pkg/new_writer.py::unblock_everything": 1}
    assert set(found) - set(CENSUS) == {"pkg/new_writer.py::unblock_everything"}


def test_the_statuses_the_detector_counts_as_re_entry_are_the_ones_decided():
    """AC11's line, read from the code rather than from a boolean expression.

    PENDING and RUNNING are a re-entry; DONE, AWAITING and WONT_DO are not — and
    that is a decision, not an implementation detail: counting AWAITING swallows
    the `OUTLIVES_ITS_STAGE` arm AC2 exists to protect, where a real decision
    holds a later gate while its own stage is parked (lg-code-knowledge-1342).
    A decision that lives only inside a boolean expression cannot be read by this
    census, so the detector publishes it as a constant the way `stale_stage_cards`
    publishes `STANDS_ON`.

    Fails today: nothing names the set, because the predicate still ends in
    `requeued_since(...)` and has no notion of re-entry at all.
    """
    from loregarden.services.requeued_block_decisions import REENTRY_STATUSES

    assert REENTRY_STATUSES == frozenset({StageStatus.PENDING, StageStatus.RUNNING})
    for key, writer in CENSUS.items():
        if writer.klass == REENTERED:
            assert writer.lands_in in REENTRY_STATUSES, f"{key} is classified REENTERED"
        if writer.klass == EXEMPT_STATUS:
            assert writer.lands_in not in REENTRY_STATUSES, f"{key} is classified EXEMPT_STATUS"
