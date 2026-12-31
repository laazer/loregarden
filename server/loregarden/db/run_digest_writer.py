"""Every ORM write that ends a run also keeps what the run did.

At the flush rather than in each writer: a stage, a chat turn, a landing repair and
an external harness each end a run in code of their own. A writer that goes around
the ORM is caught by `run_digest_store.ENDED_RUNS_HAVE_A_DIGEST`.
"""

from __future__ import annotations

import logging

from loregarden.core.transcript_compaction import compact_transcript
from loregarden.models.domain import AgentRun
from loregarden.models.domain.status_groups import TERMINAL_RUN_STATUSES
from sqlalchemy import event, inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session as OrmSession
from sqlalchemy.orm import UOWTransaction

logger = logging.getLogger(__name__)

#: `finished_at` too: `run_state` claims the status in SQL, and the ORM then only
#: sees the rest of what ended the run.
_ENDS_A_RUN = ("status", "stdout", "finished_at")


def _just_ended(session: OrmSession) -> list[AgentRun]:
    touched = [*session.new, *session.dirty]
    # isinstance: SQLAlchemy session sets hold every mapped class
    runs = [one for one in touched if isinstance(one, AgentRun)]  # py-org: allow-isinstance
    return [
        run
        for run in runs
        if run.status in TERMINAL_RUN_STATUSES
        and any(inspect(run).attrs[name].history.has_changes() for name in _ENDS_A_RUN)
    ]


@event.listens_for(OrmSession, "after_flush")
def keep_digests(session: OrmSession, _flush: UOWTransaction) -> None:
    ended = _just_ended(session)
    if not ended:
        return
    from loregarden.services.run_digest_store import keep_digest

    for run in ended:
        try:
            # As it is stored, so a digest says the same whenever it is made.
            keep_digest(session.connection(), run.id, compact_transcript(run.stdout or ""))
        except SQLAlchemyError:
            raise
        except Exception:  # the run has ended whatever its transcript holds
            logger.exception("run %s has no digest; the next pass tries again", run.run_code)
