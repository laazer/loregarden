"""Which provider a stage run dispatches on, when its own is unavailable.

A workspace may name an ordered fallback chain (`Workspace.cli_fallback_chain_json`).
The chain is consulted for two things only, and never on an ordinary dispatch:

1. **Skipping a provider already known to refuse.** Today's resolution
   (`cli_settings.resolve_effective_adapter`: env → ticket → workspace → process)
   picks the provider. If that provider has a live unavailability mark in the
   workspace (`provider_unavailability`), or this (ticket, stage) already moved
   off it, the first chain entry that is neither runs instead.
2. **Moving a stage off a provider that just refused it** (`plan_switch`, called
   from `run_completion`). The refusal is classified into a closed set of causes
   (`ProviderUnavailableCause`); anything else, including every failure in the
   work itself, is not a reason to switch.

With an empty chain nothing here changes a dispatch: the base provider is
returned as is, and the caller parks or blocks as it always did.

An env pin (`LOREGARDEN_CLI_ADAPTER`) and a ticket's own adapter pin are forces:
the chain is not consulted, so a person who pinned a provider gets that provider.

The image-input reroute (`image_input_adapter`) applies last, to whatever the
chain chose, so an image-judging agent is still moved onto a harness that shows
it the pixels.

**Resolved once.** The choice is made at dispatch and threaded to every place
that needs the adapter (prompt, argv, the run's snapshot, the warning line), so
the provider the log names is the one that spawns.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from loregarden.models.domain import (
    AgentRun,
    Artifact,
    BlockKind,
    CliAdapter,
    FallbackChain,
    FallbackChainEntry,
    ProviderUnavailableCause,
    RunStatus,
    StageBudgetArtifactKind,
    Workspace,
)
from loregarden.services.cli_auth_errors import is_cli_auth_failure, missing_adapter_binary
from loregarden.services.cli_settings import (
    adapter_available,
    adapter_label,
    resolve_effective_adapter,
)
from loregarden.services.image_input import image_input_adapter
from loregarden.services.provider_errors import model_unavailable, provider_error
from loregarden.services.provider_unavailability import live_unavailability, mark_unavailable
from loregarden.services.stages.stage_report import StageReport
from loregarden.services.usage_limits import run_usage_limit
from loregarden.websocket_events import emit_provider_switched
from pydantic import BaseModel, ValidationError
from sqlmodel import Session, select

logger = logging.getLogger(__name__)

_TRIED_KIND = StageBudgetArtifactKind.PROVIDER_FALLBACK_TRIED

#: The run-failure kinds that are never a reason to switch: the provider did its
#: job, and the work or the checkout is what refused.
_NOT_THE_PROVIDER = frozenset({BlockKind.WORK, BlockKind.CONFLICT})

#: How each cause reads in a sentence, for the block message and the run log.
CAUSE_WORDS: dict[ProviderUnavailableCause, str] = {
    ProviderUnavailableCause.USAGE_LIMIT: "out of quota",
    ProviderUnavailableCause.BINARY_MISSING: "CLI not installed",
    ProviderUnavailableCause.AUTH_FAILURE: "not signed in",
    ProviderUnavailableCause.TRANSIENT_BUDGET_EXHAUSTED: "still failing after retries",
    ProviderUnavailableCause.HARNESS_BLOCKED: "blocked by its environment",
    ProviderUnavailableCause.PROVIDER_ERROR: "API or CLI broken",
    ProviderUnavailableCause.MODEL_UNAVAILABLE: "model not on the plan",
}

#: How long a broken API or CLI keeps its provider out of the workspace. An outage
#: or a bad CLI release clears without anyone, so the mark expires instead of
#: waiting for a person to clear it.
PROVIDER_ERROR_COOLDOWN = timedelta(minutes=30)

#: Causes that are evidence about one stage, not about the provider for the
#: whole workspace, so only the stage's tried set records them.
_STAGE_ONLY_CAUSES = frozenset(
    {
        ProviderUnavailableCause.TRANSIENT_BUDGET_EXHAUSTED,
        ProviderUnavailableCause.HARNESS_BLOCKED,
    }
)


#: Causes that are facts about the account, stated by the provider itself: a quota
#: and a plan without the model. Marked for the workspace with or without a chain
#: and under a pinned provider too, because every later dispatch onto that
#: provider meets the same refusal (49 Codex runs on 2026-12-05 did, across four
#: stages, with nothing recorded). The other causes keep to the chain: a missing
#: CLI or a failed sign-in is fixed by a person whose next resume should just run.
ACCOUNT_CAUSES = frozenset(
    {ProviderUnavailableCause.USAGE_LIMIT, ProviderUnavailableCause.MODEL_UNAVAILABLE}
)


@dataclass(frozen=True)
class RuntimeChoice:
    """The provider a stage run dispatches on, and the chain entry's pins if it is one.

    ``model`` and ``effort`` are the chain entry's own values, applied at the
    workspace tier of `resolve_model_for_adapter` / `resolve_effort_for_adapter`,
    so env and ticket pins still win. Both are "" on a run that did not switch.
    """

    adapter: str
    model: str = ""
    effort: str = ""
    switched_from: str = ""
    cause: ProviderUnavailableCause | None = None

    @property
    def switched(self) -> bool:
        return bool(self.switched_from)


@dataclass(frozen=True)
class Refusal:
    """A provider refusing a run for a reason that is the provider's."""

    cause: ProviderUnavailableCause
    reset_at: datetime | None
    detail: str


@dataclass(frozen=True)
class SwitchPlan:
    """What `plan_switch` decided. ``next_adapter`` is "" when the chain is exhausted."""

    from_adapter: str
    next_adapter: str
    #: The earliest time any chain provider said it would stop refusing, when the
    #: chain is exhausted and one did.
    earliest_reset: datetime | None
    #: Every provider the stage cannot use right now, for the exhausted message.
    unavailable: tuple[tuple[str, ProviderUnavailableCause, datetime | None], ...]


class _TriedMarker(BaseModel):
    run_id: str
    adapter: str
    cause: ProviderUnavailableCause


def parse_chain(workspace: Workspace | None) -> list[FallbackChainEntry]:
    """The workspace's chain, in order; [] when it has none."""
    if workspace is None:
        return []
    raw = workspace.cli_fallback_chain_json or "[]"
    try:
        return FallbackChain.model_validate({"entries": json.loads(raw)}).entries
    except (json.JSONDecodeError, ValidationError):
        # The API validates every write, so only a hand edit reaches here. Logged
        # loudly and treated as no chain, which is today's behaviour: one
        # provider, then park or block.
        logger.warning(
            "Workspace %s has an unreadable fallback chain; dispatching without one",
            workspace.slug,
            exc_info=True,
        )
        return []


def next_entry(
    chain: list[FallbackChainEntry], *, excluded: set[str], agent_id: str = ""
) -> FallbackChainEntry | None:
    """The first entry whose CLI resolves here and that does not land on an excluded provider.

    "Lands on" applies the image reroute: an entry an image-judging agent would be
    moved off onto claude is no use when claude is the provider that is out.
    """
    for entry in chain:
        adapter = entry.adapter.value
        if not adapter_available(adapter):
            continue
        if adapter in excluded or image_input_adapter(agent_id, adapter) in excluded:
            continue
        return entry
    return None


def _tried_title(stage_key: str) -> str:
    return f"stage-provider-fallback-tried:{stage_key}"


def _tried_rows(session: Session, ticket_id: str, stage_key: str) -> list[Artifact]:
    return list(
        session.exec(
            select(Artifact).where(
                Artifact.kind == _TRIED_KIND,
                Artifact.ticket_id == ticket_id,
                Artifact.title == _tried_title(stage_key),
            )
        ).all()
    )


def _read_marker(row: Artifact) -> _TriedMarker | None:
    try:
        return _TriedMarker.model_validate_json(row.content_json or "{}")
    except ValidationError:
        logger.warning(
            "Unreadable provider-fallback marker %s on ticket %s; ignoring it, which may "
            "re-try a provider this stage already moved off",
            row.id,
            row.ticket_id,
            exc_info=True,
        )
        return None


def tried_providers(
    session: Session, ticket_id: str, stage_key: str
) -> dict[str, ProviderUnavailableCause]:
    """The providers this (ticket, stage) already moved off in this episode, and why."""
    tried: dict[str, ProviderUnavailableCause] = {}
    for row in _tried_rows(session, ticket_id, stage_key):
        marker = _read_marker(row)
        if marker is not None:
            tried[marker.adapter] = marker.cause
    return tried


def record_tried(
    session: Session,
    ticket_id: str,
    stage_key: str,
    *,
    run_id: str,
    adapter: str,
    cause: ProviderUnavailableCause,
) -> None:
    marker = _TriedMarker(run_id=run_id, adapter=adapter, cause=cause)
    session.add(
        Artifact(
            ticket_id=ticket_id,
            kind=_TRIED_KIND,
            title=_tried_title(stage_key),
            content_json=marker.model_dump_json(),
        )
    )
    session.commit()


def clear_tried(session: Session, ticket_id: str, stage_key: str) -> int:
    """End the episode: the stage settled, or the chain ran out and it parked or blocked."""
    rows = _tried_rows(session, ticket_id, stage_key)
    for row in rows:
        session.delete(row)
    if rows:
        session.commit()
    return len(rows)


def switch_armed_for_run(session: Session, ticket_id: str, stage_key: str, run_id: str) -> bool:
    """Whether this stage was re-armed onto the next provider after ``run_id`` died."""
    for row in _tried_rows(session, ticket_id, stage_key):
        marker = _read_marker(row)
        if marker is not None and marker.run_id == run_id:
            return True
    return False


def _forced(ticket_adapter: str) -> bool:
    """An env pin or a ticket pin: the chain is not consulted."""
    if os.environ.get("LOREGARDEN_CLI_ADAPTER"):
        return True
    return bool(ticket_adapter) and ticket_adapter != CliAdapter.DEFAULT


def resolve_dispatch_choice(
    session: Session,
    *,
    workspace: Workspace | None,
    ticket_adapter: str,
    agent_id: str,
    ticket_id: str,
    stage_key: str,
) -> RuntimeChoice:
    """The provider this stage run dispatches on."""
    base = resolve_effective_adapter(
        workspace=workspace, ticket_adapter=ticket_adapter, agent_id=agent_id
    )
    if workspace is None or _forced(ticket_adapter):
        return RuntimeChoice(adapter=base)
    chain = parse_chain(workspace)
    if not chain:
        return RuntimeChoice(adapter=base)
    live = live_unavailability(session, workspace.id)
    tried = tried_providers(session, ticket_id, stage_key)
    excluded = set(live) | set(tried)
    if base not in excluded:
        return RuntimeChoice(adapter=base)
    entry = next_entry(chain, excluded=excluded, agent_id=agent_id)
    if entry is None:
        # Every provider is out. The caller parked or blocked the stage on the
        # way here; a person or a reset resumed it, so the base gets the turn.
        return RuntimeChoice(adapter=base)
    cause = tried.get(base) or live[base].cause
    return RuntimeChoice(
        adapter=image_input_adapter(agent_id, entry.adapter.value),
        model=entry.model,
        effort=entry.effort,
        switched_from=base,
        cause=cause,
    )


def every_provider_out_until(
    session: Session, workspace: Workspace, *, agent_id: str
) -> datetime | None:
    """The earliest reset when every provider ``agent_id`` could run on is out; else None.

    None too when they are all out and none said when it returns: there is no
    time to wait for. Naive UTC, as stored.
    """
    adapters = [resolve_effective_adapter(workspace=workspace, agent_id=agent_id)]
    if not _forced(""):
        adapters += [
            entry.adapter.value
            for entry in parse_chain(workspace)
            if adapter_available(entry.adapter.value)
        ]
    live = live_unavailability(session, workspace.id)
    if any(adapter not in live for adapter in adapters):
        return None
    resets = [live[adapter].reset_at for adapter in adapters]
    return min((reset for reset in resets if reset is not None), default=None)


def choice_for_run(
    session: Session, run: AgentRun, workspace: Workspace, ticket_adapter: str
) -> RuntimeChoice:
    """`resolve_dispatch_choice` for one stage run.

    The executor calls it once per dispatch and hands the result to the prompt,
    argv, snapshot and log alike: a second resolution could land elsewhere.
    """
    return resolve_dispatch_choice(
        session,
        workspace=workspace,
        ticket_adapter=ticket_adapter,
        agent_id=run.agent_id,
        ticket_id=run.ticket_id,
        stage_key=run.stage_key,
    )


def stamp_provider_switch(session: Session, run: AgentRun, choice: RuntimeChoice) -> None:
    """Record on the run that it moved providers, and say so on the event stream.

    The record goes on the run that switched, not the one that died, so the run
    that is actually on the fallback provider is the one that reads as switched.
    """
    if not choice.switched or choice.cause is None:
        return
    run.fallback_from_adapter = choice.switched_from
    run.fallback_to_adapter = choice.adapter
    run.fallback_cause = choice.cause
    session.add(run)
    session.commit()
    logger.warning(
        "Run %s on stage %r moved from %s to %s (%s)",
        run.run_code,
        run.stage_key,
        choice.switched_from,
        choice.adapter,
        choice.cause.value,
    )
    emit_provider_switched(
        run.id,
        ticket_id=run.ticket_id,
        stage_key=run.stage_key,
        from_adapter=choice.switched_from,
        to_adapter=choice.adapter,
        cause=choice.cause.value,
    )


def classify_refusal(
    run: AgentRun,
    *,
    adapter: str,
    status: RunStatus,
    stdout: str,
    stderr: str,
    report,
) -> Refusal | None:
    """The provider-side reason this run ended, or None when it is not one.

    Covers the causes a single failed run shows. A spent transient-retry budget is
    known only to the retry branch, and a `harness` block only to the report
    branch; each builds its own `Refusal`.
    """
    if report is not None or status == RunStatus.CANCELLED:
        return None
    if run.failure_kind in _NOT_THE_PROVIDER:
        return None
    limit = run_usage_limit(status, stdout, stderr)
    if limit is not None:
        reset = limit.reset_at if limit.clears_on_reset else None
        return Refusal(ProviderUnavailableCause.USAGE_LIMIT, reset, limit.quote)
    if status != RunStatus.FAILED or not adapter:
        return None
    detail = stderr[:500] or stdout[-500:]
    if missing_adapter_binary(stderr) == adapter or not adapter_available(adapter):
        return Refusal(ProviderUnavailableCause.BINARY_MISSING, None, detail)
    if is_cli_auth_failure(stderr):
        return Refusal(ProviderUnavailableCause.AUTH_FAILURE, None, detail)
    refused_model = model_unavailable(stdout, stderr)
    if refused_model:
        return Refusal(ProviderUnavailableCause.MODEL_UNAVAILABLE, None, refused_model)
    broke = provider_error(stdout, stderr)
    if broke:
        reset = datetime.now(timezone.utc) + PROVIDER_ERROR_COOLDOWN
        return Refusal(ProviderUnavailableCause.PROVIDER_ERROR, reset, f"{broke}: {detail}")
    return None


def harness_refusal(report: StageReport) -> Refusal | None:
    """A `blocked` report of kind `harness`, as a refusal another provider may not repeat.

    `run_report_settlement._block_on_report` offers it to the chain before blocking: the
    next provider runs the stage first, and only an exhausted chain blocks, with
    the agent's own message rather than the chain's.
    """
    if report.blocked_kind is not BlockKind.HARNESS:
        return None
    return Refusal(ProviderUnavailableCause.HARNESS_BLOCKED, None, report.reroute_context[:500])


def plan_switch(
    session: Session,
    *,
    workspace: Workspace,
    ticket_id: str,
    ticket_adapter: str,
    run: AgentRun,
    from_adapter: str,
    refusal: Refusal,
) -> SwitchPlan | None:
    """Record the refusal and pick the next provider; None when the chain does not apply.

    None means: no chain, a forced provider, or a run whose adapter is unknown.
    The caller then settles the run exactly as it would have without this module,
    except that an account cause (`ACCOUNT_CAUSES`) is still marked for the
    workspace first, so the next dispatch does not spend a run rediscovering it.
    """
    if not from_adapter:
        return None
    if _forced(ticket_adapter) or not parse_chain(workspace):
        if refusal.cause in ACCOUNT_CAUSES:
            _mark(session, workspace, from_adapter, refusal, run.id)
        return None
    record_tried(
        session,
        ticket_id,
        run.stage_key,
        run_id=run.id,
        adapter=from_adapter,
        cause=refusal.cause,
    )
    if refusal.cause not in _STAGE_ONLY_CAUSES:
        # One stage's spent retries, or its environment refusing it, are evidence
        # about that stage, not about the provider for the whole workspace (a
        # server reload storm spends retries too; Codex's sandbox stopping a
        # sprite generation says nothing about Codex reviewing code).
        _mark(session, workspace, from_adapter, refusal, run.id)
    choice = resolve_dispatch_choice(
        session,
        workspace=workspace,
        ticket_adapter=ticket_adapter,
        agent_id=run.agent_id,
        ticket_id=ticket_id,
        stage_key=run.stage_key,
    )
    if choice.switched and choice.adapter != from_adapter:
        return SwitchPlan(from_adapter, choice.adapter, None, ())
    base = resolve_effective_adapter(
        workspace=workspace, ticket_adapter=ticket_adapter, agent_id=run.agent_id
    )
    unavailable = _unavailable_now(
        session, workspace, ticket_id, run.stage_key, [from_adapter, base]
    )
    resets = [reset for _a, _c, reset in unavailable if reset is not None]
    clear_tried(session, ticket_id, run.stage_key)
    return SwitchPlan(from_adapter, "", min(resets) if resets else None, tuple(unavailable))


def _mark(
    session: Session, workspace: Workspace, adapter: str, refusal: Refusal, run_id: str
) -> None:
    mark_unavailable(
        session,
        workspace_id=workspace.id,
        adapter=adapter,
        cause=refusal.cause,
        reset_at=refusal.reset_at,
        detail=refusal.detail,
        run_id=run_id,
    )


def _unavailable_now(
    session: Session,
    workspace: Workspace,
    ticket_id: str,
    stage_key: str,
    leading: list[str],
) -> list[tuple[str, ProviderUnavailableCause, datetime | None]]:
    """Every provider the stage could have used and cannot: ``leading`` first, then the chain."""
    live = live_unavailability(session, workspace.id)
    tried = tried_providers(session, ticket_id, stage_key)
    ordered = leading + [e.adapter.value for e in parse_chain(workspace)]
    out: list[tuple[str, ProviderUnavailableCause, datetime | None]] = []
    for adapter in dict.fromkeys(ordered):
        if adapter in live:
            row = live[adapter]
            reset = row.reset_at.replace(tzinfo=timezone.utc) if row.reset_at else None
            out.append((adapter, row.cause, reset))
        elif adapter in tried:
            out.append((adapter, tried[adapter], None))
        elif not adapter_available(adapter):
            out.append((adapter, ProviderUnavailableCause.BINARY_MISSING, None))
    return out


def _when(reset: datetime) -> str:
    """ISO-8601 UTC with its date: an agent reads it as is, and the app rewrites it
    to the reader's local date and time (`localizeIsoTimes` in the client)."""
    return reset.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def exhausted_message(plan: SwitchPlan, stage_key: str) -> str:
    """The block or park reason when every provider in the chain is unavailable."""
    named = [f"{adapter_label(a)} {CAUSE_WORDS[c]}" for a, c, _r in plan.unavailable]
    head = ", ".join(named[:3]) + (f" +{len(named) - 3} more" if len(named) > 3 else "")
    if plan.earliest_reset is not None:
        lead = f"Every provider is unavailable — waiting until {_when(plan.earliest_reset)}"
    else:
        lead = f"Every provider is unavailable — {head}"
    lines = [f"{lead}. Stage '{stage_key}' could not move to another provider:"]
    for adapter, cause, reset in plan.unavailable:
        until = f"until {_when(reset)}" if reset else "until someone clears it"
        lines.append(f"- {adapter_label(adapter)}: {CAUSE_WORDS[cause]}, {until}")
    lines.append(
        "Fix: wait for the reset, sign in or install the CLI, or clear a provider in "
        "Settings → Agent runtime once it works again."
    )
    return "\n".join(lines)


def held_message(
    adapter: str, cause: ProviderUnavailableCause, reset: datetime, stage_key: str
) -> str:
    """The block reason when a dispatch is refused because its provider is out until ``reset``."""
    return (
        f"{adapter_label(adapter)} is {CAUSE_WORDS[cause]} until {_when(reset)}, so stage "
        f"'{stage_key}' was not started: it would meet the same refusal. It resumes on its "
        "own then. To run it sooner, add another provider to the workspace's fallback "
        "chain, or clear the provider in Settings → Agent runtime once it works again."
    )


def switch_note(choice: RuntimeChoice) -> str:
    """The run-log line that says this run moved providers, or ""."""
    if not choice.switched or choice.cause is None:
        return ""
    return (
        f"Provider fallback: {adapter_label(choice.switched_from)} is "
        f"{CAUSE_WORDS[choice.cause]}, so this run is on {adapter_label(choice.adapter)}."
    )


__all__ = [
    "CAUSE_WORDS",
    "PROVIDER_ERROR_COOLDOWN",
    "harness_refusal",
    "held_message",
    "Refusal",
    "RuntimeChoice",
    "SwitchPlan",
    "ACCOUNT_CAUSES",
    "classify_refusal",
    "choice_for_run",
    "clear_tried",
    "exhausted_message",
    "next_entry",
    "parse_chain",
    "plan_switch",
    "record_tried",
    "resolve_dispatch_choice",
    "stamp_provider_switch",
    "switch_armed_for_run",
    "switch_note",
    "tried_providers",
]
