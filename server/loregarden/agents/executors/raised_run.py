"""A run whose executor raises is settled with what was raised.

The executor settles every outcome it expects (`CliAgentExecutor.execute`'s
`complete_run` calls). An exception it did not expect left the run in flight:
the orchestration's run boundary blocked the *ticket* with the exception's text,
nothing touched the *run*, and the orphan sweep failed it a moment later with
`ORPHAN_OF_TERMINAL_ORCH_MESSAGE` — "Parent orchestration is already terminal;
this run was left in flight." That was the only failure the run ever carried,
so anyone diagnosing it read the sweep's words instead of the cause
(blob-sprite-studio-224, run_1f828e and run_54ab16: tmux refusing the launch).

The exception is still re-raised: every caller's boundary keeps the behaviour
it had (`BuiltinOrchestrator.execute` blocks the ticket, a parallel member is
recorded as a failed lane). What changes is that the run row is FAILED with the
real text, its error artifact filed against it, by the time they see it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from functools import wraps
from typing import Protocol

from loregarden.models.domain import AgentRun, RunStatus, Ticket
from loregarden.models.domain.status_groups import UNFINISHED_RUN_STATUSES
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.runs.run_failure import EXECUTOR_RAISED_PREFIX
from sqlmodel import Session

logger = logging.getLogger(__name__)


class _Executor(Protocol):
    session: Session


_Execute = Callable[..., AgentRun]


def raised_run_failure(exc: Exception) -> str:
    """The failure text a run carries when its executor raised `exc`."""
    return f"{EXECUTOR_RAISED_PREFIX}{type(exc).__name__}: {exc}"


def settle_raised_run(session: Session, run: AgentRun, exc: Exception) -> None:
    """Fail `run` with `exc`'s text, unless something already settled it.

    Never raises: it runs on a path that is already failing, and the caller
    re-raises the original. A settlement that fails here is logged, and the
    orphan sweep remains the backstop it always was.
    """
    try:
        if not session.is_active:
            # The exception left the transaction unusable; nothing in it can be
            # committed by anyone, so rolling it back loses nothing.
            session.rollback()
        session.refresh(run)
        if run.status not in UNFINISHED_RUN_STATUSES:
            return
        OrchestrationService(session).complete_run(
            run,
            status=RunStatus.FAILED,
            stderr=raised_run_failure(exc),
            # The caller's boundary decides what the ticket does; this only
            # makes the run say why it ended.
            advance_workflow=False,
        )
    except Exception:  # noqa: BLE001 - already failing; the original is re-raised by the caller
        logger.exception(
            "Run %s raised %s and could not be settled with it; the orphan sweep will fail it",
            run.run_code,
            type(exc).__name__,
        )


def settled_on_raise(execute: _Execute) -> _Execute:
    """Wrap an executor's `execute` so a run it raised out of is settled first."""

    @wraps(execute)
    def wrapper(
        executor: _Executor,
        run: AgentRun,
        ticket: Ticket,
        *,
        advance_workflow: bool = True,
        skip_git_branch: bool = False,
    ) -> AgentRun:
        try:
            return execute(
                executor,
                run,
                ticket,
                advance_workflow=advance_workflow,
                skip_git_branch=skip_git_branch,
            )
        except Exception as exc:
            settle_raised_run(executor.session, run, exc)
            raise

    return wrapper
