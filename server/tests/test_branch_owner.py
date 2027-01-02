"""A classify implement stage runs the implementer that owns the branch's files (lg-loregarden-rework-3403).

In the 30 days to 2026-12-16, 23 implement runs changed nothing and handed the
stage to the sibling. In 13 of them every file the ticket's earlier stages had
changed was in the other implementer's scope: keyword scoring read "frontend"
in the ticket's text and dispatched `frontend_implementer` to a branch whose
only files were under `server/`.
"""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from loregarden.agents.registry import FULLSTACK_AGENT_ID
from loregarden.models.domain import (
    AgentRun,
    ClassifyRoute,
    OrchestratorDecision,
    RunStatus,
    Ticket,
    WorkflowStageDef,
    WorkflowTemplate,
)
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.agent_scope import crossed_paths
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestrator_decisions import decisions_of
from loregarden.services.seed import seed_database
from loregarden.services.stages.branch_owner import branch_owner, rework_owner
from loregarden.services.stages.stage_dispatch_prep import resolve_run_agent
from loregarden.services.workflow_service import workflow_instance_for
from sqlmodel import Session
from tests.factories import make_workspace_ticket

IMPLEMENT = WorkflowStageDef(
    key="implement",
    name="Implement",
    order=1,
    stage_type="classify",
    agent_id="backend_implementer",
    classify_routes=[
        ClassifyRoute(specialties=["frontend", "ui", "panel"], agent_id="frontend_implementer"),
        ClassifyRoute(specialties=["backend"], agent_id="backend_implementer", default=True),
    ],
)
FULLSTACK_IMPLEMENT = IMPLEMENT.model_copy(
    update={
        "classify_routes": [
            *IMPLEMENT.classify_routes,
            ClassifyRoute(specialties=["fullstack"], agent_id=FULLSTACK_AGENT_ID),
        ]
    }
)
DONE = WorkflowStageDef(key="done", name="Done", order=2, terminal=True)


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session) -> Ticket:
    """A ticket whose text scores frontend, on a workflow whose implement stage classifies."""
    seed_database(db_session)
    ticket = make_workspace_ticket(db_session, "Render the frontend panel UI")
    ticket.acceptance_criteria_json = serialize_criteria(["The UI panel renders in the frontend"])
    template = WorkflowTemplate(
        slug=f"bo-tpl-{uuid4()}",
        name="Classify implement",
        stages_json=json.dumps([s.model_dump(mode="json") for s in (IMPLEMENT, DONE)]),
        transitions_json="[]",
    )
    db_session.add_all([ticket, template])
    db_session.commit()
    OrchestrationService(db_session).ensure_workflow_instance(ticket, commit=True)
    instance = workflow_instance_for(db_session, ticket.id)
    instance.template_id = template.id
    instance.stages_json = "[]"
    db_session.add(instance)
    db_session.commit()
    return ticket


def _changed(
    session: Session,
    ticket: Ticket,
    *paths: str,
    status: RunStatus = RunStatus.SUCCEEDED,
    agent_id: str = "test_designer",
    stage_key: str = "test-design",
) -> None:
    session.add(
        AgentRun(
            run_code=f"r-{uuid4().hex[:6]}",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id=agent_id,
            stage_key=stage_key,
            status=status,
            changed_paths_json=json.dumps(list(paths)),
        )
    )
    session.commit()


def test_the_ticket_text_alone_scores_frontend(db_session, ticket):
    """The control: with nothing on the branch, keyword routing decides, as before."""
    routed = resolve_run_agent(
        ticket,
        IMPLEMENT,
        agent_id=None,
        skill_name=None,
        branch=branch_owner(db_session, ticket, IMPLEMENT),
    )
    assert routed.agent_id == "frontend_implementer" and routed.by_branch is None


def test_a_branch_with_only_server_files_runs_the_backend_implementer(db_session, ticket):
    _changed(db_session, ticket, "server/tests/test_x.py", "agent_context/notes.txt")

    routed = resolve_run_agent(
        ticket,
        IMPLEMENT,
        agent_id=None,
        skill_name=None,
        branch=branch_owner(db_session, ticket, IMPLEMENT),
    )

    assert routed.agent_id == "backend_implementer"
    assert routed.by_branch is not None
    assert routed.by_branch.paths == ("server/tests/test_x.py",), "unscoped files decide nothing"


@pytest.mark.parametrize(
    "paths",
    [
        ("server/tests/test_x.py", "client/src/a.test.ts"),  # both halves: keywords decide
        ("agent_context/notes.txt",),  # nobody's files
    ],
)
def test_files_in_two_scopes_or_none_leave_the_choice_to_keywords(db_session, ticket, paths):
    _changed(db_session, ticket, *paths)
    assert branch_owner(db_session, ticket, IMPLEMENT) is None


def test_files_in_both_scopes_run_the_fullstack_implementer(db_session, ticket):
    """Of 25 tickets whose tests spanned both trees before implement, 22 went on to change both."""
    _changed(db_session, ticket, "server/tests/test_x.py")
    _changed(db_session, ticket, "client/src/a.test.ts", "docs/notes.md")

    routed = resolve_run_agent(
        ticket,
        FULLSTACK_IMPLEMENT,
        agent_id=None,
        skill_name=None,
        branch=branch_owner(db_session, ticket, FULLSTACK_IMPLEMENT),
    )

    assert routed.agent_id == FULLSTACK_AGENT_ID
    assert routed.by_branch is not None
    assert routed.by_branch.paths == ("client/src/a.test.ts", "server/tests/test_x.py")


@pytest.mark.parametrize(
    ("path", "owner"),
    [("server/x.py", "backend_implementer"), ("client/src/a.ts", "frontend_implementer")],
)
def test_files_in_one_scope_keep_their_own_implementer(db_session, ticket, path, owner):
    _changed(db_session, ticket, path)
    found = branch_owner(db_session, ticket, FULLSTACK_IMPLEMENT)
    assert found is not None and found.agent_id == owner


def test_recorded_fixtures_do_not_make_server_work_fullstack(db_session, ticket):
    """`client/src/test/fixtures/prod-shape` is recorded from the server's responses."""
    _changed(db_session, ticket, "server/x.py", "client/src/test/fixtures/prod-shape/a.json")
    found = branch_owner(db_session, ticket, FULLSTACK_IMPLEMENT)
    assert found is not None and found.agent_id == "backend_implementer"


def test_the_fullstack_implementer_may_change_both_trees():
    """No scope entry, so its passing run is never handed to a sibling to check."""
    assert crossed_paths(FULLSTACK_AGENT_ID, ["server/x.py", "client/src/a.ts"]) == {}


def test_a_failed_runs_files_are_not_the_branchs(db_session, ticket):
    _changed(db_session, ticket, "server/x.py", status=RunStatus.FAILED)
    assert branch_owner(db_session, ticket, IMPLEMENT) is None


def test_only_a_classify_stage_is_routed_by_the_branch(db_session, ticket):
    _changed(db_session, ticket, "server/x.py")
    plain = IMPLEMENT.model_copy(update={"stage_type": "agent"})
    assert branch_owner(db_session, ticket, plain) is None


@pytest.mark.parametrize("pin", ["scope_reroute_agent", "next_agent"])
def test_a_pin_outranks_the_branch(db_session, ticket, pin):
    _changed(db_session, ticket, "server/x.py")
    setattr(ticket, pin, "frontend_implementer")

    routed = resolve_run_agent(
        ticket,
        IMPLEMENT,
        agent_id=None,
        skill_name=None,
        branch=branch_owner(db_session, ticket, IMPLEMENT),
    )
    assert routed.agent_id == "frontend_implementer" and routed.by_branch is None


def test_an_explicit_agent_outranks_the_branch(db_session, ticket):
    _changed(db_session, ticket, "server/x.py")
    routed = resolve_run_agent(
        ticket,
        IMPLEMENT,
        agent_id="frontend_implementer",
        skill_name=None,
        branch=branch_owner(db_session, ticket, IMPLEMENT),
    )
    assert routed.agent_id == "frontend_implementer" and routed.by_branch is None


def test_a_dispatch_routed_by_the_branch_runs_that_agent_and_says_so(db_session, ticket):
    _changed(db_session, ticket, "server/tests/test_x.py")

    run = OrchestrationService(db_session).start_run(ticket, stage_key="implement")

    assert run.agent_id == "backend_implementer"
    routed = [
        payload
        for _, payload in decisions_of(db_session, [ticket.id])
        if payload.get("decision") == OrchestratorDecision.ROUTED_BY_BRANCH_PATHS.value
    ]
    assert len(routed) == 1
    assert routed[0]["agent_id"] == "backend_implementer"
    assert routed[0]["paths"] == ["server/tests/test_x.py"]
    assert "server/tests/test_x.py" in routed[0]["reason"]


def test_an_unreadable_row_is_skipped_and_the_rest_still_decide(db_session, ticket, caplog):
    _changed(db_session, ticket, "server/x.py")
    db_session.add(
        AgentRun(
            run_code="r-bad",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
            agent_id="test_designer",
            stage_key="test-design",
            status=RunStatus.SUCCEEDED,
            changed_paths_json='{"not": "a list"}',
        )
    )
    db_session.commit()

    owner = branch_owner(db_session, ticket, IMPLEMENT)

    assert owner is not None and owner.agent_id == "backend_implementer"
    assert "r-bad" in caplog.text


@pytest.mark.parametrize("named", ["", "backend_implementer", "frontend_implementer"])
def test_rework_returns_to_the_fullstack_builder_whoever_the_reviewer_names(
    db_session, ticket, named
):
    _changed(db_session, ticket, "server/x.py", "client/src/a.ts")
    assert (
        rework_owner(db_session, ticket, FULLSTACK_IMPLEMENT, "server/x.py:1", named=named)
        == FULLSTACK_AGENT_ID
    )


def test_a_fullstack_build_that_touched_one_tree_still_goes_back_to_it(db_session, ticket):
    _changed(db_session, ticket, "server/x.py", agent_id=FULLSTACK_AGENT_ID, stage_key="implement")
    assert (
        rework_owner(db_session, ticket, FULLSTACK_IMPLEMENT, "", named="backend_implementer")
        == FULLSTACK_AGENT_ID
    )
    assert rework_owner(db_session, ticket, IMPLEMENT, "", named="backend_implementer") == (
        "backend_implementer"
    ), "a stage that does not offer the builder runs the one named"


def test_a_named_agent_that_is_not_an_implementer_stands(db_session, ticket):
    _changed(db_session, ticket, "server/x.py", "client/src/a.ts")
    assert rework_owner(db_session, ticket, FULLSTACK_IMPLEMENT, "", named="debugger") == "debugger"


def test_a_named_implementer_outranks_the_cited_files_on_a_scoped_build(db_session, ticket):
    _changed(db_session, ticket, "server/x.py")
    assert (
        rework_owner(
            db_session,
            ticket,
            FULLSTACK_IMPLEMENT,
            "client/src/a.ts:3",
            named="backend_implementer",
        )
        == "backend_implementer"
    )
