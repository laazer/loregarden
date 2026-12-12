"""A stage run moves to the next provider in its workspace's chain when its own is unavailable.

lg-durable-remote-3003. Covers the chain's shape, the durable unavailability
record, which failures switch (and which never do), the dispatch choice and the
forces that override it, that the chosen provider is what reaches argv and the
host lease, and the completion path: switch, park at the earliest reset, or
block naming each provider.
"""

from __future__ import annotations

import json
import os
from datetime import timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from loregarden.agents.cli_adapters import resolve_cli_invocation
from loregarden.models.domain import (
    AgentRun,
    Artifact,
    BlockKind,
    FallbackChain,
    ProviderUnavailability,
    ProviderUnavailableCause,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkflowInstance,
    WorkflowStageDef,
    WorkflowTemplate,
    Workspace,
    utcnow,
)
from loregarden.services import provider_fallback, provider_unavailability
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.provider_fallback import (
    PROVIDER_ERROR_COOLDOWN,
    Refusal,
    RuntimeChoice,
    classify_refusal,
    resolve_dispatch_choice,
    stamp_provider_switch,
    switch_armed_for_run,
    tried_providers,
)
from loregarden.services.provider_unavailability import (
    clear_unavailability,
    live_unavailability,
    mark_unavailable,
)
from loregarden.services.runs import run_provider_recovery
from loregarden.services.runs.run_capacity import runtime_for_run
from loregarden.services.runs.run_completion import advance_stage_after_run
from loregarden.services.runs.run_failure import classify_run_failure
from loregarden.services.runs.run_ledger import ledger_payload
from loregarden.services.stages.stage_report import parse_stage_report
from loregarden.services.stages.stage_transient_retry import stage_rearmed_for_latest_run
from loregarden.services.usage_limit_wait import pending_usage_limit_waits, read_wait
from loregarden.services.workflow_state import initial_stages_json
from pydantic import ValidationError
from sqlmodel import Session, col, select

#: A provider limit with a reset the parser resolves ("in 6 days").
WEEKLY = (
    "ActionRequiredError: Weekly usage limit reached. It resets in 6 days. Buy credits to "
    "keep going now, or upgrade your plan for more weekly usage."
)
AUTH = "Error: Authentication required. Please run `agent login` or set CURSOR_API_KEY."
MISSING_CODEX = "[Errno 2] No such file or directory: 'codex'"
WORK_FAILURE = "AssertionError: expected 3 got 4 in tests/test_widget.py"
STAGES = [
    WorkflowStageDef(key="implement", name="Implement", order=1, agent_id="backend_implementer"),
    WorkflowStageDef(key="done", name="Done", order=2, terminal=True),
]
COMMANDS = {
    "claude": "claude -p --output-format stream-json",
    "codex": "codex exec --json",
    "cursor": "cursor-agent agent -p",
}


def _chain(*entries: dict) -> str:
    return json.dumps(list(entries))


@pytest.fixture(name="workspace")
def workspace_fixture(db_session: Session, tmp_path) -> Workspace:
    template = WorkflowTemplate(
        slug=f"pf-{uuid4()}",
        name="Pf",
        stages_json=json.dumps([stage.model_dump(mode="json") for stage in STAGES]),
        transitions_json=json.dumps([{"from": "implement", "to": "done", "when": "pass"}]),
    )
    db_session.add(template)
    db_session.commit()
    workspace = Workspace(
        slug=f"pf-{uuid4().hex[:8]}",
        name="Pf",
        repo_path=str(tmp_path),
        workflow_template_id=template.id,
        cli_adapter="claude",
        cli_fallback_chain_json=_chain(
            {"adapter": "codex", "model": "gpt-5.6-terra", "effort": ""},
            {"adapter": "cursor", "model": "", "effort": ""},
        ),
    )
    db_session.add(workspace)
    db_session.commit()
    db_session.refresh(workspace)
    return workspace


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, workspace: Workspace) -> Ticket:
    ticket = Ticket(
        external_id=f"pf-{uuid4().hex[:8]}",
        workspace_id=workspace.id,
        title="A ticket",
        state=TicketState.IN_PROGRESS,
        workflow_stage_key="implement",
        workflow_stage_status=StageStatus.RUNNING,
    )
    db_session.add(ticket)
    db_session.commit()
    db_session.refresh(ticket)
    db_session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=workspace.workflow_template_id,
            current_stage_key="implement",
            stages_json=initial_stages_json(STAGES),
        )
    )
    db_session.commit()
    return ticket


@pytest.fixture(autouse=True)
def every_cli_installed_and_no_env_pin():
    """No test here depends on which CLIs this machine has; the ones that care patch it.

    The suite pins `LOREGARDEN_CLI_ADAPTER` to the stub, which is a force the chain
    never overrides, so it is lifted here; the force test sets it back itself.
    """
    env = {k: v for k, v in os.environ.items() if k != "LOREGARDEN_CLI_ADAPTER"}
    with (
        patch.dict(os.environ, env, clear=True),
        patch.object(provider_fallback, "adapter_available", return_value=True),
        patch.object(provider_unavailability, "adapter_available", return_value=True),
    ):
        yield


def _run(session: Session, ticket: Ticket, adapter: str, *, failure_kind=None) -> AgentRun:
    run = OrchestrationService(session).start_run(ticket, stage_key="implement")
    run.command = COMMANDS[adapter]
    run.status = RunStatus.FAILED
    run.failure_kind = failure_kind
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _advance(session: Session, ticket: Ticket, run: AgentRun, stderr: str) -> None:
    advance_stage_after_run(
        OrchestrationService(session), ticket, run, None, RunStatus.FAILED, stderr
    )
    session.refresh(ticket)


def _full_block_text(session: Session, ticket: Ticket) -> str:
    """The whole block message: the inline field keeps its head, the rest is an artifact."""
    row = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == "error")
        .where(col(Artifact.title).startswith("Stage blocked"))
        .order_by(col(Artifact.created_at).desc())
    ).first()
    return json.loads(row.content_json)["message"] if row else ticket.blocking_issues


def _choice(session: Session, workspace: Workspace, ticket: Ticket, **kw) -> RuntimeChoice:
    return resolve_dispatch_choice(
        session,
        workspace=workspace,
        ticket_adapter=kw.get("ticket_adapter", "default"),
        agent_id=kw.get("agent_id", "backend_implementer"),
        ticket_id=ticket.id,
        stage_key="implement",
    )


# ---- the chain's shape -----------------------------------------------------------


@pytest.mark.parametrize(
    "entries",
    [
        [{"adapter": "codex"}, {"adapter": "codex"}],
        [{"adapter": "default"}],
        [{"adapter": "local"}],
        [{"adapter": a} for a in ("claude", "cursor", "codex", "lmstudio", "opencode", "claude")],
    ],
    ids=["duplicate", "default", "local-stub", "over-cap"],
)
def test_the_chain_refuses_a_repeat_a_non_provider_and_more_than_every_provider(entries):
    with pytest.raises(ValidationError):
        FallbackChain.model_validate({"entries": entries})


# ---- the durable record ----------------------------------------------------------


def test_a_second_mark_replaces_the_first_and_survives_a_new_session(
    db_session: Session, workspace: Workspace
):
    for cause in (ProviderUnavailableCause.USAGE_LIMIT, ProviderUnavailableCause.AUTH_FAILURE):
        mark_unavailable(
            db_session,
            workspace_id=workspace.id,
            adapter="claude",
            cause=cause,
            reset_at=None,
            detail="x",
        )

    with Session(db_session.get_bind()) as fresh:
        live = live_unavailability(fresh, workspace.id)
        rows = fresh.exec(
            select(ProviderUnavailability).where(
                ProviderUnavailability.workspace_id == workspace.id
            )
        ).all()

    assert list(live) == ["claude"]
    assert live["claude"].cause is ProviderUnavailableCause.AUTH_FAILURE
    assert len(rows) == 1


def test_a_mark_whose_reset_passed_no_longer_applies(db_session: Session, workspace: Workspace):
    mark_unavailable(
        db_session,
        workspace_id=workspace.id,
        adapter="claude",
        cause=ProviderUnavailableCause.USAGE_LIMIT,
        reset_at=utcnow().replace(tzinfo=timezone.utc) + timedelta(hours=1),
        detail=WEEKLY,
    )

    assert "claude" in live_unavailability(db_session, workspace.id)
    assert live_unavailability(db_session, workspace.id, now=utcnow() + timedelta(hours=2)) == {}


def test_a_missing_cli_mark_lifts_once_the_cli_resolves(db_session: Session, workspace: Workspace):
    mark_unavailable(
        db_session,
        workspace_id=workspace.id,
        adapter="codex",
        cause=ProviderUnavailableCause.BINARY_MISSING,
        reset_at=None,
        detail=MISSING_CODEX,
    )
    with patch.object(provider_unavailability, "adapter_available", return_value=False):
        assert "codex" in live_unavailability(db_session, workspace.id)

    assert live_unavailability(db_session, workspace.id) == {}


def test_a_person_clears_a_mark_and_a_second_clear_says_there_was_none(
    db_session: Session, workspace: Workspace
):
    mark_unavailable(
        db_session,
        workspace_id=workspace.id,
        adapter="cursor",
        cause=ProviderUnavailableCause.AUTH_FAILURE,
        reset_at=None,
        detail=AUTH,
    )

    assert clear_unavailability(db_session, workspace_id=workspace.id, adapter="cursor", actor="t")
    assert live_unavailability(db_session, workspace.id) == {}
    assert not clear_unavailability(
        db_session, workspace_id=workspace.id, adapter="cursor", actor="t"
    )


# ---- which failures switch (AC2) -------------------------------------------------


@pytest.mark.parametrize(
    ("adapter", "status", "stderr", "failure_kind", "report", "installed", "expected"),
    [
        ("claude", RunStatus.FAILED, WEEKLY, BlockKind.HARNESS, None, True, "usage_limit"),
        (
            "codex",
            RunStatus.FAILED,
            MISSING_CODEX,
            BlockKind.HARNESS,
            None,
            False,
            "binary_missing",
        ),
        ("cursor", RunStatus.FAILED, AUTH, BlockKind.HUMAN_ACTION, None, True, "auth_failure"),
        ("claude", RunStatus.FAILED, WORK_FAILURE, BlockKind.WORK, None, True, None),
        ("claude", RunStatus.FAILED, AUTH, BlockKind.CONFLICT, None, True, None),
        ("claude", RunStatus.CANCELLED, WEEKLY, None, None, True, None),
        ("claude", RunStatus.FAILED, WEEKLY, BlockKind.HARNESS, object(), True, None),
    ],
    ids=["usage-limit", "missing-cli", "auth", "work", "conflict", "cancelled", "reported"],
)
def test_only_a_provider_side_refusal_is_a_reason_to_switch(
    adapter, status, stderr, failure_kind, report, installed, expected
):
    """The transient-budget cause is the fourth, owned by the retry branch; see below."""
    run = AgentRun(run_code="r", agent_id="a", stage_key="implement", failure_kind=failure_kind)
    with patch.object(provider_fallback, "adapter_available", return_value=installed):
        refusal = classify_refusal(
            run, adapter=adapter, status=status, stdout="", stderr=stderr, report=report
        )

    assert (refusal.cause.value if refusal else None) == expected


@pytest.mark.parametrize(
    ("stderr", "kind"),
    [
        (MISSING_CODEX, BlockKind.HARNESS),
        (AUTH, BlockKind.HUMAN_ACTION),
        ("[Errno 2] No such file or directory: 'notes.txt'", BlockKind.WORK),
    ],
    ids=["missing-cli", "auth", "missing-other-file"],
)
def test_a_cli_that_never_started_is_not_recorded_as_a_failure_of_the_work(stderr, kind):
    assert classify_run_failure(stderr) is kind


# ---- the dispatch choice ---------------------------------------------------------


def test_an_unmarked_provider_runs_as_today_whatever_the_chain(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    assert _choice(db_session, workspace, ticket) == RuntimeChoice(adapter="claude")


def test_with_no_chain_a_marked_provider_still_runs_as_today(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    workspace.cli_fallback_chain_json = "[]"
    db_session.add(workspace)
    db_session.commit()
    mark_unavailable(
        db_session,
        workspace_id=workspace.id,
        adapter="claude",
        cause=ProviderUnavailableCause.USAGE_LIMIT,
        reset_at=None,
        detail=WEEKLY,
    )

    assert _choice(db_session, workspace, ticket) == RuntimeChoice(adapter="claude")


def test_a_marked_provider_is_skipped_for_the_first_free_entry_with_its_own_pins(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    mark_unavailable(
        db_session,
        workspace_id=workspace.id,
        adapter="claude",
        cause=ProviderUnavailableCause.USAGE_LIMIT,
        reset_at=None,
        detail=WEEKLY,
    )

    choice = _choice(db_session, workspace, ticket)

    assert choice == RuntimeChoice(
        adapter="codex",
        model="gpt-5.6-terra",
        effort="",
        switched_from="claude",
        cause=ProviderUnavailableCause.USAGE_LIMIT,
    )


def test_an_entry_whose_cli_is_not_installed_is_passed_over(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    mark_unavailable(
        db_session,
        workspace_id=workspace.id,
        adapter="claude",
        cause=ProviderUnavailableCause.AUTH_FAILURE,
        reset_at=None,
        detail=AUTH,
    )
    with patch.object(provider_fallback, "adapter_available", side_effect=lambda a: a != "codex"):
        assert _choice(db_session, workspace, ticket).adapter == "cursor"


def test_an_env_pin_and_a_ticket_pin_are_forces_the_chain_does_not_touch(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    mark_unavailable(
        db_session,
        workspace_id=workspace.id,
        adapter="claude",
        cause=ProviderUnavailableCause.USAGE_LIMIT,
        reset_at=None,
        detail=WEEKLY,
    )
    with patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": "claude"}):
        assert _choice(db_session, workspace, ticket) == RuntimeChoice(adapter="claude")
    mark_unavailable(
        db_session,
        workspace_id=workspace.id,
        adapter="cursor",
        cause=ProviderUnavailableCause.USAGE_LIMIT,
        reset_at=None,
        detail=WEEKLY,
    )
    assert _choice(db_session, workspace, ticket, ticket_adapter="cursor") == RuntimeChoice(
        adapter="cursor"
    )


def test_the_image_reroute_applies_after_the_chain_and_never_onto_the_provider_that_is_out(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    """visual_qa on cursor is moved to claude; with claude out, cursor is no use to it."""
    workspace.cli_adapter = "codex"
    workspace.cli_fallback_chain_json = _chain({"adapter": "cursor"}, {"adapter": "claude"})
    db_session.add(workspace)
    db_session.commit()
    mark_unavailable(
        db_session,
        workspace_id=workspace.id,
        adapter="codex",
        cause=ProviderUnavailableCause.USAGE_LIMIT,
        reset_at=None,
        detail=WEEKLY,
    )

    assert _choice(db_session, workspace, ticket).adapter == "cursor"
    assert _choice(db_session, workspace, ticket, agent_id="visual_qa").adapter == "claude"

    mark_unavailable(
        db_session,
        workspace_id=workspace.id,
        adapter="claude",
        cause=ProviderUnavailableCause.USAGE_LIMIT,
        reset_at=None,
        detail=WEEKLY,
    )
    assert not _choice(db_session, workspace, ticket, agent_id="visual_qa").switched


# ---- the choice is what spawns ---------------------------------------------------


def test_the_chosen_provider_and_its_entry_model_are_what_reach_argv(workspace: Workspace):
    invocation = resolve_cli_invocation(
        agent_id="backend_implementer",
        prompt="p",
        prompt_file=Path("/tmp/prompt.md"),
        skill_name="",
        workspace_root=Path("/tmp"),
        workspace=workspace,
        selected_adapter="cursor",
        fallback_model="gpt-5",
        run_id="r1",
    )

    assert invocation.adapter == "cursor"
    assert Path(invocation.argv[0]).name == "cursor-agent"
    assert invocation.argv[invocation.argv.index("--model") + 1] == "gpt-5"


def test_a_ticket_model_pin_still_outranks_the_entry_model(workspace: Workspace):
    invocation = resolve_cli_invocation(
        agent_id="backend_implementer",
        prompt="p",
        prompt_file=Path("/tmp/prompt.md"),
        skill_name="",
        workspace_root=Path("/tmp"),
        workspace=workspace,
        selected_adapter="cursor",
        fallback_model="gpt-5",
        ticket_cursor_model="sonnet-4",
        run_id="r1",
    )

    assert invocation.argv[invocation.argv.index("--model") + 1] == "sonnet-4"


def test_the_host_lease_is_sized_for_the_provider_the_stage_moved_to(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    run = _run(db_session, ticket, "claude")
    mark_unavailable(
        db_session,
        workspace_id=workspace.id,
        adapter="claude",
        cause=ProviderUnavailableCause.USAGE_LIMIT,
        reset_at=None,
        detail=WEEKLY,
    )

    assert runtime_for_run(db_session, run).value == "codex"


# ---- the completion path ---------------------------------------------------------


def test_a_usage_limited_run_re_arms_the_stage_onto_the_next_provider(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    run = _run(db_session, ticket, "claude", failure_kind=BlockKind.HARNESS)

    _advance(db_session, ticket, run, WEEKLY)

    assert ticket.workflow_stage_status is StageStatus.PENDING
    assert ticket.blocking_issues == ""
    assert live_unavailability(db_session, workspace.id)["claude"].reset_at is not None
    assert switch_armed_for_run(db_session, ticket.id, "implement", run.id)
    assert stage_rearmed_for_latest_run(db_session, ticket, "implement")
    assert pending_usage_limit_waits(db_session) == []

    choice = _choice(db_session, workspace, ticket)
    assert (choice.adapter, choice.switched_from) == ("codex", "claude")
    switched = OrchestrationService(db_session).start_run(ticket, stage_key="implement")
    with patch.object(provider_fallback, "emit_provider_switched") as emitted:
        stamp_provider_switch(db_session, switched, choice)
    db_session.refresh(switched)
    assert (switched.fallback_from_adapter, switched.fallback_to_adapter) == ("claude", "codex")
    assert switched.fallback_cause is ProviderUnavailableCause.USAGE_LIMIT
    emitted.assert_called_once()
    db_session.refresh(run)
    assert run.fallback_from_adapter == ""
    # The Timeline badge reads the switch off the ledger; the run that died reads plain.
    attempts = {
        a["run_id"]: a for v in ledger_payload([run, switched])["visits"] for a in v["attempts"]
    }
    assert (
        attempts[switched.id]["switched_from"],
        attempts[switched.id]["ran_on"],
        attempts[switched.id]["switch_cause"],
    ) == ("claude", "codex", "usage_limit")
    assert attempts[run.id]["switched_from"] == ""


def test_with_every_provider_out_the_stage_parks_until_the_earliest_reset(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    soon = utcnow().replace(tzinfo=timezone.utc) + timedelta(hours=1)
    for adapter in ("claude", "cursor"):
        mark_unavailable(
            db_session,
            workspace_id=workspace.id,
            adapter=adapter,
            cause=ProviderUnavailableCause.USAGE_LIMIT,
            reset_at=soon if adapter == "cursor" else None,
            detail=WEEKLY,
        )
    run = _run(db_session, ticket, "codex", failure_kind=BlockKind.HARNESS)

    _advance(db_session, ticket, run, WEEKLY)

    assert ticket.workflow_stage_status is StageStatus.BLOCKED
    waits = pending_usage_limit_waits(db_session)
    assert len(waits) == 1
    reset = read_wait(waits[0]).reset_at
    assert abs(reset.replace(tzinfo=timezone.utc) - soon) < timedelta(seconds=1)
    assert "Every provider is unavailable — waiting until" in ticket.blocking_issues
    full = _full_block_text(db_session, ticket)
    for label in ("Claude Code", "Codex CLI", "Cursor Agent"):
        assert label in full
    assert tried_providers(db_session, ticket.id, "implement") == {}


def test_with_every_provider_out_and_no_reset_the_block_names_each_and_why(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    for adapter in ("codex", "cursor"):
        mark_unavailable(
            db_session,
            workspace_id=workspace.id,
            adapter=adapter,
            cause=ProviderUnavailableCause.AUTH_FAILURE,
            reset_at=None,
            detail=AUTH,
        )
    run = _run(db_session, ticket, "claude", failure_kind=BlockKind.HUMAN_ACTION)

    _advance(db_session, ticket, run, "CLAUDE_CODE_OAUTH_TOKEN is not set; not logged in to claude")

    assert ticket.workflow_stage_status is StageStatus.BLOCKED
    assert pending_usage_limit_waits(db_session) == []
    assert "Claude Code not signed in, Codex CLI not signed in" in ticket.blocking_issues
    assert "until someone clears it" in _full_block_text(db_session, ticket)


def test_a_failure_of_the_work_moves_nothing_and_marks_nothing(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    run = _run(db_session, ticket, "claude", failure_kind=BlockKind.WORK)

    _advance(db_session, ticket, run, WORK_FAILURE)

    assert live_unavailability(db_session, workspace.id) == {}
    assert tried_providers(db_session, ticket.id, "implement") == {}
    assert not stage_rearmed_for_latest_run(db_session, ticket, "implement")


def test_a_ticket_pinned_to_its_provider_parks_on_the_limit_as_before(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    ticket.orchestration_runtime_json = json.dumps({"cli_adapter": "claude"})
    db_session.add(ticket)
    db_session.commit()
    run = _run(db_session, ticket, "claude", failure_kind=BlockKind.HARNESS)

    _advance(db_session, ticket, run, WEEKLY)

    assert ticket.workflow_stage_status is StageStatus.BLOCKED
    assert len(pending_usage_limit_waits(db_session)) == 1
    # A quota is the account's, pinned or not: marked, so the next dispatch onto
    # it is held until the reset rather than spawned (lg-protocol-executors-3263).
    assert set(live_unavailability(db_session, workspace.id)) == {"claude"}


def test_spent_transient_retries_move_the_stage_without_marking_the_workspace(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    """One stage's spent retries say nothing about the provider for every other ticket."""
    run = _run(db_session, ticket, "claude", failure_kind=BlockKind.HARNESS)
    orch = OrchestrationService(db_session)
    instance, stages = orch._resolve_stages(ticket)

    settled = run_provider_recovery.settled_by_provider_fallback(
        orch,
        ticket,
        run,
        instance,
        stages,
        status=RunStatus.FAILED,
        stdout="",
        stderr="interrupted before completion",
        refusal=Refusal(ProviderUnavailableCause.TRANSIENT_BUDGET_EXHAUSTED, None, "x"),
    )

    assert settled
    assert live_unavailability(db_session, workspace.id) == {}
    assert tried_providers(db_session, ticket.id, "implement") == {
        "claude": ProviderUnavailableCause.TRANSIENT_BUDGET_EXHAUSTED
    }
    assert _choice(db_session, workspace, ticket).adapter == "codex"


def _harness_blocked(session: Session, ticket: Ticket, adapter: str) -> AgentRun:
    """A run that started, ran, and reported `blocked` with kind `harness`, as
    blob-sprite-studio-194's generate did when Codex's sandbox refused it."""
    run = _run(session, ticket, adapter)
    run.status = RunStatus.SUCCEEDED
    session.add(run)
    session.commit()
    report = parse_stage_report(
        "<<<LOREGARDEN_STAGE_REPORT>>>\n"
        + json.dumps(
            {
                "status": "blocked",
                "confidence": 0.98,
                "reroute_to_stage": None,
                "reroute_context": "nested codex exec: Operation not permitted (os error 1)",
                "unmet_criteria": [],
                "blocked_kind": "harness",
            }
        )
        + "\n<<<END_STAGE_REPORT>>>"
    )
    advance_stage_after_run(
        OrchestrationService(session), ticket, run, report, RunStatus.SUCCEEDED, ""
    )
    session.refresh(ticket)
    return run


def test_a_harness_block_moves_the_stage_to_the_next_provider_without_marking_it(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    """The provider's environment stopped one stage: the next provider runs it,
    and every other stage in the workspace keeps the provider it had."""
    _harness_blocked(db_session, ticket, "claude")

    assert ticket.workflow_stage_status is StageStatus.PENDING
    assert ticket.blocking_issues == ""
    assert live_unavailability(db_session, workspace.id) == {}
    assert tried_providers(db_session, ticket.id, "implement") == {
        "claude": ProviderUnavailableCause.HARNESS_BLOCKED
    }
    assert _choice(db_session, workspace, ticket).adapter == "codex"


def test_a_harness_block_on_the_last_provider_blocks_with_the_agents_own_words(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    for adapter in ("claude", "codex"):
        _harness_blocked(db_session, ticket, adapter)
        assert ticket.workflow_stage_status is StageStatus.PENDING, adapter

    _harness_blocked(db_session, ticket, "cursor")

    assert ticket.workflow_stage_status is StageStatus.BLOCKED
    assert "Operation not permitted" in _full_block_text(db_session, ticket)
    assert live_unavailability(db_session, workspace.id) == {}


def test_a_harness_block_with_no_chain_blocks_as_before(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    workspace.cli_fallback_chain_json = ""
    db_session.add(workspace)
    db_session.commit()

    _harness_blocked(db_session, ticket, "claude")

    assert ticket.workflow_stage_status is StageStatus.BLOCKED
    assert "Operation not permitted" in _full_block_text(db_session, ticket)


_TRUST = " ⚠ Workspace Trust Required    Cursor Agent can execute code and access files"


def test_a_broken_cli_moves_the_stage_and_keeps_the_provider_out_for_a_cooldown(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    """Retrying a CLI that refuses to start does nothing; the next provider is ready now.
    The mark expires on its own, since a bad release or an outage clears without anyone."""
    run = _run(db_session, ticket, "claude", failure_kind=BlockKind.HARNESS)
    before = utcnow().replace(tzinfo=timezone.utc)

    _advance(db_session, ticket, run, _TRUST)

    assert ticket.workflow_stage_status is StageStatus.PENDING
    mark = live_unavailability(db_session, workspace.id)["claude"]
    assert mark.cause is ProviderUnavailableCause.PROVIDER_ERROR
    reset = mark.reset_at.replace(tzinfo=timezone.utc)
    assert (
        before + PROVIDER_ERROR_COOLDOWN
        <= reset
        <= utcnow().replace(tzinfo=timezone.utc) + PROVIDER_ERROR_COOLDOWN
    )
    assert _choice(db_session, workspace, ticket).adapter == "codex"


def test_a_broken_cli_with_no_chain_settles_as_before(
    db_session: Session, workspace: Workspace, ticket: Ticket
):
    workspace.cli_fallback_chain_json = ""
    db_session.add(workspace)
    db_session.commit()
    run = _run(db_session, ticket, "claude", failure_kind=BlockKind.HARNESS)

    _advance(db_session, ticket, run, _TRUST)

    assert live_unavailability(db_session, workspace.id) == {}
    assert tried_providers(db_session, ticket.id, "implement") == {}


# ---- the API ---------------------------------------------------------------------


def test_the_settings_api_saves_reads_and_clears(client, db_session: Session, workspace: Workspace):
    url = f"/api/workspaces/{workspace.slug}/fallback-chain"

    saved = client.put(url, json={"entries": [{"adapter": "cursor", "model": " gpt-5 "}]})
    assert saved.status_code == 200, saved.text
    assert [(e["adapter"], e["model"]) for e in saved.json()["entries"]] == [("cursor", "gpt-5")]

    assert client.put(url, json={"entries": [{"adapter": "codex"}] * 2}).status_code == 422
    bad_effort = client.put(url, json={"entries": [{"adapter": "cursor", "effort": "ludicrous"}]})
    assert bad_effort.status_code == 400
    assert "entries[0].effort" in bad_effort.json()["detail"]

    mark_unavailable(
        db_session,
        workspace_id=workspace.id,
        adapter="cursor",
        cause=ProviderUnavailableCause.AUTH_FAILURE,
        reset_at=None,
        detail=AUTH,
    )
    assert [u["adapter"] for u in client.get(url).json()["unavailable"]] == ["cursor"]
    cleared = client.delete(f"/api/workspaces/{workspace.slug}/provider-unavailability/cursor")
    assert cleared.status_code == 200
    assert cleared.json()["unavailable"] == []
    again = client.delete(f"/api/workspaces/{workspace.slug}/provider-unavailability/cursor")
    assert again.status_code == 404
