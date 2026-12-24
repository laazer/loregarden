"""An SSH remote with no keepalive, which a long pre-push hook turns into rc 141.

Real repositories with real git config, for `test_doctor`'s reason: a mocked
`core.sshCommand` would prove only that the mock works. The trap these reproduce
cost eleven consecutive pushes across 2026-12-14/15 (lg-carry-product-3346),
each paying a 10-20 minute hook before dying with the ref unmoved.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import DoctorStatus, Workspace
from loregarden.services.doctor import (
    SSH_KEEPALIVE_COMMAND,
    SSH_KEEPALIVE_INTERVAL,
    check_git_ssh_keepalive,
)
from sqlmodel import Session
from tests.worktree_helpers import git, make_repo


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as made:
        yield made


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    made = make_repo(tmp_path)
    git(made, "remote", "add", "origin", "git@github.com:laazer/loregarden.git")
    return made


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo) -> Workspace:
    made = Workspace(name="keepalive", slug="keepalive", repo_path=str(repo))
    session.add(made)
    session.commit()
    session.refresh(made)
    return made


def test_an_ssh_remote_with_no_keepalive_fails_and_names_the_push_it_costs(
    session, workspace, repo
):
    finding = check_git_ssh_keepalive(session, workspace, repo)

    assert finding.status is DoctorStatus.FAIL
    assert "141" in finding.finding
    assert "core.sshCommand" in finding.remediation
    assert f"ServerAliveInterval={SSH_KEEPALIVE_INTERVAL}" in finding.remediation


def test_the_remediation_it_prints_is_one_a_shell_can_run_to_green(session, workspace, repo):
    """The remediation is the fix, not a description of one: run it and re-check."""
    assert check_git_ssh_keepalive(session, workspace, repo).status is DoctorStatus.FAIL

    git(repo, "config", "--local", "core.sshCommand", SSH_KEEPALIVE_COMMAND)

    assert check_git_ssh_keepalive(session, workspace, repo).status is DoctorStatus.PASS


def test_a_keepalive_more_frequent_than_ours_is_left_alone(session, workspace, repo):
    """Reads the interval, not the string: a checkout already surviving the hook
    some other way is not told to overwrite a working config with ours."""
    git(repo, "config", "--local", "core.sshCommand", "ssh -o ServerAliveInterval=15")

    finding = check_git_ssh_keepalive(session, workspace, repo)

    assert finding.status is DoctorStatus.PASS
    assert "15s" in finding.finding


def test_an_interval_too_long_to_beat_the_timeout_still_fails(session, workspace, repo):
    git(repo, "config", "--local", "core.sshCommand", "ssh -o ServerAliveInterval=900")

    assert check_git_ssh_keepalive(session, workspace, repo).status is DoctorStatus.FAIL


def test_an_ssh_command_with_no_interval_at_all_fails_and_quotes_what_is_set(
    session, workspace, repo
):
    git(repo, "config", "--local", "core.sshCommand", "ssh -o IdentitiesOnly=yes")

    finding = check_git_ssh_keepalive(session, workspace, repo)

    assert finding.status is DoctorStatus.FAIL
    assert "IdentitiesOnly=yes" in finding.finding


def test_an_https_remote_passes_because_nothing_idles_across_the_hook(session, workspace, repo):
    """HTTPS does ref discovery in one request and sends the pack in another."""
    git(repo, "remote", "set-url", "origin", "https://github.com/laazer/loregarden.git")

    finding = check_git_ssh_keepalive(session, workspace, repo)

    assert finding.status is DoctorStatus.PASS
    assert "https://github.com/laazer/loregarden.git" in finding.finding


def test_a_malformed_interval_reads_as_no_keepalive_and_is_quoted_back(session, workspace, repo):
    """ssh would reject it too; the FAIL quotes the command so it is fixable."""
    git(repo, "config", "--local", "core.sshCommand", "ssh -o ServerAliveInterval=soon")

    finding = check_git_ssh_keepalive(session, workspace, repo)

    assert finding.status is DoctorStatus.FAIL
    assert "ServerAliveInterval=soon" in finding.finding


def test_an_ssh_protocol_url_is_read_as_ssh(session, workspace, repo):
    git(repo, "remote", "set-url", "origin", "ssh://git@github.com/laazer/loregarden.git")

    assert check_git_ssh_keepalive(session, workspace, repo).status is DoctorStatus.FAIL


def test_a_checkout_with_no_origin_has_nothing_to_push_over(session, workspace, repo):
    git(repo, "remote", "remove", "origin")

    finding = check_git_ssh_keepalive(session, workspace, repo)

    assert finding.status is DoctorStatus.PASS
    assert "No origin remote" in finding.finding


def test_the_check_is_registered_so_doctor_actually_runs_it():
    from loregarden.models.domain import DoctorCheck
    from loregarden.services.doctor import CHECKS

    assert CHECKS[DoctorCheck.GIT_SSH_KEEPALIVE] is check_git_ssh_keepalive
