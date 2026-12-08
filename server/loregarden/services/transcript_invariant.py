"""Invariant: no stored run transcript is larger than the compaction bound.

`agent_runs.stdout` reached 6.8 GB of a 10.5 GB database before its writes were
compacted (`models.domain.transcript_column`). The guard is the column type,
so a violation means a write went around the ORM, or a row predates the guard.

Detection reads `octet_length(stdout)`, which SQLite answers from the record
header without loading the value: 0.36 s over all 7,847 live rows, against a
full read of 6.8 GB for anything that looks at the text.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date

from loregarden.core.transcript_compaction import MAX_TRANSCRIPT_BYTES, compact_transcript
from loregarden.models.domain import AgentRun, InvariantReentry, RunStatus
from loregarden.services.invariants import Invariant, Violation
from sqlalchemy import func, select
from sqlmodel import Session, col

#: Rows compacted per reconcile pass, one commit each. A row reads up to ~17 MB
#: and writes back under 1 MB, so a pass stays a few seconds and adds little to
#: the WAL; the 2,309-row backlog of 2026-12-07 clears in ~47 passes (~24 min).
REPAIR_BATCH = 50

#: A run still writing its transcript is left alone: its writer owns the row.
_SETTLED = (RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED)


def oversized_transcripts(session: Session) -> list[Violation]:
    """Settled runs whose stored stdout is over `MAX_TRANSCRIPT_BYTES`."""
    size = func.octet_length(AgentRun.stdout)
    rows = session.execute(
        select(
            col(AgentRun.id),
            col(AgentRun.ticket_id),
            col(AgentRun.run_code),
            col(AgentRun.finished_at),
            size,
        )
        .where(col(AgentRun.status).in_(_SETTLED))
        .where(size > MAX_TRANSCRIPT_BYTES)
        .order_by(col(AgentRun.finished_at))
    ).all()
    return [
        Violation(
            subject_id=run_id,
            ticket_id=ticket_id,
            entered_at=finished_at,
            detail=f"{run_code}: stdout is {nbytes:,} bytes (bound {MAX_TRANSCRIPT_BYTES:,})",
        )
        for run_id, ticket_id, run_code, finished_at, nbytes in rows
    ]


def compact_oversized_transcripts(session: Session, violations: Sequence[Violation]) -> int:
    """Rewrite up to `REPAIR_BATCH` of them through the compacting column type."""
    repaired = 0
    for violation in violations[:REPAIR_BATCH]:
        run = session.get(AgentRun, violation.subject_id)
        if run is None or run.status not in _SETTLED:
            continue
        # Compacted here as well as at the bind: assigning the stored value
        # back unchanged would be no change to the ORM, and no UPDATE.
        run.stdout = compact_transcript(run.stdout)
        session.add(run)
        session.commit()
        repaired += 1
    return repaired


STORED_TRANSCRIPTS_ARE_BOUNDED = Invariant(
    name="stored_transcripts_are_bounded",
    ticket="lg-workflow-integrity-3066",
    statement=(
        "no settled agent run stores a stdout transcript larger than "
        f"{MAX_TRANSCRIPT_BYTES:,} bytes"
    ),
    detect=oversized_transcripts,
    repair=compact_oversized_transcripts,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 8),
    prevented_by=(
        "server/tests/test_transcript_compaction.py"
        "::test_every_orm_write_of_stdout_is_compacted_and_bounded"
    ),
)
