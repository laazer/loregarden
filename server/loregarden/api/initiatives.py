"""Cross-workspace reads for initiatives, and their schedules.

Ticket writes are the ticket endpoints': create with `work_item_type=initiative`
and no workspace, attach or detach a milestone with `PATCH /tickets/{id}`
`parent_ticket_id`, delete with `DELETE /tickets/{id}`. The board reads
`GET /tickets?ancestor_ticket_id=`.

What lives here beyond reads is the schedule: the plan (targets, order, mode),
the planner's proposals, and the planner conversation — and membership: a
ticket the initiative tracks without parenting it (`initiative_membership`).
"""

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from loregarden.api.operation_inputs import OperationBody
from loregarden.api.operation_routes import run_rest_operation
from loregarden.db.session import get_session
from loregarden.models.domain import (
    DEFAULT_SPRINT_DAYS,
    MAX_SPRINT_DAYS,
    MIN_SPRINT_DAYS,
    AutopilotUpdate,
    DriveUpdate,
    FrictionEvidenceList,
    InitiativeCyclesView,
    InitiativeMilestoneView,
    InitiativePlanUpdate,
    InitiativePlanView,
    InitiativeSuggestionSet,
    InitiativeView,
    PlannerTurnMode,
    StartWorkOutcome,
    SuggestedItem,
    SuggestionApply,
    SuggestionApplyResult,
    SuggestionRequest,
    WorkspaceRuntimeSettings,
    WorkspaceRuntimeUpdate,
)
from loregarden.services.initiative_membership import member_candidates
from loregarden.services.initiative_plan_service import (
    ScheduleValidationError,
    accept_proposal,
    discard_proposal,
    update_plan,
)
from loregarden.services.initiative_planner_service import (
    PlannerChatSnapshot,
    PlannerConflictError,
    cancel_planner_turn,
    planner_snapshot,
    schedule_planner_turn,
    set_planner_runtime,
    start_turn,
)
from loregarden.services.initiative_service import (
    attachable_milestones,
    get_initiative,
    list_initiatives,
)
from loregarden.services.initiative_suggestion_agent import regroup_with_agent
from loregarden.services.initiative_suggestions import (
    SuggestionConflictError,
    addable_work,
    apply_suggestions,
    suggest_initiatives,
)
from loregarden.services.operations import OperationId
from pydantic import BaseModel
from sqlmodel import Session

router = APIRouter(prefix="/initiatives", tags=["initiatives"])

#: Why an agent's request to turn Drive on was refused, worded for the agent.
DRIVE_ON_REFUSED = (
    "Drive is the operator's switch: only the Loregarden app turns it on. "
    "If the initiative needs Drive, ask the operator to turn it on."
)

#: Who an edit made on this page is attributed to.
_OPERATOR = "human"


class InitiativeMemberAdd(
    OperationBody, operation=OperationId.INITIATIVE_MEMBER_ADD, supplied={"initiative_id"}
):
    """A ticket to track, with its subtree, without re-parenting it."""


class TicketSelection(
    OperationBody, operation=OperationId.INITIATIVE_WORK_START, supplied={"initiative_id"}
):
    """Plan tickets to queue, by the UUIDs the plan's nodes carry."""


class NeedsPersonUpdate(
    OperationBody, operation=OperationId.INITIATIVE_NEEDS_PERSON, supplied={"initiative_id"}
):
    """Plan tickets to mark as needing a person, or to clear."""


class PlannerMessageCreate(BaseModel):
    content: str = ""
    mode: PlannerTurnMode = PlannerTurnMode.CHAT


@router.get("", response_model=list[InitiativeView])
def list_initiatives_endpoint(session: Session = Depends(get_session)) -> list[InitiativeView]:
    return list_initiatives(session)


@router.get("/attachable-milestones", response_model=list[InitiativeMilestoneView])
def attachable_milestones_endpoint(
    session: Session = Depends(get_session),
) -> list[InitiativeMilestoneView]:
    return attachable_milestones(session)


@router.get("/suggestions", response_model=InitiativeSuggestionSet)
def suggestions_endpoint(
    sprint_days: int = Query(default=DEFAULT_SPRINT_DAYS, ge=MIN_SPRINT_DAYS, le=MAX_SPRINT_DAYS),
    session: Session = Depends(get_session),
) -> InitiativeSuggestionSet:
    """Instant keyword themes plus a paced sprint, from work no initiative owns."""
    return suggest_initiatives(session, days=sprint_days)


@router.post("/suggestions/agent", response_model=InitiativeSuggestionSet)
def agent_suggestions_endpoint(
    body: SuggestionRequest, session: Session = Depends(get_session)
) -> InitiativeSuggestionSet:
    """One agent turn over the same candidates. Synchronous: it holds the request
    for as long as the turn takes, and nothing is stored if it is abandoned."""
    try:
        return regroup_with_agent(session, days=body.sprint_days)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except (RuntimeError, TimeoutError) as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/suggestions/apply", response_model=SuggestionApplyResult, status_code=201)
def apply_suggestions_endpoint(
    body: SuggestionApply, session: Session = Depends(get_session)
) -> SuggestionApplyResult:
    try:
        return apply_suggestions(session, body)
    except SuggestionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{initiative_id}", response_model=InitiativeView)
def get_initiative_endpoint(
    initiative_id: str, session: Session = Depends(get_session)
) -> InitiativeView:
    try:
        return get_initiative(session, initiative_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{initiative_id}/addable-work", response_model=list[SuggestedItem])
def addable_work_endpoint(
    initiative_id: str,
    search: str = Query(min_length=2, max_length=200),
    session: Session = Depends(get_session),
) -> list[SuggestedItem]:
    """Open features and bugs that could join a sprint-style initiative."""
    return addable_work(session, initiative_id, search)


@router.get("/{initiative_id}/member-candidates", response_model=list[InitiativeMilestoneView])
def member_candidates_endpoint(
    initiative_id: str,
    search: str = Query(min_length=2, max_length=200),
    session: Session = Depends(get_session),
) -> list[InitiativeMilestoneView]:
    """Tickets of any type but initiative, in any workspace, it does not cover yet."""
    try:
        return member_candidates(session, initiative_id, search)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{initiative_id}/members", response_model=InitiativeView, status_code=201)
def add_member_endpoint(
    initiative_id: str, body: InitiativeMemberAdd, session: Session = Depends(get_session)
) -> InitiativeView:
    """Track a ticket and its subtree without re-parenting it; returns the initiative."""
    return run_rest_operation(
        session,
        OperationId.INITIATIVE_MEMBER_ADD,
        {**body.model_dump(), "initiative_id": initiative_id},
    )


@router.delete("/{initiative_id}/members/{ticket_id}", status_code=204)
def remove_member_endpoint(
    initiative_id: str, ticket_id: str, session: Session = Depends(get_session)
) -> Response:
    """Stop tracking a member. The ticket itself is not changed."""
    run_rest_operation(
        session,
        OperationId.INITIATIVE_MEMBER_REMOVE,
        {"initiative_id": initiative_id, "ticket_id": ticket_id},
    )
    return Response(status_code=204)


@router.get("/{initiative_id}/plan", response_model=InitiativePlanView)
def get_plan_endpoint(
    initiative_id: str, session: Session = Depends(get_session)
) -> InitiativePlanView:
    return run_rest_operation(
        session, OperationId.INITIATIVE_PLAN, {"initiative_id": initiative_id}
    )


@router.get(
    "/{initiative_id}/friction/loops/{loop_key}/evidence", response_model=FrictionEvidenceList
)
def friction_evidence_endpoint(
    initiative_id: str, loop_key: str, session: Session = Depends(get_session)
) -> FrictionEvidenceList:
    """One friction loop's individual filings, fetched when its row is expanded.

    Not part of `GET /plan`: that payload is polled every 30 seconds and the
    largest initiative's subtree already holds 14,511 artifacts, so the roll-up
    carries counts and this carries rows. Scoped exactly as `evidence_count` is,
    through the same function, so `len(evidence)` equals that loop's count in
    the same plan payload.

    REST only, and the operation says why: there is no MCP read tool for it
    (AC12), because the roll-up already rides the plan view both transports
    return. 404s for an unknown loop key, an unknown initiative, a milestone in
    the initiative slot, and a loop filed only outside this initiative's plan
    graph.
    """
    return run_rest_operation(
        session,
        OperationId.FRICTION_EVIDENCE_READ,
        {"initiative_id": initiative_id, "loop_key": loop_key},
    )


class AppetiteBody(
    OperationBody, operation=OperationId.INITIATIVE_APPETITE_SET, supplied={"initiative_id"}
):
    """The appetite in cycles the blueprint will be shaped to, and why that number."""


@router.get("/{initiative_id}/cycles", response_model=InitiativeCyclesView)
def get_cycles_endpoint(
    initiative_id: str, session: Session = Depends(get_session)
) -> InitiativeCyclesView:
    """What this initiative has spent, in cycles. A read, and it writes nothing.

    404s for a milestone or an unknown id, as `GET /plan` beside it already
    does: "nothing is there" and "nothing has been spent" must not collapse
    into one answer.
    """
    return run_rest_operation(
        session, OperationId.INITIATIVE_CYCLES, {"initiative_id": initiative_id}
    )


@router.post("/{initiative_id}/appetite", response_model=InitiativePlanView)
def set_appetite_endpoint(
    initiative_id: str, body: AppetiteBody, session: Session = Depends(get_session)
) -> InitiativePlanView:
    """Append an appetite version; answers with the plan, so the dialog needs no refetch."""
    return run_rest_operation(
        session,
        OperationId.INITIATIVE_APPETITE_SET,
        {**body.model_dump(), "initiative_id": initiative_id},
    )


@router.post("/{initiative_id}/baseline", response_model=InitiativePlanView)
def accept_blueprint_endpoint(
    initiative_id: str, session: Session = Depends(get_session)
) -> InitiativePlanView:
    """Accept the blueprint as the baseline: freeze the appetite, snapshot the scope."""
    return run_rest_operation(
        session, OperationId.INITIATIVE_BASELINE_ACCEPT, {"initiative_id": initiative_id}
    )


@router.patch("/{initiative_id}/plan", response_model=InitiativePlanView)
def update_plan_endpoint(
    initiative_id: str, body: InitiativePlanUpdate, session: Session = Depends(get_session)
) -> InitiativePlanView:
    try:
        return update_plan(session, initiative_id, body, actor=_OPERATOR)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ScheduleValidationError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post(
    "/{initiative_id}/plan/proposals/{proposal_id}/accept", response_model=InitiativePlanView
)
def accept_proposal_endpoint(
    initiative_id: str, proposal_id: str, session: Session = Depends(get_session)
) -> InitiativePlanView:
    try:
        return accept_proposal(session, initiative_id, proposal_id, actor=_OPERATOR)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ScheduleValidationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post(
    "/{initiative_id}/plan/proposals/{proposal_id}/discard", response_model=InitiativePlanView
)
def discard_proposal_endpoint(
    initiative_id: str, proposal_id: str, session: Session = Depends(get_session)
) -> InitiativePlanView:
    try:
        return discard_proposal(session, initiative_id, proposal_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ScheduleValidationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.patch("/{initiative_id}/autopilot", response_model=InitiativePlanView)
def update_autopilot_endpoint(
    initiative_id: str, body: AutopilotUpdate, session: Session = Depends(get_session)
) -> InitiativePlanView:
    """Turning it on queues the first batch now rather than at the next tick."""
    # The engine takes any parent (`api.ticket_autopilot`); this page is initiatives'.
    return run_rest_operation(
        session,
        OperationId.INITIATIVE_AUTOPILOT_SET,
        {"initiative_id": initiative_id, **body.model_dump(exclude_unset=True)},
    )


@router.patch("/{initiative_id}/drive", response_model=InitiativePlanView)
def update_drive_endpoint(
    initiative_id: str,
    body: DriveUpdate,
    request: Request,
    session: Session = Depends(get_session),
) -> InitiativePlanView:
    """On, the triage thread wakes itself when the initiative stalls (`initiative_drive`).

    Only a browser turns it on. MCP already refuses the switch so a thread cannot
    keep itself awake, but this route took any localhost caller, and on
    2026-12-15 the Drive thread's own agent read Drive off and curled it back on
    overnight. A browser sends ``Origin`` on every PATCH and page script cannot
    forge or drop it; an agent's ``curl`` or ``httpx`` sends none. Off is
    accepted from anyone: stopping a thread is never the hazard.
    """
    if body.enabled and not request.headers.get("origin"):
        raise HTTPException(status_code=403, detail=DRIVE_ON_REFUSED)
    return run_rest_operation(
        session,
        OperationId.INITIATIVE_DRIVE_SET,
        {"initiative_id": initiative_id, **body.model_dump()},
    )


@router.post("/{initiative_id}/work", response_model=dict[str, StartWorkOutcome])
def start_work_endpoint(
    initiative_id: str, body: TicketSelection, session: Session = Depends(get_session)
) -> dict[str, StartWorkOutcome]:
    """Queue named tickets if the plan says they are ready; returns id -> outcome.

    `dict[str, str]` here used to stringify the outcome on the way out, so the
    client received `"status='refused' ..."` and the Start-now toast had nothing
    to read. The hold has to survive the response model to reach the operator.
    """
    return run_rest_operation(
        session,
        OperationId.INITIATIVE_WORK_START,
        {**body.model_dump(), "initiative_id": initiative_id},
    )


@router.post("/{initiative_id}/needs-person", response_model=InitiativePlanView)
def needs_person_endpoint(
    initiative_id: str, body: NeedsPersonUpdate, session: Session = Depends(get_session)
) -> InitiativePlanView:
    return run_rest_operation(
        session,
        OperationId.INITIATIVE_NEEDS_PERSON,
        {**body.model_dump(), "initiative_id": initiative_id},
    )


@router.get("/{initiative_id}/planner", response_model=PlannerChatSnapshot)
def planner_snapshot_endpoint(
    initiative_id: str, session: Session = Depends(get_session)
) -> PlannerChatSnapshot:
    try:
        return planner_snapshot(session, initiative_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/{initiative_id}/planner/messages", response_model=PlannerChatSnapshot, status_code=202
)
def send_planner_message_endpoint(
    initiative_id: str, body: PlannerMessageCreate, session: Session = Depends(get_session)
) -> PlannerChatSnapshot:
    try:
        assistant = start_turn(session, initiative_id, body.content, mode=body.mode)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PlannerConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    schedule_planner_turn(assistant.id)
    # The turn settles in its own session (at once, under LOREGARDEN_SYNC_RUNS);
    # without this the snapshot reads this session's cached pending row.
    session.expire_all()
    return planner_snapshot(session, initiative_id)


@router.post("/{initiative_id}/planner/stop", response_model=PlannerChatSnapshot)
def stop_planner_endpoint(
    initiative_id: str, session: Session = Depends(get_session)
) -> PlannerChatSnapshot:
    try:
        cancel_planner_turn(session, initiative_id)
        return planner_snapshot(session, initiative_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/{initiative_id}/planner/runtime", response_model=WorkspaceRuntimeSettings)
def update_planner_runtime_endpoint(
    initiative_id: str, body: WorkspaceRuntimeUpdate, session: Session = Depends(get_session)
) -> WorkspaceRuntimeSettings:
    try:
        return set_planner_runtime(session, initiative_id, body)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
