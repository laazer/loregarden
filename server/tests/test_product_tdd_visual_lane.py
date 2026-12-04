"""`product-tdd` routes UI work, runs a visual lane, and names nothing of loregarden's.

AC1, AC2(a), AC3 and AC8(a) of lg-carry-product-885. Every assertion here reads
the template **as stored** (`workflow_templates.stages_json`), never a literal
in this module: a test over a literal `STAGES` list passes while the database
the orchestrator actually dispatches from is unchanged, which is the exact
failure AC1's "not from a literal in the test" clause names.
"""

from __future__ import annotations

import json

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.core.workflow_loader import get_template_stages
from loregarden.models.domain import Ticket, WorkflowStageDef, WorkflowTemplate
from loregarden.services.studio_routing import resolve_classify_route
from sqlmodel import Session
from tests.template_move_helpers import template

TEMPLATE = "product-tdd"
VISUAL_QA = "visual_qa"

#: AC3(a). The agents a game-engine workspace routes to. `product-tdd` serves a
#: product workspace, so any of these in it is loregarden/blobert leaking in.
ENGINE_AGENTS = frozenset(
    {
        "gdscript_reviewer",
        "core_simulation",
        "gameplay_systems",
        "presentation",
        "engine_integration",
    }
)

#: AC3(b). Literals that only make sense inside loregarden's own checkout.
LOREGARDEN_LITERALS = (
    "client/",
    "server/loregarden",
    "npm run visual-qa",
    ".visual-qa",
    "visualQaRoutes",
    "loregarden/server",
)


@pytest.fixture(name="stored")
def stored_fixture(db_session: Session) -> WorkflowTemplate:
    """The `product-tdd` row every product workspace dispatches from."""
    return template(db_session, TEMPLATE)


@pytest.fixture(name="stages")
def stages_fixture(stored: WorkflowTemplate) -> list[WorkflowStageDef]:
    return get_template_stages(stored)


def _stage(stages: list[WorkflowStageDef], key: str) -> WorkflowStageDef:
    return next(stage for stage in stages if stage.key == key)


def _agent_ids(raw_stages: list[dict]) -> list[str]:
    """Every `agent_id` anywhere in the stored stages, as AC3(a) enumerates them.

    Walks all three carriers. A predicate that reads only the top-level
    `agent_id` passes a template whose review lanes are all `gdscript_reviewer`,
    so the parallel and classify carriers are not optional here.
    """
    found: list[str] = []
    for stage in raw_stages:
        found.append(stage.get("agent_id", ""))
        for route in stage.get("classify_routes") or []:
            found.append(route.get("agent_id", ""))
        for lane in stage.get("parallel_agents") or []:
            found.append(lane.get("agent_id", ""))
    return [agent for agent in found if agent]


# ---- AC1: a UI ticket in tinkercg is routed to frontend_implementer ------------------


@pytest.mark.parametrize(
    ("title", "description", "expected"),
    [
        pytest.param(
            "Card editor: the TypeScript frontend layer panel shows an empty state",
            "Styling only; the description is deliberately ignored by routing.",
            "frontend_implementer",
            id="typescript-frontend",
        ),
        pytest.param(
            "Export API: the python backend serializer returns finish layers",
            "Frontend React component work, which routing must not read from here.",
            "backend_implementer",
            id="python-backend",
        ),
    ],
)
def test_the_stored_implement_stage_routes_by_the_work_the_ticket_names(
    stages: list[WorkflowStageDef], title: str, description: str, expected: str
):
    """AC1. The stage comes out of the stored template; only the ticket text varies."""
    implement = _stage(stages, "implement")

    agent, _skill = resolve_classify_route(
        Ticket(external_id="tin-slice-card-1", title=title, description=description),
        implement,
    )

    assert agent == expected


def test_the_implement_stage_read_here_is_the_one_in_the_database(
    stored: WorkflowTemplate, stages: list[WorkflowStageDef]
):
    """Kills the mutant where the routing test above is fed a module literal.

    If `stages` ever stops coming from `stored.stages_json`, this fails even
    though every routing assertion still passes.
    """
    implement = _stage(stages, "implement")

    raw = next(stage for stage in json.loads(stored.stages_json) if stage["key"] == "implement")

    assert implement.stage_type == "classify"
    assert [route.agent_id for route in implement.classify_routes] == [
        route["agent_id"] for route in raw["classify_routes"]
    ]
    assert implement.classify_routes, "a classify stage with no routes routes nothing"


def test_frontend_implementer_is_a_declared_route_and_not_a_fallback(
    stages: list[WorkflowStageDef],
):
    """AC1's "no new routing code": the answer is the template's own routes.

    Kills the mutant that satisfies AC1 by making `frontend_implementer` the
    stage's default agent — which would route EVERY ticket there, backend
    included, and still pass a single-case routing assertion.
    """
    implement = _stage(stages, "implement")
    routes = implement.classify_routes

    assert "frontend_implementer" in {route.agent_id for route in routes}
    defaults = [route.agent_id for route in routes if route.default]
    assert defaults == ["backend_implementer"], defaults


# ---- AC2(a): the review stage runs a visual_qa lane ----------------------------------


def test_the_stored_review_stage_carries_a_visual_qa_lane(stored: WorkflowTemplate):
    """AC2(a), asserted on the serialised shape the criterion names."""
    review = next(stage for stage in json.loads(stored.stages_json) if stage["key"] == "review")

    assert {"agent_id": VISUAL_QA} in review["parallel_agents"]


def test_the_visual_lane_joins_the_other_three_rather_than_replacing_one(
    stages: list[WorkflowStageDef],
):
    """Kills the mutant that adds the lane by overwriting an existing reviewer."""
    review = _stage(stages, "review")
    lanes = [lane.agent_id for lane in review.parallel_agents]

    assert sorted(lanes) == sorted(
        ["architecture_reviewer", "static_qa", "security_reviewer", VISUAL_QA]
    ), lanes
    assert len(lanes) == len(set(lanes)), f"a lane is declared twice: {lanes}"


# ---- AC8(a): the lane is on the default path -----------------------------------------


def test_the_visual_lane_is_reached_by_the_default_review_stage(
    stages: list[WorkflowStageDef],
):
    """AC8(a). Not behind a skip condition, an alternative group, or an opt-in.

    A lane that only runs when something asks for it is a lane that never runs:
    this is the difference between "wired" and "on the path".
    """
    review = _stage(stages, "review")

    assert review.stage_type == "parallel"
    assert not review.optional, "an optional review stage is not the default path"
    assert not (review.skip_when or ""), f"review is skipped when {review.skip_when!r}"
    lane = next(lane for lane in review.parallel_agents if lane.agent_id == VISUAL_QA)
    assert not getattr(lane, "optional", False), "the visual lane opts itself out"
    assert not getattr(lane, "alternative_group", ""), "the visual lane is an alternative"


def test_an_ordinary_ticket_reaches_review_from_implement(stored: WorkflowTemplate):
    """AC8(a)'s other half: nothing between implement and review routes around it."""
    transitions = json.loads(stored.transitions_json)
    passes = {(edge["from"], edge.get("when") or "pass"): edge["to"] for edge in transitions}

    assert passes[("implement", "pass")] == "verify"
    assert passes[("verify", "pass")] == "review"


# ---- AC3: nothing in it is loregarden's ----------------------------------------------


def test_every_agent_the_template_names_is_a_real_non_engine_agent(
    stored: WorkflowTemplate,
):
    """AC3(a), over all three carriers of an `agent_id`."""
    named = _agent_ids(json.loads(stored.stages_json))

    assert named, "a template that names no agent dispatches nothing"
    unknown = sorted({agent for agent in named if agent not in AGENTS})
    assert unknown == [], f"not in agents/registry.AGENTS: {unknown}"
    engine = sorted(set(named) & ENGINE_AGENTS)
    assert engine == [], f"engine agents have no place in a product template: {engine}"


def test_the_predicate_itself_catches_a_planted_engine_lane(stored: WorkflowTemplate):
    """The AC3 scan is only coverage if it can fail. This plants a violation.

    Without this, a bug in `_agent_ids` (reading only the top-level `agent_id`,
    say) makes the test above unfalsifiable while still reporting green.
    """
    raw = json.loads(stored.stages_json)
    for stage in raw:
        if stage["key"] == "review":
            stage["parallel_agents"] = [
                *stage["parallel_agents"],
                {"agent_id": "gdscript_reviewer"},
            ]

    assert "gdscript_reviewer" in set(_agent_ids(raw)) & ENGINE_AGENTS


def test_the_predicate_itself_catches_a_planted_classify_route(stored: WorkflowTemplate):
    """The same falsifiability check for the classify carrier."""
    raw = json.loads(stored.stages_json)
    for stage in raw:
        if stage["key"] == "implement":
            stage["classify_routes"] = [
                *stage["classify_routes"],
                {"agent_id": "core_simulation"},
            ]

    assert "core_simulation" in set(_agent_ids(raw)) & ENGINE_AGENTS


@pytest.mark.parametrize("literal", LOREGARDEN_LITERALS)
def test_the_serialised_template_names_no_loregarden_path(stored: WorkflowTemplate, literal: str):
    """AC3(b). A plain substring scan over one serialised string, with no
    mention-versus-use exception — which is why AC3 also requires the
    `_IMPLEMENT_BRIEF` sentence naming `npm run visual-qa` to be rewritten.
    A scan written without that edit fails here, as intended."""
    serialised = json.dumps(json.loads(stored.stages_json))

    assert literal not in serialised


def test_the_implement_brief_still_tells_the_agent_where_the_runner_comes_from(
    stages: list[WorkflowStageDef],
):
    """AC3's rewrite must not be a deletion.

    Kills the cheapest way to pass the scan above: drop the sentence entirely.
    The brief has to keep saying that the visual lane resolves its runner and
    instance from the workspace, in workspace-neutral words.
    """
    brief = _stage(stages, "implement").stage_brief.lower()

    assert "workspace" in brief
    assert "runner" in brief
    assert "visual" in brief
