"""What GitHub says of the pull request a wait names.

A number is asked for directly. A branch is asked for every pull request opened
from it, because a branch name is reused: an integration branch is published
again and again, and its last merged PR is not the one a new wait is about. So
an open one wins, then the newest that finished after the wait began. One that
finished earlier is named in the detail and never ends the wait. A fork's
branch of the same name is not this one.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from loregarden.models.domain.enums import comparable_utc
from loregarden.models.domain.wait_tables import AwaitedPullRequestState
from loregarden.services.github_pr_listing import GitHubReadError, read_gh
from loregarden.services.tickets.pull_request_ref import PullRequestRef
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

READ_TIMEOUT_SECONDS = 20

#: Pull requests read back for one branch, newest first.
_BRANCH_LIMIT = 30
_FIELDS = "number,url,title,state,closedAt,isCrossRepository"

# GitHub's vocabulary, which we do not own.
_STATES = {
    "OPEN": AwaitedPullRequestState.OPEN,  # py-org: allow-string
    "MERGED": AwaitedPullRequestState.MERGED,  # py-org: allow-string
    "CLOSED": AwaitedPullRequestState.CLOSED,  # py-org: allow-string
}


class _GhAwaited(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    number: int
    url: str
    title: str
    state: str
    closed_at: datetime | None = Field(default=None, alias="closedAt")
    is_cross_repository: bool = Field(default=False, alias="isCrossRepository")


_LISTING: TypeAdapter[list[_GhAwaited]] = TypeAdapter(list[_GhAwaited])


@dataclass(frozen=True)
class AwaitedReading:
    """One answer about one awaited pull request."""

    state: AwaitedPullRequestState
    url: str = ""
    title: str = ""
    #: Why it is unreadable, or what a person should know about it.
    detail: str = ""


def _reading(pr: _GhAwaited) -> AwaitedReading:
    state = _STATES.get(pr.state)
    if state is None:
        return AwaitedReading(
            AwaitedPullRequestState.UNREADABLE,
            pr.url,
            pr.title,
            f"GitHub reported an unknown state {pr.state!r}",
        )
    return AwaitedReading(state, pr.url, pr.title)


def _pick(prs: list[_GhAwaited], ref: PullRequestRef, since: datetime) -> AwaitedReading:
    """The pull request of a branch that a wait begun at ``since`` is about."""
    own = sorted(
        (pr for pr in prs if not pr.is_cross_repository), key=lambda pr: pr.number, reverse=True
    )
    opened = next((pr for pr in own if _STATES.get(pr.state) is AwaitedPullRequestState.OPEN), None)
    if opened is not None:
        return _reading(opened)
    began = comparable_utc(since)
    finished = next(
        (pr for pr in own if pr.closed_at is not None and comparable_utc(pr.closed_at) >= began),
        None,
    )
    if finished is not None:
        return _reading(finished)
    detail = ""
    if own:
        detail = (
            f"{ref.repository}#{own[0].number} from this branch had already "
            f"{'merged' if own[0].state == 'MERGED' else 'closed'} before this wait began"  # py-org: allow-string
        )
    return AwaitedReading(AwaitedPullRequestState.NOT_OPENED, detail=detail)


def read_awaited(repo_root: Path, ref: PullRequestRef, *, since: datetime) -> AwaitedReading:
    """GitHub's answer about ``ref``; UNREADABLE, with the reason, when it gave none."""
    try:
        if ref.number is not None:
            return _reading(
                _GhAwaited.model_validate_json(
                    read_gh(
                        repo_root,
                        ["pr", "view", str(ref.number), "-R", ref.repository, "--json", _FIELDS],
                        READ_TIMEOUT_SECONDS,
                    )
                )
            )
        listed = read_gh(
            repo_root,
            [
                "pr",
                "list",
                "-R",
                ref.repository,
                f"--head={ref.branch}",
                "--state=all",
                f"--limit={_BRANCH_LIMIT}",
                "--json",
                _FIELDS,
            ],
            READ_TIMEOUT_SECONDS,
        )
        return _pick(_LISTING.validate_json(listed), ref, since)
    except GitHubReadError as exc:
        return AwaitedReading(AwaitedPullRequestState.UNREADABLE, detail=str(exc))
    except ValidationError as exc:
        return AwaitedReading(
            AwaitedPullRequestState.UNREADABLE,
            detail=f"unreadable gh answer: {exc.error_count()} error(s)",
        )
