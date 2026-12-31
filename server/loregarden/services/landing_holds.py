"""Whether a failed landing is still the machine's, and the record of it while it is.

The rule every landing failure on a tree goes through before it may become an
inbox card: **a person is asked only once the machine has no move left.** The
two writers that end a landing (`tree_publish_scheduler.report_publish_failure`
and `merge_queue_reports.report_stopped`) describe the failure and call `hold`.
"" back means it is held, and `landing_repairs` owns it; anything else is why
the machine is done, which is what the card says.

Two moves, told apart by whether anything was judged:

- **repair**: the merged result was tested and is red, or does not merge. The
  repair agent gets the same turn a conflicted tree gets
  (`integration_merge_agent`), under the same switch and per-tip budget. In
  December that turn fixed 70 of the 89 it got to try. A fix moves the tip and
  so earns a fresh per-tip budget; `TURNS_PER_DAY` bounds the root across tips.
- **retry**: nothing was judged (a full host, a killed suite, a crash). The same
  step runs again after a doubling wait. Past `RETRIES_BEFORE_A_PERSON` in a row
  a person is told as well, and the retries go on: the machine may recover first.

A suite that was red on a host at its limit, or that stopped itself on a timeout,
is in doubt (`VerifyOutcome.in_doubt`): a retry that carries its output. It earns
one, and a second red at the same tip is a repair.

Kept free of the scheduler, the queue and the merge agent, so each can import it.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from loregarden.models.domain import (
    LandingHold,
    LandingHoldAction,
    LandingHoldSource,
    Ticket,
    Workspace,
)
from loregarden.models.domain.enums import comparable_utc, utcnow
from loregarden.services.integration_merge_budget import (
    harness_failures,
    harness_retry_at,
    refused_turns,
    turn_report,
    turns_spent_refusal,
)
from sqlmodel import Session

logger = logging.getLogger(__name__)

#: The wait after the first unjudged failure; it doubles after each next one.
RETRY_BASE = timedelta(minutes=15)
RETRY_CAP = timedelta(hours=6)
#: Unjudged failures in a row, of the landing or of its repair turn, before a
#: person is told: about two hours, which outlasts a busy host and not a broken one.
RETRIES_BEFORE_A_PERSON = 4


@dataclass(frozen=True)
class LandingFailure:
    """One failed landing, described by the writer that saw it."""

    source: LandingHoldSource
    action: LandingHoldAction
    branch: str
    tip: str
    #: The failure in the card's words.
    detail: str
    failing: str = ""
    files: tuple[str, ...] = ()
    entry_id: str = ""


def failure_of(held: LandingHold) -> LandingFailure:
    """The failure ``held`` records, to hold again or to put on a card."""
    return LandingFailure(
        source=held.source,
        action=held.action,
        branch=held.branch,
        tip=held.tip,
        detail=held.detail,
        failing=held.failing,
        files=tuple(json.loads(held.files_json)),
        entry_id=held.entry_id,
    )


def hold(session: Session, workspace: Workspace, root: Ticket, failure: LandingFailure) -> str:
    """Keep ``failure`` for the machine; "" when it is held, else why a person is needed.

    A failure whose turns are spent leaves no row: its card owns the tip. One
    that only keeps not running leaves both, so it still heals by itself.
    """
    if not failure.tip:
        return "the failure names no branch tip to retry or repair"
    if _red_again(session, root, failure):
        failure = replace(failure, action=LandingHoldAction.REPAIR)
    if failure.action is LandingHoldAction.RETRY:
        return defer(session, workspace, root, failure, failure.detail[:500])
    needs_person = person_needed(session, workspace, root, branch_sha=failure.tip)
    if turns_spent_refusal(session, workspace, root, branch_sha=failure.tip):
        release(session, root)
        return needs_person
    due = harness_retry_at(session, root, branch_sha=failure.tip) or utcnow()
    _write(session, workspace, root, failure, tries=0, first_at=None, due_at=due)
    return needs_person


def _red_again(session: Session, root: Ticket, failure: LandingFailure) -> bool:
    """Whether ``failure`` is in doubt and this tip was already red: its rerun is spent."""
    if failure.action is not LandingHoldAction.RETRY or not failure.failing:
        return False
    before = held_for(session, root, failure.tip)
    return before is not None and before.source is failure.source and bool(before.failing)


def defer(
    session: Session, workspace: Workspace, root: Ticket, failure: LandingFailure, why: str
) -> str:
    """Hold ``failure`` for another go after a doubling wait; "" until it has had enough.

    For a move that ended with nothing judged. The row stays past the point a
    person is told, so the retries go on beside the card.
    """
    before = session.get(LandingHold, root.id)
    same = before is not None and (before.source, before.action, before.tip) == (
        failure.source,
        failure.action,
        failure.tip,
    )
    tries = (before.tries if same and before else 0) + 1
    _write(
        session,
        workspace,
        root,
        failure,
        tries=tries,
        first_at=before.first_at if same and before else None,
        due_at=utcnow() + min(RETRY_BASE * 2 ** (tries - 1), RETRY_CAP),
    )
    if tries > RETRIES_BEFORE_A_PERSON:
        return f"it could not run {tries} times in a row, and is still being retried: {why}"
    return ""


def person_needed(session: Session, workspace: Workspace, root: Ticket, *, branch_sha: str) -> str:
    """Why the repair turn cannot settle this tip without a person; "" while it may.

    `merge_turn_refusal` answers "may a turn start now", which a backoff refuses
    too. Filing a card on that answer put a person in front of a conflict the
    next attempt resolved two minutes later, six times in two weeks.
    """
    spent = turns_spent_refusal(session, workspace, root, branch_sha=branch_sha)
    if spent:
        refused = refused_turns(session, root, branch_sha=branch_sha)
        return f"{spent}\n\nThe last one: {turn_report(refused[-1])}" if refused else spent
    unable = harness_failures(session, root, branch_sha=branch_sha)
    if len(unable) >= RETRIES_BEFORE_A_PERSON:
        return (
            f"the repair turn could not start {len(unable)} times in a row, and is still being "
            f"retried: {unable[-1].stderr[:500]}"
        )
    return ""


def _write(
    session: Session,
    workspace: Workspace,
    root: Ticket,
    failure: LandingFailure,
    *,
    tries: int,
    first_at: datetime | None,
    due_at: datetime,
) -> None:
    # One row a tree: merge replaces what it held, or adds the first.
    session.merge(
        LandingHold(
            root_id=root.id,
            workspace_id=workspace.id,
            source=failure.source,
            action=failure.action,
            branch=failure.branch,
            tip=failure.tip,
            entry_id=failure.entry_id,
            detail=failure.detail,
            failing=failure.failing,
            files_json=json.dumps(list(failure.files)),
            tries=tries,
            first_at=first_at or utcnow(),
            due_at=due_at,
        )
    )
    session.commit()
    logger.warning(
        "Landing of %s at %s failed and is held for a %s, due %s: %s",
        failure.branch,
        failure.tip[:12],
        failure.action.value,
        due_at,
        failure.detail[:300],
    )


def repair_note(session: Session, root: Ticket) -> str:
    """What is owed for ``root``'s failed landing, for its tickets' pages; "" for nothing."""
    row = session.get(LandingHold, root.id)
    if row is None:
        return ""
    step = "publish" if row.source is LandingHoldSource.PUBLISH else "merge queue run"
    due = comparable_utc(row.due_at)
    when = f" after {due:%H:%M} UTC" if due > utcnow() else " now"
    owed = (
        f"an agent repairs the branch{when}"
        if row.action is LandingHoldAction.REPAIR
        else f"{_why_again(row)}, and it runs again{when}"
    )
    return f"The last {step} failed; {owed}.\n\n{row.detail}"


def _why_again(row: LandingHold) -> str:
    if row.failing:
        return "the machine was too busy, or a time limit cut it short"
    return "nothing was judged"


def held_for(session: Session, root: Ticket, tip: str) -> LandingHold | None:
    """The hold that answers for ``tip``, if there is one."""
    row = session.get(LandingHold, root.id)
    return row if row is not None and row.tip == tip else None


def release(session: Session, root: Ticket, *, source: LandingHoldSource | None = None) -> bool:
    """Forget ``root``'s hold: its landing went through, or a card has it now.

    ``source`` limits it to that leg's hold: a publish that ends well says
    nothing about the queue entry a turn is still owed for.
    """
    row = session.get(LandingHold, root.id)
    if row is None or (source is not None and row.source is not source):
        return False
    session.delete(row)
    session.commit()
    return True
