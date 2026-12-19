"""Whether a ticket's diff calls for a parallel stage's member at all.

A review stage fans out to every lens it declares, whatever the ticket changed.
Measured over the 30 days to 2026-12-19: `visual_qa` ran 223 times and 203 of
those were on tickets whose implement stage changed nothing under the client's
pages or components (lg-adopt-from-3448). A lens can only find something in the
files it is for.

So a member may declare `dispatch_when_paths` on the template: repo-relative
prefixes, matched the way `agent_scope.is_path_in_scope` matches (a path equal
to a prefix, or under it). A member with none is dispatched always, which is
every template written before this field existed.

The diff is what this ticket's runs recorded changing, outside the stage being
decided. Outside it because the stage's own members could otherwise move the
answer mid-stage: a member left out at dispatch would turn outstanding at
settlement with nothing to dispatch it.

EVERY UNKNOWN DISPATCHES, the rule `review_relens` follows. One earlier run with
no changed-path record makes the diff unknown, and an unknown diff is not one
that misses the trigger.
"""

from __future__ import annotations

import json

from loregarden.models.domain import AgentRun, ParallelAgentSpec, Ticket, WorkflowStageDef
from loregarden.services.agent_scope import is_path_in_scope
from sqlmodel import Session, col, select

#: How many trigger prefixes the skip reason spells out before summarising.
_SHOWN_PREFIXES = 4


def changed_paths_outside_stage(
    session: Session, ticket: Ticket, stage_key: str
) -> set[str] | None:
    """Every path this ticket's runs outside ``stage_key`` changed, or None if unknown.

    No run at all is unknown, not empty: a ticket that reaches review with no
    run on record got its changes some way nothing recorded (a hand-made
    branch, an unrecorded harness), and those changes may be in any lane's paths.
    """
    rows = session.exec(
        select(AgentRun.changed_paths_json, AgentRun.changed_paths_recorded_at).where(
            col(AgentRun.ticket_id) == ticket.id,
            col(AgentRun.stage_key) != stage_key,
        )
    ).all()
    if not rows:
        return None
    changed: set[str] = set()
    for raw, recorded_at in rows:
        if recorded_at is None:
            return None
        changed.update(path for path in json.loads(raw or "[]") if path)
    return changed


def skip_reason(spec: ParallelAgentSpec, changed: set[str] | None) -> str:
    """Why the diff does not call for ``spec``, or "" when it must be dispatched."""
    triggers = tuple(prefix.strip().strip("/") for prefix in spec.dispatch_when_paths)
    triggers = tuple(prefix for prefix in triggers if prefix)
    if not triggers or changed is None:
        return ""
    if any(is_path_in_scope(path, triggers) for path in changed):
        return ""
    shown = ", ".join(triggers[:_SHOWN_PREFIXES])
    more = f" (+{len(triggers) - _SHOWN_PREFIXES} more)" if len(triggers) > _SHOWN_PREFIXES else ""
    return (
        f"the ticket's {len(changed)} changed files touch none of its "
        f"dispatch_when_paths ({shown}{more})"
    )


def members_called_for(
    session: Session, ticket: Ticket, stage_def: WorkflowStageDef, stage_key: str
) -> list[ParallelAgentSpec]:
    """The members of ``stage_def`` this ticket's diff calls for, in declaration order.

    Reads the diff only when some member declares a trigger, so a stage with
    none costs no query.
    """
    specs = list(stage_def.parallel_agents)
    if not any(spec.dispatch_when_paths for spec in specs):
        return specs
    changed = changed_paths_outside_stage(session, ticket, stage_key)
    return [spec for spec in specs if not skip_reason(spec, changed)]
