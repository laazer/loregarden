"""Row factories for tests whose subject is not the row itself.

Foreign keys are enforced (``db.session._enforce_foreign_keys``), so a queue
test that wants "a queued run" needs the ticket and the agent run it names to
exist. Writing that out inline is noise in a test about queue ordering, and
getting it wrong fails for a reason that has nothing to do with the assertion.

Each factory commits before returning. That is not incidental: SQLAlchemy orders
a flush by mapper *relationships*, and these models are joined by bare foreign
key columns with no ``Relationship`` between them, so a parent and child added
to one flush can be emitted child-first. Committing the parent first is what
makes the order deterministic.

Ids are accepted rather than generated so a test can keep asserting on the
literal it already reads for ("run-1"), instead of threading a uuid through.
"""

from __future__ import annotations

import json
from datetime import datetime

from sqlmodel import Session, select

from loregarden.models.domain import (
    AgentRun,
    Artifact,
    ExitActionRequirementKind,
    ExitActionResolution,
    OperatorJudgmentRequirement,
    OrchestrationRun,
    OrchestrationRunStatus,
    QueuedRun,
    StageReportStatus,
    Ticket,
    TicketState,
    WorkflowExitAction,
    WorkflowStageDef,
    WorkItemType,
    Workspace,
    utcnow,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.exit_actions import resolve_exit_actions
from loregarden.services.tickets.ticket_service import TicketService

# Where a workspace points when the test never said. Absolute and deliberately
# nonexistent, because `resolve_workspace_root` resolves a *relative* path
# against `settings.repo_root` — so "." and "" both name the checkout the suite
# is running in. A test that reaches git through one of these workspaces would
# then check branches out in the developer's own tree, which has happened. This
# path fails loudly instead, and names itself in the error.
NO_REPO = "/loregarden-test-workspace-with-no-repo"


def make_workspace(
    session: Session,
    *,
    workspace_id: str | None = None,
    slug: str = "proj",
    repo_path: str = NO_REPO,
) -> Workspace:
    if workspace_id:
        existing_by_id = session.get(Workspace, workspace_id)
        if existing_by_id:
            return existing_by_id
    existing = session.exec(select(Workspace).where(Workspace.slug == slug)).first()
    if existing:
        return existing
    workspace = Workspace(slug=slug, name=slug, repo_path=repo_path)
    if workspace_id:
        workspace.id = workspace_id
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


def make_workspace_with_workflow(
    session: Session,
    *,
    slug: str,
    like: str = "loregarden",
    repo_path: str = NO_REPO,
) -> Workspace:
    """A workspace that can hold executable work items, not merely exist.

    `make_workspace` leaves `workflow_template_id` unset, and `create_ticket`
    refuses an executable work item in a workspace with no template ("Workspace
    has no workflow template for executable work items") — so every suite that
    puts tickets in a SECOND workspace has had to wire one by hand, which half a
    dozen of them do inline. A real workspace is bootstrapped with a template;
    this is the factory for one, borrowing the template the seeded workspace
    already uses rather than inventing a second.

    Left as a separate factory rather than folded into `make_workspace`, because
    a workspace with no template is a real state some suites need to exercise.
    """
    workspace = make_workspace(session, slug=slug, repo_path=repo_path)
    if workspace.workflow_template_id:
        return workspace
    home = session.exec(select(Workspace).where(Workspace.slug == like)).first()
    if home and home.workflow_template_id:
        workspace.workflow_template_id = home.workflow_template_id
        session.add(workspace)
        session.commit()
        session.refresh(workspace)
    return workspace


#: What a ticket built here says done means, so it is runnable (AC1). One
#: criterion, because the count is never the point — only whether there are any.
DEFAULT_CRITERIA: list[str] = ["It does what the ticket says"]


def make_ticket(
    session: Session,
    *,
    #: None only for an initiative, which binds to no workspace.
    workspace_id: str | None,
    ticket_id: str | None = None,
    external_id: str | None = None,
    title: str = "Test ticket",
    work_item_type: WorkItemType = WorkItemType.TASK,
    #: Applied only when given, so existing callers keep the model's own default.
    #: Tests about mid-flight behaviour need IN_PROGRESS, and setting it after
    #: the fact is one more line every such test got slightly differently.
    state: TicketState | None = None,
    parent_ticket_id: str | None = None,
    description: str = "",
    #: When a resolved ticket closed. Defaults to now for a resolved `state`,
    #: as `ticket_state_service` would stamp it; schedule forecasts read it.
    resolved_at: datetime | None = None,
    #: Planted straight onto the column, past the write-time cap if asked. This
    #: factory is how a suite plants the over-cap rows the guard exists to
    #: refuse — every writer refuses them, which is the point — so it is a
    #: parameter here rather than an `.acceptance_criteria_json` assignment at
    #: each call site: the census in `test_ticket_size_guard.py` counts every
    #: module that writes that column, and one named exception is cheaper to
    #: keep honest than one per caller (lg-milestone-that-2250).
    #: Tickets here are RUNNABLE by default. A leaf with no acceptance criteria is
    #: held at every work driver (lg-work-model-2853 AC1), so a criteria-less
    #: default would make every suite that starts work assert the hold rather than
    #: the behaviour it is about. `None` means "the default criterion"; pass `[]`
    #: to build the criteria-less leaf the hold exists for, and say so at the call.
    acceptance_criteria: list[str] | None = None,
) -> Ticket:
    if ticket_id:
        existing = session.get(Ticket, ticket_id)
        if existing:
            return existing
    ticket = Ticket(
        external_id=external_id or (ticket_id or title),
        workspace_id=workspace_id,
        title=title,
        work_item_type=work_item_type,
        parent_ticket_id=parent_ticket_id,
        description=description,
        acceptance_criteria_json=serialize_criteria(
            DEFAULT_CRITERIA if acceptance_criteria is None else acceptance_criteria
        ),
    )
    if ticket_id:
        ticket.id = ticket_id
    if state is not None:
        ticket.state = state
        if state in CLOSED_TICKET_STATES:
            ticket.resolved_at = resolved_at or utcnow()
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def make_runnable(session: Session, *tickets: Ticket) -> None:
    """Give already-created tickets the criterion that makes them runnable.

    For a fixture that builds its ticket through `TicketService.create_ticket` or
    `Ticket(...)` rather than `make_ticket`: a leaf with no acceptance criteria is
    held at every work driver (lg-work-model-2853 AC1), so a suite about
    scheduling, queueing or retrying has to say that its tickets are runnable
    work. One place for the wording, so it cannot drift from `make_ticket`'s own
    default.
    """
    for ticket in tickets:
        ticket.acceptance_criteria_json = serialize_criteria(DEFAULT_CRITERIA)
        session.add(ticket)
    session.commit()
    for ticket in tickets:
        session.refresh(ticket)


def make_workspace_ticket(
    session: Session,
    external_id: str,
    *,
    slug: str = "loregarden",
    state: TicketState = TicketState.IN_PROGRESS,
    #: Passed through to `make_ticket`, so `None` is its runnable-by-default
    #: criterion and `[]` is the criteria-less leaf the start hold exists for.
    acceptance_criteria: list[str] | None = None,
) -> Ticket:
    """A ticket in an already-seeded workspace, looked up by slug.

    Three suites had grown the same five-line wrapper around `make_ticket` —
    resolve the workspace, pass IN_PROGRESS, title it after its own id — which is
    what the DRY gate flagged. The workspace lookup is the part worth sharing:
    the tests that need this are about runs, events and prompts, and none of them
    care which workspace their ticket is in beyond it existing.
    """
    workspace = session.exec(select(Workspace).where(Workspace.slug == slug)).one()
    return make_ticket(
        session,
        workspace_id=workspace.id,
        external_id=external_id,
        title=external_id,
        state=state,
        acceptance_criteria=acceptance_criteria,
    )


def make_task_in_tree(session: Session, title: str, *, slug: str = "loregarden") -> Ticket:
    """A task under a fresh milestone -> feature -> capability chain, built by `TicketService`.

    So it carries the workflow instance a real ticket has: a bare `Ticket()`
    has none, and an assertion about its stages passes without exercising
    anything. The hierarchy rules admit a task only under a capability.
    """
    svc = TicketService(session)
    parent = None
    for kind in (WorkItemType.MILESTONE, WorkItemType.FEATURE, WorkItemType.CAPABILITY):
        parent = svc.create_ticket(
            workspace_slug=slug,
            title=f"{title} — {kind.value}",
            work_item_type=kind,
            acceptance_criteria=DEFAULT_CRITERIA,
            parent_ticket_id=parent.id if parent else None,
        )
    return svc.create_ticket(
        workspace_slug=slug,
        title=title,
        work_item_type=WorkItemType.TASK,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=parent.id,
    )


def make_agent_run(
    session: Session,
    *,
    workspace_id: str,
    ticket_id: str | None = None,
    run_id: str | None = None,
    run_code: str = "RUN-1",
    agent_id: str = "backend_implementer",
    orchestration_run_id: str | None = None,
    # Remaining AgentRun fields (status, stderr, stage_key, ...) pass straight
    # through. Naming all of them here would restate the model and go stale with
    # it; SQLModel rejects a name it does not have, so a typo still fails loudly.
    **fields,
) -> AgentRun:
    if run_id:
        existing = session.get(AgentRun, run_id)
        if existing:
            return existing
    if ticket_id:
        make_ticket(session, workspace_id=workspace_id, ticket_id=ticket_id)
    run = AgentRun(
        run_code=run_code,
        ticket_id=ticket_id,
        workspace_id=workspace_id,
        agent_id=agent_id,
        orchestration_run_id=orchestration_run_id,
        **fields,
    )
    if run_id:
        run.id = run_id
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def queued_run(
    session: Session,
    *,
    run_id: str,
    ticket_id: str,
    workspace_id: str,
    **fields,
) -> QueuedRun:
    """A ``QueuedRun`` whose ticket, run and workspace exist.

    ``queued_runs`` references all three. Tests that queue work are about
    ordering and promotion, not about the rows on the other end of those
    columns — but the columns still have to resolve, so this creates whatever is
    missing under the ids the test already reads for.
    """
    make_workspace(session, workspace_id=workspace_id, slug=workspace_id)
    make_ticket(session, workspace_id=workspace_id, ticket_id=ticket_id)
    make_agent_run(session, workspace_id=workspace_id, ticket_id=ticket_id, run_id=run_id)
    return QueuedRun(run_id=run_id, ticket_id=ticket_id, workspace_id=workspace_id, **fields)


def make_orchestration_run(
    session: Session,
    *,
    workspace_id: str,
    ticket_id: str,
    orchestration_run_id: str | None = None,
    run_code: str = "ORCH-1",
    status: OrchestrationRunStatus = OrchestrationRunStatus.QUEUED,
) -> OrchestrationRun:
    """An orchestration run on an existing ticket.

    `status` is a constructor argument rather than something the caller assigns
    afterwards, because `tests/test_orchestration_start_keys.py` holds a
    repo-wide invariant that exactly one module assigns an
    `OrchestrationRunStatus` to a `.status` attribute — the single writer that
    releases the lane. A scenario that wants a run already RUNNING says so
    here; it must not become a second apparent writer of that status.
    """
    if orchestration_run_id:
        existing = session.get(OrchestrationRun, orchestration_run_id)
        if existing:
            return existing
    run = OrchestrationRun(
        workspace_id=workspace_id, ticket_id=ticket_id, run_code=run_code, status=status
    )
    if orchestration_run_id:
        run.id = orchestration_run_id
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def make_artifact(
    session: Session,
    *,
    ticket_id: str,
    kind: str,  # py-org: allow-string - artifact kinds are agent-supplied and open-ended (25+ live, no enum)
    title: str,
    content: dict,
    artifact_id: str | None = None,
    run_id: str | None = None,
    created_at: datetime | None = None,
) -> Artifact:
    """An artifact on an existing ticket, its content serialised the way the
    attach tools store it. `created_at` defaults to now; pass it where the
    row's place in a history matters."""
    if artifact_id:
        existing = session.get(Artifact, artifact_id)
        if existing:
            return existing
    artifact = Artifact(
        ticket_id=ticket_id,
        run_id=run_id,
        kind=kind,
        title=title,
        content_json=json.dumps(content),
    )
    if created_at is not None:
        artifact.created_at = created_at
    if artifact_id:
        artifact.id = artifact_id
    session.add(artifact)
    session.commit()
    session.refresh(artifact)
    return artifact


def operator_judgment_gate_payload(stage_name: str = "stage") -> str:
    """The exit-action payload of a sign-off gate, as the resolver writes it.

    One operator-judgment action — the shape migrations 0138/0149 give every
    human gate — resolved by the real resolver, so a test approving "a gate"
    approves one the server would accept. A blank payload is refused: approving
    it would attest nothing.
    """
    stage = WorkflowStageDef(
        key="gate",
        name=stage_name,
        exit_actions_enabled=True,
        exit_actions=[
            WorkflowExitAction(
                key="legacy-stage-sign-off",
                label=f"Approve {stage_name} completion",
                requirement=OperatorJudgmentRequirement(
                    kind=ExitActionRequirementKind.OPERATOR_JUDGMENT,
                    decision_prompt=f"Approve completion of stage '{stage_name}'.",
                ),
            )
        ],
    )
    resolution = resolve_exit_actions(stage, None)
    return ExitActionResolution(
        human_required_actions=resolution.human_required_actions,
        allowed_actions=resolution.allowed_actions,
    ).model_dump_json()


#: A blocking finding with its trigger, path and impact: what a review, verify or
#: gate reject needs to stand (`services/finding_bar`).
COMPLETE_BLOCKING_FINDING = {
    "summary": "the reported case is not handled",
    "blocking": True,
    "trigger": "the input the reviewer names",
    "path": "the function the reviewer names",
    "impact": "the person sees the wrong result",
    # A judgment rather than a test: a hand-written report in a test has no
    # checkout whose test could fail (`reject_tests`).
    "judgment": "a fixture report with no checkout, so no test can show it",
}


def findings_fragment(status: StageReportStatus) -> str:
    """`, "findings": [...]` for a reject status, else "": spliced into a hand-written report.

    It also answers a recheck round's first prior finding as unresolved
    (`services/recheck_round`), so a reviewer that rejects every round keeps
    rejecting on the same defect, as these tests mean it to. A first round has
    no prior findings and ignores the answer.
    """
    if status not in (StageReportStatus.FAIL, StageReportStatus.NEEDS_REWORK):
        return ""
    return (
        f', "findings": {json.dumps([COMPLETE_BLOCKING_FINDING])}'
        f', "rechecks": {json.dumps([{"id": "P1", "resolved": False}])}'
    )
