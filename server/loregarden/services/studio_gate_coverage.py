"""Which draft edges a workspace's transition script may not gate, before a publish.

A workspace's transition-gate script is told the edge it is gating by name
(`{from}_to_{to}`), and an edge it does not recognise passes with none of its
gates run (`gate_runner._is_undefined_transition`). Renaming or adding a stage
in the builder is how an edge gets a name no script knows: blobert keyed its
lint gate on `implementation` while the template said `implement`, and
blob-sprite-studio-185 crossed every transition with no lint
(lg-milestone-that-2831).

So the drift check names, per workspace that runs the published template and
has a transition script:

- a draft edge the published template does not have (`NEW_EDGE`): nobody has
  asked the script about it yet;
- a draft edge the script rejected the last time it ran there
  (`LAST_UNMODELED`), read from the `transition_script` the gate evaluation now
  records.

An edge with no recorded verdict is NOT flagged. Evaluations written before the
verdict was recorded carry none, and flagging every such edge would warn on
every publish after this landed, which trains people to ignore the notice.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable

from loregarden.models.domain import (
    DomainEvent,
    EventType,
    Ticket,
    TransitionScriptVerdict,
    WorkflowInstance,
    WorkflowTemplate,
    Workspace,
)
from loregarden.models.domain.studio_drift import UngatedEdge, UngatedEdgeReason
from loregarden.services.gates.gate_runner import resolved_transition_script
from loregarden.services.orchestration_profile import (
    ProfileUnreadableError,
    resolve_orchestration_profile,
)
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

Edge = tuple[str, str]

#: How many recent gate evaluations per workspace are read for verdicts. Enough
#: for every edge of a busy workspace to have run several times.
#: Past that many evaluations between two runs of one edge, the edge reads as
#: unrecorded and is not flagged.
# ceiling: 2000 gate evaluations per workspace — upgrade: index the verdict per (workspace, edge)
_RECENT_EVALUATIONS = 2000


class _Evaluation(BaseModel):
    """The fields of a `GateEvaluated` payload this reads."""

    model_config = ConfigDict(extra="ignore")

    from_stage: str = ""
    to_stage: str = ""
    transition_script: TransitionScriptVerdict | None = None


def edges(transitions_json: str | None) -> set[Edge]:
    """The (from, to) stage pairs a workflow's transitions name."""
    return {
        (str(item.get("from", "")), str(item.get("to", "")))
        for item in json.loads(transitions_json or "[]")
        if item.get("from") and item.get("to")
    }


def gate_coverage(
    session: Session, template: WorkflowTemplate, draft_edges: set[Edge]
) -> tuple[list[UngatedEdge], list[str]]:
    """The draft edges a workspace's transition script may not gate, and the
    workspaces whose profile could not be read (`"<slug>: <why>"`)."""
    live_edges = edges(template.transitions_json)
    ungated: list[UngatedEdge] = []
    unreadable: list[str] = []
    for workspace in _workspaces_running(session, template):
        try:
            profile = resolve_orchestration_profile(workspace)
        except ProfileUnreadableError as exc:
            unreadable.append(f"{workspace.slug}: {exc}")
            continue
        if not profile.gates.enabled or not resolved_transition_script(profile, workspace):
            continue
        verdicts = _last_verdicts(session, workspace)
        for edge in sorted(draft_edges):
            reason = _reason(edge, live_edges, verdicts)
            if reason is not None:
                ungated.append(
                    UngatedEdge(
                        workspace_slug=workspace.slug,
                        from_stage=edge[0],
                        to_stage=edge[1],
                        reason=reason,
                    )
                )
    return ungated, unreadable


def _reason(
    edge: Edge, live_edges: set[Edge], verdicts: dict[Edge, TransitionScriptVerdict]
) -> UngatedEdgeReason | None:
    if edge not in live_edges:
        return UngatedEdgeReason.NEW_EDGE
    if verdicts.get(edge) is TransitionScriptVerdict.UNMODELED:
        return UngatedEdgeReason.LAST_UNMODELED
    return None


def _workspaces_running(session: Session, template: WorkflowTemplate) -> Iterable[Workspace]:
    """Workspaces with at least one ticket on this template, in slug order."""
    workspace_ids = (
        select(Ticket.workspace_id)
        .join(WorkflowInstance, col(WorkflowInstance.ticket_id) == col(Ticket.id))
        .where(col(WorkflowInstance.template_id) == template.id)
    )
    return session.exec(
        select(Workspace).where(col(Workspace.id).in_(workspace_ids)).order_by(col(Workspace.slug))
    ).all()


def _last_verdicts(session: Session, workspace: Workspace) -> dict[Edge, TransitionScriptVerdict]:
    """The latest recorded transition-script verdict per edge in this workspace."""
    rows = session.exec(
        select(DomainEvent.payload_json)
        .where(
            col(DomainEvent.workspace_id) == workspace.id,
            col(DomainEvent.type) == EventType.GATE_EVALUATED,
        )
        .order_by(col(DomainEvent.created_at).desc())
        .limit(_RECENT_EVALUATIONS)
    ).all()
    verdicts: dict[Edge, TransitionScriptVerdict] = {}
    for body in rows:
        try:
            evaluation = _Evaluation.model_validate(json.loads(body or "{}"))
        except (ValueError, ValidationError):
            logger.warning(
                "gate coverage: a GateEvaluated payload in %s cannot be read; its edge's "
                "script verdict is unknown",
                workspace.slug,
            )
            continue
        if evaluation.transition_script is None:
            continue
        verdicts.setdefault(
            (evaluation.from_stage, evaluation.to_stage), evaluation.transition_script
        )
    return verdicts
