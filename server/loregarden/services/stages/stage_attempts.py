"""Counted stage attempts for one piece — the numerator of a cycle.

`lg-cycles-one-2852` AC1. The rule, in one line:

    counted attempts of a stage = max over that stage's agents
                                  of that agent's counted run count on it

Max-over-agents is what makes four review lanes in one round **one** trip
through `review` rather than four, without reading `dispatch_key` — which is
empty on 5270 of 6861 live rows, so a round-grouping rule built on it would
work on new tickets and silently under-count every historical rerun.

What does not count, and why (measured on the live database):

* a run whose stage is not in *this* piece's workflow — `stage_key` is never
  empty, so chat turns arrive as ``home-chat`` and other templates contribute
  ``survey``, ``learning``, ``script_review``. Emptiness cannot be the filter;
  membership is;
* an ask run (`asked_by_run_id`), which answers an earlier stage rather than
  attempting its own — 5 live rows, real and tiny;
* a run that never got to do the work: FAILED *with* `failure_kind=harness`
  (376 live rows), or `usage_status=not_run` (59). An INTERRUPTED run did the
  work and counts. Both halves of the harness conjunction matter —
  `failure_kind` is only meaningful on a FAILED row, and a FAILED run with no
  kind recorded is unknown, which is not harness.

A grouped run (`agent_group_key`) counts one attempt per covered stage key
**that this piece's workflow has**. Declared unexercised: that column is
non-empty on 0 of 6861 live rows, so the rule rests on the column's docstring
and is tested synthetically.

**No silent drop.** Every run on the piece is either counted or returned in
`discarded` with the rule that excluded it, so a reader can always ask why a
figure is what it is. A counter that quietly dropped a row it did not
recognise would deflate a cycle figure nobody re-derives.
"""

from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import dataclass, field
from enum import StrEnum

from loregarden.models.domain import AgentRun, BlockKind, RunStatus, RunUsageStatus
from sqlmodel import Session, col, select


class AttemptExclusion(StrEnum):
    """Why one run did not count as an attempt. One member per discard path."""

    #: Its stage — or, when grouped, every stage it covered — is not an
    #: attemptable stage of this piece's workflow.
    OUTSIDE_WORKFLOW = "outside_workflow"
    #: An ask: it answers an earlier stage's question (`asked_by_run_id`).
    ASK_RUN = "ask_run"
    #: FAILED with `failure_kind=harness`: it never got to do the work.
    HARNESS_FAILURE = "harness_failure"
    #: `usage_status=not_run`: the CLI was never spawned.
    USAGE_NOT_RUN = "usage_not_run"


@dataclass(frozen=True, slots=True)
class DiscardedRun:
    """One run that did not count, and the rule that says so."""

    run_id: str
    stage_key: str
    reason: AttemptExclusion


@dataclass(frozen=True)
class StageAttempts:
    """Counted attempts per attemptable stage, and what was left out.

    `attempts` names **every** attemptable stage, including those with no runs:
    the divisor is the attemptable stage *count*, so a stage nobody ran has to
    read as an honest 0 rather than vanish from the arithmetic and make a
    skipped stage cost nothing.
    """

    attempts: dict[str, int]
    discarded: list[DiscardedRun] = field(default_factory=list)
    #: Ids of the runs that counted, so `tokens_per_cycle` can price exactly
    #: the trips the ratio is about without re-applying the nine rules.
    counted_run_ids: tuple[str, ...] = ()

    @property
    def total(self) -> int:
        """The numerator: attempts summed over the piece's attemptable stages."""
        return sum(self.attempts.values())

    @property
    def counted_runs(self) -> int:
        return len(self.counted_run_ids)


def _exclusion(run: AgentRun) -> AttemptExclusion | None:
    """The rule that excludes `run` outright, before membership is considered.

    Ordered before the grouped fan-out deliberately: a grouped run that never
    did the work must not be expanded into N attempts.
    """
    if run.asked_by_run_id:
        return AttemptExclusion.ASK_RUN
    if run.status is RunStatus.FAILED and run.failure_kind is BlockKind.HARNESS:
        return AttemptExclusion.HARNESS_FAILURE
    if run.usage_status is RunUsageStatus.NOT_RUN:
        return AttemptExclusion.USAGE_NOT_RUN
    return None


def _covered_keys(run: AgentRun, attemptable: frozenset[str]) -> list[str]:
    """The attemptable stages this run is an attempt of; empty means it is none.

    A grouped run is an attempt of each key it covered that this workflow has —
    `len(covered_stage_keys)` would invent an attempt for another template's
    key. An ungrouped run is an attempt of its own stage, or of nothing.
    """
    if run.agent_group_key:
        covered = json.loads(run.covered_stage_keys_json or "[]")
        return [key for key in covered if key in attemptable]
    return [run.stage_key] if run.stage_key in attemptable else []


def count_attempts(runs: list[AgentRun], attemptable_stage_keys: list[str]) -> StageAttempts:
    """Apply the nine rules to runs already in hand. Pure; no session.

    Separate from `stage_attempts` so an aggregate over a subtree can fetch
    every piece's runs in one grouped query and still count each piece under
    exactly the same rules — `get_ticket` is the hottest tool in the system and
    a per-ticket query here would be felt on every read of it.
    """
    keys = list(attemptable_stage_keys)
    attemptable = frozenset(keys)
    per_agent: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    discarded: list[DiscardedRun] = []
    counted: list[str] = []

    for run in runs:
        reason = _exclusion(run)
        if reason is None:
            covered = _covered_keys(run, attemptable)
            if covered:
                counted.append(run.id)
                for key in covered:
                    per_agent[key][run.agent_id] += 1
                continue
            reason = AttemptExclusion.OUTSIDE_WORKFLOW
        discarded.append(DiscardedRun(run_id=run.id, stage_key=run.stage_key, reason=reason))

    return StageAttempts(
        attempts={key: max(per_agent[key].values(), default=0) for key in keys},
        discarded=discarded,
        counted_run_ids=tuple(counted),
    )


def runs_by_ticket(session: Session, ticket_ids: list[str]) -> dict[str, list[AgentRun]]:
    """Every ticket's runs, in one query for any number of tickets.

    Ordered by ``created_at`` then ``id`` so two reads of the same database
    return the same discard list in the same order.
    """
    if not ticket_ids:
        return {}
    grouped: dict[str, list[AgentRun]] = {ticket_id: [] for ticket_id in ticket_ids}
    rows = session.exec(
        select(AgentRun)
        .where(col(AgentRun.ticket_id).in_(ticket_ids))
        .order_by(col(AgentRun.created_at), col(AgentRun.id))
    ).all()
    for run in rows:
        grouped.setdefault(run.ticket_id or "", []).append(run)
    return grouped


def stage_attempts(
    session: Session, *, ticket_id: str, attemptable_stage_keys: list[str]
) -> StageAttempts:
    """Counted attempts for one piece. The caller's stage list is not modified."""
    runs = runs_by_ticket(session, [ticket_id]).get(ticket_id, [])
    return count_attempts(runs, attemptable_stage_keys)


__all__ = [
    "AttemptExclusion",
    "DiscardedRun",
    "StageAttempts",
    "count_attempts",
    "runs_by_ticket",
    "stage_attempts",
]
