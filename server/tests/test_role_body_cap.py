"""A role body past ROLE_BODY_CAP is reported, on every path that renders one.

`titled_block` learned to report a cut after the gatekeeper lost its contract at
"## Cor" (lg-workflow-integrity-91), but the executor and the agent-group block
sliced the role body *before* it reached `titled_block`, so the cut came back
silent. On 2026-12-10 `visual_qa` (16,364 chars) and `ui-design-decision`
(14,017) were losing their `## Stage outcome` instructions that way
(lg-workflow-integrity-3240). These tests drive the real prompt builder.
"""

from __future__ import annotations

import json
import logging
from unittest import mock

import pytest
from loregarden.agents.control_plane_docs import StagedDocs, point_at_staged_docs
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.agents.prompt_blocks import (
    AGENT_ROLE_HEADING,
    ROLE_BODY_CAP,
    PromptTruncation,
)
from loregarden.db.migrations_role_refresh import refresh_role_from_seed
from loregarden.db.versions import role_doctrine_to_common_assets
from loregarden.models.domain import (
    AgentRun,
    MemoryBriefingAssembly,
    StudioAgent,
    StudioAgentVersion,
    Ticket,
    Workspace,
)
from loregarden.services.thresholds.interpolate import resolve_placeholders
from loregarden.services.workspace_paths import resolve_agent_context_dir
from sqlmodel import Session, select
from tests.agent_group_harness import (
    GROUP,
    GROUP_KEYS,
    STEP_AGENTS,
    STEP_SKILLS,
    build_ticket,
    group_stages,
    seed_group_agents,
)
from tests.repo_paths import REPO_ROOT
from tests.role_refresh_helpers import seed_body

#: Read through the module, which is what makes this file that migration's
#: behavioural pair in `tests/test_migration_seed_dir.py`.
ROLES = role_doctrine_to_common_assets.ROLES


def _seed(role_file: str) -> str:
    """Kept as `_seed` because the behavioural map in
    `tests/test_migration_seed_dir.py` calls `module._seed`; the setting it
    resolves under now lives in one place."""
    return seed_body(role_file)


#: A role whose last section, the one a cap would drop, is the stage-outcome contract.
TAIL = "## Stage outcome (required)\nEnd with the stage report block."
LONG_ROLE = "".join(f"## Section {i}\n" + "x" * 900 + "\n" for i in range(14)) + TAIL


@pytest.fixture
def prompt_ticket(db_session: Session) -> Ticket:
    seed_group_agents(db_session)
    workspace = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    return build_ticket(db_session, workspace, group_stages())


def _run(session: Session, ticket: Ticket, *, grouped: bool) -> AgentRun:
    run = AgentRun(
        run_code=f"run_role_cap_{'g' if grouped else 'u'}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=STEP_AGENTS["s1"],
        stage_key="s1",
        skill_name=STEP_SKILLS["s1"],
        agent_group_key=GROUP if grouped else None,
        covered_stage_keys_json=json.dumps(list(GROUP_KEYS)) if grouped else None,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _build(
    session: Session, ticket: Ticket, run: AgentRun, role_body: str, *, grouped: bool
) -> tuple[str, list[PromptTruncation]]:
    workspace = session.get(Workspace, ticket.workspace_id)
    stage_def = next(s for s in group_stages(grouped=grouped) if s.key == "s1")
    with mock.patch("loregarden.agents.executors.cli.report_prompt_truncations") as reported:
        prompt = CliAgentExecutor(session)._build_prompt(
            ticket,
            run,
            {"role_body": role_body, "adapter": "claude"},
            resolve_agent_context_dir(workspace),
            workspace,
            stage_def,
            assembly_source=MemoryBriefingAssembly.DISPATCH,
        )
    assert reported.call_count == 1
    return prompt, list(reported.call_args.args[3])


def test_an_oversized_stage_role_is_reported_not_sliced(db_session, prompt_ticket):
    assert len(LONG_ROLE) > ROLE_BODY_CAP
    run = _run(db_session, prompt_ticket, grouped=False)

    prompt, truncations = _build(db_session, prompt_ticket, run, LONG_ROLE, grouped=False)

    roles = [t for t in truncations if t.title == AGENT_ROLE_HEADING]
    assert [(t.cap, t.original_length) for t in roles] == [(ROLE_BODY_CAP, len(LONG_ROLE))]
    # Cut at a section boundary, so the agent gets whole sections.
    assert "## Section 12\n" in prompt and "## Section 13" not in prompt
    assert TAIL not in prompt


def test_a_role_within_the_cap_reports_nothing(db_session, prompt_ticket):
    run = _run(db_session, prompt_ticket, grouped=False)

    prompt, truncations = _build(
        db_session, prompt_ticket, run, "short role\n" + TAIL, grouped=False
    )

    assert [t for t in truncations if t.title == AGENT_ROLE_HEADING] == []
    assert TAIL in prompt


def test_an_oversized_role_in_an_agent_group_is_reported_too(db_session, prompt_ticket):
    agent = db_session.exec(select(StudioAgent).where(StudioAgent.slug == STEP_AGENTS["s2"])).one()
    agent.role_body = LONG_ROLE
    db_session.add(agent)
    db_session.commit()
    run = _run(db_session, prompt_ticket, grouped=True)

    prompt, truncations = _build(db_session, prompt_ticket, run, "unused", grouped=True)

    roles = [t for t in truncations if t.title == "#### Role"]
    # The studio config prepends its role preamble, so the rendered body is longer.
    assert [t.cap for t in roles] == [ROLE_BODY_CAP]
    assert roles[0].original_length >= len(LONG_ROLE)
    assert TAIL not in prompt


def _as_rendered(raw: str) -> str:
    """A role body as the cap measures it in another workspace's prompt.

    `point_at_staged_docs` lengthens each `agent_context/` path by
    `.loregarden/`, and the threshold placeholders resolve; the raw seed is
    neither. `visual_qa` passed a raw-length check at 11,995 chars and rendered
    at 12,078, cut on every run.
    """
    context = REPO_ROOT / "agent_context"
    staged = point_at_staged_docs(raw, StagedDocs(context))
    rendered, unresolved = resolve_placeholders(staged, repo_root=REPO_ROOT)
    assert not unresolved, unresolved
    return rendered


def test_every_built_in_role_seed_fits_the_cap_as_rendered():
    """The seeds the roles are refreshed from, so a fresh install's bodies fit too."""
    seeds = sorted((REPO_ROOT / "agent_context" / "agents").rglob("*_v1.md"))
    seeds = [p for p in seeds if "common_assets" not in p.parts]
    assert len(seeds) > 20, "found too few role seeds; the glob no longer matches the tree"

    lengths = {
        str(p.relative_to(REPO_ROOT)): len(_as_rendered(p.read_text(encoding="utf-8")))
        for p in seeds
    }
    over = {path: length for path, length in lengths.items() if length > ROLE_BODY_CAP}

    assert over == {}


def test_rendering_measures_the_staged_paths_the_raw_seed_does_not_carry():
    """The control for the test above: rendering is what the prompt does to the
    body, so a reference-heavy body grows by `.loregarden/` per path."""
    raw = "Read `agent_context/agents/common_assets/ux_surfaces_v1.md` first."

    assert len(_as_rendered(raw)) == len(raw) + len(".loregarden/")


def test_the_refreshed_roles_each_carry_their_marker_and_fit(db_session: Session):
    """The migration's seeds carry the marker it gates on, and each fits."""
    context = REPO_ROOT / "agent_context"
    for slug, row in ROLES.items():
        body = (context / row.role_file).read_text(encoding="utf-8")
        assert row.marker in body, slug
        assert len(body) <= ROLE_BODY_CAP, (slug, len(body))


def _refresh(session: Session, slug: str) -> bool:
    with mock.patch("loregarden.db.migrations_role_refresh.settings") as cfg:
        cfg.seed_context_dir = REPO_ROOT / "agent_context"
        with session.get_bind().begin() as conn:
            return refresh_role_from_seed(
                conn,
                migration_id="test",
                slug=slug,
                role_file=ROLES["visual_qa"].role_file,
                marker=ROLES["visual_qa"].marker,
            )


def _body(session: Session, slug: str) -> str:
    session.expire_all()
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one().role_body


def test_the_migration_refreshes_an_unedited_role(db_session: Session):
    db_session.add(StudioAgent(slug="probe_unedited", name="probe", role_body="old body"))
    db_session.commit()

    assert _refresh(db_session, "probe_unedited") is True
    assert ROLES["visual_qa"].marker in _body(db_session, "probe_unedited")


def test_the_migration_spares_a_role_a_person_edited_and_says_so(db_session: Session, caplog):
    agent = StudioAgent(slug="probe_edited", name="probe", role_body="a person's body")
    db_session.add(agent)
    db_session.commit()
    db_session.add(
        StudioAgentVersion(agent_id=agent.id, version=2, snapshot_json="{}", created_by="studio-ui")
    )
    db_session.commit()

    with caplog.at_level(logging.WARNING):
        assert _refresh(db_session, "probe_edited") is False

    assert _body(db_session, "probe_edited") == "a person's body"
    assert any("probe_edited" in r.getMessage() for r in caplog.records)
