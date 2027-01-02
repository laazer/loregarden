"""One inbox card per workspace whose Actions jobs GitHub is refusing to run.

A billing refusal is an **account** fact. Every private repository in the
workspace has every job refused at once, so the card is keyed on the workspace,
following `merge_queue_cards`' key and not `root_cards`' root+title: a card
filed on one tree's root is invisible to the workspace's other trees, and the
refusal spans all of them.

**The volume decision.** Measured read-only on the live database: the 15 refused
poll results since 2026-12-28T18:04 are 45 check runs over 4 PRs and 2 tickets
in one workspace. Keyed per check run the card fires 45 times in four days —
about 8% of the inbox's entire 536-card history, for one fact a person acts on
once. Keyed per workspace it is one card, refreshed in place.

**Ignore is its one answer** (D8). Dismissing reads as "all clear" while every
private-repo job in the workspace is still refused, so there is no Dismiss: the
card closes itself the first time a check run in the workspace reaches its first
step. The inbox is empty at rest (0 pending of 536 all-time), so a card that
outlives its cause is the whole inbox.

**Where the link travels** (D5). `ApprovalCard` renders `impact` through
`MarkdownContent`, so a link in it is a link; `PreparedActionPanel` has no link
slot and renders `prepared` as plain text in a `<p>`. The `Billing & plans`
destination therefore lives in `impact` and nowhere else. The prepared command
is the annotations read itself, so the operator can re-read GitHub's words.
"""

from __future__ import annotations

import logging

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    EventType,
    HumanActionTier,
    Workspace,
)
from loregarden.services import approval_state
from loregarden.services.prepared_action import PreparedAction
from pydantic import BaseModel
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

#: Every refusal card's title starts with this; `card_title` is the whole key.
CARD_PREFIX = "CI refused: "
#: `Approval.resolved_by` for a card closed because a job reached its first step.
RESOLVED_BY_CI = "automation"

#: How many of GitHub's sentences the card shows. They repeat across check runs:
#: all 45 refused check runs measured carry the same one.
MAX_MESSAGES = 3
#: How much of one sentence is shown inline. The billing message is 173
#: characters, so this is headroom for one sentence and a refusal for a log.
MESSAGE_CHARS = 240

_USER_BILLING_URL = "https://github.com/settings/billing"
#: The phrase GitHub's own billing annotation names, and the link's text.
_BILLING_PHRASE = "Billing & plans"


class Refusal(BaseModel):
    """What one poll saw GitHub refuse, as the card needs it."""

    pr_number: int
    #: The refused checks, in GitHub's order.
    checks: list[str]
    #: GitHub's failure-level annotation messages, deduplicated by the caller.
    messages: list[str]
    owner: str
    repo: str
    #: From `gh api repos/{owner}/{repo}` — decides which billing page to link.
    owner_is_organization: bool = False
    #: One refused check run's own page, for a refusal that is not about billing.
    details_url: str = ""


def card_title(workspace: Workspace) -> str:
    """The card's title, and the key that keeps it to one per workspace."""
    return f"{CARD_PREFIX}{workspace.slug}"


def _billing_url(refusal: Refusal) -> str:
    if refusal.owner_is_organization:
        return f"https://github.com/organizations/{refusal.owner}/settings/billing"
    return _USER_BILLING_URL


def _shown(messages: list[str]) -> list[str]:
    """The first few messages, each cut to one sentence's worth."""
    return [
        message if len(message) <= MESSAGE_CHARS else f"{message[:MESSAGE_CHARS]}…"
        for message in messages[:MAX_MESSAGES]
    ]


def _about_billing(messages: list[str]) -> bool:
    """Whether GitHub's own sentence names the billing page.

    The *verdict* never reads the annotation's words — two never-started causes
    are recorded (ENOSPC and billing), so it reads the level. This is the card's
    copy, not the verdict: only a refusal that says Billing & plans gets the
    billing link, and every other one links the check run itself.
    """
    return any(_BILLING_PHRASE.lower() in message.lower() for message in messages)


def _impact(workspace: Workspace, refusal: Refusal) -> str:
    """The card body (D6): what happened, GitHub's reason, what to do."""
    shown = _shown(refusal.messages)
    quoted = "\n\n".join(f"> {message}" for message in shown)
    more = len(refusal.messages) - len(shown)
    fold = f"\n\nand {more} more, in the annotations the command below reads." if more > 0 else ""
    if _about_billing(refusal.messages):
        what_to_do = (
            f"Open [{_BILLING_PHRASE}]({_billing_url(refusal)}) for `{refusal.owner}` and clear "
            f"the payment or raise the Actions spending limit."
        )
    else:
        what_to_do = (
            f"Read the refused check run at [{refusal.details_url}]({refusal.details_url}) and "
            f"clear what GitHub names above."
        )
    return (
        f"**GitHub did not run these jobs.** {len(refusal.checks)} check(s) on PR "
        f"#{refusal.pr_number} completed as failures seconds after starting, with no steps and "
        f"no log. This is not a result about the code, and no retry can change it.\n\n"
        f"**GitHub's reason:**\n\n{quoted}{fold}\n\n"
        f"**What to do:** {what_to_do} Until then every Actions job in this workspace's private "
        f"repositories is refused; loregarden has stopped re-cutting and will not dispatch a fix "
        f"turn. This card closes itself the first time a check run on this workspace reaches its "
        f"first step."
    )


def _action(refusal: Refusal) -> PreparedAction:
    job_id = refusal.details_url.rsplit("/", 1)[-1] if refusal.details_url else ""
    return PreparedAction(
        tier=HumanActionTier.MANUAL,
        attempted=(
            "Read the check run's annotations, which is the only place GitHub states the "
            "reason; the job produced no log at all."
        ),
        command=f"gh api repos/{refusal.owner}/{refusal.repo}/check-runs/{job_id}/annotations",
    )


def pending_cards(session: Session, workspace: Workspace) -> list[Approval]:
    """The open refusal cards for ``workspace``."""
    return list(
        session.exec(
            select(Approval).where(
                # By workspace, not ticket: the refusal spans every tree in it.
                Approval.workspace_id == workspace.id,
                Approval.kind == ApprovalKind.HUMAN_ACTION,
                Approval.status == ApprovalStatus.PENDING,
                Approval.title == card_title(workspace),
            )
        ).all()
    )


def file_refused_card(session: Session, workspace: Workspace, refusal: Refusal) -> Approval:
    """File the workspace's refusal card, or refresh the one already pending.

    Refreshed in place, and only when what it says changed: this runs on every
    poll of every refused PR, and touching the row each tick is a write per PR
    every two minutes, each one a chance to queue behind another writer.

    A refusal with no message is not a refusal (criterion 1: a failed
    annotation read yields no messages and never a verdict), so it raises
    rather than filing a card that names nothing.
    """
    if not [message for message in refusal.messages if message.strip()]:
        raise ValueError("a refusal with no failure-level annotation message has nothing to report")
    title = card_title(workspace)
    impact = _impact(workspace, refusal)
    action = _action(refusal)
    existing = pending_cards(session, workspace)
    if existing:
        card = existing[0]
        if card.impact != impact or card.tool_name != action.command:
            card.impact = impact
            card.tool_name = action.command
            card.tool_input_json = action.model_dump_json()
            session.add(card)
            session.commit()
            session.refresh(card)
        return card
    card = Approval(
        # No ticket: an account refusal belongs to the workspace, and a card on
        # one tree's root cannot be seen from its siblings.
        ticket_id=None,
        workspace_id=workspace.id,
        kind=ApprovalKind.HUMAN_ACTION,
        title=title,
        level="high",
        impact=impact,
        tool_name=action.command,
        tool_input_json=action.model_dump_json(),
        status=ApprovalStatus.PENDING,
    )
    session.add(card)
    session.commit()
    session.refresh(card)
    logger.warning(
        "GitHub refused to run %s's Actions jobs (PR #%s): %s",
        workspace.slug,
        refusal.pr_number,
        "; ".join(_shown(refusal.messages)),
    )
    event_bus.publish(
        session,
        EventType.APPROVAL_REQUESTED,
        workspace_id=workspace.id,
        payload={"approval_id": card.id, "title": title},
    )
    return card


def close_cards(session: Session, workspace: Workspace, *, reason: str) -> int:
    """Close ``workspace``'s refusal cards; the count closed, 0 when there were none."""
    cards = pending_cards(session, workspace)
    for card in cards:
        approval_state.transition(
            card, ApprovalStatus.APPROVED, caller="ci_refused_cards.close_cards"
        )
        card.resolved_by = RESOLVED_BY_CI
        session.add(card)
    if not cards:
        return 0
    session.commit()
    for card in cards:
        event_bus.publish(
            session,
            EventType.APPROVAL_RESOLVED,
            workspace_id=workspace.id,
            payload={"approval_id": card.id, "reason": reason},
        )
    return len(cards)
