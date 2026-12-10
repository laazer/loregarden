"""A driver whose orchestration is already finished does not write to its ticket.

`run_finality` refuses a second completion of an agent run. The driver around
that run had no such check: it went on to act on the refused result. On
lg-cycles-one-2891 (2026-12-08) the reaper failed orch_10f4df's triage run at
15:37 and finished orch_10f4df; two more orchestrations then took the ticket
through spec and into test-design. At 15:55 orch_10f4df's own driver got its
run back and blocked the ticket at triage, rewriting its orchestration from
failed to blocked, and test-design's success at 16:08 landed on a blocked
ticket (lg-intervention-guards-3116).

So before a driver writes to the ticket on a stage's result, it re-reads its
orchestration's status. One that is no longer active belongs to whoever
finished it, and so does the ticket: the attempt is logged at warning and noted
on the orchestration, without replacing its verdict.
"""

from __future__ import annotations

import logging

from loregarden.models.domain import OrchestrationRun
from loregarden.models.domain.enums import utcnow
from loregarden.services.hold_line import truncate_for_storage
from loregarden.services.runs.run_concurrency import ACTIVE_ORCHESTRATION_STATUSES
from sqlmodel import Session

logger = logging.getLogger(__name__)


def driver_outlived(session: Session, orch_run: OrchestrationRun, *, attempted: str) -> bool:
    """True, with ``attempted`` recorded as refused, when ``orch_run`` is already finished.

    Re-reads the status without autoflush, so an active driver's unflushed edits
    are neither written early nor lost. A finished one's are rolled back unwritten.
    """
    with session.no_autoflush:
        session.refresh(orch_run, attribute_names=["status", "error_message"])
    if orch_run.status in ACTIVE_ORCHESTRATION_STATUSES:
        return False
    # Whatever this driver set on the session is as stale as the driver: drop it.
    session.rollback()
    note = (
        f"Late {attempted} refused at {utcnow().isoformat()}: this orchestration was "
        f"already {orch_run.status.value}, which stands."
    )
    logger.warning("Orchestration %s: %s", orch_run.run_code, note)
    orch_run.error_message = truncate_for_storage(
        f"{orch_run.error_message}\n{note}" if orch_run.error_message else note
    )
    session.add(orch_run)
    session.commit()
    return True
