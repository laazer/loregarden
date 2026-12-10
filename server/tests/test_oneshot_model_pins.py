"""A one-shot CLI turn runs on the model its agent is pinned to (1428).

`resolve_model_for_adapter` ranks env > ticket > stage > agent > workspace >
settings, and `resolve_cli_invocation` threads all of ticket/stage/agent into
it. `build_triage_invocation` — the one-shot path behind Baxter chat, the ticket
studio and the integration merge turn — passed none of them, so the agent tier
was not weaker there, it was absent: `studio_agents.repair.default_model =
'sonnet'` never reached argv and every merge turn ran on the workspace's Opus.

So these tests assert which tiers each caller supplies, and they assert it
where the model is *consumed* — the `--model` value in argv — because
`_claude_triage_invocation` recomputes the model after the resolver returns
(`LOREGARDEN_TRIAGE_CLAUDE_MODEL`, then the resolved model, then a `"haiku"`
literal). An assertion on the resolver's return value can pass while argv still
carries the wrong model.

Arming the agent tier is a behaviour change on every surface it reaches, which
is why the last group is here too: the only other live agent pin is `triage`'s
`haiku`, and the `triage` agent's lanes are all one-shot chat lanes that exist
to drive `loregarden_*` MCP tools — the models `cli_settings.WEAK_MCP_CLAUDE_MODELS`
names as too weak to do that.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.cli_adapters import resolve_cli_invocation
from loregarden.agents.registry import get_agent
from loregarden.db.versions.sonnet_for_mechanical_lanes import (
    STAGE,
    TEMPLATE,
    m_sonnet_for_mechanical_lanes,
)
from loregarden.models.domain import StudioAgent, WorkflowTemplate, Workspace
from loregarden.models.domain.schemas import StudioAgentUpdate
from loregarden.services import cli_agent_runner
from loregarden.services.cli_agent_runner import run_cli_agent_turn
from loregarden.services.cli_settings import WEAK_MCP_CLAUDE_MODELS
from loregarden.services.integration_merge_agent import INTEGRATION_MERGE_CLI_PROFILE
from loregarden.services.studio_service import StudioService, seed_builtin_agents
from loregarden.services.target_branch import IntegrationConflictError
from loregarden.services.tickets.ticket_studio_service import TICKET_STUDIO_CLI_PROFILE
from loregarden.services.triage_service import TRIAGE_CLI_PROFILE
from sqlmodel import Session, select
from tests.cli_turn_fakes import captured_turn, claude_stream
from tests.integration_merge_tree import Tree, build_merge_tree
from tests.worktree_helpers import git

#: The model the workspace is on, so a pin that reaches argv is distinguishable
#: both from the workspace tier and from `_claude_triage_invocation`'s "haiku"
#: literal fallback. Opus is what the two 2026-10-19 merge turns actually ran on.
WORKSPACE_MODEL = "opus"

#: `studio_agents.repair.default_model` as the live row and the registry carry it.
REPAIR_PIN = "sonnet"

#: Agents whose only lanes are one-shot chat lanes: Baxter home chat, branch
#: triage, the chat corrector, `reference_survey` area_suggest and
#: `oversized_ticket_split`. No workflow template stage declares any of them, so
#: a `default_model` on one of these cannot be aimed at a stage.
ONE_SHOT_CHAT_ONLY_AGENTS = ("triage",)


@pytest.fixture(autouse=True)
def real_claude_adapter(monkeypatch):
    """Resolve the agent's declared adapter, with no env tier above the pins.

    conftest forces `LOREGARDEN_CLI_ADAPTER=local` so no test shells out to a
    CLI; these tests build argv without running it, and the whole question is
    which model a *claude* invocation carries.
    """
    monkeypatch.delenv("LOREGARDEN_CLI_ADAPTER", raising=False)
    for name in ("LOREGARDEN_CLAUDE_MODEL", "LOREGARDEN_TRIAGE_CLAUDE_MODEL"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def tree(isolated_db, tmp_path: Path):
    yield from build_merge_tree(isolated_db, tmp_path)


def _workspace(session: Session, repo: Path, *, model: str = WORKSPACE_MODEL) -> Workspace:
    workspace = Workspace(slug="pins", name="pins", repo_path=str(repo), claude_model=model)
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


def _pin(session: Session, slug: str, model: str) -> None:
    """Write an agent's `default_model` the way the Studio does — not raw SQL."""
    StudioService(session).update_agent(slug, StudioAgentUpdate(default_model=model))


def _agent_row(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


def _one_shot_argv(profile, workspace: Workspace, repo: Path, reply: str = "OK") -> list[str]:
    """Run one turn against a fake `claude -p` and return the argv it started."""
    popen = captured_turn(claude_stream(reply))
    with mock.patch.object(cli_agent_runner.subprocess, "Popen", popen):
        assert (
            run_cli_agent_turn(profile, workspace=workspace, prompt="probe", workspace_root=repo)
            == reply
        )
    return popen.argv


def _model_flag(argv: list[str]) -> str:
    return argv[argv.index("--model") + 1] if "--model" in argv else ""


# --- AC1: the agent tier reaches a one-shot turn's argv -------------------------


def test_a_one_shot_turn_runs_on_the_agents_pinned_model(isolated_db, tmp_path: Path):
    """R1 + R2: `run_cli_agent_turn` supplies the agent tier, and it wins over the
    workspace tier exactly as `resolve_model_for_adapter` ranks it."""
    repo = tmp_path / "repo"
    repo.mkdir()
    with Session(isolated_db) as session:
        seed_builtin_agents(session)
        _pin(session, "repair", REPAIR_PIN)
        workspace = _workspace(session, repo)
        argv = _one_shot_argv(INTEGRATION_MERGE_CLI_PROFILE, workspace, repo)

    assert _model_flag(argv) == REPAIR_PIN, (
        "the repair agent's default_model must reach argv, not stop at the resolver"
    )


def test_a_one_shot_turn_for_an_unpinned_agent_stays_on_the_workspace_model(
    isolated_db, tmp_path: Path
):
    """The tier is threaded, not forced: an empty pin changes nothing."""
    repo = tmp_path / "repo"
    repo.mkdir()
    with Session(isolated_db) as session:
        seed_builtin_agents(session)
        _pin(session, "repair", "")
        workspace = _workspace(session, repo)
        argv = _one_shot_argv(INTEGRATION_MERGE_CLI_PROFILE, workspace, repo)

    assert _model_flag(argv) == WORKSPACE_MODEL


# --- AC2: the Ticket Studio scoper and the v3 triage stage are unchanged ---------


def test_the_ticket_studio_scoper_resolves_the_workspace_model(isolated_db, tmp_path: Path):
    """AC2, first half. `20261009_sonnet_for_mechanical_lanes` deliberately left
    `ticket_scoper.default_model` empty and pinned the v3 *stage* instead, so the
    Studio keeps the workspace model. Threading the agent tier must not change
    that — and it holds because the pin is empty, not because of an exemption."""
    repo = tmp_path / "repo"
    repo.mkdir()
    with Session(isolated_db) as session:
        seed_builtin_agents(session)
        assert _agent_row(session, "ticket_scoper").default_model == ""
        workspace = _workspace(session, repo)
        argv = _one_shot_argv(TICKET_STUDIO_CLI_PROFILE, workspace, repo)

    assert _model_flag(argv) == WORKSPACE_MODEL


def _v3_template(session: Session) -> dict:
    """The v3 template's `triage` stage, pinned the way the live row is.

    `studio-loregarden-tdd-v3` is a row a person created in the Studio, not seed
    data, so the stage is built here and pinned by the migration that pinned the
    live one — which is also what proves the pin is on the *stage* tier.
    """
    template = WorkflowTemplate(
        slug=TEMPLATE,
        name="v3",
        transitions_json="[]",
        stages_json=json.dumps(
            [{"key": STAGE, "name": "Triage", "agent_id": "ticket_scoper", "order": 1}]
        ),
    )
    session.add(template)
    session.commit()
    with session.get_bind().begin() as conn:
        m_sonnet_for_mechanical_lanes(conn)
    session.refresh(template)
    stages = json.loads(template.stages_json)
    return next(item for item in stages if item["key"] == STAGE)


def test_the_v3_triage_stage_still_resolves_sonnet(isolated_db, tmp_path: Path):
    """AC2, second half. The triage pin lives on the template stage — a tier the
    stage path reads and the one-shot path has none of — so threading the agent
    tier must leave the stage pin answering exactly as it did."""
    repo = tmp_path / "repo"
    repo.mkdir()
    with Session(isolated_db) as session:
        seed_builtin_agents(session)
        stage = _v3_template(session)
        assert stage["model"] == REPAIR_PIN, "the v3 triage stage is pinned on the stage tier"
        workspace = _workspace(session, repo)
        agent = get_agent(stage["agent_id"]) or {}
        assert agent.get("default_model", "") == ""
        invocation = resolve_cli_invocation(
            # No `adapter`: since lg-cycles-one-2849 this resolver reads the
            # agent's declared harness itself, from `agent_id`.
            agent_id=stage["agent_id"],
            prompt="probe",
            prompt_file=repo / "prompt.md",
            skill_name="",
            workspace_root=repo,
            workspace=workspace,
            stage_model=stage["model"],
            agent_model=agent.get("default_model", ""),
        )

    assert _model_flag(invocation.argv) == REPAIR_PIN


# --- AC4: the merge turn itself, through `integration_merge_agent` ---------------


def test_a_merge_turn_runs_on_the_repair_agents_pinned_model(tree: Tree, monkeypatch):
    """AC4. The whole path: the sweep's conflict, `integration_merge_agent`,
    `run_cli_agent_turn`, argv. Fails on the current code with `--model opus`.

    Two harness requirements the criterion names. The profile's stub env is
    unset, because `stub_response` short-circuits `_run_agent` before an
    invocation exists; and `Popen` is patched inside `cli_agent_runner`, which
    is where the missing pin is, rather than on
    `integration_merge_agent.run_cli_agent_turn`, which sits above it.
    """
    monkeypatch.delenv("LOREGARDEN_INTEGRATION_MERGE_STUB_RESPONSE")
    tree.workspace.claude_model = WORKSPACE_MODEL
    tree.session.add(tree.workspace)
    seed_builtin_agents(tree.session)
    _pin(tree.session, "repair", REPAIR_PIN)

    def resolve(worktree: Path) -> None:
        (worktree / "shared.txt").write_text("branch side\nmain side\n")
        git(worktree, "add", "shared.txt")

    popen = captured_turn(claude_stream("Kept both sides."), on_start=resolve)
    with mock.patch.object(cli_agent_runner.subprocess, "Popen", popen):
        assert tree.resolve() == tree.branch

    assert _model_flag(popen.argv) == REPAIR_PIN, (
        "the merge turn's argv must carry the repair agent's Sonnet pin, not the "
        f"workspace's {WORKSPACE_MODEL}"
    )


# --- AC6: the one agent pin that arming the tier would newly apply ---------------


@pytest.mark.parametrize("slug", ONE_SHOT_CHAT_ONLY_AGENTS)
def test_no_chat_only_agent_carries_a_model_pin(client, isolated_db, slug: str):
    """AC6. A seeded, migrated database — the state a fresh install reaches — must
    leave these agents unpinned.

    Both halves matter and both are this assertion: the migration has to clear
    the row the live database carries, and `agents.registry` has to stop seeding
    it, because `main`'s lifespan migrates (`init_db`) *before* it seeds, so a
    pin left in the registry is re-applied to every new database after the
    migration has already run.
    """
    with Session(isolated_db) as session:
        pinned = _agent_row(session, slug).default_model

    assert pinned == "", (
        f"{slug}'s lanes are all one-shot chat lanes that drive loregarden_* MCP "
        f"tools; a pin here is now honoured, and {pinned!r} is not aimed at a stage"
    )
    assert not any(
        weak in (get_agent(slug) or {}).get("default_model", "").lower()
        for weak in WEAK_MCP_CLAUDE_MODELS
    )


def test_home_chat_still_resolves_the_workspace_model(client, isolated_db, tmp_path: Path):
    """AC6's other half, where an operator meets it: Baxter answers on the
    workspace model, not on whatever the `triage` agent once carried."""
    repo = tmp_path / "repo"
    repo.mkdir()
    with Session(isolated_db) as session:
        workspace = _workspace(session, repo)
        argv = _one_shot_argv(TRIAGE_CLI_PROFILE, workspace, repo)

    assert _model_flag(argv) == WORKSPACE_MODEL


def test_a_refused_merge_turn_is_still_the_pinned_model(tree: Tree, monkeypatch):
    """The pin is a property of the invocation, not of the outcome: a turn that
    resolves nothing still has to have run on the model it was pinned to."""
    monkeypatch.delenv("LOREGARDEN_INTEGRATION_MERGE_STUB_RESPONSE")
    tree.workspace.claude_model = WORKSPACE_MODEL
    tree.session.add(tree.workspace)
    seed_builtin_agents(tree.session)
    _pin(tree.session, "repair", REPAIR_PIN)

    popen = captured_turn(claude_stream("This needs a person."))
    with mock.patch.object(cli_agent_runner.subprocess, "Popen", popen):
        with pytest.raises(IntegrationConflictError):
            tree.resolve()

    assert _model_flag(popen.argv) == REPAIR_PIN


# --- the pin has two names, and the fallback reader is the second place it is lost


def test_an_unseeded_database_still_hands_the_one_shot_path_the_registry_pin(
    isolated_db, tmp_path: Path
):
    """R2 reads the pin as `agent.get("default_model", "")`, and `get_agent` has
    two ways of answering. The DB row (`load_studio_agent_config`) spells it
    `default_model`; the legacy registry fallback for an agent the seeder never
    wrote spells it `claude_model` (`registry.AGENTS["repair"]`), and *that* dict
    is what the one-shot path reads when `studio_agents` has no row.

    So the ticket's own defect has a second instance one level down: a resolver
    asked for a tier the caller supplies under a different key gets `""`, which
    is not a weaker pin but an absent one, and nothing reports the difference.
    Deleting `registry.get_agent`'s `setdefault` leaves every test in this module
    green while `repair` runs on the workspace's Opus again — so the fallback is
    asserted here, where the pin is consumed, rather than on the dict.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    with Session(isolated_db) as session:
        workspace = _workspace(session, repo)
        assert not session.exec(select(StudioAgent)).all(), (
            "this test is about the fallback; a seeded row would answer from the DB"
        )
        argv = _one_shot_argv(INTEGRATION_MERGE_CLI_PROFILE, workspace, repo)

    assert _model_flag(argv) == REPAIR_PIN, (
        "the registry spells the pin `claude_model`; every reader spells it "
        "`default_model`, and the one-shot path must not be the one that drops it"
    )


def test_the_registry_fallback_reports_the_pin_under_the_key_its_readers_use(
    isolated_db, tmp_path: Path
):
    """The same fact at the seam, so a failure names which half is wrong: the
    fallback dict carries the pin, or the one-shot path lost it afterwards."""
    with Session(isolated_db) as session:
        assert not session.exec(select(StudioAgent)).all()
        agent = get_agent("repair")

    assert agent is not None
    assert agent.get("default_model") == REPAIR_PIN
