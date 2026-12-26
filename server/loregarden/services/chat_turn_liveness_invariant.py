"""Invariant: a pending chat turn names an agent process that is still running.

The restart reapers spare a turn whose agent outlived the server
(`chat_turn_survival`), which is what keeps a working turn's row — and its
`register_chat_wait` registrations — alive across a reload. Nothing in the new
server reads that agent's pipes, though, so when the process finally exits there
is no thread left to settle the row. Without this invariant a spared turn would
sit `pending` forever, and a pending assistant row disables the composer.

It also catches the turn spared on an UNKNOWN reading: `liveness` refuses to
call a pid dead when `ps` would not answer, and this is the pass that asks
again.

The repair is the boot reaper's own: it settles the row as interrupted, because
the turn's reply died with the server even though its agent kept working, and
queues a stand-in that picks the turn up (`chat_turn_resume`).

Ticket threads are covered through their run. They keep no pending row, so a
spared one was settled by nothing here and waited out its lease with no reply.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import (
    AgentRun,
    BaxterChatMessage,
    BranchTriageMessage,
    InvariantReentry,
)
from loregarden.models.domain.status_groups import IN_PROGRESS_RUN_STATUSES
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.triage_service import TRIAGE_AGENT_ID
from sqlmodel import Session, col, select


def _dead_home_turns(session: Session) -> list[BaxterChatMessage]:
    from loregarden.services.chat_turn_survival import turn_agent_is_gone

    pending = session.exec(
        select(BaxterChatMessage).where(BaxterChatMessage.status == "pending")
    ).all()
    return [turn for turn in pending if turn.run_id and turn_agent_is_gone(session, turn.run_id)]


def _dead_branch_turns(session: Session) -> list[BranchTriageMessage]:
    from loregarden.services.chat_turn_survival import turn_agent_is_gone

    pending = session.exec(
        select(BranchTriageMessage).where(BranchTriageMessage.status == "pending")
    ).all()
    return [turn for turn in pending if turn.run_id and turn_agent_is_gone(session, turn.run_id)]


def _dead_ticket_turns(session: Session) -> list[AgentRun]:
    from loregarden.services.chat_turn_survival import turn_agent_is_gone

    running = session.exec(
        select(AgentRun).where(
            AgentRun.agent_id == TRIAGE_AGENT_ID,
            col(AgentRun.ticket_id).is_not(None),
            col(AgentRun.status).in_(IN_PROGRESS_RUN_STATUSES),
        )
    ).all()
    return [run for run in running if turn_agent_is_gone(session, run.id)]


def pending_chat_turns_whose_agent_exited(session: Session) -> list[Violation]:
    """Pending chat turns whose recorded agent pid is provably gone.

    `run_id`-less turns are skipped: they never recorded a process, so this has
    nothing to test and the boot reaper already settles them.
    """
    violations = [
        Violation(
            subject_id=turn.id,
            ticket_id=None,
            entered_at=turn.created_at,
            detail=(
                f"Home chat turn {turn.id} in session {turn.session_id} is still pending; "
                f"its agent (run {turn.run_id}) has exited"
            ),
        )
        for turn in _dead_home_turns(session)
    ]
    violations.extend(
        Violation(
            subject_id=turn.id,
            ticket_id=None,
            entered_at=turn.created_at,
            detail=(
                f"Branch triage turn {turn.id} on {turn.branch} is still pending; "
                f"its agent (run {turn.run_id}) has exited"
            ),
        )
        for turn in _dead_branch_turns(session)
    )
    violations.extend(
        Violation(
            subject_id=run.id,
            ticket_id=run.ticket_id,
            entered_at=run.started_at or run.created_at,
            detail=f"Ticket chat turn {run.run_code} is still running; its agent has exited",
        )
        for run in _dead_ticket_turns(session)
    )
    return violations


def settle_chat_turns_whose_agent_exited(session: Session, violations: Sequence[Violation]) -> int:
    """Run the three restart reapers, which settle exactly these turns."""
    from loregarden.services.baxter_chat_run_service import fail_interrupted_baxter_chat_turns
    from loregarden.services.branch_triage_run_service import (
        fail_interrupted_branch_triage_turns,
    )
    from loregarden.services.triage_run_service import fail_interrupted_triage_turns

    if not violations:
        return 0
    settled = len(fail_interrupted_baxter_chat_turns(session))
    settled += len(fail_interrupted_branch_triage_turns(session))
    # Last: it fails every dead `triage` run, and the two above reply for theirs.
    settled += len(fail_interrupted_triage_turns(session))
    return settled


PENDING_CHAT_TURNS_NAME_A_LIVE_AGENT = Invariant(
    name="pending_chat_turns_name_a_live_agent",
    ticket="lg-carry-product-3340",
    statement="every pending chat turn names an agent process that is still running",
    detect=pending_chat_turns_whose_agent_exited,
    repair=settle_chat_turns_whose_agent_exited,
    reentry=InvariantReentry.EXPECTED,
    expected_because=(
        "a restart spares the turns whose agent outlived it, and nothing in the new server "
        "reads that agent's pipes, so the row sits pending from the moment the process exits "
        "until this pass settles it"
    ),
    since=date(2026, 12, 15),
)
