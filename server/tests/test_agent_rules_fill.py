"""R2 first fill, R5 guards, R6 gate/handoff rows, R10 reviewer flag."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loregarden.agents.guard_coverage import GUARD_RULE_TEXT
from loregarden.models.domain import AgentRule, StudioAgent, StudioAgentUpdate, Workspace, utcnow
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
    assert len(guards) == len(GUARD_RULE_TEXT)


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
    assert keys == {guard.value for guard in GUARD_RULE_TEXT}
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


# --- R15 first fill and one-time repair of already-stored prompt text ---

PREMISES_FRAGMENT = "The plan artifact's content must carry `premises_checked`, a list of"
PREMISES_SENTENCE = (
    "The plan artifact's content must carry premises_checked, a list of "
    '{"claim", "checked", "holds", "correction"}: checked is where you looked '
    "(file:line, a command). The attach is refused without it."
)
MCP_FRAGMENT = (
    'Config uses `"type": "stdio"` or `"type": "http"` — never a bare `url` alone (Claude Code'
)
MCP_STDIO_SENTENCE = (
    'Config uses "type": "stdio" or "type": "http" — never a bare url alone '
    "(Claude Code schema validation fails)."
)
CHAT_INVENT_PREFIX = "Never invent ticket/agent ids. Only reference ids from the live"
CHAT_INVENT_SENTENCE = (
    "Never invent ticket/agent ids. Only reference ids from the live "
    "snapshot or resolved references above, or ids returned by MCP after "
    "you create/look them up."
)
INDEPENDENT_SENTENCE = (
    "All tasks must be independent and executable once dependencies are satisfied."
)


def _prompt_texts(session, slug: str) -> set[str]:
    own = {
        row.text
        for row in own_rows(session, slug)
        if str(getattr(row.source_kind, "value", row.source_kind)) == "role_body"
    }
    every = {
        row.text
        for row in every_agent_rows(session)
        if str(getattr(row.source_kind, "value", row.source_kind))
        in {"every_agent_embed", "checkout_file"}
    }
    return own | every


def test_first_fill_stores_the_joined_planner_premises_sentence(session):
    fill_missing(session)
    texts = {row.text for row in own_rows(session, "planner")}
    assert PREMISES_SENTENCE in texts
    assert PREMISES_FRAGMENT not in texts


def test_first_fill_stores_the_joined_mcp_stdio_sentence(session):
    fill_missing(session)
    texts = {row.text for row in every_agent_rows(session)}
    assert MCP_STDIO_SENTENCE in texts
    assert MCP_FRAGMENT not in texts


def test_first_fill_stores_the_joined_chat_never_invent_ids_sentence(session):
    # Criterion 9: chat_ui_primitives_blocks wraps this list item across three
    # physical lines. A blank-line join stores the first-line prefix.
    from loregarden.services.agent_rules.view import agent_rules_view

    fill_missing(session)
    texts = {row.text for row in every_agent_rows(session)}
    assert CHAT_INVENT_SENTENCE in texts
    assert CHAT_INVENT_PREFIX not in texts
    posture = next(
        text for text in texts if text.startswith("Never tell the operator something is fixed")
    )
    assert "This turn is a conversation with the operator" not in posture
    triage = {row.text for row in agent_rules_view(session, "triage").every_agent_rules}
    planner = {row.text for row in agent_rules_view(session, "planner").every_agent_rules}
    assert CHAT_INVENT_SENTENCE in triage
    assert CHAT_INVENT_SENTENCE not in planner


def test_first_fill_strips_bold_markers_from_the_planner_independent_row(session):
    fill_missing(session)
    texts = {row.text for row in own_rows(session, "planner")}
    assert INDEPENDENT_SENTENCE in texts
    assert (
        "All tasks must be **independent** and executable once dependencies are satisfied."
        not in texts
    )


def test_first_fill_prompt_rows_show_neither_bold_nor_backtick_markers(session):
    fill_missing(session)
    dirty = [text for text in _prompt_texts(session, "planner") if "**" in text or "`" in text]
    assert dirty == []


def test_create_agent_fills_a_wrapped_marked_item_as_one_stripped_sentence(session):
    from loregarden.models.domain.schemas import StudioAgentCreate

    StudioService(session).create_agent(
        StudioAgentCreate(
            slug="rules-wrap-probe",
            name="Rules Wrap Probe",
            role_body="- Never store **markers** or a wrapped\n  continuation.\n",
        )
    )
    rows = own_rows(session, "rules-wrap-probe")
    assert any(row.text == "Never store markers or a wrapped continuation." for row in rows)
    assert not any("**" in row.text or "`" in row.text for row in rows)


def test_checkout_first_fill_joins_a_wrapped_instruction_item(session):
    checkout = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()
    path = Path(checkout.repo_path) / "CLAUDE.md"
    path.write_text(
        "- Never skip\n  hooks on a wrapped checkout line.\n",
        encoding="utf-8",
    )
    fill_missing(session)
    texts = {
        row.text
        for row in every_agent_rows(session)
        if str(getattr(row.source_kind, "value", row.source_kind)) == "checkout_file"
    }
    assert "Never skip hooks on a wrapped checkout line." in texts
    assert "Never skip" not in texts


def test_fill_missing_repairs_already_stored_pre_r15_prompt_text(session):
    # R15: fill_missing skips an agent that already has own rows, so extractor
    # change alone leaves the live tab wrong. Mutation: repairing only empty fills.
    fill_missing(session)
    row = next(
        item
        for item in own_rows(session, "planner")
        if item.text in {PREMISES_FRAGMENT, PREMISES_SENTENCE} or "premises_checked" in item.text
    )
    row.text = PREMISES_FRAGMENT
    session.add(row)
    session.commit()
    fill_missing(session)
    texts = {item.text for item in own_rows(session, "planner")}
    assert PREMISES_SENTENCE in texts
    assert PREMISES_FRAGMENT not in texts


def test_fill_missing_repairs_already_stored_every_agent_embed_text(session):
    fill_missing(session)
    row = next(
        item
        for item in every_agent_rows(session)
        if item.text in {MCP_FRAGMENT, MCP_STDIO_SENTENCE} or "never a bare" in item.text
    )
    row.text = MCP_FRAGMENT
    session.add(row)
    session.commit()
    fill_missing(session)
    texts = {item.text for item in every_agent_rows(session)}
    assert MCP_STDIO_SENTENCE in texts
    assert MCP_FRAGMENT not in texts


def test_fill_missing_repairs_already_stored_chat_embed_prefix(session):
    # Live first fill stored the wrapped chat primitive's first physical line.
    fill_missing(session)
    row = next(
        item
        for item in every_agent_rows(session)
        if item.text in {CHAT_INVENT_PREFIX, CHAT_INVENT_SENTENCE}
        or item.text.startswith(CHAT_INVENT_PREFIX)
    )
    row.text = CHAT_INVENT_PREFIX
    session.add(row)
    session.commit()
    fill_missing(session)
    texts = {item.text for item in every_agent_rows(session)}
    assert CHAT_INVENT_SENTENCE in texts
    assert CHAT_INVENT_PREFIX not in texts


def test_repair_does_not_insert_prompt_rows_the_old_extractor_missed(session):
    # R15: do not insert prompt rows the old extractor missed.
    fill_missing(session)
    for row in own_rows(session, "planner"):
        session.delete(row)
    session.commit()
    session.add(
        AgentRule(
            every_agent=False,
            agent_slug="planner",
            source_kind="role_body",
            text=PREMISES_FRAGMENT,
            stopped_by="Nothing",
            created_at=utcnow(),
        )
    )
    session.commit()
    fill_missing(session)
    texts = [row.text for row in own_rows(session, "planner")]
    assert texts == [PREMISES_SENTENCE]


def test_repair_leaves_a_stored_row_no_live_source_still_produces(session):
    fill_missing(session)
    session.add(
        AgentRule(
            every_agent=False,
            agent_slug="planner",
            source_kind="role_body",
            text="A hand-kept row that must stay as stored.",
            stopped_by="Nothing",
            created_at=utcnow(),
        )
    )
    session.commit()
    fill_missing(session)
    texts = {row.text for row in own_rows(session, "planner")}
    assert "A hand-kept row that must stay as stored." in texts


def test_repair_keeps_one_row_when_rewrite_collides_on_the_dedup_key(session):
    fill_missing(session)
    session.add(
        AgentRule(
            every_agent=False,
            agent_slug="planner",
            source_kind="role_body",
            text=PREMISES_FRAGMENT,
            stopped_by="Nothing",
            created_at=utcnow(),
        )
    )
    session.commit()
    fill_missing(session)
    matches = [
        row.text
        for row in own_rows(session, "planner")
        if row.text in {PREMISES_FRAGMENT, PREMISES_SENTENCE}
    ]
    assert matches == [PREMISES_SENTENCE]


def test_repair_does_not_rewrite_guard_folder_gate_or_handoff_texts(session):
    fill_missing(session)
    before = {
        (row.source_kind, row.agent_slug, row.guard_key, row.text)
        for row in own_rows(session, "backend_implementer")
        + own_rows(session, "godot-ddd-migrator")
        + every_agent_rows(session)
        if str(getattr(row.source_kind, "value", row.source_kind))
        in {"guard", "folder_limit", "gate_check", "handoff_check"}
    }
    row = next(
        item
        for item in own_rows(session, "planner")
        if "premises_checked" in item.text or item.text == PREMISES_FRAGMENT
    )
    row.text = PREMISES_FRAGMENT
    session.add(row)
    session.commit()
    fill_missing(session)
    after = {
        (row.source_kind, row.agent_slug, row.guard_key, row.text)
        for row in own_rows(session, "backend_implementer")
        + own_rows(session, "godot-ddd-migrator")
        + every_agent_rows(session)
        if str(getattr(row.source_kind, "value", row.source_kind))
        in {"guard", "folder_limit", "gate_check", "handoff_check"}
    }
    assert after == before


def test_repair_recomputes_needs_a_reviewer_from_the_repaired_text(session):
    # A wrap can hide the judgment token on the continuation line.
    fill_missing(session)
    agent = session.exec(select(StudioAgent).where(StudioAgent.slug == "planner")).one()
    agent.role_body = (agent.role_body or "") + "\n- Never\n  assume missing behavior.\n"
    session.add(agent)
    session.add(
        AgentRule(
            every_agent=False,
            agent_slug="planner",
            source_kind="role_body",
            text="Never",
            stopped_by="Nothing",
            reviewer_only=False,
            created_at=utcnow(),
        )
    )
    session.commit()
    fill_missing(session)
    rows = [
        row
        for row in own_rows(session, "planner")
        if row.text in {"Never", "Never assume missing behavior."}
    ]
    assert [row.text for row in rows] == ["Never assume missing behavior."]
    assert rows[0].reviewer_only is True
    assert rows[0].stopped_by == "Needs a reviewer"
