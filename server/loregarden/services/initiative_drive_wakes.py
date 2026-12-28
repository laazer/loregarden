"""The record of Drive's wakes: what woke the thread, what it moved, what changed.

`services.initiative_drive` decides when to wake and starts the turn. This
module holds what both the turn runner and the thread's snapshot need from a
wake without importing the runner: the ledger counts progress is judged on,
the prompt a wake's turn is given, settling a wake when its turn ends, and the
views the thread renders as compact activity rows.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable

from loregarden.config import settings
from loregarden.core.timestamps import as_utc
from loregarden.models.domain import (
    BaxterChatMessage,
    BaxterChatScope,
    BaxterChatSession,
    DriveCondition,
    DriveLedgerCounts,
    DriveTrigger,
    DriveView,
    DriveWakeOutcome,
    DriveWakeView,
    InitiativeDriveWake,
    InitiativePlan,
    NodeStatus,
    Ticket,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.initiative_schemas import DoneLedgerView
from loregarden.services.initiative_done_ledger import done_ledger
from loregarden.services.initiative_graph import build_plan
from loregarden.services.initiative_service import load_initiative
from pydantic import TypeAdapter, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

_CONDITIONS = TypeAdapter(list[DriveCondition])

#: Verbs of a loregarden tool that reads, for a tool the operation registry does not hold.
_READ_VERBS = ("get_", "list_", "read_", "search_", "fetch_")

#: Shell commands that change something outside the checkout: a push, a PR, the queue.
_SHELL_MOVES = ("git push", "gh pr create", "gh pr merge", "loregarden-cli.sh mcp call")


def ledger_counts(ledger: DoneLedgerView) -> DriveLedgerCounts:
    by_status = ledger.open_by_status
    return DriveLedgerCounts(
        settled=len(ledger.on_base) + len(ledger.dropped),
        total=ledger.total,
        off_main=len(ledger.landed_not_on_base) + len(ledger.done_not_landed),
        stuck=len(by_status.get(NodeStatus.BLOCKED, []))
        + len(by_status.get(NodeStatus.NEEDS_PERSON, [])),
        ready=len(by_status.get(NodeStatus.READY, [])),
        finished=ledger.finished,
    )


def current_ledger(session: Session, initiative_id: str) -> DoneLedgerView:
    initiative = load_initiative(session, initiative_id)
    return done_ledger(session, build_plan(session, initiative, now=utcnow()))


def _is_write_tool(name: str) -> bool:
    # Imported here: the operation registry imports the initiative plan service,
    # which imports this module for `drive_view`.
    from loregarden.mcp.operation_tools import OPERATION_TOOLS  # noqa: PLC0415
    from loregarden.services.operations.call import OPERATIONS  # noqa: PLC0415
    from loregarden.services.operations.spec import Effect  # noqa: PLC0415

    bare = name.rsplit("__", 1)[-1]
    operation_id = OPERATION_TOOLS.get(bare)
    if operation_id is not None:
        return OPERATIONS[operation_id].effect is Effect.WRITE
    return bare.startswith("loregarden_") and not bare.removeprefix("loregarden_").startswith(
        _READ_VERBS
    )


def moves_from(transcript: str) -> list[str]:
    """The write tool calls in a turn's thinking transcript, in order.

    The transcript marks each tool call as a line ``· <tool> · <target>``
    (`chat_thinking.ChatTurnThinkingSink._add_event`). A move is a loregarden
    write (by the operation registry's effect), an edit to a file, or a shell
    command that pushes, opens or merges a PR. Reads are not moves. The
    transcript keeps its tail (`MAX_THINKING_CHARS`), so a long turn's earliest
    calls can be missing; the reply's own summary still names them.
    """
    moves: list[str] = []
    for line in transcript.splitlines():
        if not line.startswith("· "):
            continue
        label = line[2:].strip()
        name, _, target = label.partition(" · ")
        bare = name.rsplit("__", 1)[-1]
        if _is_write_tool(name):
            moves.append(f"{bare.removeprefix('loregarden_')} {target}".strip())
        elif bare in ("Edit", "Write", "MultiEdit") and target:
            moves.append(f"edit {target}")
        elif bare == "Bash" and any(
            target.startswith(cmd) or cmd in target for cmd in _SHELL_MOVES
        ):
            moves.append(target)
    return moves


def _counts(raw: str) -> DriveLedgerCounts | None:
    if not raw or raw == "{}":
        return None
    try:
        return DriveLedgerCounts.model_validate_json(raw)
    except ValidationError:
        logger.warning("Drive wake ledger counts did not parse: %r", raw[:200])
        return None


def wake_conditions(wake: InitiativeDriveWake) -> list[DriveCondition]:
    try:
        return _CONDITIONS.validate_json(wake.conditions_json)
    except ValidationError:
        logger.warning("Drive wake %s conditions did not parse", wake.id)
        return []


def wake_view(wake: InitiativeDriveWake) -> DriveWakeView:
    return DriveWakeView(
        id=wake.id,
        trigger=wake.trigger,
        conditions=wake_conditions(wake),
        outcome=wake.outcome,
        moves=list(json.loads(wake.moves_json or "[]")),
        ledger_before=_counts(wake.ledger_before_json),
        ledger_after=_counts(wake.ledger_after_json),
        note=wake.note,
        created_at=as_utc(wake.created_at),
        settled_at=as_utc(wake.settled_at) if wake.settled_at else None,
    )


def wake_views_by_message(session: Session, message_ids: Iterable[str]) -> dict[str, dict]:
    """Each wake reply's activity row, keyed by its assistant message id."""
    ids = list(message_ids)
    if not ids:
        return {}
    rows = session.exec(
        select(InitiativeDriveWake).where(col(InitiativeDriveWake.assistant_message_id).in_(ids))
    ).all()
    return {
        row.assistant_message_id: wake_view(row).model_dump(mode="json")
        for row in rows
        if row.assistant_message_id
    }


def latest_wake(session: Session, initiative_id: str) -> InitiativeDriveWake | None:
    return session.exec(
        select(InitiativeDriveWake)
        .where(InitiativeDriveWake.initiative_id == initiative_id)
        .order_by(col(InitiativeDriveWake.created_at).desc())
        .limit(1)
    ).first()


def wake_for_run(session: Session, run_id: str) -> InitiativeDriveWake | None:
    return session.exec(
        select(InitiativeDriveWake).where(InitiativeDriveWake.run_id == run_id).limit(1)
    ).first()


def drive_is_off_for(session: Session, root_run_id: str) -> bool:
    """Whether a Drive wake started this turn, and Drive has been turned off since."""
    wake = wake_for_run(session, root_run_id)
    if wake is None:
        return False
    plan = session.get(InitiativePlan, wake.initiative_id)
    return plan is None or not plan.drive


#: Conditions named per trigger before "and N more". The first wake after Drive
#: goes on names every stall already present: on init-pre-tinkercg-3
#: (2026-12-12) that was 37 done items with no landing recorded at once.
NAMED_PER_TRIGGER = 8


def condition_lines(conditions: list[DriveCondition]) -> list[str]:
    """The conditions as prompt lines, at most `NAMED_PER_TRIGGER` per trigger."""
    lines: list[str] = []
    for trigger in DriveTrigger:
        group = [c for c in conditions if c.trigger is trigger]
        lines.extend(f"- {c.label}" for c in group[:NAMED_PER_TRIGGER])
        more = len(group) - NAMED_PER_TRIGGER
        if more > 0:
            lines.append(f"- and {more} more like these ({trigger.value})")
    return lines


def wake_turn_content(session: Session, wake: InitiativeDriveWake) -> str:
    """What the woken turn is given in place of an operator message."""
    initiative = session.get(Ticket, wake.initiative_id)
    title = initiative.title if initiative else wake.initiative_id
    lines = [
        f"[Drive] The control plane woke this thread: {title} stalled. The operator did not "
        "send a message; they turned Drive on so you would act on stalls like this one.",
        "What changed:",
        *condition_lines(wake_conditions(wake)),
        "",
        "Re-read the done ledger, then work the drive posture: take every move you may take "
        "without asking, wait on what you start, and end with the four lines. Keep the reply "
        "short; the thread shows it as an activity row.",
    ]
    return "\n".join(lines)


def settle_drive_wake(
    session: Session, wake: InitiativeDriveWake, *, failed: bool, transcript: str = ""
) -> InitiativeDriveWake:
    """Close a running wake: its moves, the ledger now, and whether that moved."""
    if wake.outcome is not DriveWakeOutcome.RUNNING:
        return wake
    after = ledger_counts(current_ledger(session, wake.initiative_id))
    before = _counts(wake.ledger_before_json)
    wake.moves_json = json.dumps(moves_from(transcript))
    wake.ledger_after_json = after.model_dump_json()
    if failed:
        wake.outcome = DriveWakeOutcome.FAILED
    elif before is not None and after.improved_on(before):
        wake.outcome = DriveWakeOutcome.PROGRESS
    else:
        wake.outcome = DriveWakeOutcome.NO_PROGRESS
    wake.settled_at = utcnow()
    session.add(wake)
    session.commit()
    return wake


def settle_wake_for_reply(
    session: Session, assistant: BaxterChatMessage, *, failed: bool, transcript: str
) -> None:
    """Called as a turn's reply settles; a reply no wake started is left alone.

    A failure here leaves the wake running. It is logged, and the next drive
    tick settles it (`initiative_drive.settle_orphaned_wakes`), because the
    reply it waits on is no longer pending.
    """
    if not assistant.run_id:
        return
    wake = wake_for_run(session, assistant.run_id)
    if wake is None:
        return
    try:
        settle_drive_wake(session, wake, failed=failed, transcript=transcript)
    except Exception:
        session.rollback()
        logger.exception(
            "Drive wake %s did not settle with its turn; the next drive tick settles it", wake.id
        )


def triage_thread(session: Session, initiative_id: str) -> BaxterChatSession | None:
    """The thread Drive wakes: the newest global thread focused on the initiative."""
    return session.exec(
        select(BaxterChatSession)
        .where(
            BaxterChatSession.initiative_id == initiative_id,
            BaxterChatSession.scope == BaxterChatScope.GLOBAL,
        )
        .order_by(col(BaxterChatSession.updated_at).desc())
        .limit(1)
    ).first()


def drive_view(session: Session, initiative: Ticket, plan: InitiativePlan | None) -> DriveView:
    last = latest_wake(session, initiative.id)
    return DriveView(
        enabled=bool(plan and plan.drive),
        stopped_reason=plan.drive_stopped_reason if plan else "",
        has_thread=triage_thread(session, initiative.id) is not None,
        available=not settings.sandbox and settings.autopilot_interval_seconds > 0,
        last_wake=wake_view(last) if last is not None else None,
    )
