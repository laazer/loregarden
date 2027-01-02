"""Escalate recurring monitor findings into report-only Bug tickets.

When ≥2 distinct tickets in one workspace currently share a persisted
``monitor_finding`` title, upsert exactly one Bug under an idempotent Milestone.
Lookup is ``legacy_external_id`` via ``ticket_ids.resolve`` — never
``Ticket.external_id LIKE 'monitor-escalation:%'``.

Called from ``workflow_monitor.sweep`` after ``record_findings`` and before
``apply_autofixes``. Filing is not an auto-fix and never opens Approvals.

Invariant re-entries (``services.invariants``) escalate on a different rule:
at the first ticket, over every finding ever recorded for the invariant. A
DEFECT invariant claims its state is unreachable, so one violation falsifies
it; and the reconciler repairs each violation in the pass that finds it, so a
currency filter would never see two at once.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone

from loregarden.models.domain import (
    Artifact,
    MonitorArtifactKind,
    MonitorCondition,
    Ticket,
    WorkflowTemplate,
    WorkItemType,
    Workspace,
)
from loregarden.services.escalation_lifecycle import reopen_if_sweep_closed
from loregarden.services.tickets.ticket_growth_guard import (
    MAX_DESCRIPTION_CHARS,
    DescriptionCapError,
    guard_description_growth,
)
from loregarden.services.tickets.ticket_ids import resolve as resolve_ticket_id
from loregarden.services.tickets.ticket_service import TicketService
from pydantic import StrictStr, TypeAdapter, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

_FINDING_PAYLOAD = TypeAdapter(dict[str, object])
_FINDING_TIME = TypeAdapter(StrictStr)

ESCALATION_THRESHOLD = 2
#: Characters held back from the cap for the "N more omitted" footer.
_OMITTED_FOOTER_BUDGET = 400
MILESTONE_LEGACY_ID = "monitor-escalations"
_EXTERNAL_ID_EXISTS_PREFIX = "external_id already exists"
_DEFAULT_TEMPLATE_SLUG = "loregarden-tdd"

# Mirrors workflow_monitor.WORKSPACE_SCOPED — those conditions never persist as
# ticket-scoped findings, and must not escalate even if planted. Kept local so
# this module does not import workflow_monitor (sweep imports us).
_WORKSPACE_SCOPED_VALUES = frozenset(
    {
        MonitorCondition.FAILURE_CLUSTER.value,
        MonitorCondition.DRAFT_DRIFT.value,
        MonitorCondition.SKIP_CONDITION_ROT.value,
        MonitorCondition.TIMEOUT_FLOOR_STALE.value,
        MonitorCondition.HARNESS_FAILURE_CLUSTER.value,
    }
)


#: Not escalated by `escalate_recurring_findings`; see the module docstring.
_INVARIANT_PREFIXES = (
    f"{MonitorCondition.INVARIANT_REENTERED.value}:",
    f"{MonitorCondition.INVARIANT_UNREPAIRED.value}:",
)


def escalation_legacy_id(condition: str, stage_key: str) -> str:
    """``monitor-escalation:{condition}:{stage_key or "-"}`` — same encoding as ``_finding_title``."""
    return f"monitor-escalation:{condition}:{stage_key or '-'}"


@dataclass(frozen=True)
class _CurrentFinding:
    ticket: Ticket
    title: str
    summary: str
    evidence: dict[str, str]


def escalate_recurring_findings(session: Session, *, sweep_started_at: datetime) -> int:
    """Upsert report-only escalation Bugs for currently recurring finding titles.

    Returns the number of ``(workspace, title)`` groups created or refreshed.
    """
    groups = _current_groups(session, sweep_started_at=sweep_started_at)
    upserted = 0
    for (workspace_id, title), findings in groups.items():
        ticket_ids = {f.ticket.id for f in findings}
        if len(ticket_ids) < ESCALATION_THRESHOLD:
            continue
        workspace = session.get(Workspace, workspace_id)
        if workspace is None:
            continue
        _ensure_workspace_template(session, workspace)
        _upsert_group(session, workspace=workspace, title=title, findings=findings)
        upserted += 1
    return upserted


def escalate_invariant_reentries(
    session: Session,
    *,
    invariant_name: str,
    condition: MonitorCondition = MonitorCondition.INVARIANT_REENTERED,
) -> int:
    """Upsert one Bug per workspace for every ticket ``condition`` was found on.

    ``condition`` is `INVARIANT_REENTERED` (a guard failing) or
    `INVARIANT_UNREPAIRED` (a violation only a person can resolve). Returns the
    number of workspaces whose Bug was created or refreshed.
    """
    title = f"{condition.value}:{invariant_name}"
    rows = session.exec(
        select(Artifact, Ticket)
        .join(Ticket, col(Artifact.ticket_id) == col(Ticket.id))
        .where(
            col(Artifact.kind) == MonitorArtifactKind.FINDING.value,
            col(Artifact.title) == title,
        )
    ).all()
    groups: dict[str, list[_CurrentFinding]] = defaultdict(list)
    for artifact, ticket in rows:
        payload = _parse_payload(artifact)
        if payload is None:
            continue
        groups[ticket.workspace_id].append(
            _CurrentFinding(
                ticket=ticket,
                title=title,
                summary=_as_str(payload.get("summary")),
                evidence=_as_str_dict(payload.get("evidence")),
            )
        )
    upserted = 0
    for workspace_id, findings in groups.items():
        workspace = session.get(Workspace, workspace_id)
        if workspace is None:
            continue
        _ensure_workspace_template(session, workspace)
        _upsert_group(session, workspace=workspace, title=title, findings=findings)
        upserted += 1
    return upserted


def _ensure_workspace_template(session: Session, workspace: Workspace) -> None:
    """TicketService refuses create without a template; bind the seeded default if missing.

    Bare workspaces (and test factories that skip WorkflowService.create_workspace)
    can still hold findings. Escalation needs create_ticket, so give them the same
    default slug the API would have assigned.
    """
    if workspace.workflow_template_id:
        return
    template = session.exec(
        select(WorkflowTemplate).where(WorkflowTemplate.slug == _DEFAULT_TEMPLATE_SLUG)
    ).first()
    if template is None:
        template = session.exec(select(WorkflowTemplate)).first()
    if template is None:
        raise ValueError(
            f"Workspace {workspace.slug!r} has no workflow template and none are available"
        )
    workspace.workflow_template_id = template.id
    session.add(workspace)
    session.commit()
    session.refresh(workspace)


def _current_groups(
    session: Session, *, sweep_started_at: datetime
) -> dict[tuple[str, str], list[_CurrentFinding]]:
    """``(workspace_id, title) → current findings`` meeting the currency filter."""
    rows = session.exec(
        select(Artifact, Ticket)
        .join(Ticket, col(Artifact.ticket_id) == col(Ticket.id))
        .where(col(Artifact.kind) == MonitorArtifactKind.FINDING.value)
    ).all()

    groups: dict[tuple[str, str], list[_CurrentFinding]] = defaultdict(list)
    for artifact, ticket in rows:
        if _title_is_workspace_scoped(artifact.title or "") or (artifact.title or "").startswith(
            _INVARIANT_PREFIXES
        ):
            continue
        payload = _parse_payload(artifact)
        if payload is None:
            continue
        last_seen = _parse_last_seen(artifact, payload.get("last_seen"))
        if last_seen is None:
            continue
        if last_seen < sweep_started_at:
            continue
        groups[(ticket.workspace_id, artifact.title or "")].append(
            _CurrentFinding(
                ticket=ticket,
                title=artifact.title or "",
                summary=_as_str(payload.get("summary")),
                evidence=_as_str_dict(payload.get("evidence")),
            )
        )
    return groups


def _title_is_workspace_scoped(title: str) -> bool:
    condition = title.split(":", 1)[0]
    return condition in _WORKSPACE_SCOPED_VALUES


def _as_str(value: object) -> str:
    return value if value.__class__ is str else ""


def _as_str_dict(value: object) -> dict[str, str]:
    try:
        items = value.items()
    except AttributeError:  # silent-ok: non-mapping evidence is dropped from the description
        return {}
    out: dict[str, str] = {}
    for key, item in items:
        if key.__class__ is str and item.__class__ is str:
            out[key] = item
    return out


def _parse_payload(artifact: Artifact) -> dict[str, object] | None:
    """The finding's JSON object, or None when it has no content.

    The content is `record_findings`' own output, so a row that is not a JSON
    object is a defect, not a transient: it is left out of escalation and said.
    """
    if not artifact.content_json:
        return None
    try:
        return _FINDING_PAYLOAD.validate_json(artifact.content_json)
    except ValidationError:
        logger.warning(
            "monitor finding %s is not a JSON object; left out of escalation", artifact.id
        )
        return None


def _parse_last_seen(artifact: Artifact, raw: object) -> datetime | None:
    """When the finding was last seen, or None when it does not say.

    An absent `last_seen` is quiet; one that is present and unreadable is said,
    since either way the finding is left out of this sweep's escalation.
    """
    if raw is None:
        return None
    try:
        text = _FINDING_TIME.validate_python(raw).strip()
        if not text:
            return None
        # record_findings may emit +00:00 or Z; fromisoformat (3.11+) accepts both.
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (ValidationError, ValueError):
        logger.warning(
            "monitor finding %s has an unreadable last_seen %r; left out of escalation",
            artifact.id,
            raw,
        )
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _upsert_group(
    session: Session,
    *,
    workspace: Workspace,
    title: str,
    findings: list[_CurrentFinding],
) -> None:
    milestone = _ensure_milestone(session, workspace)
    bug_legacy = f"monitor-escalation:{title}"
    description = _build_description(title=title, findings=findings)
    existing = resolve_ticket_id(session, bug_legacy, workspace_id=workspace.id)
    if existing is not None:
        reopen_if_sweep_closed(session, existing, title=title)
        _refresh_bug(session, existing, description=description)
        return
    _create_bug(
        session,
        workspace=workspace,
        milestone=milestone,
        legacy_id=bug_legacy,
        title=title,
        description=description,
    )


def _ensure_milestone(session: Session, workspace: Workspace) -> Ticket:
    existing = resolve_ticket_id(session, MILESTONE_LEGACY_ID, workspace_id=workspace.id)
    if existing is not None:
        return existing
    svc = TicketService(session)
    try:
        milestone = svc.create_ticket(
            workspace_slug=workspace.slug,
            title="Monitor escalations",
            work_item_type=WorkItemType.MILESTONE,
            description=(
                "Report-only parent for cross-ticket monitor finding escalations. "
                "Not driven by autopilot."
            ),
            external_id=MILESTONE_LEGACY_ID,
        )
    except ValueError as exc:
        if _EXTERNAL_ID_EXISTS_PREFIX not in str(exc):
            raise
        resolved = resolve_ticket_id(session, MILESTONE_LEGACY_ID, workspace_id=workspace.id)
        if resolved is None:
            raise
        return resolved
    return _disable_workflow(session, milestone)


def _create_bug(
    session: Session,
    *,
    workspace: Workspace,
    milestone: Ticket,
    legacy_id: str,
    title: str,
    description: str,
) -> Ticket:
    svc = TicketService(session)
    try:
        bug = svc.create_ticket(
            workspace_slug=workspace.slug,
            title=f"Monitor escalation: {title}",
            work_item_type=WorkItemType.BUG,
            parent_ticket_id=milestone.id,
            description=description,
            acceptance_criteria=[
                "The cause this finding shares across its tickets is fixed, or this ticket "
                "records why it needs no fix.",
            ],
            external_id=legacy_id,
        )
    except ValueError as exc:
        if _EXTERNAL_ID_EXISTS_PREFIX not in str(exc):
            raise
        resolved = resolve_ticket_id(session, legacy_id, workspace_id=workspace.id)
        if resolved is None:
            raise
        _refresh_bug(session, resolved, description=description)
        return resolved
    return _disable_workflow(session, bug)


def _refresh_bug(session: Session, bug: Ticket, *, description: str) -> None:
    """Rewrite the escalation bug's prose, or say why it was left alone.

    `_build_description` already keeps its output under the cap, so this is the
    backstop rather than the defence: if the guard ever refuses here, the sweep
    must not die and must not swallow it either. `warning` because `debug` and
    `info` are below the default handler level — a failure reported there is
    reported nowhere. The existing description is left intact, which is the
    honest outcome: a truncation decided here would throw away prose this
    function has no rule for cutting.
    """
    try:
        guard_description_growth(bug.description, description)
    except DescriptionCapError as refused:
        logger.warning(
            "monitor escalation %s: description not refreshed, %s",
            bug.external_id or bug.id,
            refused,
        )
        return
    bug.description = description
    # Preserve report-only: never clear workflow_disabled on refresh.
    session.add(bug)
    session.commit()


def _disable_workflow(session: Session, ticket: Ticket) -> Ticket:
    ticket.workflow_disabled = True
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def _finding_lines(finding: _CurrentFinding) -> list[str]:
    """One source ticket's block in the generated prose."""
    ticket = finding.ticket
    label = ticket.external_id or ticket.id
    lines = [f"- {label} ({ticket.id}): {finding.summary or '(no summary)'}"]
    if finding.evidence:
        evidence_bits = ", ".join(f"{k}={v}" for k, v in sorted(finding.evidence.items()))
        lines.append(f"  evidence: {evidence_bits}")
    return lines


def _build_description(*, title: str, findings: list[_CurrentFinding]) -> str:
    """The escalation bug's prose, built to fit under the write-time cap.

    The source-ticket list is truncated rather than allowed to run past
    `MAX_DESCRIPTION_CHARS`, because this prose is machine-built from monitor
    findings and rewritten every sweep — it is nobody's only copy, unlike an
    agent's own description, so dropping the tail is honest here provided the
    output says what it dropped. Measured read-only 2026-11-05: the largest
    description in the whole database, 159,960 characters, was one of these,
    ten times the cap. The full set stays in the monitor findings the bug is
    built from.
    """
    # Stable order for readable diffs between sweeps.
    by_ticket: dict[str, _CurrentFinding] = {}
    for finding in findings:
        by_ticket[finding.ticket.id] = finding
    lines = [
        f"Recurring monitor finding `{title}` across {len(by_ticket)} tickets.",
        "",
        "Source tickets:",
    ]
    # Room kept back for the footer, which has to fit whatever the list costs.
    budget = MAX_DESCRIPTION_CHARS - _OMITTED_FOOTER_BUDGET
    used = sum(len(line) + 1 for line in lines)
    ordered = sorted(by_ticket)
    for index, ticket_id in enumerate(ordered):
        block = _finding_lines(by_ticket[ticket_id])
        cost = sum(len(line) + 1 for line in block)
        if used + cost > budget:
            omitted = len(ordered) - index
            lines.append("")
            lines.append(
                f"{omitted} more source tickets omitted to keep this description under the "
                f"{MAX_DESCRIPTION_CHARS:,}-character cap; the full set is in monitor findings."
            )
            break
        lines.extend(block)
        used += cost
    return "\n".join(lines)
