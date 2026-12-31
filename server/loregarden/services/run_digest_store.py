"""Keeping each ended run's digest: written as it ends, and for the runs that have none.

`db/run_digest_writer` calls `keep_digest` on the flush that ends a run. The
invariant here reads the rest: the runs from before digests, a run ended by a
writer that goes around the ORM, and every run again when `DIGEST_VERSION` or a
built-in guard changes.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import date

from loregarden.models.domain import AgentRun, InvariantReentry
from loregarden.models.domain.run_digest_tables import AgentRunDigest
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from loregarden.services.agent_rules.guard_judging import SHELL_GUARDS, guard_version
from loregarden.services.agent_rules.past_runs import read_guards
from loregarden.services.agent_rules.run_digest import DIGEST_VERSION, digest_values
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.sandbox_endpoint import SandboxMcpUrlError
from pydantic import ValidationError
from sqlalchemy import Connection
from sqlalchemy.dialects.sqlite import insert
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Runs read per reconcile pass. A run costs about 4 ms, nearly all of it reading its
#: transcript, so a pass is a few seconds and the 12,061 runs there were on
#: 2026-12-30 take 25 passes.
REPAIR_BATCH = 500


def keep_digest(connection: Connection, run_id: str, stdout: str) -> None:
    """Write what the run did, over what was kept before."""
    values = digest_values(stdout)
    statement = insert(AgentRunDigest).values(run_id=run_id, **values)
    connection.execute(
        statement.on_conflict_do_update(index_elements=["run_id"], set_=dict(values))
    )


def _stale_judgements(session: Session) -> list[str]:
    """The kept guard answers that some guard, as it is now, did not give."""
    current: dict[str, str] = {}
    for guard in SHELL_GUARDS:
        try:
            current[guard.value] = guard_version(guard)
        except SandboxMcpUrlError as exc:
            logger.warning("%s cannot be judged by this process: %s", guard.value, exc)
    stale: list[str] = []
    for text in session.exec(select(AgentRunDigest.guards_json).distinct()).all():
        try:
            kept = read_guards(text)
        except ValidationError:
            stale.append(text)
            continue
        if any(kept.get(name, ("", False))[0] != version for name, version in current.items()):
            stale.append(text)
    return stale


def runs_without_a_digest(session: Session) -> list[Violation]:
    """Ended runs whose digest is missing, or was written by other code than this."""
    usable = (
        select(AgentRunDigest.run_id)
        .where(AgentRunDigest.digest_version == DIGEST_VERSION)
        .where(col(AgentRunDigest.guards_json).not_in(_stale_judgements(session)))
    )
    rows = session.exec(
        select(AgentRun.id, AgentRun.finished_at)
        .where(col(AgentRun.status).in_(tuple(TERMINAL_RUN_STATUSES)))
        .where(col(AgentRun.id).not_in(usable))
    ).all()
    return [
        Violation(
            subject_id=run_id,
            ticket_id=None,
            entered_at=finished_at,
            detail="what this run did is not recorded, so no rule is judged on it",
        )
        for run_id, finished_at in rows
    ]


def digest_runs(session: Session, violations: Sequence[Violation]) -> int:
    """Read up to `REPAIR_BATCH` transcripts, then write what they said together."""
    kept: list[dict[str, str | int | bool]] = []
    for violation in violations[:REPAIR_BATCH]:
        stdout = session.exec(
            select(AgentRun.stdout).where(AgentRun.id == violation.subject_id)
        ).first()
        if stdout is None:
            continue
        try:
            kept.append({"run_id": violation.subject_id, **digest_values(stdout)})
        except Exception:  # one unreadable transcript must not hold back the others
            logger.exception("run %s could not be read for its digest", violation.subject_id)
    for values in kept:
        rest = {name: value for name, value in values.items() if name != "run_id"}
        session.execute(
            insert(AgentRunDigest)
            .values(**values)
            .on_conflict_do_update(index_elements=["run_id"], set_=rest)
        )
    session.commit()
    return len(kept)


ENDED_RUNS_HAVE_A_DIGEST = Invariant(
    name="ended_runs_have_a_digest",
    ticket="lg-agent-studio-3571",
    statement="every ended run has a current record of what it did",
    detect=runs_without_a_digest,
    repair=digest_runs,
    reentry=InvariantReentry.EXPECTED,
    since=date(2026, 12, 30),
    expected_because=(
        "changing a built-in guard or what is read from a transcript makes every "
        "kept digest out of date at once, and each is then read again"
    ),
)
