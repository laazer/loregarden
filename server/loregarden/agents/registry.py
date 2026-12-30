"""Agent registry — adapters only, no orchestration logic."""

#: Takes over a stage whose tests failed, rather than the agent that just
#: declared success. Named here so routing does not hardcode the key.
DEBUGGER_AGENT_ID = "debugger"
#: Reruns a blocked stage the orchestrator judged fixable without a person
#: (lg-workflow-integrity-750). One turn, never a second; see services.block_repair.
REPAIR_AGENT_ID = "repair"
#: Breaks a brief or an oversized ticket into a tree of tickets.
TICKET_SCOPER_AGENT_ID = "ticket_scoper"
#: Agents the orchestrator itself pins on a stage through `next_agent`, though no
#: stage declares them: the repair turn, and the debugger a failing-test gate
#: hands over to. Dispatch honours them ahead of routing (`resolve_orchestrator_pin`).
ORCHESTRATOR_PINNED_AGENTS = frozenset({REPAIR_AGENT_ID, DEBUGGER_AGENT_ID})
#: Writes a ticket's acceptance criteria; its passing run is where operation
#: criteria are caught before an implementer is handed them (782).
SPEC_AGENT_ID = "spec"
#: Decides a ticket's user-facing surfaces; its passing run must leave the UX
#: answers the ticket's PR is built from (`services.ux_answers`).
UI_DESIGN_AGENT_ID = "ui-design-decision"
#: Reviews a ticket in a browser, on the workspace's own instance; its passing
#: run must leave a conforming record (`services.visual_qa_result`).
VISUAL_QA_AGENT_ID = "visual_qa"
#: Implements a ticket whose files span both scoped implementers' trees (`branch_owner`).
FULLSTACK_AGENT_ID = "fullstack_implementer"
#: The agents that write a ticket's code in a `server/` + `client/` repository.
IMPLEMENTER_AGENTS = frozenset(
    {
        "backend_implementer",
        "frontend_implementer",
        FULLSTACK_AGENT_ID,
        "implementation_backend",
        "implementation_frontend",
    }
)
#: Plays the built game before a person's playtest; its passing run must leave
#: the video of the win (`services.playtest_film`).
PLAYTESTER_AGENT_ID = "playtester"
#: Proves a ticket's acceptance criteria met, one by one (`services.criterion_ledger`).
VERIFIER_AGENT_ID = "verifier"
#: Blobert TDD's gate: maps each acceptance criterion to its evidence, so in a
#: workflow with no verify stage it is the stage that settles them met.
AC_GATEKEEPER_AGENT_ID = "ac_gatekeeper"

AGENTS: dict[str, dict] = {
    "planner": {
        "name": "Planner Agent",
        "role_file": "agents/1_planner/planner_v1.md",
        "timeout": 600,
    },
    "spec": {
        "name": "Spec Agent",
        "role_file": "agents/2_spec/spec_v1.md",
        "timeout": 600,
    },
    "test_designer": {
        "name": "Test Designer Agent",
        "role_file": "agents/3_test_designer/test_designer_v1.md",
        "timeout": 600,
    },
    "test_breaker": {
        "name": "Test Breaker Agent",
        "role_file": "agents/4_test_breaker/test_breaker_v1.md",
        "timeout": 600,
    },
    "backend_implementer": {
        "name": "Backend Implementer Agent",
        "role_file": "agents/5_backend_implementer/backend_implementer_v1.md",
        "timeout": 1800,
    },
    "frontend_implementer": {
        "name": "Frontend Implementer Agent",
        "role_file": "agents/6_frontend_implementer/frontend_implementer_v1.md",
        "timeout": 1800,
    },
    "fullstack_implementer": {
        "name": "Full-Stack Implementer Agent",
        "role_file": "agents/6_fullstack_implementer/fullstack_implementer_v1.md",
        "timeout": 1800,
    },
    "static_qa": {
        "name": "Static QA Agent",
        "role_file": "agents/9_static_qa/static_qa_v1.md",
        "timeout": 600,
        "claude_model": "sonnet",
    },
    "gatekeeper": {
        "name": "Acceptance Criteria Gatekeeper",
        "role_file": "agents/15_gatekeeper_review/gatekeeper_review_v1.md",
        "timeout": 600,
    },
    "ac_gatekeeper": {
        "name": "AC Gatekeeper",
        "role_file": "agents/acceptance_criteria_gatekeeper.md",
        "timeout": 600,
    },
    "core_simulation": {
        "name": "Core Simulation Agent",
        "role_file": "agents/5_core_simulation/core_simulation_v1.md",
        "timeout": 1800,
    },
    "gameplay_systems": {
        "name": "Gameplay Systems Agent",
        "role_file": "agents/6_gameplay_systems/gameplay_systems_v1.md",
        "timeout": 1800,
    },
    "presentation": {
        "name": "Presentation Agent",
        "role_file": "agents/7_presentation/presentation_v1.md",
        "timeout": 1800,
    },
    "engine_integration": {
        "name": "Engine Integration Agent",
        "role_file": "agents/8_engine_integration/engine_integration_v1.md",
        "timeout": 1800,
    },
    "implementation_frontend": {
        "name": "Implementation Frontend Agent",
        "role_file": "agents/misc_agents/implementation_frontend_v1.md",
        "timeout": 1800,
    },
    "implementation_backend": {
        "name": "Implementation Backend Agent",
        "role_file": "agents/misc_agents/implementation_backend_v1.md",
        "timeout": 1800,
    },
    "gdscript_reviewer": {
        "name": "GDScript Reviewer",
        "role_file": "agents/common_assets/gdscript_reviewer_v1.md",
        "timeout": 600,
    },
    "python_reviewer": {
        "name": "Python Reviewer",
        "role_file": "agents/misc_agents/python_reviewer_v1.md",
        "timeout": 600,
    },
    "verifier": {
        "name": "Verifier",
        "role_file": "agents/misc_agents/verifier_v1.md",
        "timeout": 900,
    },
    "architecture_reviewer": {
        "name": "Architecture Reviewer",
        "role_file": "agents/misc_agents/architecture_reviewer_v1.md",
        "timeout": 600,
    },
    "visual_qa": {
        "name": "Visual QA",
        "role_file": "agents/misc_agents/visual_qa_v1.md",
        "timeout": 900,
    },
    # Hyphenated because the agent already existed under this slug in live
    # databases before it was registered. Renaming it here would seed a second,
    # duplicate agent beside the one the templates point at.
    "ui-design-decision": {
        "name": "UI Design Decision Maker",
        "role_file": "agents/misc_agents/ui_design_decision_v1.md",
        "timeout": 600,
    },
    # Hyphenated for the same reason: Studio made it under this slug, and the
    # studio-sprite-batch template points at it.
    "sprite-artist": {
        "name": "Sprite Artist",
        "role_file": "agents/misc_agents/sprite_artist_v1.md",
        "timeout": 3600,
    },
    "debugger": {
        "name": "Debugger",
        "role_file": "agents/misc_agents/debugger_v1.md",
        "timeout": 900,
    },
    "repair": {
        "name": "Repair",
        "role_file": "agents/misc_agents/repair_v1.md",
        # 20261021_repair_timeout_for_merges: a merge turn reads both sides'
        # history and runs the covering tests; 900s cut off two that had resolved.
        "timeout": 2400,
        "claude_model": "sonnet",
    },
    "security_reviewer": {
        "name": "Security Reviewer",
        "role_file": "agents/misc_agents/security_reviewer_v1.md",
        "timeout": 600,
    },
    "learning": {
        "name": "Learning Agent",
        "role_file": "agents/9_learning/learning_v1.md",
        "timeout": 600,
    },
    "blog_post": {
        "name": "Blog Post Agent",
        "role_file": "agents/10_blog_post/blog_post_v1.md",
        "timeout": 600,
    },
    "playtester": {
        "name": "Playtester",
        "role_file": "agents/misc_agents/playtester_v1.md",
        "timeout": 2700,
        "claude_model": "sonnet",
    },
    "reference_surveyor": {
        "name": "Reference Surveyor",
        "role_file": "agents/misc_agents/reference_surveyor_v1.md",
        "timeout": 3600,
    },
    "retriever": {
        "name": "Research Librarian",
        "role_file": "agents/misc_agents/research_librarian_v1.md",
        "timeout": 600,
    },
    "triage": {
        "name": "Baxter",
        "role_file": "agents/misc_agents/baxter_v1.md",
        "timeout": 1800,
        # No model pin, deliberately. Every lane this agent has is a one-shot
        # chat lane, and lg-milestone-that-1428 made an agent pin apply to those
        # — so the `haiku` that sat here would have dropped Baxter's home chat,
        # branch triage and the chat corrector onto a model
        # `cli_settings.WEAK_MCP_CLAUDE_MODELS` names as too weak to drive the
        # `loregarden_*` tools those lanes exist to call. Cleared on existing
        # databases by `20261112_triage_agent_model_for_chat_lanes`; cleared
        # here too because `main` migrates before it seeds.
    },
    "ticket_scoper": {
        "name": "Ticket Scoper",
        "role_file": "agents/misc_agents/ticket_scoper_v1.md",
        "timeout": 600,
    },
    "initiative_planner": {
        "name": "Initiative Planner",
        "role_file": "agents/misc_agents/initiative_planner_v1.md",
        "timeout": 600,
    },
}


def get_agent(agent_id: str) -> dict | None:
    from loregarden.services.studio_agent_config import load_role_body
    from loregarden.services.studio_agent_prompt import load_studio_agent_config

    # The DB (studio_agents) is the source of truth. seed_builtin_agents seeds every
    # registry built-in on startup, so in production this always resolves here.
    studio = load_studio_agent_config(agent_id)
    if studio:
        return studio
    # Legacy seed-data fallback: an un-seeded built-in (e.g. a test DB that never
    # ran the seeder). Load the role body from disk here — the one place that still
    # reads a role_file — so the executor's prompt builder never touches the FS.
    cfg = AGENTS.get(agent_id)
    if not cfg:
        return None
    cfg = cfg.copy()
    # The registry spells a model pin `claude_model`; `default_model` is the key
    # every reader uses, and `seed_builtin_agents` maps one to the other. This
    # fallback did not, so an un-seeded database handed back a dict whose pin
    # nothing could see — the same two-names-for-one-pin shape
    # lg-milestone-that-1428 is about, one level down.
    cfg.setdefault("default_model", str(cfg.get("claude_model", "")))
    if "role_body" not in cfg:
        body, _ = load_role_body(str(cfg.get("role_file", "")))
        cfg["role_body"] = body
    return cfg


def list_agents() -> list[dict]:
    return [{"id": agent_id, **cfg} for agent_id, cfg in AGENTS.items()]
