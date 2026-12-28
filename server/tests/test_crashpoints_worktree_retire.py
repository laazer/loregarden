"""Crash a landed ticket's worktree retirement at every write, then recover.

The flow: a ticket ran in its own worktree (cut by `resolve_execution_root`, as
a run's tree is), committed its work there, landed it on main with the landing
recorded, and was resolved done. `release_ticket_worktree` then retires the
checkout: it proves the premises (clean tree, work reachable, a receipt), runs
`git worktree remove`, and settles the row. The repository and the database
file are real.

Recovery is the boot sequence, whose `reconcile_worktrees` is the sweep for
exactly this: a row the last process left active, for a ticket that finished.

Properties after crash + recovery:

- **retired:** the checkout is gone from disk and from `git worktree list`,
  and its row is no longer active;
- **no orphan either way:** no active row without its directory, and no
  registered linked worktree without an active row;
- **nothing lost:** the ticket's work commit is reachable from main;
- **no DEFECT invariant** reports a re-entry;
- **idempotent:** a second recovery changes no ref, row or directory.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from loregarden.models.domain import (
    AgentRun,
    GateOutcome,
    RunStatus,
    RunUsageStatus,
    Ticket,
    TicketState,
    Worktree,
    WorktreeState,
    utcnow,
)
from loregarden.services.land_verification import VerifyOutcome
from loregarden.services.landing_state import record_land_verification
from loregarden.services.tickets.ticket_worktree import resolve_execution_root
from loregarden.services.worktree_lifecycle import ReleaseAnswer, release_ticket_worktree
from sqlmodel import Session, select
from tests import crashpoints
from tests.crashpoints import Tracer
from tests.worktree_helpers import grant_receipt, make_repo

#: The writes a clean run makes, in order: the crash points. Pasted from the flow's
#: own output: `test_the_clean_flow_makes_the_pinned_writes` prints the new list
#: when a change adds, drops or reorders one.
WRITE_POINTS: tuple[str, ...] = (
    "fs replace#1",
    "git worktree prune#1",
    "fs rmtree#1",
    "commit@worktree_service._mark_cleaned#1",
    "commit@worktree_lifecycle._record_refusal#1",
)

#: Crash points that hit an open defect: name -> the xfail reason with its ticket.
#: Empty: the two crash points after the park (lg-workflow-integrity-3254/3255)
#: are finished by `interrupted_releases.finish_interrupted_releases` at boot.
KNOWN_DEFECTS: dict[str, str] = {}


def git(cwd: Path, *args: str) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    assert done.returncode == 0, f"git {' '.join(args)} in {cwd}: {done.stderr.strip()}"
    return done.stdout.strip()


class RetireWorld:
    """A done, landed ticket whose worktree is still checked out: a `crashpoints.Scenario`."""

    def __init__(self, engine, root: Path, name: str) -> None:
        self.engine = engine
        self.repo = make_repo(root, name)
        #: Where `release_directory` parks a checkout before deleting it
        #: (`WorktreeService.park_root`).
        self.parking = self.repo.parent / ".worktrees-releasing"
        with Session(engine) as session:
            workspace = crashpoints.add_workspace(session, f"retire-{name}", self.repo)
            ticket = Ticket(
                external_id=f"lg-retire-{name}",
                workspace_id=workspace.id,
                title="Retire my tree",
                branch=f"loregarden/lg-retire-{name}",
            )
            session.add(ticket)
            session.commit()
            run = AgentRun(
                run_code=f"run-{name}",
                ticket_id=ticket.id,
                workspace_id=workspace.id,
                agent_id="backend_implementer",
                status=RunStatus.RUNNING,
            )
            session.add(run)
            session.commit()
            self.tree = resolve_execution_root(session, run, ticket, workspace)
            assert self.tree != self.repo, "fixture: the ticket must have its own worktree"
            (self.tree / "work.txt").write_text("the ticket's work\n")
            git(self.tree, "add", "-A")
            git(self.tree, "commit", "-q", "-m", "work")
            self.work = git(self.tree, "rev-parse", "HEAD")
            run.status = RunStatus.SUCCEEDED
            run.usage_status = RunUsageStatus.MEASURED
            run.finished_at = utcnow()
            session.add(run)
            landed = grant_receipt(session, ticket, self.repo)
            # The verified landing `land_ticket` would have filed beside the record.
            record_land_verification(
                session,
                ticket,
                branch=ticket.branch,
                target="main",
                candidate_sha=landed,
                outcome=VerifyOutcome(ok=True, outcome=GateOutcome.PASSED, output="42 passed"),
                inputs={},
            )
            ticket.state = TicketState.DONE
            ticket.resolved_at = utcnow()
            session.add(ticket)
            session.commit()
            self.workspace_id, self.ticket_id = workspace.id, ticket.id

    def rows(self, session: Session) -> list[Worktree]:
        return list(
            session.exec(select(Worktree).where(Worktree.workspace_id == self.workspace_id)).all()
        )

    # -- crashpoints.Scenario ------------------------------------------------

    def run(self, crash_at: int | None) -> crashpoints.CrashRun:
        session = Session(self.engine)

        def flow(tracer: Tracer) -> None:
            # lg-carry-product-3031: the answer is a typed result with no truth
            # value, so the flow names the member it expects.
            released = release_ticket_worktree(session, session.get(Ticket, self.ticket_id))
            assert released.answer is ReleaseAnswer.REMOVED, released

        return crashpoints.run_crashing(flow, session, crash_at)

    def recover(self) -> None:
        crashpoints.boot_recovery(self.engine)

    def check(self, where: object) -> None:
        linked = crashpoints.linked_worktrees(self.repo)
        with Session(self.engine) as session:
            rows = self.rows(session)
            active = [row for row in rows if row.state == WorktreeState.ACTIVE]
            assert not active, (
                f"{where}: rows still active after the ticket finished: "
                + ", ".join(f"{row.worktree_path} ({row.state})" for row in active)
            )
            assert crashpoints.defect_violations(session) == [], where
        assert not self.tree.exists(), f"{where}: the finished ticket's checkout is still on disk"
        assert linked == [], f"{where}: git still lists {linked}"
        parked = sorted(p.name for p in self.parking.glob("*")) if self.parking.exists() else []
        assert parked == [], f"{where}: parked checkouts no row names are left in {self.parking}"
        assert _is_ancestor(self.repo, self.work, "refs/heads/main"), f"{where}: work lost"

    def snapshot(self) -> object:
        with Session(self.engine) as session:
            rows = sorted((row.id, str(row.state), row.worktree_path) for row in self.rows(session))
        return (rows, self.tree.exists(), crashpoints.refs(self.repo))


def _is_ancestor(repo: Path, ancestor: str, descendant: str) -> bool:
    found = subprocess.run(["git", "merge-base", "--is-ancestor", ancestor, descendant], cwd=repo)
    return found.returncode == 0


@pytest.fixture(name="world")
def world_fixture(tmp_path, isolated_db, monkeypatch) -> RetireWorld:
    crashpoints.arm_land_verification(monkeypatch, tmp_path, ["retire-one"], "true")
    return RetireWorld(isolated_db, tmp_path, "one")


def test_the_clean_flow_makes_the_pinned_writes(world):
    crashpoints.assert_clean_run(world, WRITE_POINTS, "worktree retirement")


@pytest.mark.parametrize("point", WRITE_POINTS)
def test_a_crash_before_any_write_still_retires_the_tree_and_keeps_the_work(world, point, request):
    crashpoints.assert_crash_recovers(world, WRITE_POINTS, point, request, KNOWN_DEFECTS)
