"""One inbox card per tree whose integration branch cannot take its base.

A tree's integration branch is refreshed from the base every time a ticket in
the tree is cut. When the base moves under it with a conflicting change, every
stage run in the tree refuses to start and, before this module, the only place
that said so was whichever run or chat turn happened to hit it next — once as
"Baxter unavailable: …" in a chat reply, with no ticket blocked and nothing in
the inbox (lg-durable-remote-335, after #560 changed `RunLogModal.tsx` on
`main`).

The card sits on the tree's root, names the branch and the files, and says what
to do. It is filed by whoever finds the conflict first (the periodic sweep in
`integration_branch_health`, or `target_branch.resolve_target_branch` on a cut)
and resolved by the sweep once the branch takes the base cleanly, so it never
outlives the problem it reports.

It does not block the root: the root is usually a milestone with children in
flight, and the conflict already stops each of them at its next cut. The card
is the one place a person learns why.

Kept free of `target_branch` imports so `target_branch` can file through it.
"""

from __future__ import annotations

import logging

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    Approval,
    EventType,
    HumanActionTier,
    Ticket,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.git.git_merge_noco import rev
from loregarden.services.landing_holds import person_needed
from loregarden.services.prepared_action import PreparedAction
from loregarden.services.root_cards import close_cards, file_card, pending_cards
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: `Approval.resolved_by` for a card the sweep closed because the conflict is gone.
RESOLVED_BY_SWEEP = "automation"


#: Every conflict card's title starts so; `conflict_card_title` is the whole key.
CONFLICT_CARD_PREFIX = "Merge conflict: "


def conflict_card_title(branch: str, base: str) -> str:
    """The card's title, and the key that keeps it to one per branch."""
    return f"{CONFLICT_CARD_PREFIX}{branch} cannot take {base}"


def _message(branch: str, base: str, files: tuple[str, ...], automatic: str) -> str:
    listed = "\n".join(f"- {path}" for path in files) or "- (git named no paths)"
    tried = (
        f"An agent tried the merge first and could not finish it: {automatic}\n\n"
        if automatic
        else ""
    )
    return tried + (
        f"`{base}` moved and no longer merges into `{branch}`. Conflicting files:\n"
        f"{listed}\n\n"
        f"Until this is resolved, every stage run in this tree refuses to start, and chat "
        f"turns run on `{branch}` as it is, without `{base}`'s newer commits.\n\n"
        f"First try `loregarden_repair_integration_branch` on any ticket in the tree: it "
        f"moves `{branch}` to `{base}` when `{base}` already holds its work (a squash "
        f"publish), merges when the merge is clean, and otherwise hands the conflict to the "
        f"merge agent. If it reports `conflicted`, merge `{base}` into `{branch}` in a "
        f"throwaway worktree, fix the files above, and commit. This card closes itself once "
        f"the branch takes `{base}` cleanly."
    )


def _command(branch: str, base: str) -> str:
    worktree = f"/tmp/{branch.replace('/', '-')}"
    return f"git worktree add {worktree} {branch} && git -C {worktree} merge {base}"


def report_integration_conflict(
    session: Session,
    root: Ticket,
    *,
    branch: str,
    base: str,
    files: tuple[str, ...],
    automatic: str = "",
    crashed: bool = False,
) -> Approval | None:
    """File the card, or refresh the one already pending. None while the machine has a move.

    Every finder of a conflict reports it here, and most find it between two
    automatic attempts: those cards were open two minutes on median and closed
    themselves. So the one question is asked here, for all of them: may a merge
    turn still settle this tip (`landing_holds.person_needed`)?

    ``automatic`` is why the agent's merge turn (`integration_merge_agent`) did
    not resolve it — off, out of attempts, or failed — when one was considered.
    ``crashed`` files whatever the budget says: a crash spends nothing, so
    nothing else would ever bring it to a person.
    """
    needs_person = _needs_person(session, root, branch=branch)
    automatic = needs_person or automatic
    if (
        not needs_person
        and not crashed
        and not pending_cards(session, root, conflict_card_title(branch, base))
    ):
        logger.warning(
            "Integration branch %s cannot take %s (conflicts in %s); a merge turn is owed%s",
            branch,
            base,
            ", ".join(files),
            f": {automatic}" if automatic else "",
        )
        return None
    title = conflict_card_title(branch, base)
    message = _message(branch, base, files, automatic)
    existing = pending_cards(session, root, title)
    if existing:
        card = existing[0]
        # The periodic sweep reports without `automatic`; it must not erase the
        # note a dispatch left on the same conflict about the agent's attempt.
        if card.impact != message and (automatic or not card.impact.endswith(message)):
            card.impact = message
            session.add(card)
            session.commit()
        return card

    action = PreparedAction(
        tier=HumanActionTier.MANUAL,
        attempted=f"Merged {base} into {branch} without a checkout; git reported conflicts.",
        command=_command(branch, base),
    )
    card = file_card(session, root, title=title, level="high", impact=message, action=action)
    logger.warning(
        "Integration branch %s cannot take %s (conflicts in %s); filed inbox card %s on %s",
        branch,
        base,
        ", ".join(files),
        card.id,
        root.external_id,
    )
    event_bus.publish(
        session,
        EventType.APPROVAL_REQUESTED,
        workspace_id=root.workspace_id,
        ticket_id=root.id,
        payload={"approval_id": card.id, "branch": branch, "base": base, "files": list(files)},
    )
    return card


def _needs_person(session: Session, root: Ticket, *, branch: str) -> str:
    """Why no merge turn will settle ``branch``'s conflict; "" while one may.

    A closed root's tree is one the sweep that starts the turns skips
    (`integration_branch_health`), so nothing but a person will act on it.
    """
    workspace = workspace_for_ticket(session, root)
    if workspace is None or root.state in CLOSED_TICKET_STATES:
        return "no automatic merge runs on this tree: its root ticket is closed"
    tip = rev(resolve_workspace_root(workspace), f"refs/heads/{branch}")
    if not tip:
        return f"{branch} has no tip in the workspace repository for a merge turn to run on"
    return person_needed(session, workspace, root, branch_sha=tip)


def clear_integration_conflict(session: Session, root: Ticket, *, branch: str, base: str) -> int:
    """Close the pending card for ``branch``, if any. Returns how many closed."""
    cards = close_cards(
        session,
        root,
        conflict_card_title(branch, base),
        caller="clear_integration_conflict",
        resolved_by=RESOLVED_BY_SWEEP,
        payload={"branch": branch, "base": base},
    )
    for card in cards:
        logger.info("Integration branch %s takes %s again; closed card %s", branch, base, card.id)
    return len(cards)
