"""Invariant: no ticket is blocked because tmux refused its stage's launch command.

A stage run is spawned in a tmux pane, and tmux refuses a `new-session` command
past ~16-20k characters (`tmux said: command too long`). The run never starts,
and the ticket blocks on a `TmuxSpawnError` that names neither the cause nor
the fix. Cursor's stage prompt was the first to do it (lg-external-harness-1488);
claude's rework resume was the second, carrying every earlier round's feedback
as a positional argument (blob-sprite-studio-224). The guard is that every
orchestrated launch sends its prompt on stdin or through a file, which
`test_claude_prompt_transport` enumerates over every invocation builder.

Reported, not repaired: the repair is a requeue, which spends a stage run, and
which ticket to spend one on is the operator's call.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum

from loregarden.models.domain import Artifact, InvariantReentry, Ticket, TicketState
from loregarden.models.domain.enums import ArtifactKind, StageBudgetArtifactKind
from loregarden.services.invariants import Invariant, Violation
from sqlmodel import Session, col, select

#: What `TmuxSpawnError` says when the pane command was over tmux's limit.
TMUX_REFUSED_LENGTH = "tmux said: command too long"

#: The day after the guard was written: the live server keeps launching the old
#: argv until it reloads on the merged build.
_GUARDED_SINCE = date(2026, 12, 9)


def _latest(session: Session, ticket: Ticket, kind: StrEnum) -> Artifact | None:
    return session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id)
        .where(Artifact.kind == kind)
        .order_by(col(Artifact.created_at).desc())
        .limit(1)
    ).first()


def _refused_since(session: Session, ticket: Ticket, since: datetime) -> Artifact | None:
    return session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id)
        .where(Artifact.kind == ArtifactKind.ERROR)
        .where(Artifact.created_at >= since)
        .where(col(Artifact.content_json).contains(TMUX_REFUSED_LENGTH))
        .order_by(col(Artifact.created_at).desc())
        .limit(1)
    ).first()


def tickets_blocked_by_a_refused_launch(session: Session) -> list[Violation]:
    """Blocked tickets whose latest stage dispatch tmux refused as too long.

    Keyed on the dispatch, not on the newest error: the run left behind by the
    failed spawn is failed a moment later as "left in flight", and that error
    is the newer of the two (26 ms on blob-sprite-studio-224's run_54ab16).
    """
    # Two queries per blocked ticket; 41 of 3 755 tickets were blocked on 2026-12-08.
    # ceiling: 500 blocked tickets — upgrade: one windowed query over artifacts
    blocked = session.exec(select(Ticket).where(Ticket.state == TicketState.BLOCKED)).all()
    violations = []
    for ticket in blocked:
        dispatch = _latest(session, ticket, StageBudgetArtifactKind.DISPATCH)
        if dispatch is None:
            continue
        refused = _refused_since(session, ticket, dispatch.created_at)
        if refused is None:
            continue
        violations.append(
            Violation(
                subject_id=ticket.id,
                ticket_id=ticket.id,
                entered_at=refused.created_at,
                detail=(
                    f"ticket {ticket.external_id} is blocked because tmux refused its stage's "
                    "launch command as too long"
                ),
            )
        )
    return violations


NO_TICKET_IS_BLOCKED_BY_A_REFUSED_LAUNCH = Invariant(
    name="no_ticket_is_blocked_by_a_refused_launch",
    ticket="blob-sprite-studio-224",
    statement="no ticket is blocked because tmux refused its stage's launch command as too long",
    detect=tickets_blocked_by_a_refused_launch,
    repair=None,
    unrepaired_action=(
        "requeue the ticket (loregarden_requeue_ticket); every orchestrated launch now "
        "sends its prompt on stdin, so the same stage starts"
    ),
    reentry=InvariantReentry.DEFECT,
    since=_GUARDED_SINCE,
    prevented_by=(
        "server/tests/test_claude_prompt_transport.py"
        "::test_no_orchestrated_launch_carries_its_prompt_in_argv"
    ),
)
