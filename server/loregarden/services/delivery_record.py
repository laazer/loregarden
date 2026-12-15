"""Delivery recorded by name, for work a commit shipped under another ticket.

`delivered_by_trailer` settles a done ticket with no landing when a commit on
the base carries ``Ticket: <its own external id>``. A ticket closed as "already
shipped under another ticket" can never be settled that way: the delivering
commit names the *other* ticket, and nothing else writes `on_base_sha`. The
initiative done ledger then reads it as "done, no landing recorded" forever, so
an initiative holding one can never read FINISHED (lg-carry-product-3287).

The live case it was built for: `lg-carry-product-888` ("An initiative must
never be a landing root") was closed done at triage because the fix had already
shipped as PR #505, `99a3e4db0`, which is an ancestor of loregarden's
`origin/main` and whose implementation is in `services/tree_root.py`.

**What this verifies, and what it takes on trust.** It verifies against git that
the named commit exists and that the workspace's base holds it: a caller cannot
record a delivery onto a commit that never reached main. It does *not* verify
that the commit contains this ticket's work — only a reader of the diff can say
that, which is why the call carries a `reason` recorded with it. So the refusals
here are about the commit's place in history, and the judgement stays the
caller's, written down.

Only `on_base_sha` is written. A `landed_sha` is a landing loregarden ran, and
every one of those is judged by `land_verification_ran` for its receipt; a
delivery that never went through `land_ticket` has none to show, so writing it
would report each of these forever (`delivered_by_trailer` says the same).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import Ticket, TicketState, Workspace
from loregarden.services.base_delivery import base_shas
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_merge_noco import is_ancestor, rev
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.settled_refs import SETTLED_PREFIX
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session

logger = logging.getLogger(__name__)


def _base_tip(repo_root: Path, base: str) -> str:
    """The commit this delivery is judged against: the remote's base, or the local one.

    `base_shas` offers both and `record_base_holdings` takes either, because a
    landing it records is already in the pipeline's own ledger. A delivery
    recorded by hand is not, and a commit that exists only on a local base is
    exactly the state the done ledger was built to catch: lg-milestone-that-1429
    read done with 31 files on a local branch alone. So the remote's base
    decides whenever the workspace has one, and the local base is used only by a
    repository with no `origin/<base>` at all (a workspace whose repository has
    not been pushed anywhere yet), which is said out loud.
    """
    base_shas(repo_root, base)  # fetches origin's base at most every FETCH_EVERY_SECONDS
    remote = rev(repo_root, f"refs/remotes/origin/{base}")
    if remote:
        return remote
    local = rev(repo_root, f"refs/heads/{base}")
    if local:
        logger.warning(
            "No origin/%s in %s: judging delivery against the local %s at %s",
            base,
            repo_root,
            base,
            local[:12],
        )
    return local


class DeliveryNotOnTheBase(ValueError):
    """The commit offered as a delivery is not one the workspace's base holds."""


@dataclass(frozen=True)
class RecordedDelivery:
    """What was written, in the words the caller reads back."""

    ticket: str
    commit: str
    base: str
    workspace: str
    #: False when the ticket already carried this commit: the call changed nothing.
    written: bool


def _refuse_an_unrecordable_ticket(ticket: Ticket, reason: str) -> None:
    """Raise unless ``ticket`` is one a delivery may be recorded for at all.

    The repository is not read here: `_refuse_a_landing_the_recorder_can_answer`
    asks it the one question that needs it.
    """
    if not reason.strip():
        raise ValueError(
            f"{ticket.external_id}: say which commit delivered it and how that was read; "
            "the git checks here cannot tell whose work a commit carries"
        )
    if ticket.state is not TicketState.DONE:
        raise ValueError(
            f"{ticket.external_id} is {ticket.state.value}, not done: a commit named for an "
            "open ticket is on the way to it, not its delivery"
        )


#: The namespaces `record_base_holdings` reads a landing from: the tree's local
#: branch and the tips `settled_refs` keeps. Nothing it reads is a
#: remote-tracking ref, a tag or a pull head.
_RECORDER_REFS = ("refs/heads/", SETTLED_PREFIX)


def _reached_by_a_ref(repo_root: Path, sha: str) -> bool:
    """Whether a ref `record_base_holdings` reads reaches ``sha``.

    Asked of a landing, this is whether the recorder still has anything to
    read: it answers by ancestry, against the tree's tip, the publishes' cuts
    and `settled_refs`. Only those namespaces count. A stale
    `refs/remotes/origin/integration/*` left after the local branch moved on
    reaches lg-improved-memory-804's and lg-bug-hole-574's landings, and the
    recorder never reads it, so counting it refused both forever.
    """
    listed = run_git(
        [
            "for-each-ref",
            "--contains",
            sha,
            "--count=1",
            "--format=%(refname)",
            *_RECORDER_REFS,
        ],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if listed.returncode != 0:
        raise RuntimeError(
            f"git for-each-ref --contains {sha[:12]} failed: "
            f"{(listed.stderr or listed.stdout).strip()}"
        )
    return bool(listed.stdout.strip())


def _refuse_a_landing_the_recorder_can_answer(ticket: Ticket, repo_root: Path) -> None:
    """Raise when `record_base_holdings` is still the thing that should answer.

    A ticket that landed through the pipeline is the recorder's to settle, and
    recording a delivery by hand over it would write the judgement where a read
    of history belongs. That holds while the landing is still *readable*: the
    recorder answers by ancestry against refs, so a landing no ref reaches is
    one it can never answer, however long it is left.

    The live case (lmkr-deployment-primitives-25 and -87, 2026-12-15):
    `integration/lmkr-deployment-primitives-22` was squashed to 413af45c and
    published as PR #70 (d13ea0f64420) with no `refs/loregarden/settled/` ref
    kept, so both landings became reachable from nothing while their work sat
    on master, and `held_landings` returned ``{}`` for them.

    A sha this clone does not have is refused as before: that is a landing it
    cannot read *yet* (a fresh clone, a branch not fetched), not one orphaned.
    """
    if not ticket.landed_sha:
        return
    if not rev(repo_root, f"{ticket.landed_sha}^{{commit}}"):
        raise ValueError(
            f"{ticket.external_id} landed through the pipeline at {ticket.landed_sha[:12]}, "
            f"which {repo_root} does not have: `record_base_holdings` records when the base "
            "takes that landing, and this clone cannot read it to say otherwise"
        )
    if _reached_by_a_ref(repo_root, ticket.landed_sha):
        raise ValueError(
            f"{ticket.external_id} landed through the pipeline at {ticket.landed_sha[:12]}, "
            "which a branch or settled ref still reaches; `record_base_holdings` records "
            "when the base takes that landing"
        )


def _repo_of(session: Session, ticket: Ticket) -> tuple[Workspace, Path]:
    """The ticket's workspace and the checkout to read its base from."""
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        raise ValueError(f"{ticket.external_id} has no workspace whose base to ask")
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        raise ValueError(f"{workspace.slug} has no repository at {repo_root} to read")
    return workspace, repo_root


def _commit_the_base_holds(repo_root: Path, base: str, commit: str) -> str:
    """``commit``'s full sha, once the base is seen holding it."""
    sha = rev(repo_root, commit)
    if not sha:
        raise DeliveryNotOnTheBase(f"{commit} is not a commit in {repo_root}")
    judged_against = _base_tip(repo_root, base)
    if not judged_against:
        raise DeliveryNotOnTheBase(f"no {base} in {repo_root} to judge {sha[:12]} against")
    if not is_ancestor(repo_root, sha, judged_against):
        raise DeliveryNotOnTheBase(
            f"{sha[:12]} is not in {base}'s history in {repo_root}: it delivered nothing to "
            "the base, whatever it carries"
        )
    return sha


def record_delivery(session: Session, ticket: Ticket, commit: str, reason: str) -> RecordedDelivery:
    """Record ``commit`` as the base commit that delivered ``ticket``'s work.

    Refuses a ticket that is not done, one whose pipeline landing a ref still
    reaches (the recorder's to settle), one already recorded against a different
    commit, a commit the workspace's repository does not have, and a commit the
    base does not hold. Idempotent for the same commit.
    """
    _refuse_an_unrecordable_ticket(ticket, reason)
    workspace, repo_root = _repo_of(session, ticket)
    _refuse_a_landing_the_recorder_can_answer(ticket, repo_root)
    base = base_branch(workspace)
    sha = _commit_the_base_holds(repo_root, base, commit)
    if ticket.on_base_sha and ticket.on_base_sha != sha:
        raise ValueError(
            f"{ticket.external_id} is already recorded on its base at "
            f"{ticket.on_base_sha[:12]}; delivery is a fact about history and is written once"
        )
    if ticket.on_base_sha == sha:
        return RecordedDelivery(
            ticket=ticket.external_id,
            commit=sha,
            base=base,
            workspace=workspace.slug,
            written=False,
        )
    ticket.on_base_sha = sha
    session.add(ticket)
    session.commit()
    logger.info(
        "Recorded %s as delivered on %s at %s: %s", ticket.external_id, base, sha[:12], reason
    )
    return RecordedDelivery(
        ticket=ticket.external_id, commit=sha, base=base, workspace=workspace.slug, written=True
    )
