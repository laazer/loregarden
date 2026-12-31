"""Named domain events, published to whatever sockets are listening.

These are *notifications*, not payloads. A subscriber re-reads the state it
cares about when one arrives, rather than trusting a snapshot assembled by
whichever service happened to emit — two sources of truth for one screen
disagree eventually, and the emitter's view is the one computed on a session
that may already have moved on.

That is why `emit_execution_update` takes only a workspace id. It used to
demand the active runs, queued runs and stats, so every call site ran three
queries to build an argument that was then dropped on the floor: nothing ever
instantiated the Flask-SocketIO server these called into, so `get_ws_server()`
returned None and every emit was a no-op. Two call sites had been passing the
wrong arity for long enough to prove nobody noticed.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from loregarden.services.event_hub import event_hub

logger = logging.getLogger(__name__)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


#: The queue's topic. One, not one per workspace: the execution slots are a
#: single shared pool, so every subscriber watches the same line.
QUEUE_TOPIC = "queue"


def emit_execution_update() -> None:
    """The queue changed.

    Called when a run starts, completes, is promoted out of the queue, or the
    queue is otherwise reordered.
    """
    event_hub.publish(
        QUEUE_TOPIC,
        {"type": "execution_update", "timestamp": _now_iso()},
    )


def emit_queue_promoted(
    run_id: str,
    slot_number: int,
    *,
    ticket_id: str | None = None,
    ticket_title: str | None = None,
    stage_key: str | None = None,
    agent_id: str | None = None,
) -> None:
    """A queued run took a freed slot."""
    event_hub.publish(
        QUEUE_TOPIC,
        {
            "type": "queue_promoted",
            "timestamp": _now_iso(),
            "data": {
                "runId": run_id,
                "slotNumber": slot_number,
                "ticketId": ticket_id,
                "ticketTitle": ticket_title,
                "stageKey": stage_key,
                "agentId": agent_id,
            },
        },
    )


def emit_run_completed(
    run_id: str,
    status: str,
    *,
    ticket_id: str | None = None,
    ticket_title: str | None = None,
    stage_key: str | None = None,
    agent_id: str | None = None,
) -> None:
    """A run reached a final state, whatever that state is."""
    event_hub.publish(
        QUEUE_TOPIC,
        {
            "type": "run_completed",
            "timestamp": _now_iso(),
            "data": {
                "runId": run_id,
                "status": status,
                "ticketId": ticket_id,
                "ticketTitle": ticket_title,
                "stageKey": stage_key,
                "agentId": agent_id,
            },
        },
    )


def emit_time_limit_extended(
    lease_id: str, *, label: str, progress: str, ticket_id: str | None
) -> None:
    """A test run passed its time limit and was let go on, because it is still progressing."""
    event_hub.publish(
        QUEUE_TOPIC,
        {
            "type": "time_limit_extended",
            "timestamp": _now_iso(),
            "data": {
                "leaseId": lease_id,
                "label": label,
                "progress": progress,
                "ticketId": ticket_id,
            },
        },
    )


def emit_provider_switched(
    run_id: str,
    *,
    ticket_id: str | None,
    stage_key: str,
    from_adapter: str,
    to_adapter: str,
    cause: str,
) -> None:
    """A stage run was dispatched on a fallback provider because its own refused.

    On the queue topic, beside `run_completed`, so a client watching runs sees a
    switched run arrive as one, not as an ordinary dispatch.
    """
    event_hub.publish(
        QUEUE_TOPIC,
        {
            "type": "provider_switched",
            "timestamp": _now_iso(),
            "data": {
                "runId": run_id,
                "ticketId": ticket_id,
                "stageKey": stage_key,
                "fromAdapter": from_adapter,
                "toAdapter": to_adapter,
                "cause": cause,
            },
        },
    )


def build_error_event(
    message: str,
    code: str,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The error envelope, without publishing it.

    A failure that only one socket can see has nobody to broadcast to — the
    queue websocket reports its own failed snapshot on its own connection
    rather than to every subscriber, most of which are failing identically —
    but it must be the same shape the hub sends, because the client renders
    one.
    """
    return {
        "type": "error",
        "timestamp": _now_iso(),
        "data": {"message": message, "code": code, "context": context or {}},
    }


def emit_error(
    target_room: str,
    message: str,
    code: str,
    context: dict[str, Any] | None = None,
) -> None:
    """A service-level failure, addressed to an already-formed topic."""
    event_hub.publish(target_room, build_error_event(message, code, context))
