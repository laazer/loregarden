"""What the server saw when a run launched an instance, kept per ticket.

The visual lane's `not_captured` is its own claim. Where the workspace declares
everything a visual review needs, the server could not tell "the instance would
not start because of the machine" from "the lane did not try" or "the ticket's
change broke startup", so every such non-capture was sent back for rework
until the loop cap paused the ticket for the wrong reason (lg-tickets-reach-2993).

`loregarden_launch_instance` is the one door every run's launch goes through,
so it records each outcome here, against the calling run's ticket. A launch the
instance manager refused before the process ran any of the ticket's code (no
free port, a process that could not be started at all) is the machine's fault.
A launch that started and then exited is NOT one: the ticket's own change can
make a server crash on boot, and rework is right there.
"""

from __future__ import annotations

import json

from lore_eden.instances.failures import FailureKind
from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.models.domain import AgentRun, Artifact, ArtifactKind, Ticket
from pydantic import BaseModel, ValidationError
from sqlmodel import Session, col, select

#: Refusals the ticket's own code cannot have caused: the manager raised them
#: before the process ran (`lore_eden.instances.manager.InstanceLaunchError`
#: wraps an OSError from mkdir/exec; `NoFreePortError` is the port range).
ENVIRONMENT_FAILURES = frozenset({FailureKind.NO_FREE_PORT, FailureKind.LAUNCH_FAILED})


class LaunchReply(BaseModel):
    """The launch tool's JSON reply, as far as this record needs it."""

    ok: bool
    error_kind: FailureKind | None = None
    error: str = ""


class LaunchOutcome(BaseModel):
    """One launch attempt by one run, as the server saw it."""

    template: str
    ok: bool
    error_kind: FailureKind | None = None
    error: str = ""

    def describe(self) -> str:
        """A phrase for a person: up, or refused and the kind the launch tool named."""
        if self.ok:
            return "launched"
        kind = self.error_kind.value if self.error_kind is not None else "unclassified"
        return f"refused at launch ({kind})"

    @property
    def environment_fault(self) -> bool:
        return not self.ok and self.error_kind in ENVIRONMENT_FAILURES


def record_launch_outcome(session: Session, run_id: str, template: str, reply: str) -> None:
    """Keep what the launch tool answered against the calling run's ticket.

    A call with no run, or a run with no ticket (a person's terminal), has no
    ticket to answer for and records nothing. A reply that does not parse is
    the launch tool breaking its own contract, and raises rather than writing a
    record nobody can read.
    """
    run = session.get(AgentRun, run_id) if run_id else None
    if run is None or not run.ticket_id:
        return
    parsed = LaunchReply.model_validate(json.loads(reply))
    outcome = LaunchOutcome(
        template=template, ok=parsed.ok, error_kind=parsed.error_kind, error=parsed.error
    )
    session.add(
        Artifact(
            ticket_id=run.ticket_id,
            run_id=run.id,
            kind=ArtifactKind.INSTANCE_LAUNCH,
            title=f"{template}: {outcome.describe()}",
            content_json=outcome.model_dump_json(),
        )
    )
    session.commit()


def visual_lane_launch_fault(session: Session, ticket: Ticket) -> LaunchOutcome | None:
    """The machine refusing this round's visual-lane launch, or None.

    "This round" is bounded by the visual QA results: the launch must come
    after the previous result and no later than the latest one, so a refusal
    from an earlier round cannot excuse a lane that did not try this time. The
    last launch in that window decides; a refusal followed by a launch that
    came up is no fault.

    Raises ``ValueError`` naming the record when it no longer validates.
    """
    results = session.exec(
        select(Artifact.created_at)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.VISUAL_QA_RESULT)
        .order_by(col(Artifact.created_at).desc())
        .limit(2)
    ).all()
    if not results:
        return None
    query = (
        select(Artifact)
        .join(AgentRun, col(AgentRun.id) == col(Artifact.run_id))
        .where(
            Artifact.ticket_id == ticket.id,
            Artifact.kind == ArtifactKind.INSTANCE_LAUNCH,
            AgentRun.agent_id == VISUAL_QA_AGENT_ID,
            col(Artifact.created_at) <= results[0],
        )
    )
    if len(results) > 1:
        query = query.where(col(Artifact.created_at) > results[1])
    latest = session.exec(query.order_by(col(Artifact.created_at).desc())).first()
    if latest is None:
        return None
    try:
        outcome = LaunchOutcome.model_validate_json(latest.content_json)
    except ValidationError as exc:
        raise ValueError(
            f"{ticket.external_id}'s instance launch record ({latest.id}) no longer validates: "
            f"{exc}"
        ) from exc
    return outcome if outcome.environment_fault else None
