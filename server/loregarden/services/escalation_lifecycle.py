"""An escalation bug the sweep opened is closed by the sweep, and says why.

`monitor_escalation` files one Bug per condition per workspace and refreshes it
while the condition holds. Nothing closed one, so the backlog held every
condition ever seen, live or long settled, and a reader could not tell them
apart (lg-monitor-escalations-2271). What counts as "settled" depends on where
the bug came from, because the evidence differs:

- **Report-only invariant** (no repair): its detector reads the world as it is,
  so a pass that ran and found no violation in a workspace is the condition
  gone there.
- **Self-repairing invariant**: the reconciler repairs each violation in the
  pass that finds it, so the very next pass always reads clean. Clean is no
  evidence here; time is. The bug closes once its newest finding in the
  workspace is `ESCALATION_QUIET_DAYS` old.
- **Recurring monitor finding**: the monitor's own scan is the authority on its
  swept conditions (`workflow_monitor.SWEPT_TICKET_CONDITIONS`), so a full
  sweep in which no ticket in the workspace holds the finding is the condition
  gone there.

A pass that could not answer closes nothing. A detector that raises never
reaches the close, since the close reads its result; and an invariant names the
workspaces it could not evaluate (`Invariant.undetermined_workspaces`).

The sweep only touches a bug it owns: filed under a `monitor-escalation:` legacy
id, sitting in `backlog`, not `state_locked`. A bug a person moved, locked or
closed is theirs. Every close and reopen is a `TicketStateChanged` event whose
payload carries the reason and the rule, so the history reads as a resolution,
not a disappearance.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    Artifact,
    EventType,
    MonitorArtifactKind,
    Ticket,
    TicketState,
)
from loregarden.services.tickets.ticket_growth_guard import (
    DescriptionCapError,
    guard_description_growth,
)
from loregarden.services.tickets.ticket_state_service import (
    InvalidTicketTransition,
    choose,
    state_change_payload,
)
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Who closes and reopens an escalation bug; a bug last moved by anyone else is not the sweep's.
SWEEP_ACTOR = "monitor-escalation"
#: The legacy id prefix every sweep-filed escalation bug carries.
LEGACY_PREFIX = "monitor-escalation:"
#: How long a self-repairing invariant's condition must stay unseen in a workspace
#: before its escalation bug closes. Reasoned: two weeks spans several landing
#: cycles of the writers these invariants guard, so a guard that still leaks has
#: had its chance to show it; the operator chose it on 2026-12-22.
ESCALATION_QUIET_DAYS = 14

RULE_REPORT_ONLY = "report-only invariant: the detector ran and found none in this workspace"
RULE_QUIET_WINDOW = (
    f"self-repairing invariant: no new violation in this workspace for {ESCALATION_QUIET_DAYS} days"
)
RULE_RECURRING = "recurring finding: a full sweep found no ticket in this workspace holding it"
RULE_REOPENED = "the condition was found again"


@dataclass(frozen=True)
class Settlement:
    """One escalation bug the sweep will close, and why."""

    bug: Ticket
    rule: str
    reason: str


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def open_sweep_bugs(session: Session, title: str) -> list[Ticket]:
    """The escalation bugs for ``title`` the sweep may close: its own, untouched, open."""
    return list(
        session.exec(
            select(Ticket).where(
                col(Ticket.legacy_external_id) == f"{LEGACY_PREFIX}{title}",
                col(Ticket.state) == TicketState.BACKLOG,
                col(Ticket.state_locked).is_(False),
            )
        ).all()
    )


def _open_sweep_bugs_with_prefix(session: Session, prefixes: Iterable[str]) -> list[Ticket]:
    found: list[Ticket] = []
    for prefix in prefixes:
        found.extend(
            session.exec(
                select(Ticket).where(
                    col(Ticket.legacy_external_id).startswith(f"{LEGACY_PREFIX}{prefix}"),
                    col(Ticket.state) == TicketState.BACKLOG,
                    col(Ticket.state_locked).is_(False),
                )
            ).all()
        )
    return found


def _workspaces_of(session: Session, ticket_ids: Collection[str]) -> set[str]:
    if not ticket_ids:
        return set()
    return set(
        session.exec(select(Ticket.workspace_id).where(col(Ticket.id).in_(list(ticket_ids)))).all()
    )


def _last_seen(artifact: Artifact) -> datetime | None:
    """When a finding was last seen; None when its payload cannot say."""
    try:
        raw = json.loads(artifact.content_json or "{}").get("last_seen")
        return _aware(datetime.fromisoformat(raw)) if raw else _aware(artifact.created_at)
    except (ValueError, TypeError, AttributeError):
        logger.warning(
            "escalation close: finding %s has an unreadable last_seen; its bug stays open",
            artifact.id,
        )
        return None


def _quiet_since(session: Session, title: str, workspace_id: str, now: datetime) -> bool:
    """True when no finding of ``title`` in the workspace was seen inside the window.

    A finding whose time cannot be read holds the bug open: unknown is not quiet.
    """
    findings = session.exec(
        select(Artifact)
        .join(Ticket, col(Artifact.ticket_id) == col(Ticket.id))
        .where(
            col(Artifact.kind) == MonitorArtifactKind.FINDING.value,
            col(Artifact.title) == title,
            col(Ticket.workspace_id) == workspace_id,
        )
    ).all()
    cutoff = now - timedelta(days=ESCALATION_QUIET_DAYS)
    for finding in findings:
        seen = _last_seen(finding)
        if seen is None or seen > cutoff:
            return False
    return True


def invariant_settlements(
    session: Session,
    *,
    title: str,
    violating_ticket_ids: Collection[str | None],
    self_repairing: bool,
    undetermined_workspaces: Collection[str],
    now: datetime | None = None,
) -> list[Settlement]:
    """The bugs for one invariant condition that this pass's detect result settles.

    ``violating_ticket_ids`` is every violation of this condition the pass found.
    A violation with no ticket cannot be placed in a workspace, so it holds every
    bug of the condition open rather than letting one close on a guess.
    """
    bugs = open_sweep_bugs(session, title)
    if not bugs or None in violating_ticket_ids:
        return []
    now = now or _utcnow()
    violating = _workspaces_of(session, {t for t in violating_ticket_ids if t})
    settled: list[Settlement] = []
    for bug in bugs:
        workspace = bug.workspace_id
        if workspace in undetermined_workspaces or workspace in violating:
            continue
        if not self_repairing:
            settled.append(Settlement(bug, RULE_REPORT_ONLY, f"`{title}` is no longer detected"))
        elif _quiet_since(session, title, workspace, now):
            settled.append(
                Settlement(
                    bug,
                    RULE_QUIET_WINDOW,
                    f"`{title}` has not re-entered for {ESCALATION_QUIET_DAYS} days",
                )
            )
    return settled


def recurring_settlements(
    session: Session,
    *,
    swept_conditions: Iterable[str],
    current: Collection[tuple[str, str]],
) -> list[Settlement]:
    """The recurring-finding bugs a full sweep settles.

    ``current`` holds each ``(workspace_id, title)`` some ticket held this sweep.
    Only conditions the scan itself sweeps qualify: for any other title, not
    being current says nothing about whether it still holds.
    """
    settled: list[Settlement] = []
    prefixes = [f"{condition}:" for condition in swept_conditions]
    for bug in _open_sweep_bugs_with_prefix(session, prefixes):
        title = (bug.legacy_external_id or "").removeprefix(LEGACY_PREFIX)
        if (bug.workspace_id, title) in current:
            continue
        settled.append(Settlement(bug, RULE_RECURRING, f"no ticket holds `{title}` any more"))
    return settled


def _announce(session: Session, bug: Ticket, *, rule: str, reason: str) -> None:
    payload = {**state_change_payload(bug, actor=SWEEP_ACTOR), "rule": rule, "reason": reason}
    event_bus.publish(
        session,
        EventType.TICKET_STATE_CHANGED,
        workspace_id=bug.workspace_id,
        ticket_id=bug.id,
        payload=payload,
    )


def _note_close(bug: Ticket, *, rule: str, reason: str, now: datetime) -> None:
    line = f"\n\n**Closed by the monitor sweep {now:%Y-%m-%d %H:%MZ}:** {reason} ({rule})."
    try:
        guard_description_growth(bug.description, bug.description + line)
    except DescriptionCapError as refused:
        logger.warning(
            "escalation close %s: reason not added to the description (%s); "
            "the TicketStateChanged event carries it",
            bug.external_id or bug.id,
            refused,
        )
        return
    bug.description += line


def close_settled(session: Session, settlements: Iterable[Settlement]) -> int:
    """Close each settled bug as the sweep, with its reason. Returns how many closed."""
    closed = 0
    now = _utcnow()
    for settlement in settlements:
        bug = settlement.bug
        try:
            if not choose(session, bug, TicketState.DONE, actor=SWEEP_ACTOR, emit=False):
                continue
        except InvalidTicketTransition as refused:
            logger.warning("escalation close %s refused: %s", bug.external_id or bug.id, refused)
            session.rollback()
            continue
        _note_close(bug, rule=settlement.rule, reason=settlement.reason, now=now)
        session.add(bug)
        _announce(session, bug, rule=settlement.rule, reason=settlement.reason)
        logger.warning(
            "escalation %s closed: %s (%s)",
            bug.external_id or bug.id,
            settlement.reason,
            settlement.rule,
        )
        closed += 1
    return closed


def reopen_if_sweep_closed(session: Session, bug: Ticket, *, title: str) -> bool:
    """Reopen ``bug`` when the sweep closed it and its condition is back. False otherwise.

    A bug a person closed, locked or moved is theirs: the sweep refreshes its
    prose as before but leaves its state alone.
    """
    if bug.state is not TicketState.DONE or bug.state_locked or bug.last_updated_by != SWEEP_ACTOR:
        return False
    try:
        choose(session, bug, TicketState.BACKLOG, actor=SWEEP_ACTOR, emit=False)
    except InvalidTicketTransition as refused:
        logger.warning("escalation reopen %s refused: %s", bug.external_id or bug.id, refused)
        session.rollback()
        return False
    session.add(bug)
    _announce(session, bug, rule=RULE_REOPENED, reason=f"`{title}` was found again")
    logger.warning("escalation %s reopened: `%s` was found again", bug.external_id or bug.id, title)
    return True


def reopen_where_violated(
    session: Session, *, title: str, violating_ticket_ids: Collection[str | None]
) -> int:
    """Reopen the sweep-closed bugs of ``title`` in every workspace this pass found it in.

    Driven by the detect result, not by a new finding: a report-only invariant
    writes a finding only the first time it sees a ticket, so a condition back on
    a ticket that kept its finding would otherwise leave its bug closed.
    """
    workspaces = _workspaces_of(session, {t for t in violating_ticket_ids if t})
    if not workspaces:
        return 0
    bugs = session.exec(
        select(Ticket).where(
            col(Ticket.legacy_external_id) == f"{LEGACY_PREFIX}{title}",
            col(Ticket.workspace_id).in_(list(workspaces)),
        )
    ).all()
    return sum(reopen_if_sweep_closed(session, bug, title=title) for bug in bugs)
