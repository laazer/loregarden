"""The dev server follows main: it pulls what the queue lands and reloads onto it.

Before this, a fix the merge queue landed (including one to the queue itself)
did not run until someone pulled the primary checkout and reloaded by hand.
These run `follow_main` over real repositories: a bare origin, the server's
checkout cloned from it, and a second clone that pushes to main.
"""

from __future__ import annotations

import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.executors.approval_scope import HOME_CHAT_STAGE_KEY
from loregarden.config import settings as real_settings
from loregarden.dev_supervisor import STATE_DIR
from loregarden.models.domain import (
    DoctorCheck,
    DoctorStatus,
    ExternalHarness,
    FollowMainState,
    OrchestrationDriver,
    OrchestrationRunStatus,
    RunStatus,
    StageStatus,
    TicketState,
    Workspace,
)
from loregarden.services import doctor, follow_main, reload_hold
from loregarden.services.doctor_dev_server import check_server_follows_main
from loregarden.services.follow_main_status import FollowStatus, read_follow_status
from loregarden.services.self_improve_restart import RELOAD_SENTINEL
from loregarden.services.tree_publish_claims import drop_claim, write_claim
from loregarden.services.triage_service import TRIAGE_AGENT_ID
from sqlmodel import Session
from tests.factories import make_agent_run, make_orchestration_run, make_ticket, make_workspace
from tests.repo_templates import from_template

_ENV = {k: v for k, v in os.environ.items() if k not in {"GIT_DIR", "GIT_WORK_TREE"}}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
        cwd=repo,
        env=_ENV,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(repo: Path, rel: str, text: str) -> str:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _git(repo, "add", rel)
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", f"change {rel}")
    return _git(repo, "rev-parse", "HEAD")


class Repos:
    def __init__(self, root: Path) -> None:
        """Copied from a per-process template; each clone's absolute
        `origin` URL is then pointed at this copy's bare repository."""
        tree = from_template(
            root / "repos", "follow_main_repos", _build_repos, repos=("upstream", "server-checkout")
        )
        self.origin = tree / "origin.git"
        self.server = tree / "server-checkout"
        self.upstream = tree / "upstream"
        for clone in (self.upstream, self.server):
            _git(clone, "remote", "set-url", "origin", str(self.origin))

    def land(self, rel: str, text: str) -> str:
        """What the merge queue does: a new commit on origin's main."""
        sha = _commit(self.upstream, rel, text)
        _git(self.upstream, "push", "-q", "origin", "HEAD:main")
        return sha

    def head(self) -> str:
        return _git(self.server, "rev-parse", "HEAD")

    @property
    def sentinel(self) -> Path:
        return self.server / RELOAD_SENTINEL


def _build_repos(tree: Path) -> None:
    tree.mkdir()
    origin = tree / "origin.git"
    upstream = tree / "upstream"
    _git(tree, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(tree, "clone", "-q", str(origin), str(upstream))
    _commit(upstream, "server/app.py", "VERSION = 1\n")
    _commit(upstream, "docs/notes.md", "notes\n")
    _git(upstream, "push", "-q", "origin", "HEAD:main")
    _git(tree, "clone", "-q", str(origin), str(tree / "server-checkout"))


@pytest.fixture(name="repos")
def repos_fixture(tmp_path: Path) -> Repos:
    return Repos(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session, repos: Repos) -> Workspace:
    workspace = make_workspace(db_session, slug="loregarden")
    workspace.repo_path = str(repos.server)
    db_session.add(workspace)
    db_session.commit()
    db_session.refresh(workspace)
    return workspace


@pytest.fixture(autouse=True)
def server_settings(repos: Repos):
    fake = mock.Mock(
        repo_root=repos.server,
        follow_main=True,
        sandbox=False,
        follow_main_hold_after_seconds=600.0,
        follow_main_hold_seconds=2700.0,
        follow_main_hold_cooldown_seconds=7200.0,
        follow_main_drain_after_seconds=7200.0,
        follow_main_drain_seconds=2700.0,
        follow_main_behind_warn_seconds=1800.0,
    )
    with (
        mock.patch("loregarden.services.follow_main.settings", fake),
        mock.patch("loregarden.services.self_improve_restart.settings", fake),
        mock.patch("loregarden.services.doctor_dev_server.settings", fake),
        mock.patch("loregarden.services.follow_main.base_branch", return_value="main"),
    ):
        follow_main.remember_running_build(repos.server)
        yield fake


@pytest.fixture(autouse=True)
def _forget_the_hold():
    reload_hold.reset()
    yield
    reload_hold.reset()


def _tick(session: Session, workspace: Workspace):
    return follow_main.follow_main(session, workspace)


def test_a_landed_server_change_is_pulled_and_reloaded(
    db_session: Session, workspace: Workspace, repos: Repos
):
    landed = repos.land("server/app.py", "VERSION = 2\n")

    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.RELOADING
    assert repos.head() == landed
    assert repos.sentinel.exists()
    assert read_follow_status(repos.server) == status


def test_a_reload_is_requested_once_per_head(
    db_session: Session, workspace: Workspace, repos: Repos
):
    repos.land("server/app.py", "VERSION = 2\n")
    _tick(db_session, workspace)
    repos.sentinel.unlink()

    # The supervisor refused the build, say: asking again every tick would only
    # re-run its import check. The dev_server_reload check reports the refusal.
    again = _tick(db_session, workspace)

    assert again.state is FollowMainState.RELOADING
    assert not repos.sentinel.exists()


def test_a_change_outside_server_is_pulled_without_a_reload(
    db_session: Session, workspace: Workspace, repos: Repos
):
    landed = repos.land("docs/notes.md", "more notes\n")

    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.PULLED
    assert repos.head() == landed
    assert not repos.sentinel.exists()


def test_nothing_landed_is_current(db_session: Session, workspace: Workspace, repos: Repos):
    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.CURRENT
    assert not repos.sentinel.exists()


def test_in_flight_work_holds_a_server_pull_until_it_finishes(
    db_session: Session, workspace: Workspace, repos: Repos
):
    before = repos.head()
    run = make_agent_run(db_session, workspace_id=workspace.id, status=RunStatus.RUNNING)
    landed = repos.land("server/app.py", "VERSION = 2\n")

    held = _tick(db_session, workspace)

    assert held.state is FollowMainState.WAITING_FOR_IDLE
    assert "active_agent_runs" in held.detail
    assert repos.head() == before
    assert not repos.sentinel.exists()

    run.status = RunStatus.SUCCEEDED
    db_session.add(run)
    db_session.commit()

    assert _tick(db_session, workspace).state is FollowMainState.RELOADING
    assert repos.head() == landed


def test_a_running_tree_publish_holds_a_server_pull_until_it_finishes(
    db_session: Session, workspace: Workspace, repos: Repos
):
    """2026-12-18 00:08Z: a reload cut lg-carry-product-817's publish mid land-verify;
    a publish has no run row, so nothing here saw it running."""
    root = make_ticket(db_session, workspace_id=workspace.id, external_id="lg-tree-1")
    write_claim(db_session, root.id, workspace.id)
    before = repos.head()
    landed = repos.land("server/app.py", "VERSION = 2\n")

    held = _tick(db_session, workspace)

    assert held.state is FollowMainState.WAITING_FOR_IDLE
    assert "tree_publishes: lg-tree-1" in held.detail
    assert repos.head() == before
    assert not repos.sentinel.exists()

    drop_claim(db_session, root.id)

    assert _tick(db_session, workspace).state is FollowMainState.RELOADING
    assert repos.head() == landed


@pytest.fixture(name="held_run")
def held_run_fixture(db_session: Session, workspace: Workspace, repos: Repos):
    """A landed change that has waited long enough for new work to be held."""
    run = make_agent_run(db_session, workspace_id=workspace.id, status=RunStatus.RUNNING)
    repos.land("server/app.py", "VERSION = 2\n")
    with mock.patch.object(reload_hold, "_now", return_value=1_000.0):
        assert _tick(db_session, workspace).state is FollowMainState.WAITING_FOR_IDLE
    with mock.patch.object(reload_hold, "_now", return_value=5_000.0):
        status = _tick(db_session, workspace)
        assert status.state is FollowMainState.HOLDING
        assert reload_hold.holds_starts()
        yield run


def _finish(session: Session, run) -> None:
    run.status = RunStatus.SUCCEEDED
    session.add(run)
    session.commit()


def test_a_hold_lasts_through_the_reload_it_was_for(
    db_session: Session, workspace: Workspace, repos: Repos, held_run
):
    _finish(db_session, held_run)

    assert _tick(db_session, workspace).state is FollowMainState.RELOADING

    assert repos.sentinel.exists()
    assert reload_hold.holds_starts(), "work started now would be killed by the reload"


def test_a_hold_ends_when_the_supervisor_refused_the_build(
    db_session: Session, workspace: Workspace, held_run
):
    _finish(db_session, held_run)
    _tick(db_session, workspace)

    assert _tick(db_session, workspace).state is FollowMainState.RELOADING

    assert not reload_hold.holds_starts()


def test_a_hold_ends_when_the_checkout_leaves_main(
    db_session: Session, workspace: Workspace, repos: Repos, held_run
):
    _git(repos.server, "switch", "-q", "-c", "elsewhere")

    assert _tick(db_session, workspace).state is FollowMainState.OFF_BASE

    assert not reload_hold.holds_starts()


def test_a_failed_fetch_leaves_the_hold_to_its_deadline(
    db_session: Session, workspace: Workspace, repos: Repos, held_run
):
    repos.origin.rename(repos.origin.with_name("gone.git"))

    assert _tick(db_session, workspace).state is FollowMainState.GIT_FAILED

    assert reload_hold.holds_starts()


def test_a_failed_fetch_reports_the_fetch_and_reads_nothing_else(
    db_session: Session, workspace: Workspace, repos: Repos
):
    failure = "fatal: origin is unreachable"
    with (
        mock.patch.object(follow_main, "fetch_base", return_value=("", failure)),
        mock.patch.object(follow_main, "_git", wraps=follow_main._git) as reads,
    ):
        status = _tick(db_session, workspace)

    assert status.state is FollowMainState.GIT_FAILED
    assert failure in status.detail
    reads.assert_not_called()


def test_a_prompt_waiting_on_a_person_ends_the_hold_and_says_so(
    db_session: Session, workspace: Workspace, held_run
):
    held_run.status = RunStatus.AWAITING_PERMISSION
    db_session.add(held_run)
    db_session.commit()

    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.WAITING_FOR_IDLE
    assert held_run.run_code in status.detail
    assert not reload_hold.holds_starts()


def test_a_pulled_change_waiting_to_reload_is_held_for_too(
    db_session: Session, workspace: Workspace, repos: Repos
):
    """The checkout is on main's tip, but the process runs the build before it."""
    repos.land("server/app.py", "VERSION = 2\n")
    _git(repos.server, "pull", "-q", "--ff-only")
    make_agent_run(db_session, workspace_id=workspace.id, status=RunStatus.RUNNING)
    with mock.patch.object(reload_hold, "_now", return_value=1_000.0):
        _tick(db_session, workspace)

    with mock.patch.object(reload_hold, "_now", return_value=5_000.0):
        assert _tick(db_session, workspace).state is FollowMainState.HOLDING


def test_holding_is_the_server_keeping_up(
    db_session: Session, workspace: Workspace, repos: Repos, held_run
):
    finding = check_server_follows_main(db_session, workspace, repos.server)

    assert finding.status is DoctorStatus.PASS
    assert "holding" in finding.finding


def test_a_checkout_on_another_branch_is_left_alone(
    db_session: Session, workspace: Workspace, repos: Repos
):
    _git(repos.server, "checkout", "-q", "-b", "feature")
    before = repos.head()
    repos.land("server/app.py", "VERSION = 2\n")

    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.OFF_BASE
    assert "feature" in status.detail
    assert repos.head() == before


def test_local_commits_on_main_are_never_moved(
    db_session: Session, workspace: Workspace, repos: Repos
):
    local = _commit(repos.server, "docs/local.md", "mine\n")
    repos.land("server/app.py", "VERSION = 2\n")

    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.DIVERGED
    assert repos.head() == local


def test_uncommitted_changes_to_a_landed_file_refuse_the_pull_and_survive(
    db_session: Session, workspace: Workspace, repos: Repos
):
    before = repos.head()
    (repos.server / "server" / "app.py").write_text("VERSION = 'wip'\n", encoding="utf-8")
    repos.land("server/app.py", "VERSION = 2\n")

    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.REFUSED
    assert repos.head() == before
    assert (repos.server / "server" / "app.py").read_text(encoding="utf-8") == "VERSION = 'wip'\n"


def test_a_stuck_outcome_is_a_doctor_warning(
    db_session: Session, workspace: Workspace, repos: Repos
):
    _git(repos.server, "checkout", "-q", "-b", "feature")
    _tick(db_session, workspace)

    finding = check_server_follows_main(db_session, workspace, repos.server)

    assert finding.check is DoctorCheck.SERVER_FOLLOWS_MAIN
    assert finding.status is DoctorStatus.WARN
    assert "feature" in finding.finding


def test_keeping_up_or_never_following_passes(
    db_session: Session, workspace: Workspace, repos: Repos
):
    assert check_server_follows_main(db_session, workspace, repos.server).status is (
        DoctorStatus.PASS
    )
    _tick(db_session, workspace)
    assert check_server_follows_main(db_session, workspace, repos.server).status is (
        DoctorStatus.PASS
    )


def test_an_unreadable_status_warns(db_session: Session, workspace: Workspace, repos: Repos):
    (repos.server / STATE_DIR).mkdir(parents=True)
    (repos.server / STATE_DIR / "follow-main.json").write_text("{nope", encoding="utf-8")

    finding = check_server_follows_main(db_session, workspace, repos.server)

    assert finding.status is DoctorStatus.WARN


@pytest.mark.parametrize(
    ("change", "follows"),
    [
        ({}, True),
        ({"follow_main": False}, False),
        ({"sandbox": True}, False),
        ({"repo_root": Path("/elsewhere")}, False),
    ],
)
def test_only_the_dev_servers_own_checkout_follows(
    workspace: Workspace, server_settings: mock.Mock, change: dict, follows: bool
):
    for name, value in change.items():
        setattr(server_settings, name, value)

    assert follow_main.is_server_checkout(workspace) is follows


def test_another_workspace_never_follows(db_session: Session, workspace: Workspace, repos: Repos):
    other = make_workspace(db_session, slug="blobert", repo_path=str(repos.server))

    assert follow_main.is_server_checkout(other) is False


def test_the_check_is_registered_but_does_not_park_dispatch():
    assert doctor.CHECKS[DoctorCheck.SERVER_FOLLOWS_MAIN] is check_server_follows_main
    assert DoctorCheck.SERVER_FOLLOWS_MAIN not in doctor.DISPATCH_PREFLIGHT_CHECKS


def _install_client(repos: Repos, *, behind: bool) -> None:
    """Give the server checkout a client install, older or newer than its lockfile."""
    lockfile = repos.server / follow_main.CLIENT_LOCKFILE
    stamp = repos.server / follow_main.CLIENT_INSTALL_STAMP
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text("{}", encoding="utf-8")
    locked_at = lockfile.stat().st_mtime
    installed_at = locked_at - 60 if behind else locked_at + 60
    os.utime(stamp, (installed_at, installed_at))


def test_a_client_install_behind_its_lockfile_is_deps_failed_until_fixed(
    db_session: Session, workspace: Workspace, repos: Repos
):
    repos.land(follow_main.CLIENT_LOCKFILE, '{"lockfileVersion": 3}\n')
    _tick(db_session, workspace)
    _install_client(repos, behind=True)

    # Read from the files on every tick, so it holds on a tick that pulls nothing.
    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.DEPS_FAILED
    assert "client/node_modules predates client/package-lock.json" in status.detail
    finding = check_server_follows_main(db_session, workspace, repos.server)
    assert finding.status is DoctorStatus.WARN
    assert "npm ci" in finding.remediation

    _install_client(repos, behind=False)
    assert _tick(db_session, workspace).state is FollowMainState.CURRENT


def test_a_failed_post_merge_install_is_quoted_on_the_tick_that_pulled(
    db_session: Session, workspace: Workspace, repos: Repos
):
    _commit(repos.server, follow_main.CLIENT_LOCKFILE, '{"lockfileVersion": 3}\n')
    _git(repos.server, "push", "-q", "origin", "HEAD:main")
    _git(repos.upstream, "pull", "-q", "origin", "main")
    # Installed before this pull: the hook's install is the one that failed.
    _install_client(repos, behind=True)
    hook = repos.server / ".git" / "hooks" / "post-merge"
    hook.write_text(
        "#!/bin/sh\necho 'sync-deps: npm ci FAILED; run: cd client && npm ci' >&2\nexit 1\n",
        encoding="utf-8",
    )
    hook.chmod(0o755)
    repos.land(follow_main.CLIENT_LOCKFILE, '{"lockfileVersion": 3, "packages": {}}\n')

    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.DEPS_FAILED
    assert "sync-deps: npm ci FAILED" in status.detail


def test_a_checkout_with_no_client_is_not_judged(
    db_session: Session, workspace: Workspace, repos: Repos
):
    repos.land("docs/notes.md", "more notes\n")

    assert _tick(db_session, workspace).state is FollowMainState.PULLED


def _outside_work(session: Session, workspace: Workspace, *, quiet_for: timedelta) -> None:
    """An external Claude Code session holding a verify stage, last heard `quiet_for` ago.

    The shape of orch_6868b8 on lg-milestone-that-776: an external_mcp
    orchestration, its external-harness agent run, and the ticket's stage RUNNING.
    """
    heard = datetime.now(timezone.utc) - quiet_for
    ticket = make_ticket(
        session,
        workspace_id=workspace.id,
        external_id="lg-outside-1",
        state=TicketState.IN_PROGRESS,
    )
    ticket.workflow_stage_key = "verify"
    ticket.workflow_stage_status = StageStatus.RUNNING
    orch = make_orchestration_run(
        session, workspace_id=workspace.id, ticket_id=ticket.id, run_code="orch_outside"
    )
    orch.status = OrchestrationRunStatus.RUNNING
    orch.driver = OrchestrationDriver.EXTERNAL_MCP
    orch.external_harness = ExternalHarness.CLAUDE_CODE
    orch.started_at = heard
    orch.last_seen_at = heard
    session.add_all([ticket, orch])
    session.commit()
    make_agent_run(
        session,
        workspace_id=workspace.id,
        ticket_id=ticket.id,
        run_code="run_outside",
        orchestration_run_id=orch.id,
        stage_key="verify",
        status=RunStatus.RUNNING,
        external_harness=ExternalHarness.CLAUDE_CODE,
        started_at=heard,
    )


def test_outside_work_silent_past_the_lease_does_not_hold_the_reload(
    db_session: Session, workspace: Workspace, repos: Repos, caplog
):
    """A restart cannot kill work in another process; once it has gone quiet the reload goes."""
    _outside_work(db_session, workspace, quiet_for=timedelta(hours=9))
    landed = repos.land("server/app.py", "VERSION = 2\n")

    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.RELOADING
    assert repos.head() == landed
    assert repos.sentinel.exists()
    said = caplog.text
    assert "without waiting for" in said
    assert "run_outside runs outside this server and has been silent since" in said
    assert "orch_outside runs outside this server" in said


def test_outside_work_heard_within_the_lease_still_holds_the_reload(
    db_session: Session, workspace: Workspace, repos: Repos
):
    """An external stage between two of its calls is not interrupted by a reload."""
    before = repos.head()
    _outside_work(db_session, workspace, quiet_for=timedelta(minutes=5))
    repos.land("server/app.py", "VERSION = 2\n")

    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.WAITING_FOR_IDLE
    assert "active_agent_runs" in status.detail
    assert "active_orchestrations" in status.detail
    assert "running_workflow_stages" in status.detail
    assert repos.head() == before
    assert not repos.sentinel.exists()


def _stalled_builtin_work(
    session: Session, workspace: Workspace, *, quiet_for: timedelta, with_agent: bool
) -> None:
    """A builtin orchestration last heard `quiet_for` ago, with or without a live agent.

    The shape of orch_9b17fc on 2026-12-13: RUNNING with its stage already done,
    `last_seen_at` never moved past `started_at`, and no agent beneath it.
    """
    heard = datetime.now(timezone.utc) - quiet_for
    ticket = make_ticket(
        session,
        workspace_id=workspace.id,
        external_id="lg-stalled-1",
        state=TicketState.IN_PROGRESS,
    )
    orch = make_orchestration_run(
        session, workspace_id=workspace.id, ticket_id=ticket.id, run_code="orch_stalled"
    )
    orch.status = OrchestrationRunStatus.RUNNING
    orch.driver = OrchestrationDriver.BUILTIN_AUTOPILOT
    orch.started_at = heard
    orch.last_seen_at = heard
    session.add_all([ticket, orch])
    session.commit()
    if with_agent:
        make_agent_run(
            session,
            workspace_id=workspace.id,
            ticket_id=ticket.id,
            run_code="run_stalled",
            orchestration_run_id=orch.id,
            stage_key="implement",
            status=RunStatus.RUNNING,
            started_at=heard,
        )


def test_a_builtin_driver_that_stopped_advancing_does_not_hold_the_reload(
    db_session: Session, workspace: Workspace, repos: Repos, caplog
):
    """The reload is what clears it, so waiting on it idles every lane for nothing."""
    _stalled_builtin_work(db_session, workspace, quiet_for=timedelta(hours=1), with_agent=False)
    landed = repos.land("server/app.py", "VERSION = 2\n")

    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.RELOADING
    assert repos.head() == landed
    assert repos.sentinel.exists()
    assert "orch_stalled its driver has stopped advancing it" in caplog.text


def test_a_builtin_run_with_an_agent_working_under_it_still_holds_the_reload(
    db_session: Session, workspace: Workspace, repos: Repos
):
    """A long stage renews nothing; its agent is the liveness, and a reload would kill it."""
    before = repos.head()
    _stalled_builtin_work(db_session, workspace, quiet_for=timedelta(hours=1), with_agent=True)
    repos.land("server/app.py", "VERSION = 2\n")

    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.WAITING_FOR_IDLE
    assert "active_orchestrations" in status.detail
    assert repos.head() == before
    assert not repos.sentinel.exists()


def test_silent_outside_work_does_not_excuse_work_this_server_runs(
    db_session: Session, workspace: Workspace, repos: Repos
):
    _outside_work(db_session, workspace, quiet_for=timedelta(hours=9))
    make_agent_run(
        db_session, workspace_id=workspace.id, run_code="run_here", status=RunStatus.RUNNING
    )
    repos.land("server/app.py", "VERSION = 2\n")

    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.WAITING_FOR_IDLE
    assert "active_agent_runs" in status.detail
    assert "active_orchestrations" not in status.detail
    assert "running_workflow_stages" not in status.detail


def test_a_wait_keeps_the_moment_it_began(db_session: Session, workspace: Workspace, repos: Repos):
    run = make_agent_run(db_session, workspace_id=workspace.id, status=RunStatus.RUNNING)
    repos.land("server/app.py", "VERSION = 2\n")
    first = _tick(db_session, workspace)
    assert first.state is FollowMainState.WAITING_FOR_IDLE
    assert first.waiting_since == first.at

    with mock.patch.object(
        follow_main, "datetime", mock.Mock(now=lambda tz: datetime(2099, 1, 1, tzinfo=tz))
    ):
        second = _tick(db_session, workspace)

    assert second.at == "2099-01-01T00:00:00Z"
    assert second.waiting_since == first.waiting_since
    assert read_follow_status(repos.server).waiting_since == first.waiting_since

    _finish(db_session, run)
    assert _tick(db_session, workspace).waiting_since == ""


def _waited(hours: float) -> str:
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    return since.strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.parametrize(
    ("hours", "expected"), [(0.25, DoctorStatus.PASS), (21.0, DoctorStatus.WARN)]
)
def test_a_wait_longer_than_a_whole_hold_is_a_doctor_warning(
    db_session: Session, workspace: Workspace, repos: Repos, hours, expected
):
    """Past `follow_main_behind_warn_seconds` (30 min) behind main, the doctor says so."""
    follow_main._record(
        repos.server,
        FollowStatus(
            FollowMainState.WAITING_FOR_IDLE,
            "main moved to abc; waiting for in-flight work to finish (active_agent_runs)",
            head="abc",
            at=_waited(0),
            waiting_since=_waited(hours),
        ),
    )

    finding = check_server_follows_main(db_session, workspace, repos.server)

    assert finding.status is expected
    if expected is DoctorStatus.WARN:
        assert "has waited 21h" in finding.finding
        assert "active_agent_runs" in finding.finding
        assert finding.remediation


# ---- the bound: the server reaches main however busy the machine is -------

#: Half an hour, not the CI poll's two minutes, to keep the test fast: the bound
#: is clock time, and a slower tick can only make the reload later, never earlier.
TICK = 1800.0


def _chat_turn(session: Session, workspace: Workspace, n: int):
    return make_agent_run(
        session,
        workspace_id=workspace.id,
        ticket_id=None,
        run_code=f"run_chat{n}",
        agent_id=TRIAGE_AGENT_ID,
        stage_key=HOME_CHAT_STAGE_KEY,
        status=RunStatus.RUNNING,
    )


@pytest.mark.parametrize("drain_after", [7200.0, 0.0], ids=["bounded", "unbounded-control"])
def test_follow_main_reloads_within_the_bound_while_work_is_continuously_in_flight(
    db_session: Session, workspace: Workspace, repos: Repos, drain_after: float
):
    """The 2026-12-15 shape: a driven stage always running, and Drive chat turns
    starting and ending between ticks, each one ending the hold. The server sat
    14 hours behind main. With the bound it reloads within drain-after + drain +
    one tick; the control (no drain) shows the same traffic never lets it reload.
    """
    _stalled_builtin_work(db_session, workspace, quiet_for=timedelta(0), with_agent=True)
    landed = repos.land("server/app.py", "VERSION = 2\n")
    start = 1_000.0
    window = real_settings.follow_main_drain_seconds
    now = start
    chat = None
    reloaded_at = None
    # Past the bounded case's deadline: the control must still be waiting there.
    horizon = start + real_settings.follow_main_drain_after_seconds + window + 2 * TICK
    # Nothing lands during the loop, so one fetch answers every tick.
    fetched = follow_main.fetch_base(repos.server, "main")
    with (
        mock.patch.object(real_settings, "follow_main_drain_after_seconds", drain_after),
        mock.patch.object(follow_main, "fetch_base", return_value=fetched),
    ):
        while now <= horizon and reloaded_at is None:
            if chat is None:
                chat = _chat_turn(db_session, workspace, int(now))
            else:
                _finish(db_session, chat)
                chat = None
            with mock.patch.object(reload_hold, "_now", return_value=now):
                status = _tick(db_session, workspace)
                held = reload_hold.holds_starts()
            if status.state is FollowMainState.RELOADING:
                reloaded_at = now
                assert held, "work started now would be killed by the reload"
            elif drain_after and now >= start + drain_after:
                assert status.state is FollowMainState.HOLDING
                assert held, "a chat turn ended the drain's hold"
                assert "run_stalled" in status.detail
            now += TICK

    if not drain_after:
        assert reloaded_at is None
        assert not repos.sentinel.exists()
        return
    assert reloaded_at is not None
    assert start + drain_after + window <= reloaded_at <= start + drain_after + window + TICK
    assert repos.head() == landed
    assert repos.sentinel.exists()


def test_a_wait_names_what_is_holding_it(db_session: Session, workspace: Workspace, repos: Repos):
    _stalled_builtin_work(db_session, workspace, quiet_for=timedelta(0), with_agent=True)
    repos.land("server/app.py", "VERSION = 2\n")

    status = _tick(db_session, workspace)

    assert status.state is FollowMainState.WAITING_FOR_IDLE
    assert "active_agent_runs: run_stalled" in status.detail
    assert "active_orchestrations: orch_stalled" in status.detail


def test_a_server_behind_main_past_the_threshold_warns_naming_the_holder(
    db_session: Session, workspace: Workspace, repos: Repos
):
    _stalled_builtin_work(db_session, workspace, quiet_for=timedelta(0), with_agent=True)
    repos.land("server/app.py", "VERSION = 2\n")
    _tick(db_session, workspace)
    recorded = read_follow_status(repos.server)
    follow_main._record(
        repos.server,
        FollowStatus(recorded.state, recorded.detail, recorded.head, recorded.at, _waited(0.75)),
    )

    finding = check_server_follows_main(db_session, workspace, repos.server)

    assert finding.status is DoctorStatus.WARN
    assert "has waited 0h 45m" in finding.finding
    assert "run_stalled" in finding.finding
    assert "2h behind main" in finding.remediation
