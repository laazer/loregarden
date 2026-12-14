"""A candidate tree proves its fix coverage before it lands, and is verified before it publishes.

Both run the real "PR fix coverage" script, copied into a throwaway repository
from this checkout, so what is proved is what CI would say about the same tree.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from unittest import mock

import pytest
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    GateOutcome,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.services.git import git_automation
from loregarden.services.git.git_merge_noco import merge_tips
from loregarden.services.land_verification import land_verifier
from loregarden.services.publish_ref import publish_ref_for
from loregarden.services.publish_tree import publish_tree
from loregarden.services.target_branch import read_branch_tips, resolve_target_branch
from sqlmodel import Session, col, select
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.test_tree_ux_section import FakeGitHub
from tests.worktree_helpers import commit_on, git, make_repo, make_tree_ticket

PASSING_SUITE = "python3 -c 'print(\"1 passed\")'"
FAILING_SUITE = "python3 -c 'import sys; print(\"ImportError: no module\"); sys.exit(1)'"
REGISTERED = "every_widget_is_settled"
ANSWERS = {
    "existing": "0 rows: `select count(*) from widgets where settled = 0` on live",
    "prevention": "server/tests/test_widget_guard.py::test_every_widget_writer_settles",
    "learning": "A widget written outside settle reads as handled when nothing handled it",
}
_SCRIPTS = (".github/scripts/pr_fix_coverage_check.py", ".github/scripts/fix_coverage_refs.py")


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    """A repository whose main holds the check, one registered invariant and one test."""
    repo = make_repo(tmp_path)
    for script in _SCRIPTS:
        (repo / script).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(OWN_CHECKOUT_ROOT / script, repo / script)
    registry = repo / "server" / "loregarden" / "services" / "invariant_registry.py"
    registry.parent.mkdir(parents=True)
    registry.write_text(f'WIDGETS = Invariant(name="{REGISTERED}")\n')
    guard = repo / "server" / "tests" / "test_widget_guard.py"
    guard.parent.mkdir(parents=True)
    guard.write_text("def test_every_widget_writer_settles():\n    pass\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "check, registry, guard")
    return repo


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="fix-proof", name="fix-proof", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _ticket(session, workspace, repo, external_id, kind, *, reentry: str | None):
    ms = Ticket(
        external_id=f"{external_id}-ms",
        workspace_id=workspace.id,
        title="Milestone",
        work_item_type=WorkItemType.MILESTONE,
    )
    session.add(ms)
    session.commit()
    ticket = Ticket(
        external_id=external_id,
        workspace_id=workspace.id,
        title=f"Ticket {external_id}",
        branch=f"loregarden/{external_id}",
        parent_ticket_id=ms.id,
        state=TicketState.IN_PROGRESS,
        work_item_type=kind,
        git_automation_json=json.dumps({"land_verify_commands": [PASSING_SUITE]}),
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    if reentry is not None:
        execute_tool(
            session,
            "loregarden_record_fix_coverage",
            {"ticket_id": external_id, "reentry": reentry, **ANSWERS},
        )
    target = resolve_target_branch(session, ticket, workspace, repo_root=Path(repo))
    git(repo, "branch", ticket.branch, target)
    commit_on(Path(repo), ticket.branch, f"{external_id}.txt", "work\n")
    return ticket, _candidate(repo, target, ticket.branch)


def _candidate(repo, target, branch) -> str:
    """The merge commit a landing would verify, left unreferenced."""
    before = git(repo, "rev-parse", target).stdout.strip()

    def bare(name, new, old):
        git(repo, "update-ref", f"refs/heads/{name}", new, old)
        return ""

    outcome = merge_tips(
        Path(repo),
        read_branch_tips(Path(repo), target, branch),
        target=target,
        source=branch,
        subject="candidate",
        move=bare,
    )
    assert outcome.ok, outcome.detail
    git(repo, "update-ref", f"refs/heads/{target}", before, outcome.sha)
    return outcome.sha


def test_a_bug_naming_an_unregistered_invariant_is_refused_for_its_repair_turn(
    session, workspace, repo
):
    ticket, candidate = _ticket(
        session,
        workspace,
        repo,
        "lg-proof-1",
        WorkItemType.BUG,
        reentry="`stale_widgets` catches a widget written outside settle",
    )

    verdict = land_verifier(session, ticket, workspace)(candidate)

    assert not verdict.ok
    assert verdict.outcome is GateOutcome.FAILED
    assert verdict.agent_fixable, "the record or the registry is the ticket's to fix"
    assert "`stale_widgets`, which is not registered" in verdict.output
    assert "pr_fix_coverage_check.py" in verdict.command


def test_a_bug_naming_its_registered_invariant_lands(session, workspace, repo):
    ticket, candidate = _ticket(
        session,
        workspace,
        repo,
        "lg-proof-2",
        WorkItemType.BUG,
        reentry=f"`{REGISTERED}` catches a widget written outside settle",
    )

    verdict = land_verifier(session, ticket, workspace)(candidate)

    assert verdict.ok, verdict.output
    assert "PR fix coverage: ok" in verdict.output


def test_a_ticket_that_is_not_a_bug_proves_no_coverage(session, workspace, repo):
    ticket, candidate = _ticket(
        session, workspace, repo, "lg-proof-3", WorkItemType.FEATURE, reentry=None
    )

    verdict = land_verifier(session, ticket, workspace)(candidate)

    assert verdict.ok, verdict.output
    assert "PR fix coverage" not in verdict.output


def _published_tree(session, tmp_path, repo, workspace, *, suite: str) -> tuple[Ticket, FakeGitHub]:
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "-q", "--bare", str(remote))
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "push", "-q", "-u", "origin", "main")
    root = make_tree_ticket(
        session,
        workspace,
        "lg-proof-root",
        kind=WorkItemType.FEATURE,
        git_automation_json=json.dumps(
            {"commit": True, "push": True, "open_pr": True, "land_verify_commands": [suite]}
        ),
    )
    git(repo, "branch", root.branch, "main")
    commit_on(Path(repo), root.branch, "feature.txt", "work\n")
    fake = FakeGitHub()
    return root, fake


def test_a_cut_that_fails_verification_is_not_pushed(session, workspace, repo, tmp_path):
    root, fake = _published_tree(session, tmp_path, repo, workspace, suite=FAILING_SUITE)

    with mock.patch.object(git_automation, "_gh", side_effect=fake):
        outcome = publish_tree(session, root, workspace)

    assert not outcome.ok
    assert "fails verification" in outcome.detail
    assert fake.body is None, "no PR was opened for a red cut"
    pushed = git(repo, "ls-remote", "origin", f"refs/heads/{publish_ref_for(root.branch)}").stdout
    assert pushed == "", "nothing was pushed"
    session.refresh(root)
    assert not root.landed_sha, "a refused publish records no published tip"


def test_a_cut_that_passes_verification_is_published(session, workspace, repo, tmp_path):
    root, fake = _published_tree(session, tmp_path, repo, workspace, suite=PASSING_SUITE)

    with mock.patch.object(git_automation, "_gh", side_effect=fake):
        outcome = publish_tree(session, root, workspace)

    assert outcome.ok, outcome.detail
    assert fake.body


def _receipts(session, ticket) -> list[dict]:
    """Every land-verification receipt filed for ``ticket``, oldest first."""
    rows = session.exec(
        select(Artifact)
        .where(
            col(Artifact.ticket_id) == ticket.id,
            col(Artifact.kind) == ArtifactKind.LAND_VERIFICATION,
        )
        .order_by(col(Artifact.created_at))
    ).all()
    return [json.loads(row.content_json) for row in rows]


def test_a_refused_cut_files_a_receipt_carrying_the_suites_output(
    session, workspace, repo, tmp_path
):
    """Five publishes of integration/lg-carry-product-817 were refused with
    "the tests failed" and nothing anywhere named a test: the cut's verdict was
    read for its one-line detail and dropped (lg-carry-product-3328)."""
    root, fake = _published_tree(session, tmp_path, repo, workspace, suite=FAILING_SUITE)

    with mock.patch.object(git_automation, "_gh", side_effect=fake):
        outcome = publish_tree(session, root, workspace)

    assert not outcome.ok
    filed = _receipts(session, root)
    assert len(filed) == 1, f"a cut's verdict files exactly one receipt: {filed}"
    assert filed[0]["status"] == "failed"
    assert "ImportError: no module" in filed[0]["output"], (
        "the receipt carries the suite's full output, which is the only place it survives"
    )
    assert filed[0]["exit_code"] == 1
    assert filed[0]["candidate_sha"], "the receipt names the cut it is about"


def test_a_published_cut_files_a_passing_receipt(session, workspace, repo, tmp_path):
    """On every verdict, not only refusals: a guard that writes only on failure
    cannot be told apart from one that never ran."""
    root, fake = _published_tree(session, tmp_path, repo, workspace, suite=PASSING_SUITE)

    with mock.patch.object(git_automation, "_gh", side_effect=fake):
        outcome = publish_tree(session, root, workspace)

    assert outcome.ok, outcome.detail
    filed = _receipts(session, root)
    assert [row["status"] for row in filed] == ["passed"], filed
    assert "1 passed" in filed[0]["output"]
