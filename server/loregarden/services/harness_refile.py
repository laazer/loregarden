"""Re-file blocks misfiled as WORK as HARNESS, saying so in each ticket's history.

A capacity wait (`capacity_blocks`) and a gate that never ran
(`unavailable_gate_blocks`) each leave a block no agent judged the work for.
Their detectors differ; the repair does not: flip the kind, record the
decision with the reason a person reads in the ticket's history, and log it.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Sequence
from typing import Protocol

from loregarden.models.domain import BlockKind, OrchestratorDecision, Ticket
from loregarden.services.orchestrator_decisions import record_orchestrator_decision
from sqlmodel import Session

logger = logging.getLogger(__name__)


class MisfiledWorkBlock(Protocol):
    """A block filed as WORK on `stage_key` that no agent's look at the work caused."""

    @property
    def ticket(self) -> Ticket: ...

    @property
    def stage_key(self) -> str: ...


def refile_work_blocks_as_harness(
    session: Session,
    blocks: Iterable[MisfiledWorkBlock],
    ticket_ids: Sequence[str],
    *,
    because: str,
    log_cause: str,
) -> int:
    """Re-file each of `blocks` whose ticket is in `ticket_ids` as HARNESS. Commits.

    `because` finishes the history's sentence "Block on '<stage>' re-filed as
    harness: …"; `log_cause` finishes the log line's "…from work to harness: …".
    Returns how many were re-filed.
    """
    wanted = set(ticket_ids)
    refiled = 0
    for block in blocks:
        if block.ticket.id not in wanted:
            continue
        block.ticket.block_kind = BlockKind.HARNESS
        session.add(block.ticket)
        record_orchestrator_decision(
            session,
            block.ticket,
            decision=OrchestratorDecision.CLASSIFIED_BLOCK,
            stage_key=block.stage_key,
            reason=f"Block on '{block.stage_key}' re-filed as harness: {because}",
            evidence={"block_kind": BlockKind.HARNESS.value, "was": BlockKind.WORK.value},
        )
        logger.warning(
            "Re-filed %s's block on '%s' from work to harness: %s",
            block.ticket.external_id or block.ticket.id,
            block.stage_key,
            log_cause,
        )
        refiled += 1
    session.commit()
    return refiled
