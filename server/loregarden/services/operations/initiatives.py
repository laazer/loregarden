"""An initiative's membership and plan, as operations: track a ticket or stop,
read the plan, switch the autopilot, start ready work, mark work for a person.

These were written twice, as the planner's MCP tools and as routes under
`/api/initiatives/{id}/`, and the two had drifted. The tools took an
initiative's external id and the routes did not; the tools let any ticket's
UUID stand in for an initiative when starting work or marking it, where the
routes refused anything but an initiative; and the initiatives route turned a
refused autopilot switch into a 500 where the ticket route said 409. Each
operation now resolves its tickets the one way and refuses the same things on
every transport.

The edit is one; the reply is the transport's. An agent has always been
answered with a short JSON summary, and the Initiatives page with its views.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any

from loregarden.models.domain import (
    AppetiteSet,
    AutopilotAction,
    AutopilotUpdate,
    DriveUpdate,
    InitiativeCyclesView,
    InitiativePlan,
    InitiativePlanView,
    InitiativeView,
    StartWorkOutcome,
    SubtreeAutopilotView,
    Ticket,
)
from loregarden.services.cycle_accounting import initiative_cycles
from loregarden.services.initiative_appetite import accept_blueprint, set_appetite
from loregarden.services.initiative_autopilot import (
    OPERATOR_ACTOR,
    AutopilotRefusedError,
    mark_needs_person,
    off_by_operator_or_clock,
    run_autopilot,
    set_autopilot,
    start_ready_work,
)
from loregarden.services.initiative_drive import set_drive
from loregarden.services.initiative_membership import add_member, remove_member
from loregarden.services.initiative_plan_service import plan_view
from loregarden.services.initiative_service import get_initiative, load_initiative
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.subtree_autopilot import subtree_autopilot_view
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session

#: The planner's tools have always refused a key they do not read.
_STRICT = ConfigDict(extra="forbid", use_attribute_docstrings=True)

#: Who an edit made on the Initiatives page is attributed to.
_OPERATOR = OPERATOR_ACTOR


class PlanNotFound(ValueError):
    """The initiative, plan root or membership a request names is not there."""


class MemberChange(BaseModel):
    """``ticket_id`` joins or leaves ``initiative_id``; each a UUID or an external id."""

    model_config = _STRICT

    initiative_id: str
    """Initiative id, or its external id (e.g. init-tinkercg-build-1)."""
    ticket_id: str
    """Ticket id, or its external id (e.g. lg-milestone-that-780)."""


class InitiativeRef(BaseModel):
    model_config = _STRICT

    initiative_id: str
    """Initiative id, or its external id (e.g. init-tinkercg-build-1)."""


class AppetiteChange(AppetiteSet):
    """An appetite for ``initiative_id``: a UUID or an external id."""

    model_config = _STRICT

    initiative_id: str
    """The initiative whose appetite this sets: its uuid or external id."""


class AutopilotSwitch(AutopilotUpdate):
    """The autopilot of ``initiative_id``: a UUID or an external id."""

    model_config = _STRICT

    initiative_id: str
    """The initiative, milestone or parent ticket: its uuid or external id."""


class DriveSwitch(DriveUpdate):
    """Drive for ``initiative_id``: a UUID or an external id."""

    model_config = _STRICT

    initiative_id: str
    """Initiative id, or its external id (e.g. init-tinkercg-build-1)."""


class TicketSelection(BaseModel):
    """Plan tickets of ``initiative_id``, by the UUIDs the plan's nodes carry."""

    model_config = _STRICT

    initiative_id: str
    """Initiative id, or its external id (e.g. init-tinkercg-build-1)."""
    ticket_ids: list[str]
    """Ticket ids (uuid) from the plan's nodes."""


class NeedsPersonMark(TicketSelection):
    needs_person: bool = True
    """True marks them as needing a person; false clears the mark."""


@dataclass(frozen=True)
class AutopilotSwitched:
    root_id: str
    enabled: bool
    max_parallel: int
    queued_now: int


@dataclass(frozen=True)
class NeedsPersonMarked:
    initiative_id: str
    changed: list[str]
    needs_person: bool


@contextmanager
def _found() -> Iterator[None]:
    """The services say "not there" with `LookupError`; a route says 404."""
    try:
        yield
    except LookupError as exc:
        raise PlanNotFound(str(exc)) from exc


def _ticket(session: Session, ref: str) -> Ticket:
    return OrchestrationCallbackService(session).resolve_ticket(ticket_id=ref)


def _initiative(session: Session, ref: str) -> Ticket:
    ticket = _ticket(session, ref)
    with _found():
        return load_initiative(session, ticket.id)


def _by(caller: Caller, agent: str) -> str:
    return _OPERATOR if caller.transport is Transport.REST else agent


def _add_member(session: Session, args: MemberChange, caller: Caller) -> str:
    initiative = _initiative(session, args.initiative_id)
    ticket = _ticket(session, args.ticket_id)
    with _found():
        add_member(session, initiative.id, ticket.id, actor=_by(caller, "agent"))
    return initiative.id


def _remove_member(session: Session, args: MemberChange, _caller: Caller) -> str:
    initiative = _initiative(session, args.initiative_id)
    ticket = _ticket(session, args.ticket_id)
    with _found():
        remove_member(session, initiative.id, ticket.id)
    return initiative.id


def _plan(session: Session, args: InitiativeRef, _caller: Caller) -> InitiativePlanView:
    initiative = _initiative(session, args.initiative_id)
    return plan_view(session, initiative.id)


def _cycles(session: Session, args: InitiativeRef, _caller: Caller) -> InitiativeCyclesView:
    initiative = _initiative(session, args.initiative_id)
    spent = initiative_cycles(session, initiative.id)
    return InitiativeCyclesView(
        initiative_id=initiative.id,
        cycles_spent=spent.cycles,
        piece_count=spent.piece_count,
        unknown_pieces=spent.unknown_pieces,
    )


def _set_appetite(session: Session, args: AppetiteChange, caller: Caller) -> InitiativePlanView:
    """Append an appetite version and answer with the plan the band re-renders.

    The write replies with the whole plan so the dialog needs no second fetch.
    Both of AC2's refusals — below one cycle, and a post-baseline write that is
    not replan-sourced — are `ValueError`s, which REST answers as 400 with the
    reason in the detail: that string is what `describeError` shows inline
    under the field, and a refusal with no words is a dialog that cannot
    explain a decision the server has already made.
    """
    initiative = _initiative(session, args.initiative_id)
    set_appetite(
        session,
        initiative.id,
        cycles=args.cycles,
        source=args.source,
        note=args.note,
        created_by=_by(caller, "agent"),
    )
    return plan_view(session, initiative.id)


def _accept_blueprint(session: Session, args: InitiativeRef, _caller: Caller) -> InitiativePlanView:
    """Freeze the appetite and snapshot the scope the blueprint was accepted at.

    An uncomparable baseline and one over the appetite are both accepted — the
    appetite constrains the blueprint by being visible, not by being enforced —
    so the only refusals here are "no appetite" and "no pieces".
    """
    initiative = _initiative(session, args.initiative_id)
    accept_blueprint(session, initiative.id)
    return plan_view(session, initiative.id)


#: The most an agent may run at once. Only the operator sets a higher cap.
AGENT_MAX_PARALLEL = 1


def _agents_cap(
    session: Session, root: Ticket, update: AutopilotUpdate, caller: Caller
) -> AutopilotUpdate:
    """An agent may turn the autopilot on, but only to run one ticket at a time.

    Drive threads turned init-tinkercg-build-1's autopilot on at max_parallel 4,
    twice within an hour of the operator setting 1 (2026-12-14), and four tickets
    started each time. So an agent may not ask for more than one, and turning it
    on lowers a higher stored cap to one rather than running under it. The
    operator's own picker (REST) is unchanged.
    """
    if caller.transport is Transport.REST:
        return update
    if update.max_parallel is not None and update.max_parallel > AGENT_MAX_PARALLEL:
        raise AutopilotRefusedError(
            f"an agent may set max_parallel for {root.external_id} only to "
            f"{AGENT_MAX_PARALLEL}, not {update.max_parallel}; the operator sets a higher cap. "
            "Leave max_parallel out, or ask the operator."
        )
    plan = session.get(InitiativePlan, root.id) or InitiativePlan(initiative_id=root.id)
    if update.enabled and not plan.autopilot:
        _refuse_agent_turning_back_on(session, root)
    if update.enabled and plan.max_parallel > AGENT_MAX_PARALLEL:
        return update.model_copy(update={"max_parallel": AGENT_MAX_PARALLEL})
    return update


def _refuse_agent_turning_back_on(session: Session, root: Ticket) -> None:
    """An agent may not undo the operator's "off", or its timer's.

    The Drive thread on init-tinkercg-build-1 turned the autopilot back on
    three times on 2026-12-15: twice minutes after it stopped at the end of its
    12h, and once 15 minutes after the operator turned it off. Its prompt said
    to turn on an autopilot that was off while items were ready, and nothing
    told it why it was off. So the tool tells it, and only the operator turns
    those back on. A breaker pause stays the agent's to clear.
    """
    off = off_by_operator_or_clock(session, root.id)
    if off is None:
        return
    when = off.created_at.strftime("%Y-%m-%d %H:%M UTC")
    why = (
        "the operator turned it off"
        if off.action == AutopilotAction.DISABLED
        else f"it stopped on its own timer or schedule ({off.detail})"
    )
    raise AutopilotRefusedError(
        f"the autopilot for {root.external_id} is off because {why} at {when}; only the "
        "operator turns it back on. Leave it off, and say so to the operator if ready work "
        "is waiting on it."
    )


def _switch(
    session: Session, root: Ticket, update: AutopilotUpdate, caller: Caller
) -> AutopilotSwitched:
    update = _agents_cap(session, root, update, caller)
    with _found():
        plan = set_autopilot(session, root.id, update, actor=_by(caller, "planner"))
    # Turning it on queues the first batch now rather than at the next tick.
    queued = run_autopilot(session, root.id) if plan.autopilot else 0
    return AutopilotSwitched(
        root_id=root.id,
        enabled=plan.autopilot,
        max_parallel=plan.max_parallel,
        queued_now=queued,
    )


def _set_plan_autopilot(
    session: Session, args: AutopilotSwitch, caller: Caller
) -> AutopilotSwitched:
    """Any plan root: an initiative, a milestone or a parent ticket."""
    return _switch(session, _ticket(session, args.initiative_id), args, caller)


def _set_initiative_autopilot(
    session: Session, args: AutopilotSwitch, caller: Caller
) -> AutopilotSwitched:
    return _switch(session, _initiative(session, args.initiative_id), args, caller)


def _set_drive(session: Session, args: DriveSwitch, _caller: Caller) -> str:
    initiative = _initiative(session, args.initiative_id)
    set_drive(session, initiative.id, enabled=args.enabled)
    return initiative.id


def _drive_plan(session: Session, initiative_id: str) -> InitiativePlanView:
    return plan_view(session, initiative_id)


def _start_work(
    session: Session, args: TicketSelection, caller: Caller
) -> dict[str, StartWorkOutcome]:
    initiative = _initiative(session, args.initiative_id)
    with _found():
        return start_ready_work(
            session, initiative.id, args.ticket_ids, actor=_by(caller, "planner")
        )


def _mark_needs_person(
    session: Session, args: NeedsPersonMark, _caller: Caller
) -> NeedsPersonMarked:
    initiative = _initiative(session, args.initiative_id)
    with _found():
        changed = mark_needs_person(
            session, initiative.id, args.ticket_ids, needs_person=args.needs_person
        )
    return NeedsPersonMarked(initiative.id, changed, args.needs_person)


def _members_reply(session: Session, initiative_id: str) -> dict[str, Any]:
    """The initiative's top-level tickets, as an agent has always read them."""
    view = get_initiative(session, initiative_id)
    return {
        "initiative": view.external_id,
        "items": [
            {
                "id": m.id,
                "external_id": m.external_id,
                "work_item_type": m.work_item_type.value,
                "workspace_slug": m.workspace_slug,
                "member": m.member,
                "home_milestone": m.home_milestone,
            }
            for m in view.milestones
        ],
    }


def _initiative_reply(session: Session, initiative_id: str) -> InitiativeView:
    return get_initiative(session, initiative_id)


def _no_body(_session: Session, _initiative_id: str) -> None:
    """The page's removal is a 204; the route answers it."""
    return None


def _plan_payload(_session: Session, view: InitiativePlanView) -> dict[str, Any]:
    return view.model_dump(mode="json")


def _switched_payload(_session: Session, switched: AutopilotSwitched) -> dict[str, Any]:
    return {
        "enabled": switched.enabled,
        "max_parallel": switched.max_parallel,
        "queued_now": switched.queued_now,
    }


def _switched_plan(session: Session, switched: AutopilotSwitched) -> InitiativePlanView:
    return plan_view(session, switched.root_id)


def _switched_subtree(session: Session, switched: AutopilotSwitched) -> SubtreeAutopilotView:
    return subtree_autopilot_view(session, switched.root_id)


def _marked_payload(_session: Session, marked: NeedsPersonMarked) -> dict[str, Any]:
    return {"changed": marked.changed, "needs_person": marked.needs_person}


def _marked_plan(session: Session, marked: NeedsPersonMarked) -> InitiativePlanView:
    return plan_view(session, marked.initiative_id)


def _agent_and_page(
    agent: Callable[[Session, Any], Any], page: Callable[[Session, Any], Any] | None
) -> Mapping[Transport, Callable[[Session, Any], Any]]:
    replies: dict[Transport, Callable[[Session, Any], Any]] = {
        Transport.MCP: agent,
        Transport.CLI: agent,
    }
    if page is not None:
        replies[Transport.REST] = page
    return replies


INITIATIVES = (
    Operation(
        id=OperationId.INITIATIVE_MEMBER_ADD,
        effect=Effect.WRITE,
        args=MemberChange,
        handler=_add_member,
        replies=_agent_and_page(_members_reply, _initiative_reply),
    ),
    Operation(
        id=OperationId.INITIATIVE_MEMBER_REMOVE,
        effect=Effect.WRITE,
        args=MemberChange,
        handler=_remove_member,
        replies=_agent_and_page(_members_reply, _no_body),
    ),
    Operation(
        id=OperationId.INITIATIVE_PLAN,
        effect=Effect.READ,
        args=InitiativeRef,
        handler=_plan,
        replies=_agent_and_page(_plan_payload, None),
    ),
    Operation(
        id=OperationId.PLAN_AUTOPILOT_SET,
        effect=Effect.WRITE,
        args=AutopilotSwitch,
        handler=_set_plan_autopilot,
        replies=_agent_and_page(_switched_payload, _switched_subtree),
    ),
    Operation(
        id=OperationId.INITIATIVE_AUTOPILOT_SET,
        effect=Effect.WRITE,
        args=AutopilotSwitch,
        handler=_set_initiative_autopilot,
        unavailable_on={
            Transport.MCP: (
                "an agent switches any plan root's autopilot, an initiative's included, "
                "through plan_autopilot_set"
            ),
            Transport.CLI: (
                "the CLI runs MCP's tools, which switch an initiative's autopilot "
                "through plan_autopilot_set"
            ),
        },
        replies={Transport.REST: _switched_plan},
    ),
    Operation(
        id=OperationId.INITIATIVE_DRIVE_SET,
        effect=Effect.WRITE,
        args=DriveSwitch,
        handler=_set_drive,
        unavailable_on={
            Transport.MCP: (
                "Drive decides when an agent is woken; the operator turns it on, so a "
                "thread cannot keep itself awake"
            ),
            Transport.CLI: "the CLI runs MCP's tools, which do not offer this switch",
        },
        replies={Transport.REST: _drive_plan},
    ),
    Operation(
        id=OperationId.INITIATIVE_CYCLES,
        effect=Effect.READ,
        args=InitiativeRef,
        handler=_cycles,
        unavailable_on={
            Transport.MCP: (
                "an agent reads cycles_spent, the appetite and the baseline on "
                "get_initiative_plan, and a piece's own cycles on get_ticket"
            ),
            Transport.CLI: (
                "the CLI runs MCP's tools, which carry these figures on the plan and ticket reads"
            ),
        },
    ),
    Operation(
        id=OperationId.INITIATIVE_APPETITE_SET,
        effect=Effect.WRITE,
        args=AppetiteChange,
        handler=_set_appetite,
        unavailable_on={
            Transport.MCP: (
                "the appetite is an operator's number: an agent establishing an "
                "initiative passes appetite_cycles on create_ticket, and the replan "
                "review that may move a frozen one is lg-scope-control-2855's"
            ),
            Transport.CLI: "the CLI runs MCP's tools, which do not offer this write",
        },
    ),
    Operation(
        id=OperationId.INITIATIVE_BASELINE_ACCEPT,
        effect=Effect.WRITE,
        args=InitiativeRef,
        handler=_accept_blueprint,
        unavailable_on={
            Transport.MCP: (
                "accepting a blueprint is a person's act: it freezes the appetite "
                "every later comparison is made against"
            ),
            Transport.CLI: "the CLI runs MCP's tools, which do not offer this write",
        },
    ),
    Operation(
        id=OperationId.INITIATIVE_WORK_START,
        effect=Effect.WRITE,
        args=TicketSelection,
        handler=_start_work,
    ),
    Operation(
        id=OperationId.INITIATIVE_NEEDS_PERSON,
        effect=Effect.WRITE,
        args=NeedsPersonMark,
        handler=_mark_needs_person,
        replies=_agent_and_page(_marked_payload, _marked_plan),
    ),
)
