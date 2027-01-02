"""Crash a tree child's landing at every write, then recover.

The flow is a terminal stage's landing: a milestone's child finished with one
commit on its branch, in a workspace that verifies landings (a passing
`land_verify_commands` suite). `land_ticket` merges the branch into the
milestone's integration branch without a checkout (`merge_without_checkout`:
`merge-tree`, `commit-tree`, the suite against the candidate, a
compare-and-swap `update-ref`), creating that branch from main on the tree's
first landing; it stamps `landed_sha` and files the land-verification receipt;
then the ticket is resolved done. The repository and the database file are real.

Recovery is the boot sequence, then the terminal stage again if the ticket is
not done: a crash during it leaves the stage to be run again when the
orchestration resumes, and that run lands through `land_ticket`. The re-call
stands in for the resumed stage; the resume itself needs an agent run, which
this flow does not drive.

Properties after crash + recovery:

- **nothing lost:** the branch tip is reachable from the integration branch;
- **merged once:** the integration branch holds exactly one merge, at its tip,
  whose first parent is main;
- **recorded truly:** `landed_sha` is the integration branch's tip and
  `landed_branch` names it;
- **verified:** the landing has a passing land-verification receipt
  (`land_verification_ran`'s statement, asserted directly as well);
- **no DEFECT invariant** reports a re-entry;
- **idempotent:** a second recovery changes no ref, record or receipt.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path

import pytest
from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
    utcnow,
)
from loregarden.services.capacity import capacity_progress
from loregarden.services.land_ticket import land_ticket
from loregarden.services.landing_state import RECEIPT_PASSED
from loregarden.services.target_branch import target_branch_name
from sqlmodel import Session, select
from tests import crashpoints
from tests.crashpoints import Tracer
from tests.worktree_helpers import commit_on, make_repo

#: The writes a clean run makes, in order: the crash points. Pasted from the flow's
#: own output: `test_the_clean_flow_makes_the_pinned_writes` prints the new list
#: when a change adds, drops or reorders one.
WRITE_POINTS: tuple[str, ...] = (
    # The landing claim, taken at the top of `land_ticket` and dropped when it
    # returns (lg-carry-product-3534). First and last-but-one by construction:
    # everything the landing costs happens inside it.
    "commit@process_claims.insert_claim#1",
    "git update-ref#1",
    "commit@integration_branch_moves.move_integration_branch#1",
    "git worktree add#1",
    "commit@docker_ledger.load_pool#1",
    "commit@docker_leases.refresh_ceiling#1",
    "commit@docker_ledger.load_pool#2",
    "commit@docker_leases.take_position#1",
    "commit@docker_leases.reserve#1",
    "commit@docker_leases._book_capacity_for#1",
    "commit@docker_leases._claim_promotion#1",
    "commit@capacity_heartbeat._promise#1",
    "fs replace#1",
    "fs replace#2",
    "commit@capacity_progress.record_progress#1",
    "commit@docker_leases.release_lease#1",
    "git worktree remove#1",
    "fs rmtree#1",
    "commit@landing_state.record_land_verification#1",
    "git update-ref#2",
    "commit@integration_branch_moves.move_integration_branch#2",
    "commit@landing_state.land#1",
    "commit@process_claims.drop_claim#1",
    "commit@test_crashpoints_land_ticket.finish#1",
)

#: Crash points that hit an open defect: name -> the xfail reason with its ticket.
#: Empty: lg-workflow-integrity-3252 and -3253 were the last.
KNOWN_DEFECTS: dict[str, str] = {}

PASSING_SUITE = "python3 -c 'print(\"42 passed\")'"

#: Every test here drives a real `land_ticket` end to end — `git init`, a merge-tree
#: and commit-tree, a `git worktree add` for the verification checkout, a subprocess
#: suite, a compare-and-swap `update-ref` and a `git worktree remove` — against a real
#: repository and a real database file, then boots recovery and does it again. That is
#: the whole point of the module (see its docstring): a faked git or an in-memory
#: database proves nothing about a crash between two refs moving. Measured 2.2-4.5s per
#: case on this machine, and the cost is the subprocesses, not the assertions, so there
#: is no module-scoped fixture to hoist: each case must crash its own landing at its own
#: write point and leave a tree nobody else has touched.
pytestmark = pytest.mark.slow(
    reason=(
        "drives a real land_ticket through real git (init, worktree add/remove, "
        "ref compare-and-swap) and a real database file, then recovers and replays it; "
        "faking either is what the module exists to not do"
    )
)


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert done.returncode == 0, f"git {' '.join(args)} in {cwd}: {done.stderr.strip()}"
    return done.stdout.strip()


class LandWorld:
    """A repository, a milestone and its finished child: a `crashpoints.Scenario`."""

    def __init__(self, engine, root: Path, name: str) -> None:
        self.engine = engine
        self.repo = make_repo(root, name)
        with Session(engine) as session:
            workspace = crashpoints.add_workspace(session, f"land-{name}", self.repo)
            milestone = Ticket(
                external_id=f"lg-ms-{name}",
                workspace_id=workspace.id,
                title="Milestone",
                work_item_type=WorkItemType.MILESTONE,
            )
            session.add(milestone)
            session.commit()
            child = Ticket(
                external_id=f"lg-child-{name}",
                workspace_id=workspace.id,
                title="Child",
                branch=f"loregarden/lg-child-{name}",
                parent_ticket_id=milestone.id,
                state=TicketState.IN_PROGRESS,
            )
            session.add(child)
            session.commit()
            self.workspace_id, self.ticket_id = workspace.id, child.id
            self.branch = child.branch
            self.target = target_branch_name(session, child, workspace)
        self.main = git(self.repo, "rev-parse", "refs/heads/main")
        git(self.repo, "branch", self.branch, "main")
        self.tip = commit_on(self.repo, self.branch, "work.txt", "the child's work\n")

    def finish(self, session: Session) -> None:
        """The terminal stage: land, then resolve the ticket done."""
        ticket = session.get(Ticket, self.ticket_id)
        result = land_ticket(session, ticket, session.get(Workspace, self.workspace_id))
        assert result.ok, result.detail
        ticket = session.get(Ticket, self.ticket_id)
        ticket.state = TicketState.DONE
        ticket.resolved_at = utcnow()
        session.add(ticket)
        session.commit()

    def receipts(self, session: Session) -> list[Artifact]:
        return list(
            session.exec(
                select(Artifact)
                .where(Artifact.ticket_id == self.ticket_id)
                .where(Artifact.kind == ArtifactKind.LAND_VERIFICATION)
            ).all()
        )

    # -- crashpoints.Scenario ------------------------------------------------

    def run(self, crash_at: int | None) -> crashpoints.CrashRun:
        session = Session(self.engine)

        def flow(tracer: Tracer) -> None:
            self.finish(session)

        return crashpoints.run_crashing(flow, session, crash_at)

    def recover(self) -> None:
        crashpoints.boot_recovery(self.engine)
        with Session(self.engine) as session:
            if session.get(Ticket, self.ticket_id).state is not TicketState.DONE:
                self.finish(session)
        crashpoints.reaper_pass_after_expiry(self.engine)

    def check(self, where: object) -> None:
        tip = git(self.repo, "rev-parse", f"refs/heads/{self.target}")
        assert _is_ancestor(self.repo, self.tip, tip), f"{where}: the branch's work was lost"
        merges = git(self.repo, "rev-list", "--merges", f"{self.main}..{tip}").split()
        assert merges == [tip], f"{where}: {self.target} holds merges {merges}, not one at its tip"
        assert git(self.repo, "rev-parse", f"{tip}^1") == self.main, where
        with Session(self.engine) as session:
            ticket = session.get(Ticket, self.ticket_id)
            assert (ticket.landed_sha, ticket.landed_branch) == (tip, self.target), (
                f"{where}: recorded {ticket.landed_sha} on {ticket.landed_branch}, "
                f"but {self.target} is at {tip}"
            )
            statuses = [json.loads(r.content_json)["status"] for r in self.receipts(session)]
            assert RECEIPT_PASSED in statuses, (
                f"{where}: the landing's receipts read {statuses}: the suite passed, and no "
                "receipt says so"
            )
            assert crashpoints.live_leases(session) == [], (
                f"{where}: the verification's capacity lease outlived its process"
            )
            assert crashpoints.defect_violations(session) == [], where
        assert crashpoints.linked_worktrees(self.repo) == [], (
            f"{where}: the verification's checkout outlived its process"
        )

    def snapshot(self) -> object:
        with Session(self.engine) as session:
            ticket = session.get(Ticket, self.ticket_id)
            record = (ticket.landed_sha, ticket.landed_branch, ticket.state.value)
            receipts = sorted(r.id for r in self.receipts(session))
        return (record, receipts, crashpoints.refs(self.repo))


def _is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    found = subprocess.run(["git", "merge-base", "--is-ancestor", ancestor, descendant], cwd=repo)
    return found.returncode == 0


@pytest.fixture(name="world")
def world_fixture(tmp_path, isolated_db, monkeypatch) -> LandWorld:
    crashpoints.arm_land_verification(monkeypatch, tmp_path, ["land-one"], PASSING_SUITE)
    # The verification's scratch checkout goes under tempfile's directory; a crash
    # can leave it there, so keep it inside this test's own tree.
    scratch = tmp_path / "tmp"
    scratch.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(scratch))
    # The progress thread's wall-clock tick can copy the report before the
    # holder's exit sync does, leaving that sync nothing to write: whether the
    # pinned `record_progress#1` happens would then depend on how slow the suite ran.
    monkeypatch.setattr(capacity_progress.ProgressSync, "_run", lambda _self: None)
    return LandWorld(isolated_db, tmp_path, "one")


def test_the_clean_flow_makes_the_pinned_writes(world):
    crashpoints.assert_clean_run(world, WRITE_POINTS, "land_ticket")


@pytest.mark.parametrize("point", WRITE_POINTS)
def test_a_crash_before_any_write_still_lands_the_child_once_verified(world, point, request):
    crashpoints.assert_crash_recovers(world, WRITE_POINTS, point, request, KNOWN_DEFECTS)


# --- The two crash points that were open defects, named -------------------------


def _crash_then_recover(world: LandWorld, name: str) -> None:
    run = world.run(WRITE_POINTS.index(name) + 1)
    assert run.point is not None and run.point.name == name, (
        f"the crash meant for {name} fired at {run.point}"
    )
    world.recover()


def test_a_crash_mid_land_verification_leaves_no_scratch_checkout(world):
    """lg-workflow-integrity-3252: the killed verifier's checkout is reclaimed by recovery."""
    _crash_then_recover(world, "commit@docker_leases.reserve#1")

    leaked = [p for p in crashpoints.linked_worktrees(world.repo) if "loregarden-land-verify-" in p]
    assert leaked == [], f"recovery left the verifier's checkout registered: {leaked}"
    left = sorted(p.name for p in Path(tempfile.gettempdir()).glob("loregarden-land-verify-*"))
    assert left == [], f"recovery left the verifier's holder on disk: {left}"


def test_a_crash_after_the_integration_ref_moves_keeps_the_passing_receipt(world):
    """lg-workflow-integrity-3253: the verdict is durable before the ref moves."""
    _crash_then_recover(world, "commit@landing_state.land#1")

    with Session(world.engine) as session:
        statuses = [json.loads(r.content_json)["status"] for r in world.receipts(session)]
    assert statuses == [RECEIPT_PASSED], f"the suite passed, and the receipts read {statuses}"
