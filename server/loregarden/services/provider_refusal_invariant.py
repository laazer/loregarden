"""Invariant: a provider that refused a run on its quota is marked until the reset.

`provider_fallback.plan_switch` marks the provider (`provider_unavailability`)
whenever a run, or a parallel lane, dies of an account refusal, chain or no
chain. Before that, nothing marked it: on the live database at 2026-12-11 the
Cursor runs of 2026-12-03 in blobert and loregarden had said "Your usage limits
will reset when your monthly cycle ends on 12/20/2026", and the table had no
row, so a dispatch onto Cursor in either workspace would have spawned into it.

The detector reads failed runs of the last `_WINDOW` (a quota window is at most
a month) whose stderr states a usage limit with a reset still ahead, and whose
provider has neither a live mark nor a later successful run in that workspace (a
success means the account was topped up, and the refusal no longer holds). The
repair records the mark the writer would have. Only a limit with a reset is
repaired: a refusal with no end, marked from history, would keep a provider out
until someone noticed.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    InvariantReentry,
    ProviderUnavailableCause,
    RunStatus,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.cli_settings import adapter_for_command
from loregarden.services.exit_action_ledger import stored_run_adapter
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.provider_unavailability import live_unavailability, mark_unavailable
from loregarden.services.usage_limits import UsageLimit, run_usage_limit
from sqlalchemy.orm import defer
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: How far back a refusal can still be in force: the longest window a provider
#: names is a monthly cycle.
_WINDOW = timedelta(days=35)


@dataclass(frozen=True)
class _Unmarked:
    run: AgentRun
    adapter: str
    limit: UsageLimit


def _adapter(run: AgentRun) -> str:
    return stored_run_adapter(run) or adapter_for_command(run.command or "")


def _latest_success(session: Session, since: datetime) -> dict[tuple[str, str], datetime]:
    """When each (workspace, adapter) last ran a run to success, within the window."""
    rows = session.exec(
        select(AgentRun)
        .options(defer(AgentRun.stdout), defer(AgentRun.stderr))
        .where(AgentRun.status == RunStatus.SUCCEEDED, col(AgentRun.created_at) >= since)
    ).all()
    latest: dict[tuple[str, str], datetime] = {}
    for run in rows:
        key = (run.workspace_id, _adapter(run))
        moment = run.finished_at or run.created_at
        if key not in latest or moment > latest[key]:
            latest[key] = moment
    return latest


def _unmarked(session: Session, *, now: datetime | None = None) -> list[_Unmarked]:
    """The newest unrecorded, still-running refusal per (workspace, adapter)."""
    moment = (now or utcnow()).astimezone(timezone.utc)
    # Stored timestamps are naive UTC; compare against them naive.
    since = (moment - _WINDOW).replace(tzinfo=None)
    failed = session.exec(
        select(AgentRun)
        .options(defer(AgentRun.stdout))
        .where(
            AgentRun.status == RunStatus.FAILED,
            col(AgentRun.failure_kind).in_([BlockKind.HARNESS, BlockKind.HUMAN_ACTION]),
            col(AgentRun.created_at) >= since,
        )
        .order_by(col(AgentRun.created_at).desc())
    ).all()
    successes = _latest_success(session, since)
    live: dict[str, set[str]] = {}
    found: dict[tuple[str, str], _Unmarked] = {}
    for run in failed:
        adapter = _adapter(run)
        key = (run.workspace_id, adapter)
        if not adapter or key in found:
            continue
        ended = run.finished_at or run.created_at
        limit = run_usage_limit(
            run.status, "", run.stderr or "", now=ended.replace(tzinfo=timezone.utc)
        )
        if limit is None or limit.reset_at is None or not limit.clears_on_reset:
            continue
        if limit.reset_at <= moment:
            continue
        if key in successes and successes[key] > ended:
            continue
        if run.workspace_id not in live:
            live[run.workspace_id] = set(live_unavailability(session, run.workspace_id, now=moment))
        if adapter in live[run.workspace_id]:
            continue
        found[key] = _Unmarked(run, adapter, limit)
    return list(found.values())


def unmarked_provider_refusals(session: Session) -> list[Violation]:
    """Entered when the refused run ended."""
    return [
        Violation(
            subject_id=item.run.id,
            ticket_id=item.run.ticket_id,
            entered_at=item.run.finished_at or item.run.created_at,
            detail=(
                f"{item.adapter} refused run {item.run.run_code} on a usage limit that resets "
                f"{item.limit.reset_text or item.limit.reset_at}, and workspace "
                f"{item.run.workspace_id} has no mark keeping it out until then"
            ),
        )
        for item in _unmarked(session)
    ]


def mark_unmarked_provider_refusals(session: Session, violations: Sequence[Violation]) -> int:
    """Record the mark the writer would have, ending at the provider's own reset."""
    wanted = {violation.subject_id for violation in violations}
    repaired = [item for item in _unmarked(session) if item.run.id in wanted]
    for item in repaired:
        mark_unavailable(
            session,
            workspace_id=item.run.workspace_id,
            adapter=item.adapter,
            cause=ProviderUnavailableCause.USAGE_LIMIT,
            reset_at=item.limit.reset_at,
            detail=item.limit.quote,
            run_id=item.run.id,
        )
    if repaired:
        logger.warning(
            "Marked %d provider(s) out until their stated reset, from refusals nothing "
            "recorded: %s",
            len(repaired),
            ", ".join(f"{item.adapter} ({item.run.run_code})" for item in repaired[:20]),
        )
    return len(repaired)


PROVIDER_REFUSALS_ARE_MARKED = Invariant(
    name="provider_refusals_are_marked",
    ticket="lg-protocol-executors-3263",
    statement=(
        "a provider that refused a run on a usage limit with a reset still ahead has a live "
        "provider_unavailability mark in that workspace, unless it has run since"
    ),
    detect=unmarked_provider_refusals,
    repair=mark_unmarked_provider_refusals,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 11),
    prevented_by=(
        "server/tests/test_provider_account_refusals.py"
        "::test_every_writer_of_an_account_refusal_marks_the_provider"
    ),
)
