"""Whether a builtin orchestration still has a driver is a fact, not an inference.

lg-carry-product-3536. `orphaned_orchestrations._driverless` asked the *process*
boot time — "did the process that drove this die" — so a driver thread that
stopped inside a living server was invisible to it, and in every process that
never marks a boot (the CLI, every test) the invariant reported nothing at all,
which reads exactly like a clean database. `slot_occupancy` asked the other
proxy, the 30-minute `ORCHESTRATION_LEASE`.

The fact both now ask for is whether a thread of *this* process is inside
`BuiltinOrchestrator.execute` for that run id, recorded in a process-local
registry entered in execute's own try/finally.

Three files, one defect: this one holds the predicate (criteria 1, 5, 6),
`test_driverless_lane_reclaim.py` holds the repair (criteria 2, 3), and
`tests/driverless_fixtures.py` holds the rows, read from the live database.

The contract this suite pins, which did not exist when it was written:

* `loregarden.core.driver_presence.driving(run_id)` — a re-entrant context
  manager, entered by `BuiltinOrchestrator.execute` itself so a nested child
  registers too.
* `loregarden.core.driver_presence.driver_is_registered(run_id) -> bool`.
* `loregarden.services.runs.run_concurrency.builtin_driver_absent(session, run)`
  — the one shared predicate, sitting in FRONT of `orchestration_lease_expired`
  and never inside it.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from unittest import mock

import pytest
from loregarden.core.driver_presence import driver_host, driver_is_registered, driving
from loregarden.core.process_boot import booted_at
from loregarden.models.domain import (
    ExternalHarness,
    OrchestrationRunStatus,
    RunStatus,
    Ticket,
    Workspace,
)
from loregarden.services.invariants import run_invariant
from loregarden.services.orphaned_orchestrations import (
    DRIVER_GRACE,
    ORCHESTRATIONS_OUTLIVE_NO_DRIVER,
    orphaned_orchestrations,
)
from loregarden.services.queue_lanes import QueueLaneService
from loregarden.services.runs.run_concurrency import builtin_driver_absent
from sqlmodel import Session
from tests import driverless_fixtures as shapes
from tests.source_ast import PACKAGE, repo_relative_posix
from tests.test_auto_mode_subtree import _make_ticket, _make_workspace

# ---------------------------------------------------------------------------
# The census of readers (criterion 5)
# ---------------------------------------------------------------------------

#: The predicate itself: the one place allowed to ask `orchestration_lease_expired`
#: on this question, and the clause that sits in FRONT of it. Named rather than
#: exempted, because a census that did not name its own owner would pass while
#: the predicate was deleted.
THE_PREDICATE = {"server/loregarden/services/runs/run_concurrency.py::builtin_driver_absent"}

#: The two sites that must ask the shared predicate, from the spec artifact's
#: `census_readers_of_builtin_driver_liveness` (75ecfb4e).
ASKS_THE_PREDICATE = {
    "server/loregarden/services/orphaned_orchestrations.py::_driverless",
    "server/loregarden/services/slot_occupancy.py::orchestration_holds_slot",
}

#: The exempt members, each with the reason it keeps its own proxy. A reason is
#: required: an exemption nobody wrote a reason for is an oversight wearing an
#: allowlist. Every one of these is also recorded in the ticket's out-of-scope.
EXEMPT = {
    "server/loregarden/services/runs/run_service.py::settle_expired_orchestration_leases": (
        "reconciliation.py orders ORCHESTRATIONS_OUTLIVE_NO_DRIVER before this sweep so an "
        "orphan is continued rather than failed; with the widened predicate it never reaches "
        "a driverless builtin"
    ),
    "server/loregarden/services/self_improve_restart.py::_silent_outside": (
        "orch_9b17fc decided a reload waits the full lease before preempting a builtin "
        "driver; at DRIVER_GRACE a reload would preempt a healthy driver in its adoption window"
    ),
    "server/loregarden/services/capacity/docker_reaper.py::_run_is_live": (
        "lg-machine-resource-1923's ground: reclaiming containers 28 minutes earlier risks "
        "tearing down a live stack under a run in its adoption window"
    ),
    "server/loregarden/services/runs/run_service.py::fail_interrupted_orchestration_runs": (
        "external-harness branch only, where the 30-minute lease is the decided answer "
        "(lg-carry-product-3507)"
    ),
    "server/loregarden/services/runs/run_ending_invariants.py::_unrecorded_completions": (
        "the other booted_at reader, asking a different question — did the process that owned "
        "an agent run's TAIL die — for which boot is the right fact"
    ),
}

#: A caller that must not survive the fix. `entered_at=booted_at()` is None in
#: every process that never marked a boot, so the invariant's own history line
#: would date a violation to nothing; it must become when the run went quiet.
MUST_NOT_SURVIVE = {
    "server/loregarden/services/orphaned_orchestrations.py::orphaned_orchestrations",
}

#: The symbols that answer "does this builtin orchestration still have a driver".
#: `driver_is_registered` is here because this ticket makes it public and writes
#: both older proxies up as the wrong answer, which makes it the symbol the next
#: author reaches for — and a site asking it alone skips every sparing clause
#: `builtin_driver_absent` wraps it in, so it would reap a QUEUED claim or a run
#: seconds into its adoption window.
LIVENESS_SYMBOLS = frozenset(
    {
        "booted_at",
        "orchestration_lease_expired",
        "builtin_driver_absent",
        "driver_is_registered",
    }
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(name="no_boot", autouse=True)
def no_boot_fixture() -> Iterator[None]:
    """The process boot time is untouched, as in every test process (criterion 1).

    Asserted rather than patched: a test that mocked `booted_at` would be
    testing the mock. `schedule_orchestration` is patched because the repair
    queues a continuation and nothing here wants a thread.
    """
    assert booted_at() is None, "this process marked a boot; the suite's premise is gone"
    # Server-shaped in the one way that matters here and in no other: builtin
    # drivers would be threads of this process, so its registry is evidence
    # about a run that has none. A role, not a boot time - `booted_at()` is
    # still None above, which is what criterion 1 asks for.
    with (
        driver_host(),
        mock.patch("loregarden.services.runs.run_service.schedule_orchestration"),
    ):
        yield


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session, tmp_path) -> Workspace:
    QueueLaneService(db_session, max_concurrent=6).slots.initialize_slots()
    return _make_workspace(db_session, tmp_path, "driver-presence")


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, workspace: Workspace) -> Ticket:
    return _make_ticket(db_session, workspace, external_id="dp-1", title="Carry the product")


# ---------------------------------------------------------------------------
# Criterion 1 — reported whether or not the server restarted
# ---------------------------------------------------------------------------


def test_a_stopped_driver_is_reported_with_no_restart_anywhere(db_session: Session, ticket: Ticket):
    """The whole defect, at the invariant: no boot marked, no registry entry.

    The permanent home of this ticket's repro. It was written first in
    `test_open_defect_repros.py` as `xfail(strict=True)`, proven under
    `--runxfail` to fail on its own assertion, and XPASSed on the fix; the
    defect-repros entry was then removed, as that module's own rule requires.
    `shapes.observed_shape` is the shape it built, lane included.
    """
    shape = shapes.observed_shape(db_session, ticket)

    reported = orphaned_orchestrations(db_session)

    assert [v.subject_id for v in reported] == [shape.run.id], (
        "a builtin orchestration with no driver thread in this process, no agent run in "
        "flight and nothing finished under it for DRIVER_GRACE went unreported"
    )
    assert reported[0].ticket_id == ticket.id


def test_the_violation_does_not_tell_a_person_a_restart_happened(
    db_session: Session, ticket: Ticket
):
    """Risk 6: an invariant whose history line names the wrong cause.

    Kills the smallest fix that passes the test above — deleting the boot
    comparison and leaving every string around it saying "since the server
    restarted" over a server that has been up the whole time.
    """
    shapes.observed_shape(db_session, ticket)

    reported = orphaned_orchestrations(db_session)

    assert len(reported) == 1, "nothing was reported, so there is no detail to read"
    violation = reported[0]
    assert "restart" not in violation.detail.lower(), (
        f"the invariant told a person this run lost its driver in a restart: {violation.detail}"
    )
    assert "restart" not in ORCHESTRATIONS_OUTLIVE_NO_DRIVER.statement.lower()


def test_the_violation_is_dated_to_when_the_run_went_quiet(db_session: Session, ticket: Ticket):
    """`entered_at=booted_at()` is None outside the server, so it dated nothing."""
    shapes.observed_shape(db_session, ticket)

    reported = orphaned_orchestrations(db_session)

    assert len(reported) == 1, "nothing was reported, so there is no entry time to read"
    violation = reported[0]
    assert violation.entered_at is not None, (
        "the violation carries no entry time, so the monitor cannot say how long it has been so"
    )
    quiet_at = shapes.now() - shapes.CHILD_FINISHED_AGO
    assert abs((violation.entered_at - quiet_at).total_seconds()) < 90, (
        f"entered_at is {violation.entered_at}, not the moment the last agent finished ({quiet_at})"
    )


def test_a_run_whose_last_agent_named_another_stage_is_reported_too(
    db_session: Session, ticket: Ticket
):
    """The incident's own last run named `spec`, not the terminal stage.

    Which stage the last agent ran is not what makes the orchestration
    driverless, so a predicate that only names runs whose last agent sat on the
    terminal stage would have missed orch_e5a94e itself.
    """
    run = shapes.make_orchestration(db_session, ticket)
    shapes.make_child_run(db_session, run, stage_key="spec", run_code="run_33846a")
    shapes.park_on_terminal_stage(db_session, ticket)

    assert [v.subject_id for v in orphaned_orchestrations(db_session)] == [run.id]


# ---------------------------------------------------------------------------
# Criterion 6 — every live shape, one flipped input each
# ---------------------------------------------------------------------------


def test_the_predicate_names_the_observed_shape(db_session: Session, ticket: Ticket):
    """True for exactly one shape: the one in criterion 4."""
    shape = shapes.observed_shape(db_session, ticket)

    assert builtin_driver_absent(db_session, shape.run) is True


def test_a_registered_driver_is_the_one_fact_that_spares_the_live_near_miss(
    db_session: Session, ticket: Ticket
):
    """orch_ed06e0, read live while it was healthy: the incident's columns exactly.

    RUNNING, non-harness builtin, no agent run in flight, last child finished
    ten minutes earlier — five times DRIVER_GRACE — on its terminal stage,
    holding a lane, and its driver was inside the landing the whole time. The
    registry is the only thing that can tell the two apart, so this asserts both
    answers against the same row.
    """
    shape = shapes.live_near_miss(db_session, ticket)

    with driving(shape.run.id):
        assert driver_is_registered(shape.run.id) is True
        assert builtin_driver_absent(db_session, shape.run) is False
        assert orphaned_orchestrations(db_session) == []

    assert driver_is_registered(shape.run.id) is False, "the registry outlived its try/finally"
    assert builtin_driver_absent(db_session, shape.run) is True


def test_the_process_role_is_what_turns_an_empty_registry_into_evidence(
    db_session: Session, ticket: Ticket
):
    """Criterion 4's shape, with the process role as the only input flipped.

    An empty registry means "no driver of MINE is in that run". In a process
    that hosts no drivers at all that is true of every run, and says nothing
    about any of them — the ambiguity `process_boot`'s docstring named when it
    said a process that never marks a boot must treat nothing as orphaned.
    `loregarden-cli.sh mcp call` and the stdio MCP server are two such
    processes that reach this predicate through
    `QueueAdmissionService.reserve_orchestration` -> `reconcile_slots`.

    A role and not a clock, which is why criterion 1 still holds: the autouse
    fixture above asserts `booted_at() is None` and this row is still reported.
    """
    shape = shapes.observed_shape(db_session, ticket)

    with driver_host(False):
        assert builtin_driver_absent(db_session, shape.run) is False, (
            "a process that drives nothing read its own empty registry as proof that "
            "another process's driver is gone"
        )
        assert orphaned_orchestrations(db_session) == []

    assert builtin_driver_absent(db_session, shape.run) is True, (
        "the same row in a driver host is the observed shape and must be reported"
    )


def test_a_nested_child_under_a_live_parent_is_not_driverless(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    """The highest-cost false positive this change can have.

    A nested child is created inside the parent's own thread
    (`builtin_orchestrator._orchestrate_incomplete_children`) and never passes
    through `start_detached`, so a registry of hand-offs would read every live
    child as driverless and `_roots` would report each as an orphan root —
    killing live work with every stage green. Registering in `execute` itself is
    what covers it, which is why this asserts through the invariant as well as
    the predicate.
    """
    child = _make_ticket(db_session, workspace, external_id="dp-2", title="Child")
    child.parent_ticket_id = ticket.id
    db_session.add(child)
    db_session.commit()
    parent = shapes.make_orchestration(db_session, ticket, run_code="orch_parent")
    child_run = shapes.make_orchestration(db_session, child, run_code="orch_child")
    shapes.make_child_run(db_session, child_run, stage_key="work", run_code="run_child")

    with driving(parent.id), driving(child_run.id):
        assert builtin_driver_absent(db_session, child_run) is False
        assert builtin_driver_absent(db_session, parent) is False
        assert orphaned_orchestrations(db_session) == []


def test_a_re_entrant_registration_survives_the_inner_exit(db_session: Session, ticket: Ticket):
    """A parent and a nested child of the *same* run id must not unregister each other.

    Counted, not a set: `execute` is re-entered for the same id by
    `orchestration_resume` and by a child that shares it, and a plain set would
    have the inner `finally` declare the outer driver gone.
    """
    run = shapes.make_orchestration(db_session, ticket)
    shapes.make_child_run(db_session, run)

    with driving(run.id):
        with driving(run.id):
            assert builtin_driver_absent(db_session, run) is False
        assert builtin_driver_absent(db_session, run) is False, (
            "the inner exit unregistered a driver that is still inside execute()"
        )

    assert builtin_driver_absent(db_session, run) is True


def test_the_registry_is_released_when_the_driver_raises(db_session: Session, ticket: Ticket):
    """Entered in execute's own try/finally: a stage that raises still releases it."""
    run = shapes.make_orchestration(db_session, ticket)
    shapes.make_child_run(db_session, run)

    with pytest.raises(RuntimeError, match="stage blew up"):
        with driving(run.id):
            raise RuntimeError("stage blew up")

    assert driver_is_registered(run.id) is False
    assert builtin_driver_absent(db_session, run) is True


@pytest.mark.parametrize(
    ("why", "build"),
    [
        (
            "a QUEUED claim is still waiting for a lane, and its driver has not started",
            lambda s, t: shapes.make_orchestration(
                s, t, status=OrchestrationRunStatus.QUEUED, run_code="orch_queued"
            ),
        ),
        (
            "a run inside DRIVER_GRACE: the driver renews the moment the stage returns",
            lambda s, t: _with_child(s, t, finished_ago=timedelta(seconds=20)),
        ),
        (
            "an agent run is in flight under it, which outranks every clock",
            lambda s, t: _with_child(s, t, status=RunStatus.RUNNING, finished_ago=None),
        ),
        (
            "a run with cancel requested is a person's decision, not an orphan",
            lambda s, t: _cancelled(s, t),
        ),
        (
            "an external harness renews by talking to the control plane, and is not ours",
            lambda s, t: _with_child(s, t, external=ExternalHarness.CLAUDE_CODE),
        ),
        (
            "a continuation in its adoption window: RUNNING seconds before execute can register it",
            lambda s, t: _with_child(
                s, t, started_ago=timedelta(seconds=5), finished_ago=timedelta(minutes=20)
            ),
        ),
    ],
    ids=["queued claim", "inside the grace", "agent in flight", "cancelled", "harness", "adopting"],
)
def test_the_predicate_spares_every_live_shape(db_session: Session, ticket: Ticket, why, build):
    """One input flipped from the observed shape, nothing registered in either case."""
    run = build(db_session, ticket)
    shapes.park_on_terminal_stage(db_session, ticket)

    assert builtin_driver_absent(db_session, run) is False, why
    assert orphaned_orchestrations(db_session) == [], why


def test_a_capacity_waiter_with_its_lane_yielded_is_not_driverless(
    db_session: Session, ticket: Ticket
):
    """lg-carry-product-3560's shape, quiet for an hour by design.

    A run that gave its lane back and waits for a host-capacity lease is quiet
    far longer than DRIVER_GRACE — CLAUDE.md records waits of hours as normal —
    and its driver is parked inside `execute`. A predicate built on silence
    alone reaps it, which would undo the ticket this one waited for.
    """
    run = shapes.make_orchestration(
        db_session, ticket, run_code="orch_waiting", yielded_slot_number=3
    )
    shapes.make_child_run(db_session, run, finished_ago=timedelta(hours=1))

    with driving(run.id):
        assert builtin_driver_absent(db_session, run) is False
        assert orphaned_orchestrations(db_session) == []


def test_the_grace_is_still_the_grace(db_session: Session, ticket: Ticket):
    """The boundary, either side of it, on two runs built together.

    Off by one here is a reap inside the handoff window between two stages,
    which is how orch_749069 died 345ms after its last reviewer passed. Two runs
    rather than one rebuilt: a row deleted mid-test takes its agent run's
    foreign key with it, and the failure would read as a predicate bug.
    """
    inside = _with_child(
        db_session,
        ticket,
        finished_ago=DRIVER_GRACE - timedelta(seconds=20),
        run_code="orch_inside",
    )
    outside = _with_child(
        db_session,
        ticket,
        finished_ago=DRIVER_GRACE + timedelta(seconds=20),
        run_code="orch_outside",
    )

    assert builtin_driver_absent(db_session, inside) is False, "reaped inside the grace"
    assert builtin_driver_absent(db_session, outside) is True, "spared past the grace"


def test_the_predicate_is_deterministic_on_an_unchanged_row(db_session: Session, ticket: Ticket):
    """Same rows, same answer: nothing here may depend on a read's ordering."""
    shape = shapes.observed_shape(db_session, ticket)

    assert [builtin_driver_absent(db_session, shape.run) for _ in range(3)] == [True, True, True]


def _with_child(
    session: Session,
    ticket: Ticket,
    *,
    status: RunStatus = RunStatus.SUCCEEDED,
    finished_ago: timedelta | None = shapes.CHILD_FINISHED_AGO,
    started_ago: timedelta = shapes.SINCE_START,
    external: ExternalHarness | None = None,
    run_code: str = "orch_flipped",
):
    run = shapes.make_orchestration(
        session, ticket, run_code=run_code, started_ago=started_ago, external=external
    )
    shapes.make_child_run(session, run, status=status, finished_ago=finished_ago)
    return run


def _cancelled(session: Session, ticket: Ticket):
    run = _with_child(session, ticket, run_code="orch_cancelled")
    run.cancel_requested_at = shapes.now() - timedelta(minutes=10)
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


# ---------------------------------------------------------------------------
# Criterion 5 — the census, so a seventh reader fails too
# ---------------------------------------------------------------------------


def _liveness_callers(trees: dict[Path, ast.Module]) -> dict[str, set[str]]:
    """`module::function` → the liveness symbols it calls, over the whole package.

    Read from the trees the worker already parsed (`package_trees`), so this
    census costs its analysis and not a second parse.
    """
    callers: dict[str, set[str]] = {}
    for path, tree in trees.items():
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            called = {
                sub.func.attr
                if isinstance(sub.func, ast.Attribute)
                else getattr(sub.func, "id", "")
                for sub in ast.walk(node)
                if isinstance(sub, ast.Call)
            }
            asked = called & LIVENESS_SYMBOLS
            if asked:
                callers.setdefault(f"{repo_relative_posix(path)}::{node.name}", set()).update(asked)
    return callers


def test_every_reader_of_builtin_driver_liveness_is_in_the_census(package_trees):
    """A seventh site that answers this question for itself fails here.

    The defect's class, not its instance: each of the six sites below reads a
    *proxy* for the same fact, and the two that must act on it now ask one
    predicate. A new caller is either the predicate's or an exemption someone
    wrote a reason for.
    """
    found = set(_liveness_callers(package_trees))
    known = THE_PREDICATE | ASKS_THE_PREDICATE | set(EXEMPT)

    assert found - known == set(), (
        "these decide whether a builtin orchestration still has a driver and are in no "
        f"census: {sorted(found - known)}. Ask run_concurrency.builtin_driver_absent, or "
        "add the site to EXEMPT here and to the spec artifact with its reason."
    )
    assert known - found == set(), (
        f"the census names sites that no longer ask: {sorted(known - found)}. A stale census "
        "is an allowlist nobody checked."
    )


def test_both_in_scope_readers_ask_the_one_predicate(package_trees):
    """Risk 5: the two readers drifting apart, which reads as a queue bug far from here."""
    callers = _liveness_callers(package_trees)

    for site in sorted(ASKS_THE_PREDICATE):
        assert "builtin_driver_absent" in callers.get(site, set()), (
            f"{site} still decides on a proxy of its own instead of the shared predicate"
        )


def test_the_invariant_no_longer_dates_a_violation_to_the_process_boot(package_trees):
    """The detect function's own `booted_at()` must go with the inference it served."""
    callers = _liveness_callers(package_trees)

    for site in sorted(MUST_NOT_SURVIVE):
        assert site not in callers, (
            f"{site} still reads the process boot time, which is None in every process that "
            "never marked one"
        )


def test_the_census_carries_a_reason_for_every_exemption():
    """An exemption with no reason is an oversight wearing an allowlist."""
    assert all(reason.strip() for reason in EXEMPT.values())
    assert ASKS_THE_PREDICATE.isdisjoint(EXEMPT)
    assert THE_PREDICATE.isdisjoint(set(EXEMPT) | ASKS_THE_PREDICATE)


def test_the_repair_still_runs_before_the_lease_sweep():
    """The ordering the census records rather than changes (criterion 2's race).

    `settle_expired_orchestration_leases` settles a run FAILED with no
    continuation, so a driverless builtin reaching it first would be closed over
    its unlanded work. Asserted on the real schedule, not on a comment beside it.
    """
    from loregarden.services.reconciliation import PERIODIC_STEPS

    names = [step.name for step in PERIODIC_STEPS]

    assert names.index(ORCHESTRATIONS_OUTLIVE_NO_DRIVER.name) < names.index(
        "settle_expired_orchestration_leases"
    ), "the lease sweep runs first, so a driverless builtin is failed before it is continued"


def test_the_invariant_is_reported_and_repaired_in_one_pass(db_session: Session, ticket: Ticket):
    """Detect and repair agree about the same row; a detect-only widening is half a fix."""
    shapes.observed_shape(db_session, ticket)

    result = run_invariant(db_session, ORCHESTRATIONS_OUTLIVE_NO_DRIVER)

    assert (result.found, result.repaired) == (1, 1)


def test_the_registry_answers_about_this_run_and_not_about_any_driver(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    """Keyed on the run id, not on "is a driver running in this process at all".

    A registry asked the wrong question reads every run as live the moment one
    driver is working, which is every moment on a busy server — and the
    invariant would go quiet again while looking implemented.
    """
    other = _make_ticket(db_session, workspace, external_id="dp-3", title="Another ticket")
    live = shapes.make_orchestration(db_session, other, run_code="orch_live")
    shapes.make_child_run(db_session, live, run_code="run_live")
    stopped = shapes.observed_shape(db_session, ticket)

    with driving(live.id):
        assert builtin_driver_absent(db_session, live) is False
        assert builtin_driver_absent(db_session, stopped.run) is True, (
            "another ticket's live driver vouched for this run"
        )
        assert [v.subject_id for v in orphaned_orchestrations(db_session)] == [stopped.run.id]


def test_a_seventh_reader_that_asks_the_registry_directly_is_named_by_the_census():
    """Criterion 5's "a seventh site nobody listed fails it too", for the likeliest seventh.

    The census watches `booted_at`, `orchestration_lease_expired` and
    `builtin_driver_absent`. It does not watch `driver_is_registered`, which
    this ticket makes public in `core.driver_presence` and documents as *the*
    fact every reader of this question wants — so it is the symbol the next
    author reaches for, now that both older proxies are written up as wrong. A
    site that asks it alone skips every sparing clause `builtin_driver_absent`
    wraps it in (the QUEUED claim, the adoption window, cancel-requested, the
    grace), which is the class of defect this census exists to catch, and the
    census is silent about it.
    """
    source = (
        "from loregarden.core.driver_presence import driver_is_registered\n"
        "def _reap_what_nothing_drives(run):\n"
        "    return driver_is_registered(run.id)\n"
    )
    seventh = PACKAGE / "services" / "a_seventh_reader.py"
    callers = _liveness_callers({seventh: ast.parse(source)})

    assert f"{repo_relative_posix(seventh)}::_reap_what_nothing_drives" in callers, (
        "a site deciding driver liveness from the registry alone is invisible to the "
        "census, so it never has to be exempted or routed through the shared predicate"
    )
