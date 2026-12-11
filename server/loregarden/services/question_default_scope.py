"""What a question's default would change, checked before the default is offered.

On blob-sprite-studio-226 an agent asked at low confidence, so the question
blocked, and the default it offered was "land .loregarden/instances.yaml on
blobert's main checkout". That file calls two scripts that arrived in the same
unmerged commit, so taking the default would have pointed main at scripts it
lacks. Nothing had asked where the default writes: the operator saw a sentence.

So an agent says what its default changes (`DefaultChanges`: files, branch,
repo), and the server checks it against the ticket before anyone sees it:

- **On the ticket's own branch**, in its own workspace: a low-confidence
  default is taken as a recorded assumption instead of stopping the stage. The
  gate still waits for the operator's answer, as for any assumption below high
  confidence, and an override sends the work back.
- **Outside it** (another branch, another workspace, a path out of the repo):
  the question blocks whatever the agent said, and the prompt says the default
  writes outside the ticket's branch, so it is never applied unasked.
- **Not said**: nothing was checked, and low confidence blocks as before.

`repo` is a workspace slug. Anything else, a filesystem path included, is not
this ticket's workspace and counts as outside: a primary checkout's path names
whatever branch is checked out there, which is how "main" arrived unnoticed.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import PurePosixPath

from loregarden.models.domain import DefaultScope, Ticket
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session


class DefaultChanges(BaseModel):
    """What taking the default writes, as the asking agent states it."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    files: list[str] = []
    """Files the default writes, relative to the repository root."""
    branch: str = ""
    """The branch it writes to; empty for this ticket's own branch."""
    repo: str = ""
    """The workspace slug whose repository it writes to; empty for this ticket's."""


@dataclass(frozen=True)
class DefaultCheck:
    """A default's changes, checked against the ticket it was asked on."""

    scope: DefaultScope
    changes: DefaultChanges | None
    ticket_branch: str
    ticket_repo: str
    #: Why the default is outside the ticket's branch, one phrase per cause.
    outside_because: tuple[str, ...] = ()

    def summary(self) -> str:
        """The line the operator reads beside the default, naming where it writes."""
        if self.changes is None:
            return (
                "What the default changes: not stated by the agent (no files, branch or repo), "
                "so it was not checked against this ticket's branch."
            )
        files = ", ".join(self.changes.files) if self.changes.files else "no files named"
        branch = self.changes.branch.strip() or self.ticket_branch
        repo = self.changes.repo.strip() or self.ticket_repo
        where = f"What the default changes: {files} — branch '{branch}' in '{repo}'."
        if self.scope is DefaultScope.TICKET_BRANCH:
            return f"{where} That is this ticket's own branch."
        return (
            f"{where} This writes OUTSIDE this ticket's branch ("
            + "; ".join(self.outside_because)
            + "), so it is never applied without your answer."
        )


def _outside_path(path: str) -> bool:
    parts = PurePosixPath(path.strip().replace("\\", "/"))
    return parts.is_absolute() or ".." in parts.parts or path.strip().startswith("~")


def check_default(session: Session, ticket: Ticket, changes: DefaultChanges | None) -> DefaultCheck:
    """Where `changes` would write, relative to this ticket's branch and workspace."""
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        raise ValueError(f"ticket {ticket.external_id or ticket.id} has no workspace")
    ticket_branch = resolve_ticket_branch(ticket)
    if changes is None:
        return DefaultCheck(
            scope=DefaultScope.UNDECLARED,
            changes=None,
            ticket_branch=ticket_branch,
            ticket_repo=workspace.slug,
        )
    outside: list[str] = []
    branch = changes.branch.strip()
    if branch and branch != ticket_branch:
        outside.append(f"branch '{branch}', not this ticket's '{ticket_branch}'")
    repo = changes.repo.strip()
    if repo and repo != workspace.slug:
        outside.append(f"repo '{repo}', not this ticket's workspace '{workspace.slug}'")
    outside.extend(
        f"file '{path}' is outside the repository" for path in changes.files if _outside_path(path)
    )
    return DefaultCheck(
        scope=DefaultScope.OUTSIDE_BRANCH if outside else DefaultScope.TICKET_BRANCH,
        changes=changes,
        ticket_branch=ticket_branch,
        ticket_repo=workspace.slug,
        outside_because=tuple(outside),
    )
