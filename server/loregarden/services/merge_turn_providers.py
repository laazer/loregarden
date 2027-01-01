"""Which provider an integration merge turn runs on, and the next one when it is refused.

A stage run that meets a provider's limit ends, and its stage is dispatched again
on the next provider in the workspace's chain (`runs.run_provider_recovery`). A
merge turn has no stage to re-arm, so it asked for the workspace's own provider
and nothing else: on 2027-01-01 the two turns owed to loregarden#1699 died on
Cursor's monthly limit and the next was held until 21 January, while every stage
run in the same workspace had moved to Codex. The turn moves on inside itself
instead, in the checkout it already has and on the same run row.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable

from loregarden.models.domain import AgentRun, CliAdapter, RunStatus, Workspace
from loregarden.services.cli_settings import apply_runtime_overrides
from loregarden.services.provider_fallback import (
    RuntimeChoice,
    choice_for_run,
    classify_refusal,
    clear_tried,
    exhausted_message,
    plan_switch,
    stamp_provider_switch,
)
from sqlmodel import Session

logger = logging.getLogger(__name__)


def run_on_available_provider(
    session: Session,
    workspace: Workspace,
    run: AgentRun,
    turn: Callable[[Workspace, str], str],
) -> str:
    """Call ``turn(workspace, adapter)`` on the first provider that will take it.

    A refusal that is the provider's (a limit, a failed sign-in, a missing CLI) is
    marked for the workspace and the turn starts again on the next provider. Any
    other failure is the turn's own and raises at once, as does the last refusal
    when no provider is left. Each refusal excludes a provider, so this ends.
    """
    try:
        while True:
            choice = choice_for_run(session, run, workspace, CliAdapter.DEFAULT)
            stamp_provider_switch(session, run, choice)
            try:
                return turn(_with_entry_pins(session, workspace, choice), choice.adapter)
            except TimeoutError:
                # The agent had its time on the merge; what it staged still counts.
                raise
            except (OSError, RuntimeError) as exc:
                if not _another_provider_is_left(session, workspace, run, choice.adapter, exc):
                    raise
    finally:
        # The providers tried are this turn's own record: the next turn asks afresh.
        clear_tried(session, run.ticket_id, run.stage_key)


def _with_entry_pins(session: Session, workspace: Workspace, choice: RuntimeChoice) -> Workspace:
    """``workspace`` carrying the chain entry's own model and effort, when it names them."""
    pins = {f"{choice.adapter}_model": choice.model, f"{choice.adapter}_effort": choice.effort}
    named = {field: value for field, value in pins.items() if value}
    if named:
        # The marks above committed, which expires the row, and `model_dump` copies
        # an expired row as an empty one.
        session.refresh(workspace)
    return apply_runtime_overrides(workspace, json.dumps(named))


def _another_provider_is_left(
    session: Session, workspace: Workspace, run: AgentRun, adapter: str, failure: Exception
) -> bool:
    """Record ``failure`` if it is ``adapter`` refusing; True when the chain has another."""
    refusal = classify_refusal(
        run,
        adapter=adapter,
        status=RunStatus.FAILED,
        stdout="",
        stderr=str(failure),
        report=None,
    )
    if refusal is None:
        return False
    plan = plan_switch(
        session,
        workspace=workspace,
        ticket_id=run.ticket_id,
        ticket_adapter=CliAdapter.DEFAULT,
        run=run,
        from_adapter=adapter,
        refusal=refusal,
    )
    if plan is None:
        return False
    if not plan.next_adapter:
        logger.warning("Merge turn %s: %s", run.run_code, exhausted_message(plan, run.stage_key))
        return False
    return True


__all__ = ["run_on_available_provider"]
