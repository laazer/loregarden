"""A run that broke a check the operator put on a rule does not pass its stage.

Every single-agent test drives the real stage path with a shell script for the
agent, as `test_run_scope_settlement` does.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from loregarden.models.domain import AgentRun, StageStatus, TicketState
from loregarden.models.domain.agent_rules_tables import (
    AgentRule,
    AgentRuleCheck,
    AgentRuleSourceKind,
    AgentRunRuleChecks,
    RuleBreakAction,
    RuleCheckKind,
)
from loregarden.services.agent_rules import check_match
from loregarden.services.agent_rules.checks import save_check, turn_off
from loregarden.services.orchestration import ApprovalService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.rework_cap_checks import pauses_on_uncharged_rounds
from loregarden.services.rework_feedback import MAX_REWORK_REROUTES, render_rework_feedback
from loregarden.services.runs import run_completion
from loregarden.services.runs import run_rule_check_settlement as settlement
from sqlmodel import Session
from tests.agent_rules_support import add_agent
from tests.implement_stage_support import (
    implement_stage,
    implement_status,
    pause_cards,
    run_stage,
    staged_ticket,
    stub_agents,
)

BACKEND = "backend_implementer"
FRONTEND = "frontend_implementer"
RULE = "Leave the shared fixtures alone"


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="agents")
def agents_fixture(tmp_path: Path, monkeypatch):
    return stub_agents(tmp_path, monkeypatch)


def turn_on(
    session: Session,
    *patterns: str,
    kind: RuleCheckKind = RuleCheckKind.FILES,
    on_break: RuleBreakAction = RuleBreakAction.SEND_BACK,
    exceptions: tuple[str, ...] = (),
    every_agent: bool = False,
    slug: str = BACKEND,
) -> AgentRule:
    rule = AgentRule(
        agent_slug=slug,
        source_kind=AgentRuleSourceKind.ROLE_BODY,
        text=RULE,
        stopped_by="Nothing",
    )
    session.add(rule)
    session.commit()
    save_check(
        session,
        rule,
        slug,
        text=RULE,
        every_agent=every_agent,
        kind=kind,
        patterns=list(patterns),
        exceptions=list(exceptions),
        on_break=on_break,
    )
    return rule


@pytest.fixture(name="stage")
def stage_fixture(session, tmp_path):
    return staged_ticket(session, tmp_path, implement_stage(BACKEND), trees=("server",))


def _tree(ticket_run: AgentRun) -> Path:
    return Path(ticket_run.start_repo_path)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=True
    ).stdout


def test_a_forbidden_file_sends_the_work_back_and_keeps_it(session, agents, stage):
    ticket, orch_run = stage
    turn_on(session, "fixtures/", exceptions=("fixtures/mine",))
    agents(BACKEND, "server/a.py", "fixtures/shared.json", "fixtures/mine/a.json")

    run = run_stage(session, ticket, orch_run)

    assert implement_status(session, ticket) is StageStatus.PENDING
    told = render_rework_feedback(session, ticket, "implement")
    assert RULE in told
    assert "fixtures/shared.json" in told
    assert "fixtures/mine/a.json" not in told
    assert run.start_head_sha in told
    committed = _git(_tree(run), "show", "--name-only", "--format=", "HEAD")
    assert "server/a.py" in committed
    assert "fixtures/shared.json" in committed


def test_putting_the_file_back_passes_the_next_run(session, agents, stage):
    ticket, orch_run = stage
    turn_on(session, "server/seed")
    agents(BACKEND, "server/seed")
    first = run_stage(session, ticket, orch_run)
    assert implement_status(session, ticket) is StageStatus.PENDING

    agents(BACKEND, script=f"git checkout {first.start_head_sha} -- server/seed")
    second = run_stage(session, ticket, orch_run)

    assert json.loads(second.changed_paths_json) == ["server/seed"]
    assert implement_status(session, ticket) is StageStatus.DONE


def test_a_second_try_is_told_the_commit_from_before_the_first(session, agents, stage):
    """The run before it already holds the broken file, so its own start is no use."""
    ticket, orch_run = stage
    turn_on(session, "server/seed")
    agents(BACKEND, "server/seed")
    first = run_stage(session, ticket, orch_run)
    agents(BACKEND, "server/seed", "server/b.py")
    second = run_stage(session, ticket, orch_run)
    assert second.start_head_sha != first.start_head_sha
    told = render_rework_feedback(session, ticket, "implement")
    assert first.start_head_sha in told
    assert second.start_head_sha not in told


def test_a_rework_run_that_leaves_the_change_in_place_does_not_pass(session, agents, stage):
    ticket, orch_run = stage
    turn_on(session, "server/seed")
    agents(BACKEND, "server/seed")
    run_stage(session, ticket, orch_run)
    agents(BACKEND)
    again = run_stage(session, ticket, orch_run)
    assert json.loads(again.changed_paths_json) == []
    assert implement_status(session, ticket) is not StageStatus.DONE
    # It said the same thing about the same tree: a person decides.
    assert ticket.state is TicketState.BLOCKED
    assert len(pause_cards(session, ticket)) == 1


def test_putting_back_only_the_second_change_is_not_putting_it_back(session, agents, stage):
    ticket, orch_run = stage
    turn_on(session, "server/seed")
    agents(BACKEND, "server/seed")
    run_stage(session, ticket, orch_run)
    agents(BACKEND, "server/seed")
    second = run_stage(session, ticket, orch_run)
    agents(BACKEND, script=f"git checkout {second.start_head_sha} -- server/seed")
    third = run_stage(session, ticket, orch_run)
    assert implement_status(session, ticket) is not StageStatus.DONE
    # The Rules tab counts it too: nothing was recorded as put back.
    spec = settlement.given_checks(session, third)[0].spec
    assert check_match.broken_by(spec, third) == ["server/seed"]


def test_work_a_person_accepted_is_not_held_again(session, agents, stage):
    ticket, orch_run = stage
    turn_on(session, "fixtures/", on_break=RuleBreakAction.ASK)
    agents(BACKEND, "fixtures/a.json")
    run_stage(session, ticket, orch_run)
    (card,) = pause_cards(session, ticket)
    ApprovalService(session).resolve(card.id, approved=True, response_text="")
    agents(BACKEND, "server/a.py")
    run_stage(session, ticket, orch_run)
    assert implement_status(session, ticket) is StageStatus.DONE


@pytest.mark.parametrize("on_break", [RuleBreakAction.SEND_BACK, RuleBreakAction.ASK])
def test_a_stage_the_run_finished_with_a_tool_is_held_too(
    session, agents, stage, monkeypatch, on_break
):
    """`complete_stage` marks the stage done before the run's changes are recorded."""
    ticket, orch_run = stage
    turn_on(session, "fixtures/", on_break=on_break)
    settled = run_completion.stop_if_already_settled

    def finished_by_tool(orch, *args):
        OrchestrationCallbackService(session).complete_stage(
            orch_run, ticket, stage_key="implement"
        )
        session.refresh(args[3])
        return settled(orch, *args)

    monkeypatch.setattr(run_completion, "stop_if_already_settled", finished_by_tool)
    agents(BACKEND, "fixtures/a.json")
    run_stage(session, ticket, orch_run)

    assert ticket.workflow_stage_key == "implement"
    if on_break is RuleBreakAction.ASK:
        assert implement_status(session, ticket) is StageStatus.BLOCKED
        assert ticket.state is TicketState.BLOCKED
        assert len(pause_cards(session, ticket)) == 1
    else:
        assert implement_status(session, ticket) is StageStatus.PENDING
        assert "fixtures/a.json" in render_rework_feedback(session, ticket, "implement")


def test_deleting_a_file_the_stage_created_passes_the_next_run(session, agents, stage):
    ticket, orch_run = stage
    turn_on(session, "fixtures/")
    agents(BACKEND, "fixtures/new.json")
    run_stage(session, ticket, orch_run)
    agents(BACKEND, script="git rm -q fixtures/new.json")
    run_stage(session, ticket, orch_run)
    assert implement_status(session, ticket) is StageStatus.DONE


def test_work_sent_back_counts_toward_the_rework_cap(session, agents, stage):
    ticket, orch_run = stage
    turn_on(session, "fixtures/")
    agents(BACKEND, "fixtures/a.json")
    for _ in range(MAX_REWORK_REROUTES):
        run_stage(session, ticket, orch_run)
        assert ticket.state is not TicketState.BLOCKED
    run_stage(session, ticket, orch_run)
    assert ticket.state is TicketState.BLOCKED
    assert len(pause_cards(session, ticket)) == 1


def test_a_check_that_asks_puts_a_card_in_the_inbox(session, agents, stage):
    ticket, orch_run = stage
    turn_on(session, "fixtures/", on_break=RuleBreakAction.ASK)
    agents(BACKEND, "fixtures/a.json")
    run_stage(session, ticket, orch_run)
    assert ticket.state is TicketState.BLOCKED
    assert RULE in ticket.blocking_issues
    (card,) = pause_cards(session, ticket)
    # No charged round stands behind it, and that is not a defect.
    assert pauses_on_uncharged_rounds(session) == []

    ApprovalService(session).resolve(card.id, approved=True, response_text="")
    assert implement_status(session, ticket) is StageStatus.DONE


def test_a_check_that_only_records_holds_nothing(session, agents, stage):
    ticket, orch_run = stage
    turn_on(session, "fixtures/", on_break=RuleBreakAction.RECORD)
    agents(BACKEND, "fixtures/a.json")
    run = run_stage(session, ticket, orch_run)
    assert implement_status(session, ticket) is StageStatus.DONE
    spec = settlement.given_checks(session, run)[0].spec
    assert check_match.broken_by(spec, run) == ["fixtures/a.json"]


def test_a_tool_never_called_sends_the_work_back(session, agents, stage):
    ticket, orch_run = stage
    turn_on(session, "loregarden_find_code", kind=RuleCheckKind.REQUIRED_TOOL)
    agents(BACKEND, "server/a.py")
    run_stage(session, ticket, orch_run)
    assert implement_status(session, ticket) is StageStatus.PENDING
    assert "loregarden_find_code" in render_rework_feedback(session, ticket, "implement")


def test_a_check_for_every_agent_holds_one_added_later(session, tmp_path, agents):
    turn_on(session, "fixtures/", every_agent=True, slug=FRONTEND)
    add_agent(session, "added_later", role_body="Do the work.")
    ticket, orch_run = staged_ticket(
        session, tmp_path, implement_stage("added_later"), trees=("server",)
    )
    agents("added_later", "fixtures/a.json")
    run_stage(session, ticket, orch_run)
    assert implement_status(session, ticket) is StageStatus.PENDING


@pytest.mark.parametrize("off", [True, False])
def test_a_check_that_is_off_or_another_agents_holds_nothing(session, agents, stage, off):
    ticket, orch_run = stage
    slug = BACKEND if off else FRONTEND
    rule = turn_on(session, "fixtures/", slug=slug)
    if off:
        turn_off(session, rule, slug)
    agents(BACKEND, "fixtures/a.json")
    run = run_stage(session, ticket, orch_run)
    assert implement_status(session, ticket) is StageStatus.DONE
    assert session.get(AgentRunRuleChecks, run.id) is None


def test_a_run_is_judged_by_the_checks_it_started_with(session, agents, stage, monkeypatch):
    """Turned on while the run is going: it applies from the next one."""
    ticket, orch_run = stage
    settle = settlement.rule_checks_held

    def turned_on_meanwhile(orch, *args):
        turn_on(orch.session, "fixtures/")
        return settle(orch, *args)

    with monkeypatch.context() as patched:
        patched.setattr(
            "loregarden.services.runs.run_completion.rule_checks_held", turned_on_meanwhile
        )
        agents(BACKEND, "fixtures/a.json")
        run_stage(session, ticket, orch_run)
    assert implement_status(session, ticket) is StageStatus.DONE


def test_a_check_that_crashes_waits_for_a_person(session, agents, stage, monkeypatch):
    ticket, orch_run = stage
    turn_on(session, "fixtures/")

    def crash(*_args, **_kwargs):
        raise RuntimeError("no such luck")

    monkeypatch.setattr(settlement, "broken_by", crash)
    agents(BACKEND, "server/a.py")
    run_stage(session, ticket, orch_run)
    assert ticket.state is TicketState.BLOCKED
    assert "could not be checked" in ticket.blocking_issues
    assert "no such luck" in json.dumps(pause_cards(session, ticket)[0].model_dump(mode="json"))


def test_a_check_that_cannot_be_read_waits_for_a_person(session, agents, stage):
    ticket, orch_run = stage
    rule = turn_on(session, "fixtures/")
    check = session.exec(
        settlement.select(AgentRuleCheck).where(AgentRuleCheck.rule_id == rule.id)
    ).one()
    check.patterns_json = "[1, "
    session.add(check)
    session.commit()
    agents(BACKEND, "server/a.py")
    run_stage(session, ticket, orch_run)
    assert ticket.state is TicketState.BLOCKED
    assert "could not be checked" in ticket.blocking_issues


def test_a_folder_hand_off_tells_the_next_agent_what_else_broke(session, tmp_path, agents):
    ticket, orch_run = staged_ticket(
        session, tmp_path, implement_stage(BACKEND, FRONTEND), trees=("server", "client")
    )
    turn_on(session, "fixtures/")
    agents(BACKEND, "client/a.tsx", "fixtures/a.json")
    run_stage(session, ticket, orch_run)
    assert ticket.scope_reroute_agent == FRONTEND
    assert "fixtures/a.json" in render_rework_feedback(session, ticket, "implement")


def test_a_refused_command_is_given_to_the_run_and_holds_nothing_at_its_end(
    session, agents, stage, tmp_path
):
    """The hook answers for it before it runs (`test_guard_coverage` runs that hook)."""
    ticket, orch_run = stage
    turn_on(session, "git push", kind=RuleCheckKind.COMMANDS, on_break=RuleBreakAction.REFUSE)
    seen = tmp_path / "seen.json"
    agents(BACKEND, "server/a.py", script=f'printf %s "$LOREGARDEN_RULE_CHECKS" > {seen}')
    run = run_stage(session, ticket, orch_run)
    given = json.loads(seen.read_text())
    assert given["repo"] == run.start_repo_path
    assert [check["patterns"] for check in given["checks"]] == [["git push"]]
    assert implement_status(session, ticket) is StageStatus.DONE
