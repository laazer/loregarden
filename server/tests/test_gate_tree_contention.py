"""A gate verdict computed over a tree an agent wrote under it is discarded, not kept.

R4 of the spec (artifact d9a500b4, A4.1-A4.7). `gate_tree_guard` already
fingerprints the worktree around every gate command and turns a pass that
rewrote an existing file into FAILED (lg-milestone-that-2831). What it lacks is
ATTRIBUTION: every change in the window is charged to the gate, so an agent run
writing the same checkout concurrently reads as the gate rewriting it —
`run_concurrency.find_active_run`'s own docstring says those runs "hold a live
CLI subprocess against the workspace's on-disk checkout, which is not
worktree-isolated on the default execution path".

Two tests here are load-bearing in opposite directions, and the second is the
one this requirement is most likely to break:

* `test_a_result_over_a_tree_an_agent_wrote_is_not_kept` — A4.1, the criterion's
  own required test. Neither the pass nor the FAILED-for-rewrite survives.
* `test_a_gate_that_rewrites_a_file_with_nothing_in_flight_still_fails` — A4.4.
  A contention predicate that is True too often silently restores
  blob-sprite-studio-185 (a lint gate that fixes as it checks passes every
  transition) and re-opens lg-milestone-that-2831.

A contended window is UNAVAILABLE, never FAILED (D3): FAILED routes to the
stage's own agent, and no agent can stop another agent writing the tree.
"""

from __future__ import annotations

import shlex
import sys
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from loregarden.models.domain import AgentRun, GateOutcome, RunStatus, Ticket, Workspace
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.git_tables import Worktree
from loregarden.services.gates import gate_runner
from loregarden.services.gates.gate_tree_guard import TreeFingerprint, attributable
from loregarden.services.runs.run_concurrency import runs_writing_tree
from sqlmodel import Session
from tests.worktree_helpers import git, make_repo

CONTENDER = "run_abc123"


@pytest.fixture(name="repo")
def repo_fixture(tmp_path: Path) -> Path:
    repo = make_repo(tmp_path)
    (repo / "mod.py").write_text("import sys\nimport os\n")
    git(repo, "add", "mod.py")
    git(repo, "commit", "-q", "-m", "mod")
    return repo


def _python(code: str) -> str:
    return f"{shlex.quote(sys.executable)} -c {shlex.quote(code)}"


def _writers(*rounds: list[str]):
    """A stand-in for the agent-worked query: what it answers on each call, in order.

    Injected rather than mocked at the database, so the discard/re-run decision
    is tested without a session and the query is tested on its own below. The
    last answer repeats, so a one-element tuple means "contended every time".
    """
    answers = list(rounds)
    calls: list[tuple] = []

    def query(since, until):
        calls.append((since, until))
        return answers[min(len(calls) - 1, len(answers) - 1)]

    query.calls = calls
    return query


def _gate(repo: Path, code: str, writers=None):
    return gate_runner._run_judging_an_unchanged_tree(
        _python(code), repo, env={}, timeout=60, writers=writers
    )


#: A gate command that rewrites an existing file and exits 0 — the
#: lg-milestone-that-2831 shape, which must still FAIL when nothing contends.
REWRITES = "open('mod.py','w').write('import os\\nimport sys\\n')"
READS_ONLY = "open('mod.py').read()"


# -- A4.1-A4.3: discard, re-run once, then could-not-run ------------------------------


def test_a_result_over_a_tree_an_agent_wrote_is_not_kept(repo):
    """A4.1. Not the pass, and not the FAILED-for-rewrite: no verdict at all is kept."""
    result = _gate(repo, REWRITES, writers=_writers([CONTENDER]))

    assert result.outcome is not GateOutcome.PASSED
    assert result.outcome is not GateOutcome.FAILED
    assert result.outcome is GateOutcome.UNAVAILABLE


def test_a_clean_pass_over_a_contended_tree_is_also_not_kept(repo):
    """The pass is the half an implementation forgets: it judged a tree that moved too."""
    result = _gate(repo, READS_ONLY, writers=_writers([CONTENDER]))

    assert result.outcome is GateOutcome.UNAVAILABLE
    assert result.ok is False


def test_a_contended_window_is_never_reported_as_a_failure(repo):
    """D3. FAILED routes to the stage's own agent, who cannot settle a race."""
    result = _gate(repo, REWRITES, writers=_writers([CONTENDER]))

    assert "rewrote" not in result.message


def test_contended_twice_says_no_verdict_was_reached_and_names_the_run(repo):
    """A4.2. The exhaustion case lands in machinery that already exists (gate_recovery)."""
    result = _gate(repo, READS_ONLY, writers=_writers([CONTENDER]))

    assert result.outcome is GateOutcome.UNAVAILABLE
    assert CONTENDER in result.message
    assert "re-run" in result.message.lower() or "run finishes" in result.message.lower()


def test_contended_once_then_clean_keeps_the_re_runs_own_pass(repo):
    """A4.3. One discard is silent (D2): the command runs again and its verdict stands."""
    writers = _writers([CONTENDER], [])

    result = _gate(repo, READS_ONLY, writers=writers)

    assert (result.ok, result.outcome) == (True, GateOutcome.PASSED)
    assert len(writers.calls) == 2, "the command must be run again, exactly once"


def test_contended_once_then_clean_keeps_the_re_runs_own_failure(repo):
    """A discard must not launder a real failure into a pass on the second attempt."""
    writers = _writers([CONTENDER], [])

    result = _gate(repo, "import sys; sys.exit(1)", writers=writers)

    assert (result.ok, result.outcome) == (False, GateOutcome.FAILED)


def test_the_command_is_re_run_at_most_once(repo):
    """Three runs against a demonstrably moving tree is the cost gate_enums.py:35-41 records."""
    writers = _writers([CONTENDER])

    _gate(repo, READS_ONLY, writers=writers)

    assert len(writers.calls) == 2


def test_a_single_discard_leaves_no_discard_text_in_the_kept_verdict(repo):
    """A4.7 / D2, as the operator sees it: the first discard writes nothing for anyone to read."""
    result = _gate(repo, READS_ONLY, writers=_writers([CONTENDER], []))

    assert "discard" not in result.message.lower()
    assert result.message == "" or "agent" not in result.message.lower()


def test_a_second_consecutive_discard_is_what_the_operator_is_told_about(repo):
    """The pair to the test above: two is the threshold, 1 and 3 were rejected (D2)."""
    result = _gate(repo, READS_ONLY, writers=_writers([CONTENDER]))

    assert "discard" in result.message.lower()
    assert "twice" in result.message.lower() or "two" in result.message.lower()


def test_a_genuine_failure_in_a_contended_window_is_also_discarded(repo):
    """AC4 says "a gate result", not "a passing gate result".

    Break pass: `_run_judging_an_unchanged_tree` returns early on `not ok`
    today, before it fingerprints at all, so the obvious implementation leaves
    every failure attributed to a tree it may not have judged — the
    lg-carry-product-831 shape, where the block recorded the output and nothing
    about the tree. Flagged to spec: A4.1 names only the pass and the
    FAILED-for-rewrite, and this is the third case.
    """
    writers = _writers([CONTENDER])

    result = _gate(repo, "import sys; sys.exit(1)", writers=writers)

    assert result.outcome is GateOutcome.UNAVAILABLE
    assert len(writers.calls) == 2, "the failure must be re-tried before it is believed"


# -- A4.4: the regression guard ------------------------------------------------------


def test_a_gate_that_rewrites_a_file_with_nothing_in_flight_still_fails(repo):
    """A4.4. The decided policy survives, with its own message, unchanged."""
    result = _gate(repo, REWRITES, writers=_writers([]))

    assert (result.ok, result.outcome) == (False, GateOutcome.FAILED)
    assert "rewrote 1 file(s)" in result.message and "mod.py" in result.message


def test_a_gate_that_rewrites_a_file_with_no_query_at_all_still_fails(repo):
    """`writers=None` is every caller that has no session — `_dry_run_one` among them.

    A throwaway checkout of HEAD with no agent near it: the plain before/after
    guard is correct there, and an attribution branch would be unreachable.
    """
    result = _gate(repo, REWRITES, writers=None)

    assert (result.ok, result.outcome) == (False, GateOutcome.FAILED)
    assert "rewrote" in result.message


def test_the_window_the_query_is_asked_about_spans_the_command(repo):
    """An overlap, not a point sample: a run that starts and ends inside it must be seen."""
    writers = _writers([])

    _gate(repo, "import time; time.sleep(0)", writers=writers)

    [(since, until)] = writers.calls
    assert since <= until


# -- A4.6: the decision function, alone ------------------------------------------------


def _prints(*paths: str) -> tuple[TreeFingerprint, TreeFingerprint]:
    before = TreeFingerprint(contents=dict.fromkeys(paths, "a"), untracked=frozenset())
    after = TreeFingerprint(contents=dict.fromkeys(paths, "b"), untracked=frozenset())
    return before, after


def test_with_no_agent_at_work_the_changed_files_are_the_gates_own():
    """A4.6, first half: the existing FAILED path reads this list unchanged."""
    before, after = _prints("a.py", "b.py")

    assert attributable(before, after, agent_worked=False) == ["a.py", "b.py"]


def test_with_an_agent_at_work_nothing_is_attributable_to_the_gate():
    """A4.6, second half: None means "do not keep this result", not "no files changed"."""
    before, after = _prints("a.py", "b.py")

    assert attributable(before, after, agent_worked=True) is None


def test_an_unchanged_tree_with_no_agent_at_work_is_an_empty_list_not_none():
    """The distinction the caller turns on: [] keeps the verdict, None discards it."""
    clean = TreeFingerprint(contents={}, untracked=frozenset())

    assert attributable(clean, clean, agent_worked=False) == []


def test_an_unchanged_tree_with_an_agent_at_work_is_still_discarded():
    """The spec's literal reading: None whatever the files say.

    Conservative on purpose — an agent that wrote and reverted inside the
    window leaves a fingerprint pair that is identical to one nobody touched.
    """
    clean = TreeFingerprint(contents={}, untracked=frozenset())

    assert attributable(clean, clean, agent_worked=True) is None


def test_a_new_untracked_file_is_still_the_gates_own_output():
    """gate_tree_guard.py:16-18, unchanged: a report a gate wrote is not a rewrite."""
    before = TreeFingerprint(contents={}, untracked=frozenset())
    after = TreeFingerprint(contents={"report.txt": "x"}, untracked=frozenset({"report.txt"}))

    assert attributable(before, after, agent_worked=False) == []


# -- A4.5: the agent-worked query ------------------------------------------------------


@pytest.fixture(name="shared_repo")
def shared_repo_fixture(tmp_path: Path) -> Path:
    return make_repo(tmp_path / "shared", name="shared")


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session, shared_repo: Path) -> Workspace:
    ws = Workspace(slug=f"contention-{uuid4()}", name="Contention", repo_path=str(shared_repo))
    db_session.add(ws)
    db_session.commit()
    db_session.refresh(ws)
    return ws


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, workspace: Workspace) -> Ticket:
    ticket = Ticket(external_id=f"LG-C-{uuid4()}", workspace_id=workspace.id, title="Contended")
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    return ticket


def _run(
    db_session: Session,
    workspace: Workspace,
    ticket: Ticket,
    *,
    status: RunStatus = RunStatus.RUNNING,
    worktree_path: str | None = None,
    started: int = -30,
    finished: int | None = None,
) -> AgentRun:
    """An agent run in the window, optionally in a worktree of its own."""
    now = utcnow()
    run = AgentRun(
        run_code=f"run_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        status=status,
        started_at=now + timedelta(seconds=started),
        finished_at=None if finished is None else now + timedelta(seconds=finished),
    )
    db_session.add(run)
    db_session.commit()
    db_session.refresh(run)
    if worktree_path is not None:
        db_session.add(
            Worktree(
                workspace_id=workspace.id,
                agent_run_id=run.id,
                ticket_id=ticket.id,
                worktree_path=worktree_path,
            )
        )
        db_session.commit()
    return run


def _window():
    now = utcnow()
    return now - timedelta(seconds=60), now


def _asked(db_session, workspace, repo_root: Path) -> list[AgentRun]:
    since, until = _window()
    return runs_writing_tree(
        db_session, workspace_id=workspace.id, repo_root=repo_root, since=since, until=until
    )


def test_no_runs_at_all_is_no_contention(db_session, workspace, shared_repo):
    assert _asked(db_session, workspace, shared_repo) == []


def test_a_run_in_flight_with_no_worktree_contends_the_shared_checkout(
    db_session, workspace, ticket, shared_repo
):
    """The default execution path: no worktree means it holds the workspace's own checkout."""
    run = _run(db_session, workspace, ticket, worktree_path=None)

    assert [r.id for r in _asked(db_session, workspace, shared_repo)] == [run.id]


def test_a_run_in_its_own_worktree_contends_that_worktree(
    db_session, workspace, ticket, tmp_path, shared_repo
):
    tree = tmp_path / "wt"
    run = _run(db_session, workspace, ticket, worktree_path=str(tree))

    assert [r.id for r in _asked(db_session, workspace, tree)] == [run.id]
    assert _asked(db_session, workspace, shared_repo) == []


def test_a_run_in_a_different_worktree_does_not_contend_this_one(
    db_session, workspace, ticket, tmp_path, shared_repo
):
    """The predicate that is True too often is the risk; this is the test that bounds it."""
    _run(db_session, workspace, ticket, worktree_path=str(tmp_path / "elsewhere"))

    assert _asked(db_session, workspace, tmp_path / "here") == []


def test_a_run_that_started_and_finished_inside_the_window_contends(
    db_session, workspace, ticket, shared_repo
):
    """A4.5's overlap case: a point sample at either end misses it entirely."""
    run = _run(db_session, workspace, ticket, status=RunStatus.SUCCEEDED, started=-40, finished=-20)

    assert [r.id for r in _asked(db_session, workspace, shared_repo)] == [run.id]


def test_a_run_that_finished_before_the_window_does_not_contend(
    db_session, workspace, ticket, shared_repo
):
    run_before = _run(
        db_session, workspace, ticket, status=RunStatus.SUCCEEDED, started=-600, finished=-300
    )

    assert run_before.id not in [r.id for r in _asked(db_session, workspace, shared_repo)]


def test_a_run_in_another_workspace_does_not_contend(db_session, workspace, ticket, shared_repo):
    """Scoped by workspace: another project's agent cannot be writing this checkout."""
    other = Workspace(slug=f"other-{uuid4()}", name="Other", repo_path=str(shared_repo))
    db_session.add(other)
    db_session.commit()
    _run(db_session, workspace, ticket, worktree_path=None)

    assert _asked(db_session, other, shared_repo) == []


@pytest.mark.parametrize("status", [RunStatus.QUEUED, RunStatus.SUCCEEDED, RunStatus.FAILED])
def test_a_run_that_holds_no_subprocess_in_the_window_does_not_contend(
    db_session, workspace, ticket, shared_repo, status
):
    """Only a live CLI writes the tree. A queued run has not started; a finished one stopped.

    The SUCCEEDED and FAILED rows here finished before the window opened, which
    is what separates them from the overlap case above.
    """
    _run(db_session, workspace, ticket, status=status, started=-600, finished=-300)

    assert _asked(db_session, workspace, shared_repo) == []


def test_the_run_the_gate_is_running_for_is_not_its_own_contention(
    db_session, workspace, ticket, shared_repo
):
    """Without this, no transition gate can ever pass.

    A transition gate runs at a stage boundary while that stage's own agent run
    is still in flight, so a query that counts every in-flight run in the
    workspace counts the gate's own caller and discards every result — twice,
    and then reports UNAVAILABLE forever. Flagged to spec: no criterion names
    this exclusion, and the design does not work without it.
    """
    own = _run(db_session, workspace, ticket, worktree_path=None)
    since, until = _window()

    found = runs_writing_tree(
        db_session,
        workspace_id=workspace.id,
        repo_root=shared_repo,
        since=since,
        until=until,
        excluding_run_id=own.id,
    )

    assert found == []


def test_a_later_run_reusing_its_tickets_worktree_contends_that_worktree(
    db_session, workspace, ticket, tmp_path, shared_repo
):
    """A4.1 on the live execution path, where a ticket's stages SHARE one tree.

    `Worktree.agent_run_id` is provenance for whichever run cut the tree, and
    `Worktree.ticket_id` is the reuse key every other reader of this table uses
    (`worktree_service.active_worktree_for_ticket`, which is what
    `resolve_ticket_root` — the gate's own `repo_root` — resolves through). A
    ticket's second and later runs therefore have NO row of their own, so a
    lookup keyed on `agent_run_id` resolves them to the shared checkout: the
    concurrent writer the guard exists to see is invisible at the tree it is
    actually writing, and is counted against a checkout it is nowhere near.
    """
    tree = tmp_path / "ticket-tree"
    cutter = _run(
        db_session, workspace, ticket, worktree_path=str(tree), started=-600, finished=-300
    )
    reuser = _run(db_session, workspace, ticket, worktree_path=None)

    contending = [r.id for r in _asked(db_session, workspace, tree)]

    assert reuser.id in contending, "a run reusing its ticket's worktree writes that worktree"
    assert cutter.id not in contending, "the cutter finished before the window"
    assert reuser.id not in [r.id for r in _asked(db_session, workspace, shared_repo)], (
        "it is not writing the shared checkout"
    )


# -- review (architecture_reviewer, run_a8eaef): the own-run exclusion, and the window's tail ----


def test_the_gates_own_run_is_excluded_when_another_run_is_also_in_flight(
    db_session, workspace, ticket, shared_repo
):
    """`_writers_of` must exclude the run the gate is running FOR, not an arbitrary one.

    `runs_writing_tree`'s docstring states the contract: "The caller passes the
    run the gate is running for." `_writers_of` instead asks
    `find_active_run(session, ticket.id)`, which is `.first()` over every
    in-flight run of the ticket with no ORDER BY — the OLDEST row. A ticket
    routinely has more than one run in flight at once (parallel review lanes,
    a fan-out group, an unreaped AWAITING_PERMISSION handoff run: 3,950
    overlapping run pairs across 399 tickets on the live database). Whenever
    there is a second one, the oldest is excluded and the gate's own caller is
    counted as a contender, so both guarded attempts are discarded and every
    transition gate for that ticket reports UNAVAILABLE forever — the wedge
    `_writers_of`'s own docstring says must not happen.
    """
    older = _run(db_session, workspace, ticket, status=RunStatus.AWAITING_PERMISSION, started=-3600)
    own = _run(db_session, workspace, ticket, started=-30)
    since, until = _window()

    contenders = gate_runner._writers_of(db_session, workspace, ticket, shared_repo)(since, until)

    assert own.run_code not in contenders, (
        f"the gate's own run contends with itself; excluded {older.run_code} instead"
    )


def test_the_attribution_window_covers_the_fingerprint_taken_after_the_command(repo, monkeypatch):
    """Who-wrote must be asked over the whole interval what-changed is measured over.

    `_one_guarded_attempt` asks `writers(since, utcnow())` BEFORE it takes the
    after-fingerprint, so an agent run that starts while the tree is being
    fingerprinted (a git status plus a content hash of every tracked file — not
    instant on this repository) writes files the diff sees and the attribution
    does not. That change is then charged to the gate and reported FAILED with
    the rewrite message, which routes a race to the stage's own agent: the
    collapse AC4's D3 exists to stop.
    """
    taken: list[object] = []
    real = gate_runner.fingerprint

    def timed(root):
        result = real(root)
        taken.append(utcnow())
        return result

    monkeypatch.setattr(gate_runner, "fingerprint", timed)
    writers = _writers([])

    _gate(repo, READS_ONLY, writers=writers)

    _since, until = writers.calls[0]
    assert until >= taken[-1], (
        "the attribution window closed before the after-fingerprint was taken"
    )
