"""A milestone whose integration branch and `main` conflict, for merge-turn tests.

Lifted out of `test_integration_merge_budget.py` when a second module needed the
same shape: lg-milestone-that-1428 asks what a merge turn's invocation carries
and what its run row records, which is the same tree with a different question.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from loregarden.services.integration_merge_budget import (
    INTEGRATION_MERGE_STAGE,
    merge_turn_refusal,
)
from loregarden.services.target_branch import resolve_target_branch
from sqlmodel import Session, select
from tests.worktree_helpers import commit_on, git, make_repo

#: The integration branch `build_merge_tree` leaves conflicted.
BRANCH = "integration/ms-budget"


class Tree:
    def __init__(
        self,
        session: Session,
        workspace: Workspace,
        repo: Path,
        root: Ticket,
        child: Ticket,
        branch: str = BRANCH,
    ):
        self.session, self.workspace, self.repo, self.root, self.child = (
            session,
            workspace,
            repo,
            root,
            child,
        )
        self.branch = branch

    @property
    def tip(self) -> str:
        return git(self.repo, "rev-parse", self.branch).stdout.strip()

    def resolve(self) -> str:
        return resolve_target_branch(self.session, self.child, self.workspace, repo_root=self.repo)

    def runs(self) -> list[AgentRun]:
        self.session.expire_all()
        return list(
            self.session.exec(
                select(AgentRun)
                .where(
                    AgentRun.ticket_id == self.root.id,
                    AgentRun.stage_key == INTEGRATION_MERGE_STAGE,
                )
                .order_by(AgentRun.started_at)
            ).all()
        )

    def run(self) -> AgentRun:
        """The one merge run this tree produced."""
        [only] = self.runs()
        return only

    def cards(self) -> list[Approval]:
        return list(
            self.session.exec(
                select(Approval).where(
                    Approval.ticket_id == self.root.id,
                    Approval.kind == ApprovalKind.HUMAN_ACTION,
                    Approval.status == ApprovalStatus.PENDING,
                )
            ).all()
        )

    def card(self) -> Approval:
        [card] = self.cards()
        return card

    def refusal(self) -> str:
        return merge_turn_refusal(self.session, self.workspace, self.root, branch_sha=self.tip)

    def age_run(self, run: AgentRun, by: timedelta) -> None:
        """Move a run's finish back in time, as if the backoff had elapsed."""
        run.finished_at = (run.finished_at or datetime.now(timezone.utc)) - by
        self.session.add(run)
        self.session.commit()


def build_merge_tree(engine, tmp_path: Path) -> Iterator[Tree]:
    """Milestone `ms-budget` whose integration branch and `main` both rewrote one line."""
    repo = make_repo(tmp_path)
    with Session(engine) as session:
        workspace = Workspace(slug="budget", name="budget", repo_path=str(repo))
        session.add(workspace)
        session.commit()
        session.refresh(workspace)
        tickets: dict[str, Ticket] = {}
        for external_id, kind, parent in (
            ("ms-budget", WorkItemType.MILESTONE, None),
            ("tk-budget", WorkItemType.TASK, "ms-budget"),
        ):
            ticket = Ticket(
                external_id=external_id,
                workspace_id=workspace.id,
                title=external_id,
                state=TicketState.IN_PROGRESS,
                work_item_type=kind,
                parent_ticket_id=tickets[parent].id if parent else None,
            )
            session.add(ticket)
            session.commit()
            session.refresh(ticket)
            tickets[external_id] = ticket
        built = Tree(session, workspace, repo, tickets["ms-budget"], tickets["tk-budget"])
        assert built.resolve() == BRANCH
        commit_on(repo, BRANCH, "shared.txt", "branch side\n")
        commit_on(repo, "main", "shared.txt", "main side\n")
        yield built
