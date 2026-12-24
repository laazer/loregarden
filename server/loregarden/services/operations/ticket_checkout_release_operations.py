"""`loregarden_release_ticket_checkout`: remove a closed ticket's unlanded checkout.

A closed ticket whose branch never landed keeps its checkout forever: the
ordinary path (`ticket_manual_edit` -> `release_ticket_worktree`) asks
`_keep_reason`, whose receipt premise refuses a tree with no landing on record,
and the only agent-reachable relaxation — `loregarden_purge_failed_canaries` —
reaches a tree only through a `WorkspaceCanaryRun` row. A ticket somebody made
disposable by hand has no such row, so nothing reached it.

**The premise set here is NOT `canary_keep_reason`'s.** That gate returns the
claim refusal alone, dropping `UNCOMMITTED`, `STRANDED_HEAD`,
`NOTHING_COMMITTED` and `NO_RECEIPT`, and its own safety argument is
`canary_guard`, which holds every landing writer to refusing a canary row. A
hand-made disposable ticket has no canary row and no such guard, so none of
that argument transfers: an observed external-harness case had 1164 uncommitted
lines across seven files. The default gate is therefore
`discarded_work_keep_reason` — the receipt and `NOTHING_COMMITTED` dropped (a
discarded tree has no landing to prove), every premise that can LOSE something
kept.

`discard_uncommitted=True` is the caller saying the CONTENTS are disposable
too, and only then does the bar fall to `canary_keep_reason`'s: the claimant
premise alone. It is denied to an orchestrated pipeline agent
(`ORCHESTRATED_DENIED_MCP_ARGUMENTS`), because destroying a person's
uncommitted work is a person's call.

Modelled on `canary_purge_operations.py`, the reviewed template for an MCP-only
operation, and that is the whole of the relationship: this operation starts no
canary, creates no `WorkspaceCanaryRun` and reaches none of that module's
purge.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from loregarden.models.domain import AgentRun, Worktree, WorktreeState
from loregarden.models.domain.status_groups import (
    CLOSED_TICKET_STATES,
    UNFINISHED_RUN_STATUSES,
)
from loregarden.services.checkout_guard import unregenerable_loss
from loregarden.services.checkout_release import (
    WorktreeRemoval,
    release_removal,
    unregenerable_refusal,
)
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    TicketNamedRefusal,
    Transport,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.worktree_lifecycle import (
    NotAttempted,
    ReleaseAnswer,
    TicketRelease,
    canary_keep_reason,
    discarded_work_keep_reason,
    release_closed_ticket_checkout,
)
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session, col, select


class ReleaseTicketCheckout(BaseModel):
    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    ticket_id: str
    """The ticket whose checkout to remove: its external id or UUID."""
    workspace_slug: str = ""
    """The workspace the external id belongs to; omit for a globally unique id."""
    discard_uncommitted: bool = False
    """Destroy work this tree holds and nothing else does. A person's call only."""


def _live_runs(session: Session, ticket_id: str) -> int:
    """Runs on this ticket that have not settled, mirroring `canary_purge._live_runs`.

    The second of two guards no premise set here drops. The claim gate answers
    for the process holding the DIRECTORY; this answers for the ticket still
    having a run at all, which is the case where a tree is pulled from under an
    agent that has not written its claim yet.
    """
    return len(
        session.exec(
            select(AgentRun.id).where(
                col(AgentRun.ticket_id) == ticket_id,
                col(AgentRun.status).in_(UNFINISHED_RUN_STATUSES),
            )
        ).all()
    )


def _not_attempted(reason: NotAttempted) -> TicketRelease:
    """This module's own fourth answer, in the shape the lifecycle's three use."""
    return TicketRelease(answer=ReleaseAnswer.NOT_ATTEMPTED, not_attempted=reason)


def _checkout_path(session: Session, ticket_id: str) -> str:
    """The recorded checkout this answer is about, or "" when no row names one.

    Read BEFORE the release, because releasing settles the row and the answer
    still has to say which directory it was about. The same query
    `WorktreeService.active_worktree_for_ticket` makes, asked without building
    a service: a workspace whose `repo_path` is gone must still reach the
    workspace-gone answer rather than raise on construction.
    """
    row = session.exec(
        select(Worktree)
        .where(col(Worktree.ticket_id) == ticket_id)
        .where(col(Worktree.state) == WorktreeState.ACTIVE)
        .order_by(col(Worktree.created_at).desc())
    ).first()
    return "" if row is None else row.worktree_path


def _payload(release: TicketRelease, path: str, live_runs: int) -> dict[str, Any]:
    """The tool's answer: branch triage's three outcomes, plus the fourth answer.

    `RemovalOutcome` is NOT widened — three client surfaces branch on its three
    members — so "nothing was attempted" is its own field, empty on every
    answer that did look at a tree. Every field is always present: a caller
    that has to test for a key's absence is a caller that will forget to.
    """
    if release.answer is ReleaseAnswer.NOT_ATTEMPTED:
        attempted = release.not_attempted
        return {
            "outcome": "",
            "path": path,
            "reason": "",
            "detail": "",
            "parked_path": "",
            "not_attempted": "" if attempted is None else attempted.value,
            "live_runs": live_runs,
        }
    return _removal_payload(release_removal(path, release), live_runs)


def _removal_payload(removal: WorktreeRemoval, live_runs: int) -> dict[str, Any]:
    """One looked-at answer, in branch triage's own vocabulary.

    Two answers reach it: the release's, and the ignored-file refusal, which is
    a `WorktreeRemoval` already and must NOT be routed through
    `release_removal` — that path prefixes the refusal member's own words, so
    the detail's opening clause would stop being its opening clause here while
    staying the opening clause on branch triage's surface for one directory.
    """
    return {
        "outcome": removal.outcome.value,
        "path": removal.path,
        "reason": removal.reason,
        "detail": removal.detail,
        "parked_path": removal.parked_path,
        "not_attempted": "",
        "live_runs": live_runs,
    }


def _unregenerable(path: str) -> WorktreeRemoval | None:
    """The ignored-file refusal for the recorded path, or None to carry on.

    `unregenerable_loss` DECIDES and `checkout_release.unregenerable_refusal`
    SHAPES, from that one answer. The deciding half is the half of the guard no
    premise can see — the repository's main checkout, and the files git was
    told to ignore — and asking only on it is what keeps the gate below the
    author of every answer about the tree's own work: that gate reports the
    member that fired with its own key (`stranded_head` rather than
    `uncommitted`), and `discard_uncommitted` is the caller speaking for
    exactly those premises and no others. Narrowing the producer instead would
    narrow branch triage's pre-flight with it, and `delete_branch` checks every
    checkout of a branch before it removes any.

    The sentence is handed to the shaper rather than re-derived there, so
    `git status --ignored` and `find_precious` each run ONCE per directory on
    this path (C5); the shaper is still the one producer of the detail branch
    triage's removal reads, so the two surfaces cannot hold different bars for
    one directory (C4).

    The path must be NON-EMPTY: `_checkout_path` returns "" with no ACTIVE row
    and `Path("")` is `.`, which exists and under a server IS a real checkout,
    so the no-row case would come back as a refusal about the wrong tree.
    """
    if not path:
        return None
    lost = unregenerable_loss(Path(path))
    if lost is None:
        return None
    return unregenerable_refusal(path, lost=lost)


def _release(session: Session, args: ReleaseTicketCheckout, _caller: Caller) -> dict[str, Any]:
    """Remove one closed ticket's checkout, or say which answer happened instead.

    The two guards no premise set drops are both here and the CLOSED one is the
    OUTER of the two: a `discard_uncommitted=True` call that reached an open
    ticket would be a tool that destroys a RUNNING agent's uncommitted work.
    The live-run count is asked second, so an open ticket is reported as the
    open ticket it is rather than as whichever run is still on it.

    The ignored-file question is asked THIRD, and on BOTH arms (C4). It asks
    `checkout_release.unregenerable_refusal`, the one producer branch triage's
    removal asks, so the two surfaces cannot hold different bars for one
    directory. `discard_uncommitted` does not pass it: an `.env`, a key or an
    unexported database is not the tree's WORK, the argument's own denial
    reason speaks only of uncommitted work, and one flag must not come to mean
    two kinds of loss. It is asked HERE and never inside
    `discarded_work_keep_reason`, whose body `release_chat_worktree` shares,
    and only for a NON-EMPTY path — `Path("")` is `.`, which exists, so a no-row
    ticket would otherwise be answered about the server's own directory.
    """
    ticket = OrchestrationCallbackService(session).resolve_ticket(
        ticket_id=args.ticket_id, workspace_slug=args.workspace_slug or None
    )
    path = _checkout_path(session, ticket.id)
    if ticket.state not in CLOSED_TICKET_STATES:
        return _payload(_not_attempted(NotAttempted.TICKET_NOT_CLOSED), path, 0)
    live = _live_runs(session, ticket.id)
    if live:
        return _payload(_not_attempted(NotAttempted.LIVE_RUN), path, live)
    unregenerable = _unregenerable(path)
    if unregenerable is not None:
        return _removal_payload(unregenerable, 0)
    gate = canary_keep_reason if args.discard_uncommitted else discarded_work_keep_reason
    return _payload(release_closed_ticket_checkout(session, ticket, keep_reason=gate), path, 0)


TICKET_CHECKOUT_RELEASE_OPERATIONS = (
    Operation(
        id=OperationId.TICKET_CHECKOUT_RELEASE,
        effect=Effect.WRITE,
        args=ReleaseTicketCheckout,
        handler=_release,
        ticket_named_refusal=TicketNamedRefusal(ticket_arg="ticket_id", subject="Checkout release"),
        unavailable_on={
            Transport.REST: "branch triage's per-path removal endpoint "
            "(DELETE /api/workspaces/{id}/branch-triage/worktrees) is REST's answer for "
            "removing one checkout; this tool is the ticket-shaped one, for an agent",
        },
    ),
)
