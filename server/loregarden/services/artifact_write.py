"""Append one artifact row to a ticket, and say so on the event bus.

The pair `OrchestrationCallbackService.attach_artifact` and
`ux_answers.amend_with_built_surface` share. It lives here rather than on the
callback service because a service that owns a writer-owned kind must be able
to append its own row without importing the orchestration callbacks — which
reach `stage_verdict`, which reads those very records.

The caller builds the row, because the columns differ by kind (evidence carries
what it proves and the commit it proves it against; nothing else does). What is
shared, and what a dead run looks like when it is missed, is the announcement:
an artifact nobody is told about is one the IDE does not show until something
else happens to refresh.

Nothing here guards anything. A kind's write authority is decided at the door
that took the request (`artifact_kind_owners.refuse_if_writer_owned`), and the
kind-specific checks stay with the caller that knows them.
"""

from __future__ import annotations

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import Artifact, EventType, Ticket
from sqlmodel import Session


def write_artifact(session: Session, ticket: Ticket, artifact: Artifact) -> Artifact:
    """Store `artifact` on `ticket`, announce it, and return the stored row."""
    session.add(artifact)
    session.commit()
    event_bus.publish(
        session,
        EventType.ARTIFACT_CREATED,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        run_id=artifact.run_id,
        artifact_id=artifact.id,
        payload={"kind": artifact.kind},
    )
    return artifact
