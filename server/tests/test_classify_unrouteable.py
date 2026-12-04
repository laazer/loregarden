"""A classify stage whose roster owns none of the ticket's work must say so.

`blob-procedural-sdf-25` — "FastAPI CRUD routes for jailed creature definitions",
whose acceptance criteria say "backend" eight times — routed to
`implementation_frontend` on a score of 1: the word "layout", from AC-02's "the
route-first backend layout". The frontend agent read the criteria, correctly
concluded no frontend code was required, committed nothing and exited
`succeeded`; the transition gate then failed the stage for producing no change.
Five identical runs (`run_d186a8` … `run_cba3fc`).

Two defects, both covered here: one incidental synonym outvoting the route the
template declared `default`, and "no route owns this" being indistinguishable
from "this route won".
"""

import pytest
from loregarden.models.domain import ClassifyRoute, Ticket, WorkflowStageDef
from loregarden.models.domain.enums import ClassifyBasis
from loregarden.services.studio_routing import (
    classify_decision,
    resolve_classify_route,
    unrouteable_classify_detail,
)

GODOT_ROSTER = [
    ClassifyRoute(specialties=["simulation", "core", "deterministic"], agent_id="core_simulation"),
    ClassifyRoute(specialties=["gameplay", "mechanic", "combat"], agent_id="gameplay_systems"),
    ClassifyRoute(specialties=["presentation", "ui", "hud", "audio"], agent_id="presentation"),
    ClassifyRoute(specialties=["engine", "godot", "scene"], agent_id="engine_integration"),
    ClassifyRoute(
        specialties=["frontend", "web", "editor", "asset"],
        languages=["typescript", "javascript"],
        agent_id="implementation_frontend",
    ),
    ClassifyRoute(agent_id="core_simulation", default=True),
]


def _stage(routes: list[ClassifyRoute], key: str = "implement") -> WorkflowStageDef:
    return WorkflowStageDef(
        key=key, name=key, stage_type="classify", agent_id="core_simulation", classify_routes=routes
    )


def _ticket(title: str, criteria: list[str], *, next_agent: str = "") -> Ticket:
    import json

    return Ticket(
        external_id="blob-procedural-sdf-25",
        workspace_id="ws",
        title=title,
        acceptance_criteria_json=json.dumps(criteria),
        next_agent=next_agent,
    )


BACKEND_TICKET_CRITERIA = [
    "AC-01: The backend exposes only the in-scope CRUD routes for this ticket: "
    "GET /api/creatures, PUT /api/creatures/{id}, DELETE /api/creatures/{id}.",
    "AC-02: The routes are implemented in the route-first backend layout with a "
    "creatures router registered in main.py and a route-owned Pydantic schema.",
    "AC-03: The api endpoint is backed by the CreatureStore public API.",
]


def test_backend_ticket_on_a_godot_roster_is_unrouteable():
    decision = classify_decision(
        _ticket("FastAPI CRUD routes for jailed creature definitions", BACKEND_TICKET_CRITERIA),
        _stage(GODOT_ROSTER),
    )

    assert decision is not None
    assert decision.basis is ClassifyBasis.UNROUTEABLE
    assert decision.route is None
    assert "backend" in decision.detail
    assert "implement" in decision.detail


#: `GODOT_ROSTER` plus the lane migration 0129 adds. Kept beside the roster it
#: fixes so the pair reads as before/after rather than two unrelated fixtures.
ROSTER_WITH_BACKEND_LANE = [
    *GODOT_ROSTER[:-1],
    ClassifyRoute(
        specialties=["backend", "pipeline", "tooling"],
        languages=["python"],
        agent_id="implementation_backend",
    ),
    GODOT_ROSTER[-1],
]


def test_backend_lane_routes_the_ticket_the_godot_roster_could_not():
    """0129's lane closes the gap UNROUTEABLE could only name.

    Naming the defect is not dispatching the work: a stage that reports
    `UNROUTEABLE` still has nobody to send the ticket to. This is the assertion
    that the roster now does.
    """
    decision = classify_decision(
        _ticket("FastAPI CRUD routes for jailed creature definitions", BACKEND_TICKET_CRITERIA),
        _stage(ROSTER_WITH_BACKEND_LANE),
    )

    assert decision is not None
    assert decision.basis is ClassifyBasis.CONTENT
    assert decision.route is not None
    assert decision.route.agent_id == "implementation_backend"


def test_the_backend_lane_does_not_capture_a_ticket_on_one_passing_mention():
    """The frontend lane's failure, pointed the other way, must not reappear.

    `api` and `route` are already `backend` SYNONYMS, so the lane deliberately
    does not declare them as specialties — declaring one promotes it to a direct
    hit, and a single incidental mention would then outrank both the declared
    default and an operator's pin. That is exactly how `implementation_frontend`
    took this ticket on the word "layout".
    """
    decision = classify_decision(
        _ticket("Tune the spawn curve", ["AC-01: The api call stays as it is."]),
        _stage(ROSTER_WITH_BACKEND_LANE),
    )

    assert decision is not None
    assert decision.basis is ClassifyBasis.DEFAULT
    assert decision.route is not None
    assert decision.route.agent_id == "core_simulation"


def test_unrouteable_stage_resolves_no_agent_rather_than_the_least_wrong_one():
    ticket = _ticket("FastAPI CRUD routes for jailed creature definitions", BACKEND_TICKET_CRITERIA)

    assert resolve_classify_route(ticket, _stage(GODOT_ROSTER)) == ("", "")
    assert "backend" in unrouteable_classify_detail(ticket, _stage(GODOT_ROSTER))


def test_a_stale_pin_cannot_revive_an_unrouteable_ticket():
    """The pin is the previous misroute replaying itself — five runs' worth."""
    ticket = _ticket(
        "FastAPI CRUD routes for jailed creature definitions",
        BACKEND_TICKET_CRITERIA,
        next_agent="implementation_frontend",
    )

    decision = classify_decision(ticket, _stage(GODOT_ROSTER))

    assert decision is not None
    assert decision.basis is ClassifyBasis.UNROUTEABLE


def test_one_synonym_does_not_outvote_a_declared_default():
    """ "layout" is a frontend synonym and also how backend code is organised."""
    routes = [
        ClassifyRoute(specialties=["frontend"], agent_id="frontend_implementer"),
        ClassifyRoute(specialties=["backend"], agent_id="backend_implementer", default=True),
    ]

    decision = classify_decision(
        _ticket("Route-first backend layout", ["AC-01: Keep the backend layout route-first."]),
        _stage(routes),
    )

    assert decision is not None
    assert decision.route is not None
    assert decision.route.agent_id == "backend_implementer"


def test_a_declared_specialty_still_wins_outright():
    routes = [
        ClassifyRoute(specialties=["frontend"], agent_id="frontend_implementer"),
        ClassifyRoute(specialties=["backend"], agent_id="backend_implementer", default=True),
    ]

    decision = classify_decision(
        _ticket("Frontend modal for the queue board", ["AC-01: Add the frontend dialog."]),
        _stage(routes),
    )

    assert decision is not None
    assert decision.basis is ClassifyBasis.CONTENT
    assert decision.route is not None
    assert decision.route.agent_id == "frontend_implementer"


def test_a_stage_with_no_default_still_takes_its_best_match():
    """One hit is the best evidence available where nothing is declared default."""
    routes = [
        ClassifyRoute(specialties=["frontend"], agent_id="frontend_implementer"),
        ClassifyRoute(specialties=["gameplay"], agent_id="gameplay_systems"),
    ]

    decision = classify_decision(
        _ticket("Tune the combat layout", ["AC-01: Adjust the layout."]), _stage(routes)
    )

    assert decision is not None
    assert decision.route is not None
    assert decision.route.agent_id == "frontend_implementer"


@pytest.mark.parametrize("title", ["Rename the queue service", "Add a creature list endpoint"])
def test_a_size_routed_stage_is_never_unrouteable(title: str):
    """`triage` splits on ticket size, not domain, and both routes name one agent.

    Measured against the live database: without this, 217 open tickets were
    called unrouteable for wanting a backend specialist from a stage that has
    never dispatched one.
    """
    routes = [
        ClassifyRoute(specialties=["typo", "docs", "changelog"], agent_id="ticket_scoper"),
        ClassifyRoute(agent_id="ticket_scoper", default=True),
    ]

    decision = classify_decision(
        _ticket(title, ["AC-01: api endpoint schema service."]), _stage(routes, key="triage")
    )

    assert decision is not None
    assert decision.basis is not ClassifyBasis.UNROUTEABLE
    assert decision.route is not None


def test_a_default_agent_named_for_the_specialty_counts_as_owning_it():
    """`spike`'s default is `backend_implementer` and declares no specialties."""
    routes = [
        ClassifyRoute(specialties=["godot", "engine"], agent_id="engine_integration"),
        ClassifyRoute(specialties=["frontend"], agent_id="frontend_implementer"),
        ClassifyRoute(agent_id="backend_implementer", default=True),
    ]

    decision = classify_decision(
        _ticket("Creature CRUD", BACKEND_TICKET_CRITERIA), _stage(routes, key="experiment")
    )

    assert decision is not None
    assert decision.basis is ClassifyBasis.DEFAULT
    assert decision.route is not None
    assert decision.route.agent_id == "backend_implementer"


def test_a_single_passing_mention_is_not_a_specialty():
    """One word in a title is a mention, not a domain.

    "Needs a server change" would have refused a dispatch the roster may well
    have been able to serve. Refusing is the stronger claim and takes real
    evidence — see `_UNROUTEABLE_MIN_HITS`.
    """
    decision = classify_decision(_ticket("Needs a server change", []), _stage(GODOT_ROSTER))

    assert decision is not None
    assert decision.basis is not ClassifyBasis.UNROUTEABLE
    assert decision.route is not None
    assert decision.route.agent_id == "core_simulation"


def test_a_curated_synonym_is_as_good_as_the_word_itself():
    """Nobody titles a refactor "Refactor…".

    `refactor`'s synonyms were curated to exclude every generic structural verb,
    so a hit on one is real evidence — unlike a hit on the broad frontend and
    backend lists, which exist because tickets say "button", not "frontend".
    Treating both as weak sent "Extract the retry loop out of the orchestration
    service" to the default route and dropped the refactor skill with it.
    """
    routes = [
        ClassifyRoute(
            specialties=["refactor"], agent_id="backend_implementer", skill_name="refactor"
        ),
        ClassifyRoute(specialties=["backend"], agent_id="backend_implementer", default=True),
    ]

    decision = classify_decision(
        _ticket("Extract the retry loop out of the orchestration service", []), _stage(routes)
    )

    assert decision is not None
    assert decision.basis is ClassifyBasis.CONTENT
    assert decision.route is not None
    assert decision.route.skill_name == "refactor"


# ---- negated criteria are not evidence for the route they exclude --------------

#: `blob-sprite-studio-227`, verbatim from the live database (2026-12-04). It is
#: API/CLI-only; its last criterion excludes the frontend, and that exclusion
#: ("asset-editor browser page/component/route") was the frontend lane's whole
#: score: `asset` and `editor` direct, `browser`/`page`/`component` synonyms.
SPRITE_STUDIO_TITLE = (
    "Sprite generation from the approved canonical: every pose, view and new cast member "
    "is the canonical with one change"
)
SPRITE_STUDIO_CRITERIA = [
    "Canonical approval requires and persists the deterministic identity_recap (build, "
    "named-peer height relation, skin, hair, wardrobe garment/#RRGGBB) and every later "
    "existing-subject prompt begins byte-for-byte with its stored text; missing recap "
    "refuses later generation.",
    "Every existing-subject source request is exactly [approved canonical, approved "
    "style/v0001/style.png]; ordered role/version/SHA-256 provenance persists in the "
    "completed sheet manifest.",
    "Pose accepts one bounded sentence change, emits canonical-first prompt/references, "
    "merges only candidate exterior pixels plus 8-neighbour-connected differing pixels into "
    "canonical RGBA grid, records canonicalKeptShare, and publishes nothing below the fixed "
    "0.90 floor.",
    "Cast composes approved anchor left beside reserved new-subject area in deterministic "
    "1536x1024 reference, records anchor/composite provenance, reports opaque-strip heights, "
    "and warns only when a same-height request exceeds 5.0% difference.",
    "Fix dispatches the chosen draft take through a distinct source edit operation with "
    "exactly one change and never calls generate; generic generate after canonical approval "
    "refuses fresh reroll absent explicit authorized_reroll and provenance records "
    "authorization.",
    "Pose, cast, and fix API/CLI return the established named-error/final-JSON contract: "
    "stdout final report, stderr-only <=10-second heartbeats, Ctrl-C cancellation report, "
    "duplicate-job refusal, no source/publish mutation on validation/refusal failure, and "
    "canonical remains unchanged.",
    "Focused executable model/service/pure-image/router/CLI tests cover all above behavior "
    "using offline source fakes; one real P1 pose evidence attachment includes source image, "
    "read-back sheet, subject/sheet/version, and unrounded kept share at or above 0.90.",
    "No asset-editor browser page/component/route or roster/list command is added or "
    "altered; each new foreground CLI operation is single-target.",
]


#: `studio-blobert-editor-tdd`'s implement stage, read from the live database
#: (2026-12-04): the workflow 227 actually runs.
EDITOR_TDD_ROSTER = [
    ClassifyRoute(
        languages=["typescript", "javascript"],
        specialties=["frontend", "web", "editor"],
        agent_id="implementation_frontend",
    ),
    ClassifyRoute(
        languages=["python"],
        specialties=["backend", "pipeline", "tooling"],
        agent_id="implementation_backend",
        default=True,
    ),
]


def _sprite_studio_ticket() -> Ticket:
    ticket = _ticket(SPRITE_STUDIO_TITLE, SPRITE_STUDIO_CRITERIA)
    ticket.external_id = "blob-sprite-studio-227"
    return ticket


def test_api_cli_ticket_whose_criteria_exclude_the_editor_routes_to_backend():
    decision = classify_decision(_sprite_studio_ticket(), _stage(EDITOR_TDD_ROSTER))

    assert decision is not None
    assert decision.route is not None
    assert decision.route.agent_id == "implementation_backend"


def test_the_excluded_editor_does_not_win_on_a_roster_with_more_lanes():
    # On the wider blobert roster the backend lane only ties the others, so the
    # assertion is the defect's own: the excluded frontend no longer wins.
    decision = classify_decision(_sprite_studio_ticket(), _stage(ROSTER_WITH_BACKEND_LANE))

    assert decision is not None
    assert decision.route is not None
    assert decision.route.agent_id != "implementation_frontend"


FRONTEND_LANE = ClassifyRoute(
    specialties=["frontend", "web", "editor", "asset"], agent_id="implementation_frontend"
)
NEGATION_ROSTER = [FRONTEND_LANE, ClassifyRoute(agent_id="core_simulation", default=True)]


@pytest.mark.parametrize(
    "criterion",
    [
        "No asset editor page is added.",
        "AC-03: No asset editor page is added.",
        "Nothing in the asset editor changes.",
        "Never touch the asset editor.",
        "Without an asset editor change",
        "Do not alter the asset editor.",
        "Don't open the asset editor.",
        "Must not render the asset editor",
        "The asset editor is out of scope.",
        "Bake the atlas; no asset editor page is added.",
        # A decimal or a file name does not end the negated clause early.
        "Nothing below 0.90 or in app.py reaches the asset editor.",
    ],
)
def test_a_clause_opening_on_a_negation_scores_for_no_route(criterion):
    decision = classify_decision(_ticket("Bake the atlas", [criterion]), _stage(NEGATION_ROSTER))

    assert decision is not None
    assert decision.basis is ClassifyBasis.DEFAULT
    assert decision.route is not None
    assert decision.route.agent_id == "core_simulation"


@pytest.mark.parametrize(
    "criterion",
    [
        # The negation's clause ends at the semicolon, the full stop, or "but".
        "No CLI flag changes; the asset editor gains a toolbar.",
        "Nothing else moves. The asset editor gains a toolbar.",
        "Not the CLI but the asset editor gains a toolbar.",
        # In mid-clause a negation qualifies the work instead of excluding it.
        "The asset editor updates without a reload.",
        "The asset editor morphs continuously, not a hard show/hide.",
    ],
)
def test_a_clause_after_the_negated_one_still_counts(criterion):
    decision = classify_decision(_ticket("Bake the atlas", [criterion]), _stage(NEGATION_ROSTER))

    assert decision is not None
    assert decision.route is not None
    assert decision.route.agent_id == "implementation_frontend"


def test_a_negation_does_not_run_on_into_the_next_criterion():
    # Each criterion is its own clause, punctuated or not.
    decision = classify_decision(
        _ticket("Bake the atlas", ["No CLI flag changes", "The asset editor gains a toolbar"]),
        _stage(NEGATION_ROSTER),
    )

    assert decision is not None
    assert decision.route is not None
    assert decision.route.agent_id == "implementation_frontend"


def test_no_op_is_not_a_negation():
    decision = classify_decision(
        _ticket("Bake the atlas", ["A no-op asset editor save still writes the file."]),
        _stage(NEGATION_ROSTER),
    )

    assert decision is not None
    assert decision.route is not None
    assert decision.route.agent_id == "implementation_frontend"
