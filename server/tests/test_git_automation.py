"""Git automation: what a finished run is allowed to do with its work.

The behaviour worth pinning is the chain — each step gated on the one before —
and that a queued run's work goes to its own worktree branch rather than the
shared checkout.
"""

import subprocess
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import AgentRun, RunStatus, Ticket, Workspace
from loregarden.services.git import git_automation
from loregarden.services.git.git_automation import PublishSubject, publish_run
from loregarden.services.git.git_automation_config import (
    enabled_steps,
    parse_override,
    resolve_git_automation,
    serialize_override,
)
from loregarden.services.orchestration_profile import GitAutomationConfig
from loregarden.services.worktree_service import WorktreeService
from sqlmodel import Session


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    """A throwaway repo with a `main` branch and one commit."""
    root = tmp_path / "project"
    root.mkdir()

    def git(*args):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "Test")
    (root / "seed.txt").write_text("seed\n")
    git("add", "-A")
    git("commit", "-q", "-m", "seed")
    return root


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="proj", name="proj", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


@pytest.fixture(name="ticket")
def ticket_fixture(session, workspace):
    ticket = Ticket(
        external_id="LG-1",
        workspace_id=workspace.id,
        title="Add the thing",
        branch="lg-1-add-the-thing",
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


@pytest.fixture(name="run")
def run_fixture(session, workspace, ticket):
    run = AgentRun(
        run_code="run_abc",
        ticket_id=ticket.id,
        workspace_id=workspace.id,
        agent_id="backend_implementer",
        status=RunStatus.RUNNING,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


# ---- config resolution -------------------------------------------------


def test_steps_stop_at_the_first_switch_that_is_off():
    """The steps are a chain, not four independent choices: pushing an
    uncommitted tree does nothing and a PR needs a pushed branch."""
    assert enabled_steps(GitAutomationConfig(commit=True, push=True, open_pr=True)) == [
        "commit",
        "push",
        "open_pr",
    ]
    # open_pr on with push off runs neither — the config is incoherent, and
    # doing half of it would push work nobody asked to publish.
    assert enabled_steps(GitAutomationConfig(commit=True, open_pr=True)) == ["commit"]
    assert enabled_steps(GitAutomationConfig()) == []


def test_a_ticket_overrides_only_the_keys_it_names(session, workspace, ticket):
    ticket.git_automation_json = serialize_override({"auto_merge": False})
    session.add(ticket)
    session.commit()

    config = resolve_git_automation(workspace, ticket)

    assert config.auto_merge is False
    # Everything else still comes from the profile, so a workspace that later
    # turns on PRs reaches this ticket too.
    assert config.worktree is GitAutomationConfig().worktree


def test_no_override_means_inherit_not_everything_off(session, workspace, ticket):
    assert ticket.git_automation_json == ""
    assert resolve_git_automation(workspace, ticket) == resolve_git_automation(workspace)


def test_unknown_and_unparseable_overrides_are_ignored():
    assert parse_override('{"commit": true, "launch_missiles": true}') == {"commit": True}
    assert parse_override("not json") == {}
    assert parse_override("[1,2]") == {}
    assert serialize_override({"nope": 1}) == ""


# ---- the pipeline ------------------------------------------------------


def _publish(session, run, ticket, config):
    title = f"{ticket.external_id}: {ticket.title}"
    subject = PublishSubject(branch=ticket.branch, commit_message=title, pr_title=title, pr_body="")
    return publish_run(session, run, session.get(Workspace, ticket.workspace_id), subject, config)


def test_commit_off_does_nothing_at_all(session, run, ticket):
    result = _publish(session, run, ticket, GitAutomationConfig(commit=False))

    assert result.steps == []
    assert result.ok


def test_commit_uses_the_subjects_message(session, run, ticket, repo):
    (repo / "new.txt").write_text("work\n")

    result = _publish(session, run, ticket, GitAutomationConfig(commit=True))

    assert result.ok, result.as_dict()
    log = subprocess.run(
        ["git", "log", "-1", "--pretty=%s"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    assert log.stdout.strip() == "LG-1: Add the thing"


def test_an_empty_tree_is_not_a_failure(session, run, ticket):
    """A stage that only read the codebase has nothing of its own to commit,
    and must not block a PR that should still open."""
    result = _publish(session, run, ticket, GitAutomationConfig(commit=True))

    assert result.ok
    assert result.steps[0].detail == "nothing to commit"


def test_a_tree_holding_only_loregardens_own_files_has_nothing_to_commit(
    session, run, ticket, repo
):
    """`add -A` leaves loregarden's own files out, so nothing is staged and git
    says "nothing *added* to commit". That wording once read as a failure, and a
    Drive thread's three commits sat unpushed behind it."""
    (repo / "node_modules").write_text("loregarden's own link stands in here\n")
    own = ["--", ":/", ":(top,exclude,glob)[n]ode_modules"]

    with mock.patch.object(git_automation, "excluding_own_files", return_value=own):
        result = _publish(session, run, ticket, GitAutomationConfig(commit=True))

    assert result.ok, result.as_dict()
    assert result.steps[0].detail == "nothing to commit"


def test_a_refused_commit_keeps_gits_own_reason_from_stdout():
    """A commit's hooks write to stderr, git's own reason to stdout; stderr
    alone told the operator only "summary: (done in 0.13 seconds)"."""
    refused = subprocess.CompletedProcess(
        args=["git", "commit"],
        returncode=1,
        stdout="On branch chat/x\nnothing added to commit but untracked files present\n",
        stderr="summary: (done in 0.13 seconds)\n",
    )

    detail = git_automation._refusal(refused, "git commit failed", "git commit")

    assert detail.startswith("summary: (done in 0.13 seconds)")
    assert "nothing added to commit but untracked files present" in detail


def _queued_then_refused_push() -> subprocess.CompletedProcess[str]:
    """A pre-push that waited 33 minutes in the capacity queue, then failed a test.

    The shape of the push behind init-tinkercg-build-1's 14:06 publish failure on
    2026-12-13: stderr was a progress report every two minutes, and the failing
    test was on stdout, which that publish never read.
    """
    progress = []
    for waited in range(0, 33, 2):
        progress += [
            f"capacity: waiting for host capacity — 9 ahead, about 46m · waited {waited}m00s",
            "capacity:   ahead: 'run orch_abffaf · loregarden · lg-carry-product-3281' held 1h38m",
            "capacity:   … and 1 more holding",
        ]
    stderr = "\n".join(
        [
            *progress,
            "capacity: holding 3 cpus / 8192 MB (e915a014) after waiting 33m19s",
            "capacity: 'pre-push server-tests · x@fix/y' exited 2 after waiting 33m19s and running 1m18s",
            "error: failed to push some refs to 'github.com:laazer/loregarden.git'",
        ]
    )
    stdout = "\n".join(
        [
            "FAILED tests/test_question_default_scope.py::test_every_writer - AssertionError",
            "1 failed, 384 passed, 4 warnings in 28.73s",
            "summary: (done in 1824.22 seconds)",
            "🥊 server-tests (1823.38 seconds)",
        ]
    )
    return subprocess.CompletedProcess(["git", "push"], 1, stdout=stdout, stderr=stderr)


def test_a_refused_push_names_the_failing_test_not_the_queue_it_waited_in(tmp_path):
    with mock.patch.object(git_automation, "_git", return_value=_queued_then_refused_push()):
        result = git_automation._push(tmp_path, "chat/x")

    assert not result.ok
    assert "waiting for host capacity" not in result.detail
    assert "held 1h38m" not in result.detail
    assert "exited 2 after waiting 33m19s" in result.detail
    assert "error: failed to push some refs" in result.detail
    assert "FAILED tests/test_question_default_scope.py::test_every_writer" in result.detail


def test_a_refusal_keeps_the_end_of_a_long_hook_output():
    """A pre-push run's whole jest output once made one chat message 1,979 lines."""
    noisy = subprocess.CompletedProcess(
        ["git", "push"],
        1,
        stdout="",
        stderr="\n".join(
            [*(f"console.error line {i}" for i in range(2000)), "error: failed to push"]
        ),
    )

    lines = git_automation._fail_text(noisy, "git push failed").splitlines()

    assert len(lines) == git_automation._STDERR_TAIL_LINES + 1
    assert lines[0] == "… 1976 earlier lines omitted"
    assert lines[-1] == "error: failed to push"


def test_a_failed_push_stops_the_pipeline_before_the_pr(session, run, ticket, repo):
    (repo / "new.txt").write_text("work\n")

    # No `origin` configured, so the push cannot succeed.
    result = _publish(
        session, run, ticket, GitAutomationConfig(commit=True, push=True, open_pr=True)
    )

    assert not result.ok
    assert result.failure.step == "push"
    # The PR step never ran: publishing a branch that is not on the remote
    # would open a PR against commits nobody else can see.
    assert [s.step for s in result.steps] == ["commit", "push"]


# ---- worktrees ---------------------------------------------------------


def test_a_worktree_gets_its_own_branch_off_the_parent(session, workspace, run, repo):
    service = WorktreeService(session, repo_path=str(repo))

    worktree = service.create_worktree(
        workspace_id=workspace.id,
        agent_run_id=run.id,
        parent_branch="main",
        branch="lg-1-add-the-thing",
    )

    assert worktree is not None
    assert worktree.branch == "lg-1-add-the-thing"
    head = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=worktree.worktree_path,
        capture_output=True,
        text=True,
        check=True,
    )
    # Not `main`: checking the parent out directly is what git refuses when the
    # root already has it, and it put the run's commits straight onto main.
    assert head.stdout.strip() == "lg-1-add-the-thing"


def test_the_run_commits_in_its_worktree_not_the_workspace(session, workspace, ticket, run, repo):
    service = WorktreeService(session, repo_path=str(repo))
    worktree = service.create_worktree(
        workspace_id=workspace.id,
        agent_run_id=run.id,
        parent_branch="main",
        branch="lg-1-add-the-thing",
    )
    run.worktree_id = worktree.id
    session.add(run)
    session.commit()

    (Path(worktree.worktree_path) / "in-worktree.txt").write_text("work\n")

    result = _publish(session, run, ticket, GitAutomationConfig(commit=True))

    assert result.ok, result.as_dict()
    # The shared checkout is untouched — the whole point of the isolation.
    assert not (repo / "in-worktree.txt").exists()
    files = subprocess.run(
        ["git", "show", "--name-only", "--pretty=", "HEAD"],
        cwd=worktree.worktree_path,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "in-worktree.txt" in files.stdout


def test_a_ticket_override_round_trips_through_the_patch_field(session, workspace, ticket):
    """The override is only useful if something can set it."""
    from loregarden.models.domain import UpdateTicketRequest
    from loregarden.services.tickets.ticket_manual_edit import _apply_operator_edits

    _apply_operator_edits(ticket, UpdateTicketRequest(git_automation={"commit": True}))
    session.add(ticket)
    session.commit()

    assert resolve_git_automation(workspace, ticket).commit is True

    # {} restores inheritance, which is not the same as everything off.
    _apply_operator_edits(ticket, UpdateTicketRequest(git_automation={}))
    session.add(ticket)
    session.commit()

    assert ticket.git_automation_json == ""
    assert resolve_git_automation(workspace, ticket) == resolve_git_automation(workspace)


# --- the merge step is the merge queue (lg-milestone-that-791 / 973) -----------------


def test_auto_merge_without_a_queue_fails_closed_and_never_asks_gh_to_merge():
    """The immediate-merge path is gone: with no queue to hand the PR to, the step
    fails with a reason, and `gh` is never asked to merge (with or without --auto)."""
    with mock.patch.object(git_automation, "_gh") as gh:
        result = git_automation._auto_merge("https://github.com/o/r/pull/7", None)

    assert not result.ok and "merge queue" in result.detail
    gh.assert_not_called()


def test_auto_merge_hands_the_pr_to_the_queue():
    queued = git_automation.StepResult("auto_merge", True, "merge queue: queued at position 1")
    enqueue = mock.Mock(return_value=queued)
    with mock.patch.object(git_automation, "_gh") as gh:
        result = git_automation._auto_merge("https://github.com/o/r/pull/7", enqueue)

    assert result is queued
    enqueue.assert_called_once_with("https://github.com/o/r/pull/7")
    gh.assert_not_called()
