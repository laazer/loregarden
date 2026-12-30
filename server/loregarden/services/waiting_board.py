"""Everything in a workspace that is waiting, and on whom (lg-living-map-3462).

The Waiting page answers "what is waiting, on what, and when do I look again?".
Five sources hold that answer, and each one lands in exactly one place:

| Source                                     | Dated               | Undated group |
|--------------------------------------------|---------------------|---------------|
| an open wait with a wake date              | its wake day        | -             |
| an open `person` wait                      | -                   | you           |
| an open `ticket` wait                      | -                   | ticket        |
| an open `external` wait                    | -                   | outside       |
| a blocked ticket only a person can clear   | -                   | you           |
| an open operator question                  | -                   | you           |
| a blocked ticket, `tickets`                | -                   | ticket        |
| unmet dependency edges                     | -                   | ticket        |

Whether a block is a person's is `blocked_on`'s answer, not a list of kinds kept
here: one that named `human_action` and `decision` left ten live tickets off the
page on 2026-12-30 (`conflict`, and `work` with no re-run left). Two blocks are
left to the row that already carries them: `answers`, by its open question, and
an agent's block held by a prerequisite, by its blocker.

Dependency edges are counted per blocking ticket: on 2026-12-22 the live
loregarden workspace held 582 open edges from 263 blockers, so one row per
dependent would bury the rest of the page.

A wake date stored at 00:00 UTC was given as a bare date (`parse_wake_at`), so
it goes out as that date (`wake_on`) for the client to put on that calendar day
in the operator's zone, rather than as an instant that lands on the day before
west of Greenwich.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Container
from datetime import datetime, timezone
from enum import StrEnum
from typing import Any

from loregarden.models.domain import Ticket, TicketDependency, TicketState, Workspace, utcnow
from loregarden.models.domain.block_kinds import BlockedOn, BlockKind
from loregarden.models.domain.enums import comparable_utc
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.models.domain.wait_tables import AwaitedPullRequestState, TicketWait, WaitKind
from loregarden.services.blocked_on import blocked_on_map
from loregarden.services.operator_questions import (
    open_workspace_questions,
    question_meta,
    question_text,
)
from loregarden.services.tickets.ticket_waits import bare_wake_date, wake_has_arrived
from sqlalchemy.orm import aliased
from sqlmodel import Session, col, select


class WaitingGroup(StrEnum):
    """Who can move an undated wait."""

    YOU = "you"
    TICKET = "ticket"
    OUTSIDE = "outside"


class WaitSource(StrEnum):
    """What a row on the page is."""

    WAIT = "wait"
    BLOCKED = "blocked"
    QUESTION = "question"
    PREREQUISITE = "prerequisite"


_UNDATED_GROUP = {
    WaitKind.PERSON: WaitingGroup.YOU,
    WaitKind.TICKET: WaitingGroup.TICKET,
    WaitKind.EXTERNAL: WaitingGroup.OUTSIDE,
    # A date wait always has a wake date, so it is never undated; kept total.
    WaitKind.DATE: WaitingGroup.YOU,
}


def _ref(ticket: Ticket) -> dict[str, str]:
    return {"id": ticket.id, "external_id": ticket.external_id, "title": ticket.title}


def _instant(value: datetime) -> str:
    return comparable_utc(value).replace(tzinfo=timezone.utc).isoformat()


def wake_on(value: datetime) -> str | None:
    """The bare date a wake date was given as, if it was given as one."""
    day = bare_wake_date(value)
    return day.isoformat() if day else None


def _undated_group(wait: TicketWait) -> WaitingGroup:
    """Who can move an undated wait. A pull request closed without merging will
    not arrive, so it is the person's."""
    if wait.pr_state is AwaitedPullRequestState.CLOSED:
        return WaitingGroup.YOU
    return _UNDATED_GROUP[wait.kind]


def _pull_request(wait: TicketWait) -> dict[str, str | None] | None:
    """The pull request a wait names and what GitHub last said of it; None for none."""
    if not wait.waits_for_pr:
        return None
    return {
        "ref": wait.waits_for_pr,
        "state": wait.pr_state.value if wait.pr_state else None,
        "url": wait.pr_url,
        "title": wait.pr_title,
        "detail": wait.pr_detail,
        "checked_at": _instant(wait.pr_checked_at) if wait.pr_checked_at else None,
    }


def _wait_row(wait: TicketWait, ticket: Ticket, awaited: Ticket | None, now: datetime) -> dict:
    due = wait.wake_at is not None and wake_has_arrived(wait.wake_at, now)
    return {
        "key": f"wait-{wait.id}",
        "source": WaitSource.WAIT.value,
        "ticket": _ref(ticket),
        "text": wait.reason,
        "wait": {
            "id": wait.id,
            "kind": wait.kind.value,
            "reason": wait.reason,
            "wake_at": _instant(wait.wake_at) if wait.wake_at else None,
            "wake_on": wake_on(wait.wake_at) if wait.wake_at else None,
            "waits_for": _ref(awaited) if awaited else None,
            "pull_request": _pull_request(wait),
            "created_at": _instant(wait.created_at),
            "overdue": due,
        },
    }


def open_waits(session: Session, workspace_id: str) -> list[tuple[TicketWait, Ticket]]:
    """Every unsettled wait on a parked ticket in the workspace, with its ticket."""
    rows = session.exec(
        select(TicketWait, Ticket)
        .join(Ticket, col(Ticket.id) == col(TicketWait.ticket_id))
        .where(
            col(TicketWait.settled_at).is_(None),
            Ticket.workspace_id == workspace_id,
            Ticket.state == TicketState.PARKED,
        )
    ).all()
    return [(wait, ticket) for wait, ticket in rows]


def _block_group(ticket: Ticket, answer: BlockedOn | None, asked: bool) -> WaitingGroup | None:
    """Where a blocked ticket goes; None when no one owes it or another row carries it."""
    if ticket.block_kind is BlockKind.TICKETS:
        return WaitingGroup.TICKET
    if ticket.block_kind is BlockKind.ANSWERS and asked:
        return None
    return WaitingGroup.YOU if answer is BlockedOn.PERSON else None


def _blocked_rows(
    session: Session, workspace_id: str, asked: Container[str]
) -> list[tuple[WaitingGroup, dict]]:
    """A row per blocked ticket the page lists; ``asked`` holds tickets with an open question."""
    tickets = list(
        session.exec(
            select(Ticket).where(
                Ticket.workspace_id == workspace_id, Ticket.state == TicketState.BLOCKED
            )
        ).all()
    )
    answers = blocked_on_map(session, tickets)
    rows: list[tuple[WaitingGroup, dict]] = []
    for ticket in tickets:
        group = _block_group(ticket, answers.get(ticket.id), ticket.id in asked)
        if group is None:
            continue
        kind = ticket.block_kind.value if ticket.block_kind else None
        rows.append(
            (
                group,
                {
                    "key": f"blocked-{ticket.id}",
                    "source": WaitSource.BLOCKED.value,
                    "ticket": _ref(ticket),
                    "text": _first_line(ticket.blocking_issues)
                    or kind
                    or "Blocked, with no reason recorded",
                    "block_kind": kind,
                },
            )
        )
    return rows


def _blockers(session: Session, workspace_id: str) -> list[tuple[Ticket, int]]:
    """Each open ticket that open tickets in this workspace wait on, with how many."""
    dependent = aliased(Ticket)
    prerequisite = aliased(Ticket)
    rows = session.exec(
        select(TicketDependency.depends_on_ticket_id)
        .join(dependent, col(dependent.id) == col(TicketDependency.ticket_id))
        .join(prerequisite, col(prerequisite.id) == col(TicketDependency.depends_on_ticket_id))
        .where(
            dependent.workspace_id == workspace_id,
            col(dependent.state).not_in(CLOSED_TICKET_STATES),
            col(prerequisite.state).not_in(CLOSED_TICKET_STATES),
        )
    ).all()
    held = Counter(rows)
    tickets = {
        t.id: t for t in session.exec(select(Ticket).where(col(Ticket.id).in_(list(held)))).all()
    }
    ranked = sorted(held.items(), key=lambda item: (-item[1], tickets[item[0]].external_id))
    return [(tickets[ticket_id], count) for ticket_id, count in ranked]


def _first_line(text: str) -> str:
    return next((line.strip() for line in text.splitlines() if line.strip()), "")


def waiting_board(
    session: Session, workspace: Workspace, *, now: datetime | None = None
) -> dict[str, Any]:
    """The Waiting page's whole answer for one workspace."""
    moment = comparable_utc(now or utcnow())
    dated: list[dict] = []
    groups: dict[WaitingGroup, list[dict]] = {group: [] for group in WaitingGroup}

    waits = open_waits(session, workspace.id)
    awaited_ids = {w.waits_for_ticket_id for w, _ in waits if w.waits_for_ticket_id}
    awaited = {
        t.id: t for t in session.exec(select(Ticket).where(col(Ticket.id).in_(awaited_ids))).all()
    }
    for wait, ticket in waits:
        row = _wait_row(wait, ticket, awaited.get(wait.waits_for_ticket_id or ""), moment)
        if wait.wake_at is not None:
            dated.append(row)
        else:
            groups[_undated_group(wait)].append(row)

    questions = open_workspace_questions(session, workspace.id)
    asked = {
        t.id: t
        for t in session.exec(
            select(Ticket).where(col(Ticket.id).in_({q.ticket_id for q in questions}))
        ).all()
    }
    for group, row in _blocked_rows(session, workspace.id, asked):
        groups[group].append(row)
    for question in questions:
        if question.ticket_id not in asked:
            continue
        groups[WaitingGroup.YOU].append(
            {
                "key": f"question-{question.id}",
                "source": WaitSource.QUESTION.value,
                "ticket": _ref(asked[question.ticket_id]),
                "text": question_meta(question).question or question_text(question),
                "approval_id": question.id,
            }
        )

    for blocker, count in _blockers(session, workspace.id):
        groups[WaitingGroup.TICKET].append(
            {
                "key": f"prerequisite-{blocker.id}",
                "source": WaitSource.PREREQUISITE.value,
                "ticket": _ref(blocker),
                "text": f"{count} open ticket{'s' if count != 1 else ''} wait for it",
                "held_count": count,
            }
        )

    dated.sort(key=lambda row: row["wait"]["wake_at"])
    return {
        "workspace": workspace.slug,
        "now": _instant(moment),
        "dated": dated,
        "overdue": sum(1 for row in dated if row["wait"]["overdue"]),
        "groups": {group.value: rows for group, rows in groups.items()},
    }
