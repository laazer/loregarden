"""Turning one filesystem path into one receipt-gate answer, in one place.

`retire_worktree` takes a `Worktree` row. Two callers hold a path instead: the
branch-triage surfaces an operator drives, and the checkout self-repair on the
live stage-dispatch path. Only the first had this decision, privately inside a
1150-line service — so the second ran `git worktree remove --force` on any path
git called a linked worktree and destroyed uncommitted work nothing could
regenerate (lg-external-harness-1452).

A move, not a redesign: `WorktreeRemoval`'s fields and `as_payload` are
unchanged, because three operator surfaces read them. What changed is that
there is now one definition of "may this checkout be removed", and both
callers ask it by name.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain import RemovalOutcome, Worktree, WorktreeState
from loregarden.services import worktree_lifecycle
from loregarden.services.checkout_guard import checkout_removal_refusal
from loregarden.services.worktree_lifecycle import (
    KeepReason,
    Retirement,
    RetirementRefusal,
    TicketRelease,
    retire_worktree,
)
from sqlmodel import Session, select

# Bound, not imported: py-organization rejects `from ... import _name`, and AC1
# forbids promoting either helper. Tests patch these names on this module.
_REASON_CLAUSE = worktree_lifecycle._REASON_CLAUSE
_refused = worktree_lifecycle._refused
_service_for = worktree_lifecycle._service_for

#: How a checkout is actually retired, said once. Both the gate's own refusal
#: and the stage-dispatch self-repair's note print it, so an operator who was
#: told "nothing was deleted" is never left to find the supported route
#: themselves — and one spelling means the two cannot drift apart.
RETIREMENT_ROUTE = "Land the branch, or publish the tree, from the ticket that owns it."


@dataclass(frozen=True)
class WorktreeRemoval:
    """What happened to one checkout branch triage was asked to remove.

    A typed outcome rather than "the call did not raise". The three operator
    surfaces that reach this read `outcome` and nothing else to decide what to
    render: `deleted` is green, `refused` is amber and means nothing was lost,
    `parked` is the loud one and carries the only record of where the bytes
    went.

    `reason` is the gate's own member name as a snake_case key — a stable thing
    to group refusals on, where the rendered sentence is not — and is "" on a
    deletion. `detail` is the gate's sentence, which the surface prints.
    """

    outcome: RemovalOutcome
    path: str
    reason: str = ""
    detail: str = ""
    parked_path: str = ""

    def as_payload(self, branch: str) -> dict[str, object]:
        """The removal endpoint's body.

        Built here and not in the route because the route may not name this
        vocabulary: a bare `"refused"` or `"deleted"` written in the API layer
        has nothing behind it the day somebody types `"refuse"`, which is what
        the py-organization gate is for.
        """
        return {
            "branch": branch,
            "removed_path": self.path,
            "outcome": self.outcome.value,
            "reason": self.reason,
            "detail": self.detail,
            "parked_path": self.parked_path,
        }


def unregenerable_refusal(path: str, lost: str | None = None) -> WorktreeRemoval | None:
    """What removing the checkout at `path` would lose that no receipt speaks for.

    `checkout_guard` asks the one question the receipt gate cannot. A receipt
    says the branch's work landed; it says nothing about an `.env`, a database
    or a key git was told to ignore, which `git status` never lists and which
    is exactly what somebody keeps in a worktree and nowhere else. It also
    names the repository's main checkout, and fails closed when git cannot say
    which checkout that is.

    Read-only, and a REFUSAL ONLY: `None` where the tree holds nothing of the
    kind, because an absence here licenses nothing — every caller's removal is
    still gated on its own premise set. Never an empty `WorktreeRemoval`, which
    a caller reading `if refusal:` would take for a refusal of every checkout.

    Public, and the ONE producer of this sentence: branch triage's
    `checkout_refusal` and `loregarden_release_ticket_checkout` both ask it, so
    a second spelling of the detail is the drift this exists to prevent. The
    answer is a `WorktreeRemoval` rather than a sentence or a `TicketRelease`
    because the ticket release's payload path prefixes a refusal member's own
    words, which would push `Nothing was deleted:` off the front of the detail
    on one surface and not the other.

    Asks the WHOLE guard, `checkout_loss` included, because branch triage reads
    it as a PRE-FLIGHT: `delete_branch` checks every checkout of a branch before
    it removes any of them, and a narrower question here lets a dirty second
    tree pass the pre-check and the first tree be removed before the refusal
    lands. A caller whose own gate also asks `checkout_loss` decides whether to
    ask at all with `checkout_guard.unregenerable_loss`, rather than narrowing
    this.

    `path` is never empty: `Path("")` is `.`, the caller's own directory, and
    judging that answers about the wrong tree. A caller holding a possibly
    empty recorded path asks only when it has one.

    `lost` is the guard's sentence when the caller has ALREADY got one — the
    ticket release asks `checkout_guard.unregenerable_loss` to decide whether a
    refusal is owed, and passing that answer back here shapes it without
    walking the directory a second time (C5). It is the same sentence from the
    same module either way; what it must not become is a sentence the caller
    wrote, which is the drift this function is the one producer against.
    Omitted, the whole guard is asked here, so branch triage's pre-flight is
    unchanged.
    """
    if lost is None:
        lost = checkout_removal_refusal(Path(path))
    if lost is None:
        return None
    return WorktreeRemoval(
        outcome=RemovalOutcome.REFUSED,
        path=path,
        # The tree holds content that exists nowhere else, which is what this
        # member says; a second spelling of it would be a vocabulary with
        # nothing behind it.
        reason=KeepReason.UNCOMMITTED.name.lower(),
        detail=f"Nothing was deleted: {lost}",
    )


def _reason_key(refusal: RetirementRefusal | None) -> str:
    """The gate's refusal as the key a client groups on, or "" for a deletion.

    The member's NAME, lowercased: `no_receipt`, `cleanup_failed`. Not the
    value, which is operator copy and changes when the copy is tightened, and
    not the rendered sentence, which is what grouping on prose would mean.

    Takes the refusal MEMBER rather than a carrier of one, because two carriers
    now reach it: `Retirement`, from branch triage's per-path removal, and
    `TicketRelease`, from the ticket's own. A key derived twice is two keys.
    """
    return "" if refusal is None else refusal.name.lower()


def _removal(
    path: str, refusal: RetirementRefusal | None, detail: str, parked_path: str
) -> WorktreeRemoval:
    """One gate answer, in the shape the API and the three surfaces read.

    The single home for the pairing, so the ticket's removal and branch
    triage's cannot report a different `outcome` for the same answer. PARKED is
    decided by `parked_path` alone.
    """
    if refusal is None:
        return WorktreeRemoval(outcome=RemovalOutcome.DELETED, path=path)
    return WorktreeRemoval(
        outcome=RemovalOutcome.PARKED if parked_path else RemovalOutcome.REFUSED,
        path=path,
        reason=_reason_key(refusal),
        # The member's own words in front of the gate's sentence. The `reason`
        # key beside it is what a client GROUPS on; this is what it renders,
        # and a reader of one line needs to know which premise fired before
        # they read what it did about it.
        detail=f"{refusal.value} — {detail}",
        parked_path=parked_path,
    )


def _as_removal(path: str, outcome: Retirement) -> WorktreeRemoval:
    """Branch triage's per-path answer, from `retire_worktree`'s `Retirement`."""
    return _removal(path, outcome.refusal, outcome.detail, outcome.parked_path)


def release_removal(path: str, release: TicketRelease) -> WorktreeRemoval:
    """A ticket's own release answer, in branch triage's vocabulary.

    `loregarden_release_ticket_checkout` reports in the same three outcomes and
    the same `reason` key the branch-triage surfaces already render, rather
    than a second vocabulary for one question. NOT_ATTEMPTED has no
    `RemovalOutcome` and is never passed here — it is a separate field on the
    tool's payload, because `RemovalOutcome` is not widened (three client
    surfaces branch on its three members).
    """
    return _removal(path, release.keep_reason, release.detail, release.parked_path)


def no_receipt(path: str) -> WorktreeRemoval:
    """The refusal for a checkout the `worktrees` table does not know about."""
    return WorktreeRemoval(
        outcome=RemovalOutcome.REFUSED,
        path=path,
        reason=KeepReason.NO_RECEIPT.name.lower(),
        detail=(
            f"Nothing was deleted: {path} has no worktrees row, so there is no record "
            f"of whose work it holds or whether that work finished. {RETIREMENT_ROUTE}"
        ),
    )


def checkout_refusal(session: Session, path: str) -> tuple[Worktree | None, WorktreeRemoval | None]:
    """The owner row for `path`, or the refusal that needs no removal attempted.

    A path git has registered and the `worktrees` table does not is a tree
    whose completion cannot be proved: there is no owner to resolve a receipt
    for, no claim to read and no row to record the refusal on. It is REPORTED,
    not performed — removing it anyway is the branch-triage half of exactly the
    bug this gate closes, and it is the half the three operator surfaces
    actually reach.

    `unregenerable_refusal` is the second one, and the reason it is read here
    rather than at the removal: both are answers about one tree that a caller
    holding several of them can read before it destroys any of them.
    """
    row = session.exec(
        select(Worktree)
        .where(Worktree.worktree_path == path)
        .where(Worktree.state == WorktreeState.ACTIVE)
    ).first()
    if row is None:
        return None, no_receipt(path)
    lost = unregenerable_refusal(path)
    if lost is not None:
        return row, lost
    return row, None


def retire_checkout(session: Session, row: Worktree, path: str) -> WorktreeRemoval:
    """The removal itself, through the receipt gate and nowhere else.

    Containment is judged against the workspace that cut this checkout, not
    against the caller's path. On the live dispatch path the caller is the
    ticket's own worktree, already under `.worktrees/`, and scoping the gate
    from that path names `<ws_parent>/.worktrees/.worktrees` as the base
    (lg-external-harness-1488).
    """
    service = _service_for(session, row.workspace_id)
    if service is None:
        outcome = _refused(
            session,
            row,
            KeepReason.WORKSPACE_GONE,
            _REASON_CLAUSE[KeepReason.WORKSPACE_GONE],
            parked_path="",
        )
        return _as_removal(path, outcome)
    return _as_removal(path, retire_worktree(session, service, row))


def release_checkout(session: Session, path: str) -> WorktreeRemoval:
    """Remove one checkout through the receipt gate, or report why not."""
    row, refusal = checkout_refusal(session, path)
    if refusal is not None:
        return refusal
    if row is None:  # unreachable: a missing row is a refusal above
        return no_receipt(path)
    return retire_checkout(session, row, path)
