"""The scenario's provider fallback chain: what Settings → Agent runtime and a
switched run's Timeline row show.

**Measured 2026-12-06 (live, read-only, last 30 days):** 66 of 226 failed runs
carry usage-limit text, 52 on Codex (`gpt-5.6-terra`, 7 tickets) and 13 on
Cursor `Auto` (3 tickets). Of 10 workspaces, 4 pin `claude`, 1 `codex`, 5 none.
No chain exists yet (the feature is new), so its length is the ticket's
expectation, 2-4 entries, and the scenario draws 3 behind a Claude workspace:
Codex, then Cursor, then LM Studio. It marks the two providers live data says
refuse most, each the way it refuses: Codex out of quota with a reset time, and
Cursor not signed in, which names none. One worked-ticket retry is drawn as the
run that moved off Codex, so the Timeline fixture holds one switch badge among
ordinary attempts. Re-measure once chains are in use.

Split from `prod_shape` (near its size cap); `build_prod_shape` calls it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import timedelta

from sqlmodel import Session, col, select

from loregarden.models.domain import (
    AgentRun,
    ProviderUnavailableCause,
    RunStatus,
    Workspace,
    utcnow,
)
from loregarden.services.provider_unavailability import mark_unavailable

#: The workspace's own provider first, then the chain.
BASE_ADAPTER = "claude"
CHAIN = (
    {"adapter": "codex", "model": "gpt-5.6-terra", "effort": ""},
    {"adapter": "cursor", "model": "", "effort": ""},
    {"adapter": "lmstudio", "model": "", "effort": ""},
)
#: A Codex weekly window, a few hours from the build.
QUOTA_RESET = timedelta(hours=5)


def add_fallback_shape(
    session: Session,
    workspace_id: str,
    worked_run_id: Callable[[int], str],
) -> int:
    """Give the workspace its chain and marks, and stamp one worked retry as a
    switch. Returns how many runs read as switched (idempotent by id)."""
    workspace = session.get(Workspace, workspace_id)
    workspace.cli_adapter = BASE_ADAPTER
    workspace.cli_fallback_chain_json = json.dumps(list(CHAIN))
    session.add(workspace)
    session.commit()
    mark_unavailable(
        session,
        workspace_id=workspace_id,
        adapter="codex",
        cause=ProviderUnavailableCause.USAGE_LIMIT,
        reset_at=utcnow() + QUOTA_RESET,
        detail="You've hit your usage limit.",
    )
    mark_unavailable(
        session,
        workspace_id=workspace_id,
        adapter="cursor",
        cause=ProviderUnavailableCause.AUTH_FAILURE,
        reset_at=None,
        detail="Authentication required. Please run 'cursor-agent login' first.",
    )
    first = session.get(AgentRun, worked_run_id(0))
    runs = session.exec(
        select(AgentRun)
        .where(AgentRun.ticket_id == first.ticket_id)
        .order_by(col(AgentRun.created_at), col(AgentRun.id))
    ).all()
    # The first attempt that follows a failed one on its own stage: the retry a
    # Codex limit would have moved onto Claude.
    previous: dict[str, AgentRun] = {}
    for run in runs:
        before = previous.get(run.stage_key)
        if before is not None and before.status is RunStatus.FAILED:
            run.fallback_from_adapter = "codex"
            run.fallback_to_adapter = BASE_ADAPTER
            run.fallback_cause = ProviderUnavailableCause.USAGE_LIMIT
            session.add(run)
            session.commit()
            return 1
        previous[run.stage_key] = run
    return 0


__all__ = ["BASE_ADAPTER", "CHAIN", "add_fallback_shape"]
