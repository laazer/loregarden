"""HTTP contract for Rules, broken runs, and index Rule-break counts."""

from __future__ import annotations

import json

from fastapi.testclient import TestClient
from loregarden.agents.cli_hook_settings import STASH_GUARD_UNSUPPORTED
from loregarden.agents.guard_coverage import GUARD_RULE_TEXT, LaunchPath, RuntimeGuard, guard_gap
from loregarden.models.domain import CliAdapter, Workspace
from loregarden.models.domain.run_enums import RunStatus
from sqlmodel import Session, select
from tests.agent_rules_support import (
    BREAKS_PATH,
    INDEX_COUNTS_PATH,
    RULES_PATH,
    bash_transcript,
    ended_run,
    utc,
)
from tests.repo_paths import OWN_CHECKOUT_ROOT


def _rules(client: TestClient, slug: str) -> dict:
    response = client.get(RULES_PATH.format(slug=slug))
    assert response.status_code == 200, response.text
    return response.json()


def _all_rows(body: dict) -> list[dict]:
    assert "own_rules" in body and "every_agent_rules" in body, body.keys()
    return list(body["own_rules"]) + list(body["every_agent_rules"])


def test_get_agents_fills_every_studio_agent_before_index_counts(client: TestClient):
    listed = client.get("/api/studio/agents")
    assert listed.status_code == 200
    slugs = [item["slug"] for item in listed.json()]
    assert slugs
    counts = client.get(INDEX_COUNTS_PATH)
    assert counts.status_code == 200, counts.text
    payload = counts.json()["breaks"]
    for slug in slugs:
        assert slug in payload, f"{slug} missing from index counts after list fill"
        assert payload[slug] == 0 or payload[slug] > 0
    assert _rules(client, "planner")["own_rules"]


def test_index_counts_do_not_require_opening_each_rules_tab(client: TestClient):
    # Mutation: filling only on Rules-tab read leaves index counts empty until
    # each agent is opened. The first counts GET must fill on its own.
    counts = client.get(INDEX_COUNTS_PATH)
    assert counts.status_code == 200, counts.text
    assert "planner" in counts.json()["breaks"]
    body = _rules(client, "planner")
    assert body["own_rules"]


def test_rules_payload_never_includes_a_stored_break_count_field(
    client: TestClient, db_session: Session
):
    client.get("/api/studio/agents")
    body = _rules(client, "planner")
    for row in _all_rows(body):
        assert "break_count" not in row
        assert "cached_breaks" not in row
        assert "broken_label" in row


def test_never_run_agent_prints_not_measured_on_a_matchable_guard(client: TestClient):
    client.get("/api/studio/agents")
    body = _rules(client, "blog_post")
    guards = [row for row in body["every_agent_rules"] if row.get("source_kind") == "guard"]
    assert guards, "guard rows missing"
    for row in guards:
        assert row["broken_label"] == "Not measured"
        assert row["broken_label"] != "0"
        assert "0 of 0" not in row["broken_label"]


def test_files_rule_on_triage_prints_not_measured(client: TestClient, db_session: Session):
    client.get("/api/studio/agents")
    ws = db_session.exec(select(Workspace)).first()
    ended_run(
        db_session,
        ws.id,
        agent_id="triage",
        stage_key="home-chat",
        stdout="",
        changed_paths_recorded_at=None,
    )
    body = _rules(client, "triage")
    guards = [row for row in body["every_agent_rules"] if row.get("source_kind") == "guard"]
    assert guards, "guard rows missing"
    for row in guards:
        assert row["broken_label"] == "Not measured", row


def test_measured_zero_prints_0_of_m_runs(client: TestClient, db_session: Session):
    client.get("/api/studio/agents")
    ws = db_session.exec(select(Workspace)).first()
    ended_run(
        db_session,
        ws.id,
        agent_id="planner",
        stdout=bash_transcript("pytest -q"),
        changed_paths_json="[]",
        changed_paths_recorded_at=utc(),
    )
    body = _rules(client, "planner")
    stash = next(row for row in body["every_agent_rules"] if row.get("guard_key") == "shared_stash")
    assert stash["broken_label"].endswith(" runs")
    assert stash["broken_label"].startswith("0 of ")
    assert stash["broken_label"] != "Not measured"
    prompt = [row for row in body["own_rules"] if row.get("source_kind") == "role_body"]
    assert prompt, "planner role_body rules missing"
    for row in prompt:
        assert row["broken_label"] == "Not measured"


def test_unfinished_runs_stay_out_of_m(client: TestClient, db_session: Session):
    client.get("/api/studio/agents")
    ws = db_session.exec(select(Workspace)).first()
    ended_run(
        db_session,
        ws.id,
        agent_id="planner",
        status=RunStatus.RUNNING,
        finished_at=None,
        stdout=bash_transcript("git stash"),
    )
    body = _rules(client, "planner")
    stash = next(row for row in body["every_agent_rules"] if row.get("guard_key") == "shared_stash")
    # A running stash must not enter M or N. With no ended judgeable run, Not measured.
    assert stash["broken_label"] == "Not measured"


def test_live_workspace_shell_guard_carries_the_codex_gap_reason(
    client: TestClient, db_session: Session
):
    ws = db_session.exec(select(Workspace).where(Workspace.slug == "loregarden")).first()
    if ws is None:
        ws = db_session.exec(select(Workspace)).first()
    ws.cli_adapter = "cursor"
    ws.cli_fallback_chain_json = json.dumps(
        [
            {"adapter": "cursor", "model": "", "effort": ""},
            {"adapter": "codex", "model": "", "effort": ""},
        ]
    )
    db_session.add(ws)
    db_session.commit()
    client.get("/api/studio/agents")
    body = _rules(client, "planner")
    stash = next(row for row in body["every_agent_rules"] if row.get("guard_key") == "shared_stash")
    gaps = stash.get("fallback_gaps") or []
    adapters = {gap["adapter"] for gap in gaps}
    assert "codex" in adapters
    reason = next(gap["reason"] for gap in gaps if gap["adapter"] == "codex")
    assert reason == STASH_GUARD_UNSUPPORTED[CliAdapter.CODEX]
    assert stash["stopped_by"] == "Shared-stash hook"
    report = next(
        row for row in body["every_agent_rules"] if row.get("guard_key") == "stage_report"
    )
    report_gaps = report.get("fallback_gaps") or []
    cursor_reasons = {gap["reason"] for gap in report_gaps if gap["adapter"] == "cursor"}
    assert (
        guard_gap(RuntimeGuard.STAGE_REPORT, LaunchPath.STAGE, CliAdapter.CURSOR) in cursor_reasons
    )


def test_positive_break_lists_runs_newest_first_with_link_targets(
    client: TestClient, db_session: Session
):
    client.get("/api/studio/agents")
    ws = db_session.exec(select(Workspace)).first()
    ended_run(
        db_session,
        ws.id,
        agent_id="planner",
        run_code="OLD-1",
        ticket_id=None,
        stage_key="home-chat",
        stdout=bash_transcript("git stash"),
        finished_at=utc(30),
    )
    newer = ended_run(
        db_session,
        ws.id,
        agent_id="planner",
        run_code="NEW-1",
        ticket_id="ticket-rules-break",
        stage_key="implement",
        stdout=bash_transcript("git stash"),
        finished_at=utc(1),
    )
    ended_run(
        db_session,
        ws.id,
        agent_id="planner",
        run_code="CLEAN-1",
        stdout=bash_transcript("pytest -q"),
        finished_at=utc(2),
    )
    body = _rules(client, "planner")
    stash = next(row for row in body["every_agent_rules"] if row.get("guard_key") == "shared_stash")
    assert stash["broken_label"].startswith("2 of ")
    breaks = client.get(BREAKS_PATH.format(slug="planner", rule_id=stash["id"]))
    assert breaks.status_code == 200, breaks.text
    rows = breaks.json()["runs"]
    assert [row["run_code"] for row in rows] == ["NEW-1", "OLD-1"]
    assert "CLEAN-1" not in {row["run_code"] for row in rows}
    ticketed = next(row for row in rows if row["run_code"] == "NEW-1")
    href = ticketed.get("href") or ticketed.get("link")
    assert href and "/timeline" in href
    assert ticketed.get("did")
    chat = next(row for row in rows if row["run_code"] == "OLD-1")
    assert (chat.get("href") or chat.get("link")) == "/chat"
    assert newer.id


def test_home_chat_break_links_to_chat(client: TestClient, db_session: Session):
    client.get("/api/studio/agents")
    ws = db_session.exec(select(Workspace)).first()
    ended_run(
        db_session,
        ws.id,
        agent_id="triage",
        run_code="CHAT-1",
        ticket_id=None,
        stage_key="home-chat",
        stdout=bash_transcript("git stash"),
    )
    body = _rules(client, "triage")
    stash = next(row for row in body["every_agent_rules"] if row.get("guard_key") == "shared_stash")
    assert stash["broken_label"] != "Not measured", (
        "an executed stash with a transcript is judgeable"
    )
    breaks = client.get(BREAKS_PATH.format(slug="triage", rule_id=stash["id"])).json()["runs"]
    chat = next(row for row in breaks if row["run_code"] == "CHAT-1")
    assert chat.get("href") == "/chat" or chat.get("link") == "/chat"


def test_branch_triage_break_links_to_branch_triage(client: TestClient, db_session: Session):
    client.get("/api/studio/agents")
    ws = db_session.exec(select(Workspace)).first()
    ended_run(
        db_session,
        ws.id,
        agent_id="triage",
        run_code="BT-1",
        ticket_id=None,
        stage_key="branch-triage",
        stdout=bash_transcript("git stash"),
    )
    body = _rules(client, "triage")
    stash = next(row for row in body["every_agent_rules"] if row.get("guard_key") == "shared_stash")
    breaks = client.get(BREAKS_PATH.format(slug="triage", rule_id=stash["id"])).json()["runs"]
    row = next(item for item in breaks if item["run_code"] == "BT-1")
    assert (row.get("href") or row.get("link")) == "/branch-triage"


def test_another_agents_stash_does_not_enter_this_agents_m(client: TestClient, db_session: Session):
    # Mutation: counting every agent's runs on one tab mixes unrelated work.
    client.get("/api/studio/agents")
    ws = db_session.exec(select(Workspace)).first()
    ended_run(
        db_session,
        ws.id,
        agent_id="spec",
        stdout=bash_transcript("git stash"),
        changed_paths_json="[]",
        changed_paths_recorded_at=utc(),
    )
    body = _rules(client, "planner")
    stash = next(row for row in body["every_agent_rules"] if row.get("guard_key") == "shared_stash")
    assert stash["broken_label"] == "Not measured"


def test_cancelled_runs_enter_m(client: TestClient, db_session: Session):
    client.get("/api/studio/agents")
    ws = db_session.exec(select(Workspace)).first()
    ended_run(
        db_session,
        ws.id,
        agent_id="planner",
        status=RunStatus.CANCELLED,
        stdout=bash_transcript("pytest -q"),
        changed_paths_json="[]",
        changed_paths_recorded_at=utc(),
    )
    body = _rules(client, "planner")
    stash = next(row for row in body["every_agent_rules"] if row.get("guard_key") == "shared_stash")
    assert stash["broken_label"].startswith("0 of ")
    assert " of 0 " not in stash["broken_label"]


_CHAT_ONLY_RULE = (
    "Never tell the operator something is fixed, landed, or now looks right "
    "unless you checked it in this turn: opened the image or file, measured it, "
    "or ran the check. Say what you checked. Your own earlier turn, an "
    "instruction you passed on, and another agent's report are claims, not "
    "checks; repeat one only as a claim, with who made it. When the operator "
    "says it is still wrong, look before you answer: they are looking at it "
    "and you may not be."
)


def test_stage_only_agent_does_not_list_chat_only_every_agent_rules(client: TestClient):
    # Fill stores chat posture lines on the every-agent table. Planner never
    # runs chat, so those surfaces do not reach it.
    client.get("/api/studio/agents")
    planner = [row["text"] for row in _rules(client, "planner")["every_agent_rules"]]
    triage = [row["text"] for row in _rules(client, "triage")["every_agent_rules"]]
    assert _CHAT_ONLY_RULE not in planner
    assert _CHAT_ONLY_RULE in triage


def test_triage_never_invent_rule_stopped_by_is_needs_a_reviewer(client: TestClient):
    # Criterion 1/7: the spec names this live triage line as a judgment.
    client.get("/api/studio/agents")
    rows = [
        row
        for row in _rules(client, "triage")["own_rules"]
        if "Never invent a ticket" in row["text"]
    ]
    assert rows, "triage Rules tab omitted the Never invent a ticket line"
    assert rows[0]["stopped_by"] == "Needs a reviewer", rows[0]
    assert rows[0]["reviewer_only"] is True, rows[0]


def test_zero_prompt_agent_rules_read_still_returns_every_agent_guards(client: TestClient):
    client.get("/api/studio/agents")
    body = _rules(client, "architecture_reviewer")
    guards = [row for row in body["every_agent_rules"] if row.get("source_kind") == "guard"]
    assert {row.get("guard_key") for row in guards} == {guard.value for guard in GUARD_RULE_TEXT}


def test_gate_studio_edit_shows_on_the_next_rules_read(client: TestClient):
    client.get("/api/studio/agents")
    patched = client.patch(
        "/api/studio/agents/planner",
        json={
            "gate_checks": [
                {"kind": "workflow_gate", "title": "New gate title", "impact": "Blocks land"}
            ]
        },
    )
    assert patched.status_code == 200, patched.text
    body = _rules(client, "planner")
    texts = [row["text"] for row in body["own_rules"] if row.get("source_kind") == "gate_check"]
    assert any("New gate title" in text for text in texts)
    for row in body["own_rules"]:
        if row.get("source_kind") in {"gate_check", "handoff_check"}:
            assert row["stopped_by"] == "Nothing"


def test_planner_rules_show_the_joined_premises_sentence(client: TestClient):
    # Criterion 9 / R15: the row that used to end `a list of` is the joined sentence.
    client.get("/api/studio/agents")
    texts = [row["text"] for row in _rules(client, "planner")["own_rules"]]
    joined = (
        "The plan artifact's content must carry premises_checked, a list of "
        '{"claim", "checked", "holds", "correction"}: checked is where you looked '
        "(file:line, a command). The attach is refused without it."
    )
    assert joined in texts
    assert "The plan artifact's content must carry `premises_checked`, a list of" not in texts
    assert not any(text.endswith("a list of") for text in texts)


def test_every_agent_rules_show_the_joined_stdio_sentence(client: TestClient):
    client.get("/api/studio/agents")
    texts = [row["text"] for row in _rules(client, "planner")["every_agent_rules"]]
    joined = (
        'Config uses "type": "stdio" or "type": "http" — never a bare url alone '
        "(Claude Code schema validation fails)."
    )
    assert joined in texts
    assert not any(text.endswith("(Claude Code") for text in texts)


def test_triage_rules_show_the_joined_chat_never_invent_ids_sentence(client: TestClient):
    # Criterion 9: the live chat primitive wrap must not end at "from the live".
    client.get("/api/studio/agents")
    texts = [row["text"] for row in _rules(client, "triage")["every_agent_rules"]]
    joined = (
        "Never invent ticket/agent ids. Only reference ids from the live "
        "snapshot or resolved references above, or ids returned by MCP after "
        "you create/look them up."
    )
    assert joined in texts
    assert "Never invent ticket/agent ids. Only reference ids from the live" not in texts
    assert not any(text.endswith("from the live") for text in texts)


def test_planner_and_every_agent_prompt_rows_show_neither_bold_nor_backtick(
    client: TestClient,
):
    # Planner omits chat-only embeds; triage lists them.
    client.get("/api/studio/agents")
    prompt_kinds = {"role_body", "every_agent_embed", "checkout_file"}
    dirty = [
        row["text"]
        for slug in ("planner", "triage")
        for row in _all_rows(_rules(client, slug))
        if row.get("source_kind") in prompt_kinds and ("**" in row["text"] or "`" in row["text"])
    ]
    assert dirty == []


def test_prompt_patch_does_not_rewrite_role_body_rows(client: TestClient):
    client.get("/api/studio/agents")
    before = [
        row["text"]
        for row in _rules(client, "planner")["own_rules"]
        if row.get("source_kind") == "role_body"
    ]
    patched = client.patch(
        "/api/studio/agents/planner",
        json={"role_body": "- Never rewrite stored prompt rows.\n"},
    )
    assert patched.status_code == 200, patched.text
    after = [
        row["text"]
        for row in _rules(client, "planner")["own_rules"]
        if row.get("source_kind") == "role_body"
    ]
    assert after == before
    assert "Never rewrite stored prompt rows." not in after


def test_new_rules_routes_are_operations_not_ledger_additions(client: TestClient):
    assert client.get(RULES_PATH.format(slug="planner")).status_code == 200
    assert client.get(INDEX_COUNTS_PATH).status_code == 200
    ledger = (OWN_CHECKOUT_ROOT / "server/tests/operation_ledger/rest_routes.txt").read_text()
    assert "agents/{slug}/rules" not in ledger
    assert "agent-rule-breaks" not in ledger


def test_unknown_agent_rules_are_404(client: TestClient):
    known = client.get(RULES_PATH.format(slug="planner"))
    assert known.status_code == 200, known.text
    response = client.get(RULES_PATH.format(slug="no-such-agent"))
    assert response.status_code == 404


def test_index_rule_breaks_counts_unstopped_breaks_including_zero(
    client: TestClient, db_session: Session
):
    client.get("/api/studio/agents")
    ws = db_session.exec(select(Workspace)).first()
    ended_run(
        db_session,
        ws.id,
        agent_id="planner",
        stdout=bash_transcript("git stash"),
    )
    response = client.get(INDEX_COUNTS_PATH)
    assert response.status_code == 200, response.text
    assert response.json()["unmeasured_runs"] == 0
    counts = response.json()["breaks"]
    assert counts.get("blog_post") == 0
    assert counts.get("planner", 0) >= 1
    assert "Not measured" not in json.dumps(counts)


def test_stage_report_break_does_not_claim_a_forbidden_command(
    client: TestClient, db_session: Session
):
    """A stage run that ended with no report ran no forbidden command.

    The stage-report guard breaks on a MISSING report, not on a command, so the
    broken-runs dialog must not tell the operator the run ran one: on the live
    snapshot every one of planner's 1,171 stage-report breaks says exactly that.
    """
    client.get("/api/studio/agents")
    ws = db_session.exec(select(Workspace)).first()
    ended_run(
        db_session,
        ws.id,
        agent_id="planner",
        run_code="NOREPORT-1",
        stage_key="implement",
        stdout=bash_transcript("pytest -q"),
        finished_at=utc(1),
    )
    body = _rules(client, "planner")
    rule = next(row for row in body["every_agent_rules"] if row.get("guard_key") == "stage_report")
    breaks = client.get(BREAKS_PATH.format(slug="planner", rule_id=rule["id"]))
    assert breaks.status_code == 200, breaks.text
    row = next(r for r in breaks.json()["runs"] if r["run_code"] == "NOREPORT-1")
    assert row["did"] != "Ran a forbidden command", row
    assert "report" in row["did"].lower(), row


def test_rules_reads_do_not_hold_every_runs_stdout_at_once(client: TestClient, db_session: Session):
    """Every Rules read judges runs one at a time.

    `_ended_runs` and `_ended_runs_by_agent` both undefer `AgentRun.stdout` over
    a whole `.all()`, so one read materialises every ended run's transcript. On
    the live snapshot that is 8.85 GB resident and 120 s for
    GET /api/studio/agent-rule-breaks (measured 2026-12-30, 12,032 ended runs).
    The bound is on the pattern, not one call site: each of the three reads is
    asserted, so a fix at one of them cannot leave the others loading the lot.
    """
    import tracemalloc

    client.get("/api/studio/agents")
    ws = db_session.exec(select(Workspace)).first()
    chunk = bash_transcript("git stash") + ("\n" + "x" * 1000) * 120
    runs = 60
    for _ in range(runs):
        ended_run(db_session, ws.id, agent_id="planner", stdout=chunk)
    stored = runs * len(chunk)

    body = _rules(client, "planner")
    rule_id = next(
        row["id"] for row in body["every_agent_rules"] if row.get("guard_key") == "shared_stash"
    )
    reads = {
        "rules view": RULES_PATH.format(slug="planner"),
        "break runs": BREAKS_PATH.format(slug="planner", rule_id=rule_id),
        "index counts": INDEX_COUNTS_PATH,
    }
    over = {}
    for name, path in reads.items():
        tracemalloc.start()
        assert client.get(path).status_code == 200
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        if peak >= stored // 2:
            over[name] = peak
    assert over == {}, (
        f"these reads held at least half of {stored:,} stored stdout bytes at once: {over}; "
        "judge each run and release it before reading the next"
    )
