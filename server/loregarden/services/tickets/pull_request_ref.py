"""How a ticket names a pull request it waits for, in any GitHub repository.

Two shapes, because a wait often starts before the PR exists:

- ``owner/repo#91``: that pull request.
- ``owner/repo@branch``: whichever pull request is opened from that branch.

A pasted GitHub URL of either is read into the same shape. A bare ``#91`` is
refused: it names no repository, and the one it would be read against is the
waiting ticket's own, which is rarely the one meant.

The parts are matched strictly because they become `gh` arguments: no part may
start with ``-`` or hold a space.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_OWNER = r"(?P<owner>[A-Za-z0-9][A-Za-z0-9-]*)"
_REPO = r"(?P<repo>[A-Za-z0-9_.][A-Za-z0-9_.-]*)"
_BRANCH = r"(?P<branch>[A-Za-z0-9_][A-Za-z0-9_./+#-]*)"
_NUMBER = r"(?P<number>[1-9][0-9]*)"
_HOST = r"(?:https?://)?(?:www\.)?github\.com/"

_SHAPES = tuple(
    re.compile(pattern)
    for pattern in (
        rf"{_HOST}{_OWNER}/{_REPO}/pull/{_NUMBER}(?:[/?#].*)?",
        rf"{_HOST}{_OWNER}/{_REPO}/tree/{_BRANCH}",
        rf"{_OWNER}/{_REPO}#{_NUMBER}",
        rf"{_OWNER}/{_REPO}@{_BRANCH}",
    )
)


class PullRequestRefError(ValueError):
    """Text that names no pull request or branch loregarden can look up."""


@dataclass(frozen=True)
class PullRequestRef:
    """One pull request, by number, or by the branch it is or will be opened from."""

    owner: str
    repo: str
    number: int | None = None
    branch: str = ""

    @property
    def repository(self) -> str:
        return f"{self.owner}/{self.repo}"

    def __str__(self) -> str:
        if self.number is not None:
            return f"{self.repository}#{self.number}"
        return f"{self.repository}@{self.branch}"

    def names_same(self, other: PullRequestRef) -> bool:
        """GitHub ignores case in an owner and a repository, never in a branch."""
        return (
            self.repository.casefold() == other.repository.casefold()
            and self.number == other.number
            and self.branch == other.branch
        )


def names_pull_request(text: str) -> bool:
    """Whether ``text`` is meant as a pull request rather than a ticket id.

    No ticket id holds a slash, and every way to name a PR here does, so a
    malformed one is still told apart and refused as a PR.
    """
    return "/" in text


def parse_pull_request_ref(text: str) -> PullRequestRef:
    """The pull request ``text`` names, or `PullRequestRefError` saying what would."""
    wanted = text.strip()
    for shape in _SHAPES:
        match = shape.fullmatch(wanted)
        if match is None:
            continue
        parts = match.groupdict()
        number = parts.get("number")
        return PullRequestRef(
            owner=parts["owner"],
            repo=parts["repo"],
            number=int(number) if number else None,
            branch=parts.get("branch") or "",
        )
    raise PullRequestRefError(
        f"{text!r} names no pull request: give its GitHub URL, owner/repo#91, or "
        "owner/repo@branch when it is not open yet"
    )
