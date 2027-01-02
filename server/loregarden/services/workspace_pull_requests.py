"""A workspace's open pull requests, in the order a person should review them.

The dashboard's answer to "where do PRs stand, and in what order do I review
them?". One paginated GraphQL listing (`github_pr_listing`) returns every open
PR with its checks, review decision, mergeability and changed files. This
module then adds what GitHub cannot know: which tickets each PR carries, which
other open PRs touch the same files, and a review order.

**The order** is a tier (`PullRequestReviewTier`: ready to merge, to review,
needs work, conflicting, draft), then the fewest overlapping PRs, then the
smallest diff, then the oldest number. Overlap comes before size because
merging one PR changes every PR that shares files with it. Reviewing the
independent ones first means fewer of them go stale, and among PRs that
overlap, the smaller one lands first and the larger one rebases onto it.

Every read here returns what GitHub said or raises `GitHubReadError`, as
`ci_checks` does. "No open pull requests" and "gh could not be asked" must stay
distinguishable, because the second one is how this page first failed: `gh`
answered as the wrong account.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from itertools import combinations

from loregarden.models.domain import (
    CIRunResult,
    CIStatus,
    PrListingState,
    PullRequestReview,
    PullRequestReviewTier,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services import ci_commit_refusals
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.ci_checks import (
    GH_TIMEOUT_SECONDS,
    HEAD_CHECKS_FIELDS,
    GhHeadCommit,
    failing_checks,
    rollup,
)
from loregarden.services.github_pr_listing import (
    GhPage,
    PullRequestStates,
    list_pull_requests,
)
from loregarden.services.publish_ref import branch_for_pr_head
from loregarden.services.tickets.ticket_pull_request import (
    GhPullRequest,
    PullRequestStatus,
    pull_request_status,
)
from loregarden.services.workspace_paths import resolve_workspace_root
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

_LIST_FIELDS = (
    "number url title state isDraft baseRefName headRefName additions deletions "
    "changedFiles reviewDecision mergeable headRefOid mergeStateStatus body "
    "createdAt updatedAt author { login } files(first: 100) { nodes { path } } "
    + HEAD_CHECKS_FIELDS
)
_TIER_RANK = {tier: index for index, tier in enumerate(PullRequestReviewTier)}


class _GhFile(BaseModel):
    path: str


class _GhFiles(BaseModel):
    #: The first 100; `changedFiles` says how many there are.
    nodes: list[_GhFile]


class _GhAuthor(BaseModel):
    login: str


class _GhListedPullRequest(GhPullRequest):
    model_config = ConfigDict(populate_by_name=True)

    files: _GhFiles
    created_at: datetime = Field(alias="createdAt")
    updated_at: datetime = Field(alias="updatedAt")
    #: Null when the account was deleted.
    author: _GhAuthor | None
    commits: GhHeadCommit

    @field_validator("review_decision", mode="before")
    @classmethod
    def _no_decision(cls, value: str | None) -> str:
        # GraphQL says null where `gh pr list` said "": no review required.
        return "" if value is None else value

    @model_validator(mode="after")
    def _checks_from_head(self) -> _GhListedPullRequest:
        self.checks = self.commits.checks()
        return self


_LISTED_PAGES = TypeAdapter(list[GhPage[_GhListedPullRequest]])


class LinkedTicket(BaseModel):
    id: str
    external_id: str
    title: str
    state: TicketState


class PullRequestOverlap(BaseModel):
    number: int
    shared_files: int


class WorkspacePullRequest(BaseModel):
    pull_request: PullRequestStatus
    ci: CIStatus
    author: str
    created_at: datetime
    updated_at: datetime
    tier: PullRequestReviewTier
    #: 1-based position in the review order. Drafts are ranked last, in their own tier.
    review_rank: int
    #: True when GitHub returned fewer files than the PR changes, so overlap is a lower bound.
    files_truncated: bool
    tickets: list[LinkedTicket]
    overlaps: list[PullRequestOverlap]


class WorkspacePullRequests(BaseModel):
    workspace_slug: str
    #: Every open PR, in review order.
    pull_requests: list[WorkspacePullRequest]
    #: GitHub's own `hasNextPage` on the last page read: ``incomplete`` means
    #: there are open PRs this list does not hold. Never ``unavailable``; a
    #: listing that could not be read raises `GitHubReadError`.
    listing_state: PrListingState


def tier_for(status: PullRequestStatus, ci: CIStatus) -> PullRequestReviewTier:
    if status.is_draft:
        return PullRequestReviewTier.DRAFT
    if status.has_conflicts:
        return PullRequestReviewTier.CONFLICTING
    if status.review is PullRequestReview.CHANGES_REQUESTED:
        # A person asked for changes: that is a claim about the code, and it
        # stands whatever GitHub did with the checks.
        return PullRequestReviewTier.NEEDS_WORK
    if ci is CIStatus.NEVER_STARTED:
        # Before the APPROVED arm, or an approved PR whose checks nothing ran
        # reads `Ready to merge`. NEEDS_WORK would say "the author owes a fix",
        # which is the false claim this verdict exists to stop; TO_REVIEW claims
        # only "a person has not looked", which is true (D3).
        return PullRequestReviewTier.TO_REVIEW
    if ci is CIStatus.FAILING:
        return PullRequestReviewTier.NEEDS_WORK
    if status.review is PullRequestReview.APPROVED:
        return PullRequestReviewTier.READY_TO_MERGE
    return PullRequestReviewTier.TO_REVIEW


def _overlaps(listed: list[_GhListedPullRequest]) -> dict[int, list[PullRequestOverlap]]:
    files = {pr.number: {f.path for f in pr.files.nodes} for pr in listed}
    found: dict[int, list[PullRequestOverlap]] = {pr.number: [] for pr in listed}
    for a, b in combinations(files, 2):
        shared = len(files[a] & files[b])
        if shared:
            found[a].append(PullRequestOverlap(number=b, shared_files=shared))
            found[b].append(PullRequestOverlap(number=a, shared_files=shared))
    for overlaps in found.values():
        overlaps.sort(key=lambda o: (-o.shared_files, o.number))
    return found


class _TicketIndex:
    """Finds the tickets a PR carries: by its head branch, then by ids it names.

    Branch match is the strong signal, because a ticket's own branch is where
    the orchestrator pushes. PRs opened by hand or by an agent session sit on
    arbitrary branches (every open blobert PR does), so an external id named in
    the head branch, title or body counts as well. That is how an integration
    branch (`integration/<root id>`) and a PR whose body says "clears
    blob-core-absorption-150" find their tickets.
    """

    def __init__(self, tickets: list[Ticket]) -> None:
        self._by_branch: dict[str, list[Ticket]] = {}
        self._by_external: dict[str, Ticket] = {}
        for ticket in tickets:
            self._by_branch.setdefault(resolve_ticket_branch(ticket), []).append(ticket)
            if ticket.external_id:
                self._by_external[ticket.external_id] = ticket
        # Longest first, so `x-150` is not read as `x-15` followed by a zero.
        ids = sorted(self._by_external, key=len, reverse=True)
        self._mention = (
            re.compile(r"(?<![\w-])(" + "|".join(map(re.escape, ids)) + r")(?![\w-])")
            if ids
            else None
        )

    def linked(self, pr: _GhListedPullRequest) -> list[LinkedTicket]:
        found: dict[str, Ticket] = {
            t.id: t for t in self._by_branch.get(branch_for_pr_head(pr.head), [])
        }
        if self._mention is not None:
            for match in self._mention.finditer(f"{pr.head}\n{pr.title}\n{pr.body}"):
                ticket = self._by_external[match.group(1)]
                found.setdefault(ticket.id, ticket)
        return [
            LinkedTicket(id=t.id, external_id=t.external_id, title=t.title, state=t.state)
            for t in found.values()
        ]


def _ranked(rows: list[WorkspacePullRequest]) -> list[WorkspacePullRequest]:
    rows.sort(
        key=lambda row: (
            _TIER_RANK[row.tier],
            len(row.overlaps),
            row.pull_request.additions + row.pull_request.deletions,
            row.pull_request.number,
        )
    )
    for index, row in enumerate(rows, start=1):
        row.review_rank = index
    return rows


def _refused_head_shas(
    session: Session, workspace: Workspace, listed: list[_GhListedPullRequest]
) -> set[str]:
    """The listed head commits the CI poller recorded as refused by GitHub.

    The Checks column has to answer "did my code fail, or did GitHub never run
    it?", and only GitHub can say — but it has already been asked. The poller
    reads a failing commit's annotations once and writes the verdict to
    `ci_run_results` (for a PR a ticket publishes) and to `ci_refused_commits`
    (for every open PR, ticket or none), so this request reads those rows
    instead of asking again:
    rendering a workspace of refused PRs costs no `gh` call beyond the listing
    the page already makes (criterion 11). Asking here cost two reads per failing
    check on *every* dashboard request, with no cache and nobody waiting on a
    fresher answer than the last poll's.

    A commit the poller has not judged yet is simply absent, and the column
    reads what the checks roll up to, as it does today.
    """
    shas = {pr.head_sha for pr in listed if failing_checks(pr.commits.checks())}
    if not shas:
        return set()
    rows = session.exec(
        select(CIRunResult).where(
            CIRunResult.workspace_id == workspace.id,
            CIRunResult.status == CIStatus.NEVER_STARTED,
            col(CIRunResult.head_sha).in_(shas),
        )
    ).all()
    # Two rows say this, and neither can contradict the other: one judgment
    # writes both (`CIService._judge_refusal`). `ci_run_results` is the ticket's
    # verdict and carries the commits recorded before `ci_refused_commits`
    # existed; `ci_refused_commits` is the commit's, and is the only one of the
    # two a PR no ticket publishes ever gets.
    return {row.head_sha for row in rows} | ci_commit_refusals.refused_head_shas(
        session, workspace, sorted(shas)
    )


def workspace_pull_requests(session: Session, workspace: Workspace) -> WorkspacePullRequests:
    """Every open PR in ``workspace``'s repository, in review order."""
    listing = list_pull_requests(
        resolve_workspace_root(workspace),
        _LIST_FIELDS,
        _LISTED_PAGES,
        states=PullRequestStates.OPEN,
        timeout_seconds=GH_TIMEOUT_SECONDS,
    )
    listed = listing.pull_requests
    index = _TicketIndex(
        list(session.exec(select(Ticket).where(Ticket.workspace_id == workspace.id)).all())
    )
    overlaps = _overlaps(listed)
    refused_heads = _refused_head_shas(session, workspace, listed)
    rows: list[WorkspacePullRequest] = []
    for pr in listed:
        status = pull_request_status(pr)
        # The body is on the PR page; carrying 100 of them would dwarf the rest.
        status.body = ""
        ci = rollup(pr.checks)
        if ci is CIStatus.FAILING and pr.head_sha in refused_heads:
            # The poller judged this commit: GitHub never ran it. Red here would
            # be the false claim about the code the ticket exists to stop.
            ci = CIStatus.NEVER_STARTED
        rows.append(
            WorkspacePullRequest(
                pull_request=status,
                ci=ci,
                author=pr.author.login if pr.author else "",
                created_at=pr.created_at,
                updated_at=pr.updated_at,
                tier=tier_for(status, ci),
                review_rank=0,
                files_truncated=pr.changed_files > len(pr.files.nodes),
                tickets=index.linked(pr),
                overlaps=overlaps[pr.number],
            )
        )
    return WorkspacePullRequests(
        workspace_slug=workspace.slug,
        pull_requests=_ranked(rows),
        listing_state=listing.state,
    )
