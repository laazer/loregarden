"""What a one-shot turn records when the turn did not go well (1428).

`tests/test_integration_merge_usage` asks for a run row at every exit, and its
timeout case is a turn killed before a single line was read — the honest shape
of the two lg-milestone-that-1216 turns, and the case where the invocation's pin
is the only answer that run will ever have. That shape cannot tell `exc.output`
from `""`, because both are unmeasurable: a sink wired with the stdout the exit
had and a sink wired with an empty string record the same NULLs there.

So this module stands at the three edges that shape leaves open.

1. A turn killed *after* its `result` event is measurable, and `CliTurnTimeout`
   is already carrying that stdout. A merge turn that resolved four conflicts
   and then ran out of time is the single most expensive run this control plane
   produces, and it is the one the ticket was filed over.
2. A recorder that fails must not rewrite the turn's own exit.
   `integration_merge_agent._attempt` catches `CliTurnTimeout`, `OSError`,
   `ValueError` and `RuntimeError` into four different outcomes — `never_ran`,
   the attempt budget, `BlockKind.HARNESS` — all read off the exception's type.
   A sink raising inside those handlers replaces the diagnosis with its own.
3. A turn whose CLI never started leaves a run row too, and the AC7 detector
   reads `model` and `usage_status` off exactly that row — NULL *or*
   `RunUsageStatus.UNKNOWN`, since the column is not nullable and a row the
   recorder never touched carries `''`. Report-only invariants report every
   violation on every pass forever, so a shape nothing can record is a finding
   that can never be cleared — and a shape two different exits share is a
   finding nobody can read.
4. A recorder that fails inside its own `commit` takes the Session with it, and
   the next write on that Session is the one that settles the turn. Both a
   locked database and a usage figure the column cannot hold get there.
"""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest
from loregarden.agents.executors import run_evidence
from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    RunStatus,
    RunUsageStatus,
    Workspace,
)
from loregarden.models.domain.schemas import StudioAgentUpdate
from loregarden.services import cli_agent_runner
from loregarden.services.cli_agent_runner import CliTurnTimeout, run_cli_agent_turn
from loregarden.services.integration_merge_agent import (
    INTEGRATION_MERGE_CLI_PROFILE,
    INTEGRATION_MERGE_STAGE,
)
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.invariants import Invariant
from loregarden.services.merge_turn_usage_record import merge_runs_that_recorded_no_usage
from loregarden.services.studio_service import StudioService, seed_builtin_agents
from loregarden.services.target_branch import IntegrationConflictError
from sqlalchemy import event
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select
from tests.cli_turn_fakes import (
    CAPTURED_MODEL,
    CapturedTurn,
    FakeCliProcess,
    captured_turn,
    claude_stream,
)
from tests.integration_merge_tree import Tree, build_merge_tree
from tests.worktree_helpers import git

REPAIR_PIN = "sonnet"
INPUT_TOKENS = 2
OUTPUT_TOKENS = 4

MERGE_USAGE_INVARIANT = "integration_merge_runs_record_their_usage"

FINISHED_STREAM = claude_stream(
    "Kept both sides.", input_tokens=INPUT_TOKENS, output_tokens=OUTPUT_TOKENS
)


class _SinkFailed(Exception):
    """A usage recorder's own failure — a closed session, a locked database."""


@pytest.fixture(autouse=True)
def real_claude_adapter(monkeypatch):
    monkeypatch.delenv("LOREGARDEN_CLI_ADAPTER", raising=False)
    for name in ("LOREGARDEN_CLAUDE_MODEL", "LOREGARDEN_TRIAGE_CLAUDE_MODEL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def tree(isolated_db, tmp_path: Path):
    yield from build_merge_tree(isolated_db, tmp_path)


@pytest.fixture
def pinned_tree(tree: Tree, monkeypatch) -> Tree:
    monkeypatch.delenv("LOREGARDEN_INTEGRATION_MERGE_STUB_RESPONSE")
    tree.workspace.claude_model = "opus"
    tree.session.add(tree.workspace)
    seed_builtin_agents(tree.session)
    StudioService(tree.session).update_agent("repair", StudioAgentUpdate(default_model=REPAIR_PIN))
    return tree


@pytest.fixture
def one_shot(isolated_db, tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    with Session(isolated_db) as session:
        seed_builtin_agents(session)
        StudioService(session).update_agent("repair", StudioAgentUpdate(default_model=REPAIR_PIN))
        workspace = Workspace(slug="edge", name="edge", repo_path=str(repo), claude_model="opus")
        session.add(workspace)
        session.commit()
        session.refresh(workspace)
        yield workspace, repo


def _resolve_conflict(worktree: Path) -> None:
    (worktree / "shared.txt").write_text("branch side\nmain side\n")
    git(worktree, "add", "shared.txt")


# --- 1. a turn killed after it had already said what it cost --------------------


class _ClockStoppedAtExhaustion:
    """A clock that jumps past any deadline once stdout has run dry.

    The drain loop's deadline is wall-clock, and the turn under test has to read
    its whole stream *and then* be killed. Counting the loop's calls to
    `time.time()` would pin the test to the loop's current shape; this ties the
    jump to the only event that matters — the last line having been read — so
    the turn is killed at a known point with no sleeping and no spin.
    """

    def __init__(self) -> None:
        self.exhausted = False

    def __call__(self) -> float:
        return 1_000_000.0 if self.exhausted else 0.0


class _LinesThenSilence:
    """stdout that hands over its lines and then reports the process as idle."""

    def __init__(self, text: str, clock: _ClockStoppedAtExhaustion) -> None:
        self._lines = text.splitlines(keepends=True)
        self._clock = clock

    def readline(self) -> str:
        if self._lines:
            return self._lines.pop(0)
        self._clock.exhausted = True
        return ""


def _turn_killed_after_its_stream(stdout_text: str, on_start=None):
    """A `Popen` whose process never exits, and the clock that kills it."""
    clock = _ClockStoppedAtExhaustion()

    def process(cwd: str) -> FakeCliProcess:
        if on_start is not None and cwd:
            on_start(Path(cwd))
        proc = FakeCliProcess(stdout_text, never_exits=True)
        proc.stdout = _LinesThenSilence(stdout_text, clock)
        return proc

    return CapturedTurn(process=process), clock


def test_a_timed_out_turn_records_what_its_stream_already_reported(pinned_tree: Tree, monkeypatch):
    """The sink is handed `exc.output`, not an empty string.

    `CliTurnTimeout` already carries the stdout the turn wrote before the kill,
    and `_attempt` already reads the agent's reply out of it — a turn that
    resolved the conflicts and then ran out of time did the work, so its figures
    are real. Wiring the timeout exits with `""` passes a suite whose only
    timeout case was killed before its first line.
    """
    popen, clock = _turn_killed_after_its_stream(FINISHED_STREAM, on_start=_resolve_conflict)
    monkeypatch.setattr(cli_agent_runner, "time", SimpleNamespace(time=clock))

    with mock.patch.object(cli_agent_runner.subprocess, "Popen", popen):
        try:
            pinned_tree.resolve()
        except IntegrationConflictError:
            pass

    run = pinned_tree.run()
    assert (run.input_tokens, run.output_tokens) == (INPUT_TOKENS, OUTPUT_TOKENS), (
        "the stream reported its usage before the kill; the sink must be handed "
        "the stdout that exit had"
    )
    assert run.model == CAPTURED_MODEL
    assert run.usage_status is RunUsageStatus.MEASURED


# --- 2. a failing recorder does not become the turn's outcome -------------------


def _raising_sink(invocation, stdout):
    raise _SinkFailed("the run row could not be written")


def test_a_failing_usage_sink_leaves_a_timeout_a_timeout(one_shot, caplog):
    """`_attempt` reads the turn's outcome off the exception's type: a
    `CliTurnTimeout` kept the agent's partial reply and spends an attempt, while
    a `ValueError` means the CLI never started and spends none. A recorder
    raising inside the timeout handler swaps one for the other, and the merge
    agent then reports a harness failure for a turn that ran for forty minutes.

    Evidence, not the turn, is what the sink produces — so its failure is
    reported and the turn's own exit survives it.
    """
    workspace, repo = one_shot
    popen = captured_turn(FINISHED_STREAM, timeout_on_communicate=True)

    with (
        caplog.at_level(logging.WARNING),
        mock.patch.object(cli_agent_runner.subprocess, "Popen", popen),
        mock.patch.object(cli_agent_runner, "resolve_agent_timeout", lambda *_a, **_k: 0),
    ):
        with pytest.raises(CliTurnTimeout):
            run_cli_agent_turn(
                INTEGRATION_MERGE_CLI_PROFILE,
                workspace=workspace,
                prompt="probe",
                workspace_root=repo,
                thinking_sink=None,
                usage_sink=_raising_sink,
            )

    assert caplog.records, "a recorder that failed must not fail quietly"


def test_a_failing_usage_sink_leaves_a_successful_turn_its_reply(one_shot, caplog):
    """The same the other way round: a turn that answered has answered, whatever
    happened to its bookkeeping."""
    workspace, repo = one_shot
    popen = captured_turn(FINISHED_STREAM)

    with (
        caplog.at_level(logging.WARNING),
        mock.patch.object(cli_agent_runner.subprocess, "Popen", popen),
    ):
        reply = run_cli_agent_turn(
            INTEGRATION_MERGE_CLI_PROFILE,
            workspace=workspace,
            prompt="probe",
            workspace_root=repo,
            usage_sink=_raising_sink,
        )

    assert reply == "Kept both sides."
    assert caplog.records


# --- 3. the shape the AC7 detector cannot clear ---------------------------------


def _merge_usage_invariant() -> Invariant:
    invariant = next((item for item in INVARIANTS if item.name == MERGE_USAGE_INVARIANT), None)
    assert invariant is not None, "AC7's invariant is not registered"
    return invariant


def test_a_merge_turn_whose_cli_never_started_is_not_a_standing_violation(
    pinned_tree: Tree,
):
    """`integration_merge_runs_record_their_usage` is report-only, so every
    violation it finds is reported on every pass until a person resolves it —
    and a finished run's figures cannot be resolved by anyone.

    A CLI that is not installed raises `FileNotFoundError` out of `Popen`,
    before the turn exists to be priced. That run is unmeasured and always will
    be, and the detector must be able to tell it from a run that was never
    wired to the recorder at all: either the sink fires for an invocation that
    never started a process, or the predicate excludes a turn that never ran.
    Otherwise the backlog grows one permanent `invariant_unrepaired` finding
    every time `claude` is missing, and the next real re-entry arrives into
    noise nobody reads.
    """

    def never_starts(_cwd: str) -> FakeCliProcess:
        raise FileNotFoundError(2, "No such file or directory: 'claude'")

    # Through `CapturedTurn`, so git still starts for real: the runner reaches
    # `Popen` through the module it imported, and a merge turn needs its worktree.
    popen = CapturedTurn(process=never_starts)
    with mock.patch.object(cli_agent_runner.subprocess, "Popen", popen):
        try:
            pinned_tree.resolve()
        except IntegrationConflictError:
            pass

    run = pinned_tree.run()
    violations = list(_merge_usage_invariant().detect(pinned_tree.session))

    assert run.id not in [item.subject_id for item in violations], (
        "a turn whose CLI could not start is unmeasurable, not unrecorded; a "
        "report-only detector that flags it can never be cleared"
    )


def test_a_merge_turn_whose_cli_never_started_records_the_pin_not_a_missing_turn(
    pinned_tree: Tree,
):
    """The test above accepts either answer to the same shape — "either the sink
    fires for an invocation that never started a process, or the predicate
    excludes a turn that never ran" — and that is one answer too many. Both
    keep the detector quiet, so deleting the `_price` call on the `OSError`
    path leaves it green: `priced` stays empty, `_finish_run` writes `NO_TURN`,
    and the detector excludes `NO_TURN` too.

    They are not the same record. `NO_TURN` means nothing was ever going to
    price this row — the lane's conflict-free `git merge`, a stubbed profile —
    and it is the honest word for an exit where no invocation was built. Here
    one *was* built: the argv was assembled, the pin was resolved, and the only
    thing that failed was starting the binary. That is a harness failure on a
    machine whose `claude` is missing, and collapsing it into the same value as
    a clean merge hides a broken installation in the bucket reserved for
    turns that were never meant to cost anything.

    So this asserts the distinction the row has to carry: the model the turn
    would have run on (which is known, and is the pin this ticket threaded) and
    `UNAVAILABLE` — a turn that could not be measured, not a turn that was
    never spent. It also keeps `_finish_run`'s docstring true, which claims
    `priced` is only ever False where no invocation existed.
    """

    def never_starts(_cwd: str) -> FakeCliProcess:
        raise FileNotFoundError(2, "No such file or directory: 'claude'")

    popen = CapturedTurn(process=never_starts)
    with mock.patch.object(cli_agent_runner.subprocess, "Popen", popen):
        try:
            pinned_tree.resolve()
        except IntegrationConflictError:
            pass

    run = pinned_tree.run()

    assert run.usage_status is RunUsageStatus.UNAVAILABLE, (
        "an invocation was built and could not be measured; NO_TURN would claim "
        "no turn was ever going to be priced on this row"
    )
    assert run.model == REPAIR_PIN, (
        "the pin is the only thing this run will ever know about what it would "
        "have cost, and the sink already holds it"
    )
    assert run.input_tokens is None and run.output_tokens is None, (
        "nothing ran, so a zero here would enter a cost average as free work"
    )


def test_the_merge_agents_usage_seam_does_not_cycle():
    """R5 claims "No import cycle: `run_evidence` imports neither
    `integration_merge_agent` nor `cli_agent_runner`" — which is true and is not
    the cycle. `run_evidence` imports `git_commit_push_service` (for
    `record_changed_paths`, a different function in the same module), which
    imports `ticket_worktree`, which imports `branch_takes_target`, which
    imports `integration_merge_agent`.

    So a module-level `from loregarden.agents.executors import run_evidence` in
    `integration_merge_agent` raises ImportError at server start, from either
    end of the ring — and a function-local import to dodge it is what this
    repo's Python review rules refuse ("Fix the cycle"). Whatever seam the
    recorder arrives on has to leave both ends importable.
    """
    import importlib

    for module in (
        "loregarden.services.integration_merge_agent",
        "loregarden.services.tickets.ticket_worktree",
        "loregarden.agents.executors.run_evidence",
    ):
        importlib.import_module(module)


# --- 4. a recorder that fails inside its own commit (AC9) ----------------------


def _fail_the_next_write(session: Session) -> None:
    """Make the next statement this session sends fail at the driver, once.

    A recorder's commit fails for reasons loregarden cannot pre-empt: SQLite
    takes one writer, and a merge turn runs for tens of minutes beside the
    reconcile pass and every other lane. Raising from `record_usage` *before* it
    commits would not reproduce anything — the Session is still clean, and the
    next write succeeds whether or not the fix is in place. The failure has to
    happen inside the commit, because that is what deactivates the transaction
    and makes every later write on that Session raise `PendingRollbackError`
    (lg-milestone-that-2593, amended into lg-milestone-that-1428 as AC9).

    One shot, so the Session is usable again the moment somebody rolls it back:
    with the rollback in place `_finish_run` settles the row, and without it the
    very next commit — the row's own — is the one that dies.
    """
    connection = session.connection()
    fired: list[bool] = []

    def locked(conn, cursor, statement, parameters, context, executemany):
        if fired:
            return
        fired.append(True)
        raise OperationalError(statement, parameters, Exception("database is locked"))

    event.listen(connection, "before_cursor_execute", locked)


def _recorder_whose_commit_fails(session: Session, run, *, stdout: str, invocation) -> None:
    """`record_usage`'s shape, failing where it actually can: the commit."""
    run.usage_status = RunUsageStatus.MEASURED
    session.add(run)
    _fail_the_next_write(session)
    session.commit()


def _reported(session: Session, run: AgentRun) -> bool:
    """Whether the AC7 detector still names this run.

    The assertion the two tests below are really making. Both used to read
    `usage_status is UNKNOWN` as a proxy for it, and the merge with
    `integration/lg-milestone-that-491` made that proxy wrong without making
    either test's claim wrong: a merge settle skips `complete_run`, so
    `_finish_run` now closes a still-UNKNOWN row as `NOT_RUN`
    (lg-cycles-one-2849), and `_UNRECORDED` carries `NOT_RUN` beside `UNKNOWN`
    for exactly this row. Asking the detector instead of the column is the
    claim itself, and it cannot be falsified by the next status that lands.
    """
    return any(
        violation.subject_id == run.id for violation in merge_runs_that_recorded_no_usage(session)
    )


def test_a_recorder_that_dies_in_its_commit_does_not_become_the_merge_turns_outcome(
    pinned_tree: Tree, isolated_db, monkeypatch, caplog
):
    """The turn's outcome is the turn's, even when the bookkeeping takes the
    Session down with it.

    `_price` stops a sink that *raises* from becoming the exit, and the two
    tests above hold it to that. It cannot stop one that fails inside
    `session.commit()`: the swallow leaves that Session needing a rollback, and
    the next write on it is `_finish_run` — so the merge turn's real answer (an
    agent that ran out of time with the conflicts still unresolved, worth an
    attempt and a `BlockKind`) is replaced by a `PendingRollbackError` about
    bookkeeping, and the row it was going to settle stays RUNNING forever.

    A run left RUNNING is the shape the lease reaper and every "is this alive?"
    surface read as a live turn, which is the one thing this control plane must
    never show for a turn that is over.
    """
    popen, clock = _turn_killed_after_its_stream(FINISHED_STREAM)
    monkeypatch.setattr(cli_agent_runner, "time", SimpleNamespace(time=clock))

    with (
        caplog.at_level(logging.WARNING),
        mock.patch.object(run_evidence, "record_usage", _recorder_whose_commit_fails),
        mock.patch.object(cli_agent_runner.subprocess, "Popen", popen),
    ):
        with pytest.raises(IntegrationConflictError):
            pinned_tree.resolve()

    assert caplog.records, "a recorder that failed must not fail quietly"

    # Read the row on a Session of its own: the question is what was committed,
    # and the lane's Session is exactly what the defect leaves unusable.
    with Session(isolated_db) as reader:
        [run] = reader.exec(
            select(AgentRun).where(AgentRun.stage_key == INTEGRATION_MERGE_STAGE)
        ).all()
        assert run.status is RunStatus.FAILED, (
            "the merge turn ended; a row still RUNNING is a turn nothing will ever settle"
        )
        assert run.finished_at is not None
        assert run.failure_kind is not BlockKind.HARNESS, (
            "`_attempt` read a CliTurnTimeout — the agent ran and left the "
            "conflicts; a harness kind means the recorder's failure, or some "
            "other exception type, became the diagnosis"
        )
        assert run.model is None
        assert run.usage_status is RunUsageStatus.NOT_RUN, (
            "the recorder recorded nothing and `_finish_run`'s UNKNOWN backstop "
            "closed the row as NOT_RUN (lg-cycles-one-2849) — NOT NO_TURN, which "
            "`priced` being appended before the recorder is what rules out"
        )
        assert _reported(reader, run), (
            "the recorder recorded nothing, which is not the same as no turn "
            "having run: this row stays a violation "
            "`merge_runs_that_recorded_no_usage` reports"
        )


#: A token count past SQLite's signed 64-bit INTEGER range. The driver rejects
#: it inside the flush, which is the one place a failure deactivates the
#: transaction — so this reaches AC9's defect from the data side, through
#: `record_usage` itself, with nothing about the recorder patched.
UNSTORABLE_TOKENS = 2**63


def test_a_usage_figure_the_database_cannot_store_does_not_become_the_outcome(
    pinned_tree: Tree, isolated_db, caplog
):
    """The same defect as the test above, with no test double in the recorder
    and on a merge turn that *worked*.

    That test patches `record_usage` and arms a listener to raise, and a
    reviewer is entitled to ask whether the failure it forces is one this
    control plane can actually have. This one forces nothing: the CLI reports a
    token count, the real `record_usage` writes it, and SQLite refuses an
    integer outside its signed 64-bit range *during the flush*. The Session is
    poisoned by data that crossed the adapter boundary — the part no caller can
    pre-empt, since a usage event is whatever the provider wrote and nothing
    between the CLI and the column checks its range.

    So the guard AC9 asks for cannot be a check on one exception type: a locked
    database and an unstorable figure both reach `_finish_run` the same way, and
    the fix has to be the Session being usable again rather than the recorder
    anticipating its own failures.

    Here the agent resolved the conflict and the branch really took the base, so
    there is no turn-level exception to be confused with: at HEAD a *successful*
    merge raises `PendingRollbackError` out of `resolve_target_branch` and the
    caller is told the merge failed. `2**63` is not the realistic figure; a
    flush that fails is, and this is the way to produce one deterministically
    without reaching inside the recorder.
    """
    popen = captured_turn(
        claude_stream(
            "Kept both sides.",
            input_tokens=UNSTORABLE_TOKENS,
            output_tokens=UNSTORABLE_TOKENS,
            cache_write_tokens=UNSTORABLE_TOKENS,
        ),
        on_start=_resolve_conflict,
    )

    with caplog.at_level(logging.WARNING):
        with mock.patch.object(cli_agent_runner.subprocess, "Popen", popen):
            # No `pytest.raises`: the merge is the outcome, and the bookkeeping
            # is not entitled to replace it with an exception of its own.
            pinned_tree.resolve()

    assert caplog.records, "a recorder that failed must not fail quietly"

    with Session(isolated_db) as reader:
        [run] = reader.exec(
            select(AgentRun).where(AgentRun.stage_key == INTEGRATION_MERGE_STAGE)
        ).all()
        assert run.status is RunStatus.SUCCEEDED, (
            "the agent resolved the conflict; the recorder's failure is not the turn's answer"
        )
        assert run.finished_at is not None, (
            "a run the recorder poisoned is still a run that ended; RUNNING is "
            "what the lease reaper reads as a live turn"
        )
        assert run.input_tokens is None and run.output_tokens is None, (
            "the figure was never stored, so the row must not claim it was"
        )
        assert run.usage_status is RunUsageStatus.NOT_RUN, (
            "the UNKNOWN backstop closed it; the turn ran, so NO_TURN would be a lie"
        )
        assert _reported(reader, run), (
            "`priced` is appended before the recorder, so a turn that ran and "
            "recorded nothing stays a row the AC7 detector reports"
        )
