"""The second attempt per gate command is accounted for everywhere the first was.

R7 of the spec (artifact 32a1c530, A7.1-A7.4). The contention discard gives
every gate command up to two guarded attempts, and each attempt carries its own
timeout retry — four executions of a command's timeout in the worst case. Two
accountings were sized for one attempt and were not revisited when the second
arrived:

* `_lease_ttl` still multiplies the budget by a literal 2 and its docstring
  still says "every command twice", so a gate can outlive the capacity lease
  that books its share of the machine — and `gate_capacity.py:79` records that
  an expired lease is reclaimable, so the capacity is handed to another holder
  while the gate is still using it. That failure is the quiet kind: nothing
  errors, the machine is simply double-booked.
* `_one_guarded_attempt` returns `_Attempt(None, …)` for a discarded attempt,
  dropping its `GateRunResult` and with it `timeout_retries`. A command that
  timed out, retried, and was then discarded for contention reports zero
  retries, so the retry it really spent is invisible to whoever reads the count.

The two halves pull in opposite directions over one return value and are
written as a pair for that reason: the retry COUNT must be carried forward and
the discarded VERDICT must not. A test asserting only one of the two would let
the other regress, and carrying the verdict forward would undo AC4 outright.

`ATTEMPTS_PER_COMMAND` is the shared constant the criterion asks for. These
tests read it rather than restating its value, and one of them asserts that the
retry policy really does attempt a command that many times — which is what
makes "the attempt count and the lease budget cannot drift apart" a check
rather than a hope.
"""

from __future__ import annotations

import shlex
import sys
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from loregarden.models.domain import GateOutcome, Ticket, Workspace
from loregarden.services.gates import gate_runner
from loregarden.services.gates.gate_runner import GateRunResult
from loregarden.services.orchestration_profile import (
    DEFAULT_GATE_TIMEOUT_SECONDS,
    GatesConfig,
)
from sqlmodel import Session
from tests.worktree_helpers import git, make_repo

CONTENDER = "run_contended"

#: Executions one attempt can reach: the command, and once more if it timed out
#: (`_run_once_more_on_timeout`). Pinned by a test below rather than assumed, so
#: the arithmetic here cannot drift from the retry it is budgeting for.
EXECUTIONS_PER_ATTEMPT = 2

#: A command's own timeout. Nothing here waits it out: every test that passes it
#: stubs the process boundary, so the value only has to be a plausible budget.
GATE_TIMEOUT_SECONDS = 11

#: Timeouts for a two-command gate, chosen so the budget is nothing like the
#: default and a formula that ignores it is visible.
TIMEOUTS = {"gate-a": 11, "gate-b": 29}


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    repo = make_repo(tmp_path)
    (repo / "mod.py").write_text("import sys\n")
    git(repo, "add", "mod.py")
    git(repo, "commit", "-q", "-m", "mod")
    return repo


def _python(code: str) -> str:
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


READS_ONLY = "open('mod.py').read()"


def _writers(*rounds: list[str]):
    """The agent-worked query: what it answers on each call, in order.

    The last answer repeats, so one argument means "contended every time".
    """
    answers = list(rounds)
    calls: list[tuple] = []

    def query(since, until):  # noqa: ANN001
        calls.append((since, until))
        return answers[min(len(calls) - 1, len(answers) - 1)]

    query.calls = calls
    return query


class _Executions:
    """A stand-in for the process boundary that counts and answers in order.

    Only `_run_command` is replaced — the subprocess is the one true external
    boundary here. Everything the requirement is about (the retry, the guard,
    the discard, the aggregation) runs for real above it. The last outcome
    repeats, so one argument means "every execution ends this way".
    """

    def __init__(self, *outcomes: GateOutcome) -> None:
        self.outcomes = list(outcomes)
        self.commands: list[str] = []

    def __call__(self, command: str, cwd: Path, *, extra_env=None, timeout=None) -> GateRunResult:  # noqa: ANN001
        self.commands.append(command)
        outcome = self.outcomes[min(len(self.commands) - 1, len(self.outcomes) - 1)]
        return GateRunResult(
            ok=outcome is GateOutcome.PASSED,
            outcome=outcome,
            message="timed out after its budget" if outcome is GateOutcome.TIMEOUT else "ok",
            command=command,
        )


def _gate(repo: Path, command: str, writers=None) -> GateRunResult:  # noqa: ANN001
    return gate_runner._run_judging_an_unchanged_tree(
        command, repo, env={}, timeout=GATE_TIMEOUT_SECONDS, writers=writers
    )


# -- A7.1: the lease covers what a command can actually do -----------------------------


def test_the_lease_covers_every_execution_one_command_can_reach():
    """A7.1. Two attempts, each with its own timeout retry, plus the script's own.

    Reads `ATTEMPTS_PER_COMMAND` rather than restating it: a branch that fixes
    the arithmetic with a second literal passes this and fails the drift test
    below.
    """
    gates = GatesConfig(commands=list(TIMEOUTS), command_timeouts=TIMEOUTS)
    templates = list(TIMEOUTS)
    worst = gate_runner.ATTEMPTS_PER_COMMAND * EXECUTIONS_PER_ATTEMPT

    ttl = gate_runner._lease_ttl(gates, templates)

    assert ttl >= worst * (sum(TIMEOUTS.values()) + DEFAULT_GATE_TIMEOUT_SECONDS), (
        f"a lease of {ttl}s cannot outlive {worst} executions of every command's timeout"
    )


def test_the_lease_budget_follows_the_attempt_count_rather_than_a_literal(monkeypatch):
    """A7.1's drift half, and the test a corrected literal still fails.

    The criterion is not "the number is bigger now"; it is that one constant
    feeds both the retry policy and the budget. Moving the constant must move
    the budget, or the next change to the policy falsifies the lease silently
    all over again.
    """
    gates = GatesConfig(commands=list(TIMEOUTS), command_timeouts=TIMEOUTS)
    templates = list(TIMEOUTS)
    before = gate_runner._lease_ttl(gates, templates)

    monkeypatch.setattr(gate_runner, "ATTEMPTS_PER_COMMAND", gate_runner.ATTEMPTS_PER_COMMAND + 1)
    after = gate_runner._lease_ttl(gates, templates)

    assert after - before >= sum(TIMEOUTS.values()), (
        "one more attempt per command did not buy one more command budget of lease"
    )


def test_a_fully_contended_command_is_attempted_the_shared_constants_many_times(repo, monkeypatch):
    """A7.1's other drift half: the constant must be the one the policy obeys.

    Without this, `ATTEMPTS_PER_COMMAND` is a number the budget reads and the
    retry loop ignores, and a later change from two attempts to three is exactly
    the drift the criterion forbids — with no test to see it.
    """
    runs = _Executions(GateOutcome.PASSED)
    monkeypatch.setattr(gate_runner, "_run_command", runs)

    result = _gate(repo, _python(READS_ONLY), writers=_writers([CONTENDER]))

    assert result.outcome is GateOutcome.UNAVAILABLE
    assert len(runs.commands) == gate_runner.ATTEMPTS_PER_COMMAND, (
        f"{len(runs.commands)} executions against a constant of {gate_runner.ATTEMPTS_PER_COMMAND}"
    )


def test_one_attempt_executes_a_timed_out_command_no_more_than_twice(repo, monkeypatch):
    """Pins `EXECUTIONS_PER_ATTEMPT`, which the budget assertion above is built on.

    A retry policy that grew a third execution would make the worst case this
    module asserts an under-estimate, and nothing else here would notice.
    """
    runs = _Executions(GateOutcome.TIMEOUT)
    monkeypatch.setattr(gate_runner, "_run_command", runs)

    gate_runner._run_once_more_on_timeout(
        _python(READS_ONLY), repo, env={}, timeout=GATE_TIMEOUT_SECONDS
    )

    assert len(runs.commands) == EXECUTIONS_PER_ATTEMPT


def test_the_lease_docstring_states_the_worst_case_it_now_budgets_for():
    """A7.2. The docstring is wrong whether or not the arithmetic bites today."""
    doc = gate_runner._lease_ttl.__doc__ or ""

    assert "twice" not in doc, f"still claims every command runs twice: {doc!r}"
    assert "attempt" in doc.lower(), "it does not say what an attempt is"
    assert "retry" in doc.lower() or "retries" in doc.lower(), "it does not count the retry"


# -- A7.3 / A7.4: the retry is carried forward, the verdict is not ---------------------


def test_a_command_that_timed_out_then_lost_its_tree_still_reports_its_retry(repo, monkeypatch):
    """A7.3. The retry was really spent; a count that omits it is a silent failure."""
    command = _python(READS_ONLY)
    monkeypatch.setattr(gate_runner, "_run_command", _Executions(GateOutcome.TIMEOUT))

    result = _gate(repo, command, writers=_writers([CONTENDER]))

    assert result.outcome is GateOutcome.UNAVAILABLE
    assert command in result.timeout_retries, (
        "the discarded attempt's timeout retry is not reported anywhere"
    )


def test_the_discarded_attempts_verdict_is_still_discarded_when_its_retry_is_carried(
    repo, monkeypatch
):
    """A7.4. The pair's other half: the count travels, the verdict does not.

    The obvious way to carry the retry forward is to keep the discarded
    `GateRunResult`, which is AC4's whole point undone — a timeout is a verdict,
    and a contended window has none.
    """
    command = _python(READS_ONLY)
    runs = _Executions(GateOutcome.TIMEOUT)
    monkeypatch.setattr(gate_runner, "_run_command", runs)

    result = _gate(repo, command, writers=_writers([CONTENDER]))

    assert result.outcome is not GateOutcome.TIMEOUT
    assert result.outcome is not GateOutcome.FAILED
    assert result.ok is False
    assert "timed out after its budget" not in result.message, (
        "the discarded attempt's own verdict reached the operator anyway"
    )


def test_the_retry_of_a_discarded_attempt_reaches_the_runners_retried_counter(
    db_session: Session, tmp_path: Path, repo: Path, monkeypatch
):
    """A7.3 where the criterion names it: `_run_gate_commands`'s own counter.

    The unit assertion above is on the result one command returns; this is the
    aggregation the gate reports, which is what a person actually reads. Driven
    through the real function with no transition script, so nothing of the
    counting is stubbed.
    """
    command = _python(READS_ONLY)
    monkeypatch.setattr(gate_runner, "_run_command", _Executions(GateOutcome.TIMEOUT))
    workspace = Workspace(
        slug=f"ttl-{uuid4().hex[:8]}", name="Ttl", repo_path=str(tmp_path / "checkout")
    )
    db_session.add(workspace)
    db_session.commit()
    ticket = Ticket(
        workspace_id=workspace.id,
        external_id=f"ttl-{uuid4().hex[:6]}",
        ticket_number=1,
        title="ttl",
    )
    db_session.add(ticket)
    db_session.commit()

    result = gate_runner._run_gate_commands(
        db_session,
        ticket,
        repo,
        {},
        None,
        [command],
        env={},
        gates=GatesConfig(commands=[command], command_timeouts={command: GATE_TIMEOUT_SECONDS}),
        writers=_writers([CONTENDER]),
    )

    assert result.outcome is GateOutcome.UNAVAILABLE
    assert result.timeout_retries == (command,), (
        f"the gate reports {result.timeout_retries} retries for a command that spent one"
    )


def test_a_clean_command_reports_no_retry_it_did_not_spend(repo, monkeypatch):
    """The counter must not become "a retry happened" for every contended command.

    Carrying the count forward by stamping the UNAVAILABLE result with the
    command unconditionally would pass A7.3 and report a retry nothing spent.
    """
    command = _python(READS_ONLY)
    monkeypatch.setattr(gate_runner, "_run_command", _Executions(GateOutcome.PASSED))

    result = _gate(repo, command, writers=_writers([CONTENDER]))

    assert result.outcome is GateOutcome.UNAVAILABLE
    assert result.timeout_retries == ()


def test_the_attempt_constant_is_not_quietly_a_single_attempt():
    """The discard is worth nothing if the shared constant says "attempt once".

    A constant of 1 would satisfy every arithmetic assertion here while removing
    the re-run AC4 requires, so the floor is stated once, here.
    """
    assert gate_runner.ATTEMPTS_PER_COMMAND >= 2


def test_a_timed_out_command_that_keeps_its_verdict_still_reports_the_retry(repo, monkeypatch):
    """The uncontended path stays as it was: a kept timeout reports its own retry.

    Threading the count through the discard must not disturb the case that
    already worked, which is the one every ordinary gate takes.
    """
    command = _python(READS_ONLY)
    monkeypatch.setattr(gate_runner, "_run_command", _Executions(GateOutcome.TIMEOUT))

    result = _gate(repo, command, writers=_writers([]))

    assert result.outcome is GateOutcome.TIMEOUT
    assert result.timeout_retries == (command,)
    assert replace(result, timeout_retries=()).ok is False


# -- The break pass: the mutations the assertions above still let through --------------


def test_the_retry_of_a_discarded_attempt_survives_a_second_attempt_that_passed(repo, monkeypatch):
    """The gap every test above leaves: both attempts time out in each of them.

    An implementation that carries only the LAST attempt's retries passes all of
    them and still loses the count in the ordinary case — one contended window,
    then a clean re-run that passes. The retry was spent before the discard, and
    the verdict that is kept is a different attempt's.
    """
    command = _python(READS_ONLY)
    runs = _Executions(GateOutcome.TIMEOUT, GateOutcome.TIMEOUT, GateOutcome.PASSED)
    monkeypatch.setattr(gate_runner, "_run_command", runs)

    result = _gate(repo, command, writers=_writers([CONTENDER], []))

    assert result.outcome is GateOutcome.PASSED, "the re-run's own clean verdict is kept"
    assert command in result.timeout_retries, (
        "the first attempt's retry vanished with the attempt that was discarded"
    )


def test_a_command_retried_in_both_attempts_is_not_counted_as_two_gates(repo, monkeypatch):
    """The opposite mutation: concatenating both attempts' retries doubles the count.

    `_run_gate_commands` reports `len(retried)` to a person as "N passed only on
    a retry after timing out", and N is a count of COMMANDS, not of executions.
    One command may appear once.
    """
    command = _python(READS_ONLY)
    monkeypatch.setattr(gate_runner, "_run_command", _Executions(GateOutcome.TIMEOUT))

    result = _gate(repo, command, writers=_writers([CONTENDER]))

    assert result.timeout_retries.count(command) == 1, (
        f"one command reported as {len(result.timeout_retries)} retried commands"
    )
