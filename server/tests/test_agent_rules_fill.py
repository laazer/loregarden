"""R2 first fill, R5 guards, R6 gate/handoff rows, R10 reviewer flag."""

from __future__ import annotations

import json

import pytest
from loregarden.agents.guard_coverage import RuntimeGuard
from loregarden.models.domain import AgentRule, StudioAgent, StudioAgentUpdate, Workspace
from loregarden.services.seed import seed_database
from loregarden.services.studio_service import StudioService
from sqlmodel import Session, select
from tests.agent_rules_support import (
    STOPPED_BY,
    add_agent,
    every_agent_rows,
    fill_missing,
    own_rows,
)


@pytest.fixture(name="session")
def session_fixture(isolated_db, tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "CLAUDE.md").write_text("- Never skip hooks.\n", encoding="utf-8")
    (checkout / "AGENTS.md").write_text("- Always match existing style.\n", encoding="utf-8")
    (checkout / "CLAUDE.local.md").write_text(
        "- Never read the local file as a workspace rule.\n", encoding="utf-8"
    )
    rules_dir = checkout / ".cursor" / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "entry.mdc").write_text("- Never skip the cursor rule.\n", encoding="utf-8")
    home = tmp_path / "home-claude.md"
    home.write_text("- Never read the home file as a workspace rule.\n", encoding="utf-8")
    with Session(isolated_db) as session:
        seed_database(session)
        ws = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
        ws.repo_path = str(checkout)
        ws.cli_adapter = "cursor"
        ws.cli_fallback_chain_json = json.dumps(
            [
                {"adapter": "cursor", "model": "", "effort": ""},
                {"adapter": "codex", "model": "", "effort": ""},
            ]
        )
        session.add(ws)
        add_agent(
            session,
            "godot-ddd-migrator",
            built_in=False,
            role_body="Migrate Godot scenes.\n",
            gate_checks_json=json.dumps(
                [{"kind": "workflow_gate", "title": "Sign off", "impact": "Blocks merge"}]
            ),
            handoff_checks_json=json.dumps(
                [{"kind": "mcp_complete", "prompt": "Call loregarden_complete_stage."}]
            ),
        )
        # seed fills from repo_path "."; drop those rows so fill_missing reads
        # this fixture's checkout and any role_body the tests mutate.
        for row in session.exec(select(AgentRule)).all():
            session.delete(row)
        session.commit()
        yield session


def test_fill_missing_writes_own_rows_for_every_studio_agent(session):
    fill_missing(session)
    slugs = [row.slug for row in session.exec(select(StudioAgent)).all()]
    assert slugs, "seed wrote no studio agents"
    assert every_agent_rows(session), "every-agent rows were not written"
    for slug in slugs:
        agent = session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()
        has_checks = agent.gate_checks_json not in ("", "[]") or agent.handoff_checks_json not in (
            "",
            "[]",
        )
        has_scope = slug in {"backend_implementer", "frontend_implementer"}
        filled = own_rows(session, slug)
        if has_checks or has_scope:
            assert filled, f"{slug} has checks or a folder limit but no own rows"
        if slug == "planner":
            assert filled, "planner has obligation lines in its live role_body"


def test_zero_prompt_agent_still_receives_every_agent_guard_rows(session):
    fill_missing(session)
    own = own_rows(session, "architecture_reviewer")
    assert [row for row in own if row.source_kind == "folder_limit"] == []
    guards = [row for row in every_agent_rows(session) if row.source_kind == "guard"]
    assert len(guards) == len(list(RuntimeGuard))


def test_fill_does_not_open_each_rules_tab(session):
    fill_missing(session)
    planner = own_rows(session, "planner")
    assert planner, "planner has obligation lines in its live role_body"


def test_folder_limit_rows_only_for_scoped_implementers(session):
    fill_missing(session)
    backend = [
        row for row in own_rows(session, "backend_implementer") if row.source_kind == "folder_limit"
    ]
    frontend = [
        row
        for row in own_rows(session, "frontend_implementer")
        if row.source_kind == "folder_limit"
    ]
    planner = [row for row in own_rows(session, "planner") if row.source_kind == "folder_limit"]
    assert [row.text for row in backend] == ["Write only under server/"]
    assert [row.text for row in frontend] == ["Write only under client/"]
    assert planner == []
    for row in backend + frontend:
        assert row.stopped_by == "Path-scope settlement"
        assert json.loads(row.matcher_json)["kind"] == "files"
        assert row.reviewer_only is False


def test_every_runtime_guard_is_an_every_agent_row(session):
    fill_missing(session)
    guards = [row for row in every_agent_rows(session) if row.source_kind == "guard"]
    keys = {row.guard_key for row in guards}
    assert keys == {guard.value for guard in RuntimeGuard}
    for row in guards:
        assert row.stopped_by == STOPPED_BY[row.guard_key]
        assert row.matcher_json, "guards are matchable at first fill"
        payload = json.loads(row.matcher_json)
        assert payload["kind"] == "commands"
        assert payload["guard"] == row.guard_key


def test_checkout_instruction_files_are_filled_by_default(session):
    fill_missing(session)
    texts = {row.text for row in every_agent_rows(session) if row.source_kind == "checkout_file"}
    assert "Never skip hooks." in texts
    assert "Always match existing style." in texts
    assert "Never skip the cursor rule." in texts
    assert "Never read the home file as a workspace rule." not in texts
    assert "Never read the local file as a workspace rule." not in texts


def test_stage_embed_lines_reach_a_stage_capable_agent(session):
    # Mutation: filling only role_body and checkout files leaves the embedded
    # UI-primitives prohibitions off the every-agent table.
    fill_missing(session)
    texts = {
        row.text for row in every_agent_rows(session) if row.source_kind == "every_agent_embed"
    }
    assert "Do not invent ticket/agent ids. Look them up via MCP first." in texts


def test_fill_writes_the_custom_agents_stored_gate_check(session):
    fill_missing(session)
    rows = [
        row for row in own_rows(session, "godot-ddd-migrator") if row.source_kind == "gate_check"
    ]
    assert rows, "stored gate checks must appear as own-table rules"
    assert any("Sign off" in row.text for row in rows)
    assert all(row.stopped_by == "Nothing" for row in rows)


def test_fill_refills_an_agent_whose_own_rows_were_deleted(session):
    fill_missing(session)
    for row in own_rows(session, "planner"):
        session.delete(row)
    session.commit()
    assert own_rows(session, "planner") == []
    fill_missing(session)
    assert own_rows(session, "planner"), "fill_missing skipped an agent that had no own rows"


def test_deleting_an_agent_drops_its_own_rows_and_keeps_every_agent_rows(session):
    fill_missing(session)
    before_every = len(every_agent_rows(session))
    StudioService(session).delete_agent("godot-ddd-migrator")
    assert own_rows(session, "godot-ddd-migrator") == []
    assert len(every_agent_rows(session)) == before_every


def test_mockup_strings_are_not_a_fill_source(session):
    fill_missing(session)
    texts = {row.text for row in own_rows(session, "planner") + every_agent_rows(session)}
    assert "Never ship a mockup rule" not in texts


def test_prompt_save_does_not_rewrite_stored_prompt_rows(session):
    fill_missing(session)
    before = {(row.source_kind, row.text) for row in own_rows(session, "planner")}
    StudioService(session).update_agent(
        "planner",
        StudioAgentUpdate(role_body="- Never do the newly saved thing.\n"),
    )
    fill_missing(session)
    after = {(row.source_kind, row.text) for row in own_rows(session, "planner")}
    assert after == before
    assert ("role_body", "Never do the newly saved thing.") not in after


def test_create_agent_fills_the_new_agent(session):
    from loregarden.models.domain.schemas import StudioAgentCreate

    StudioService(session).create_agent(
        StudioAgentCreate(
            slug="rules-create-probe",
            name="Rules Create Probe",
            role_body="- Never skip the probe.\n",
        )
    )
    rows = own_rows(session, "rules-create-probe")
    assert any(row.text == "Never skip the probe." for row in rows)


def test_reviewer_only_prompt_row_is_flagged(session):
    agent = session.exec(select(StudioAgent).where(StudioAgent.slug == "test_designer")).one()
    agent.role_body = (agent.role_body or "") + "\n- Never assume missing behavior.\n"
    session.add(agent)
    session.commit()
    fill_missing(session)
    rows = [
        row
        for row in own_rows(session, "test_designer")
        if "Never assume missing behavior" in row.text
    ]
    assert rows, "extractor missed the live test_designer line"
    assert rows[0].reviewer_only is True
    assert rows[0].stopped_by == "Needs a reviewer"
    assert rows[0].matcher_json in (None, "", "null")


def test_triage_never_invent_row_is_needs_a_reviewer(session):
    # R10 live hit: triage's role_body names inventing a ticket/agent/run id.
    fill_missing(session)
    rows = [row for row in own_rows(session, "triage") if "Never invent a ticket" in row.text]
    assert rows, "extractor missed triage's Never invent a ticket line"
    assert rows[0].reviewer_only is True
    assert rows[0].stopped_by == "Needs a reviewer"


def test_fill_does_not_rewrite_an_agent_that_already_has_own_rows(session):
    fill_missing(session)
    first = own_rows(session, "planner")
    fill_missing(session)
    second = own_rows(session, "planner")
    assert [row.id for row in first] == [row.id for row in second]


def test_first_fill_reads_checkout_files_when_repo_path_is_the_live_dot(session, monkeypatch):
    """Live loregarden stores repo_path '.'. The server cwd is server/, so
    Path('.') is not the checkout. First fill must still write the checkout
    instruction lines the runtime reads (operator answer 4242b26d).
    """

    from loregarden.services.workspace_paths import resolve_repo_path
    from tests.agent_rules_support import extract_lines

    ws = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    ws.repo_path = "."
    session.add(ws)
    session.commit()
    checkout = resolve_repo_path(".")
    monkeypatch.chdir(checkout / "server")
    fill_missing(session)
    texts = {
        row.text
        for row in every_agent_rows(session)
        if str(getattr(row.source_kind, "value", row.source_kind)) == "checkout_file"
    }
    expected = extract_lines((checkout / "CLAUDE.md").read_text(encoding="utf-8"))
    assert expected, "live CLAUDE.md yielded no obligation lines"
    missing = [line for line in expected if line not in texts]
    assert texts, "first fill wrote no checkout_file rows for repo_path '.'"
    assert not missing, f"checkout fill missed live CLAUDE.md lines: {missing[:3]}"


def test_stage_only_agent_every_agent_rows_omit_chat_only_embed_lines(session):
    # Criterion 10: every-agent surfaces that reach this agent. Planner does not
    # run chat; triage does. Chat posture belongs on triage, not on planner.
    from loregarden.services.agent_rules.view import agent_rules_view

    fill_missing(session)
    planner = {row.text for row in agent_rules_view(session, "planner").every_agent_rules}
    triage = {row.text for row in agent_rules_view(session, "triage").every_agent_rules}
    assert not any(
        text.startswith("Never tell the operator something is fixed") for text in planner
    ), "chat-only posture reached planner's Rules tab"
    assert any(text.startswith("Never tell the operator something is fixed") for text in triage), (
        "triage runs chat and must still receive the chat posture line"
    )
