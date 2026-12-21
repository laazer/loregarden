"""A provider's quota or plan refusal marks it, moves the stage, and stops re-dispatching into it.

lg-protocol-executors-3263. The live database had 63 quota refusals in the 14 days
to 2026-12-11 and no `provider_unavailability` row. The fixtures are the runs'
own stderr (one figure in the Cursor sample is replaced; nothing else in them
names the account).
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone
from datetime import time as clock_time
from unittest.mock import patch
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    OrchestrationRun,
    OrchestrationRunStatus,
    ParallelAgentSpec,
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
from loregarden.services import invariant_registry, provider_fallback, provider_unavailability
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.parallel_stage import member_result_from_run, reconcile_parallel_stage
from loregarden.services.provider_errors import model_unavailable
from loregarden.services.provider_fallback import resolve_dispatch_choice, tried_providers
from loregarden.services.provider_refusal_invariant import (
    PROVIDER_REFUSALS_ARE_MARKED,
    mark_unmarked_provider_refusals,
    unmarked_provider_refusals,
)
from loregarden.services.provider_unavailability import live_unavailability, mark_unavailable
from loregarden.services.runs.provider_dispatch_hold import held_for_unavailable_provider
from loregarden.services.runs.run_completion import advance_stage_after_run
from loregarden.services.runs.run_failure import classify_run_failure
from loregarden.services.usage_limit_wait import pending_usage_limit_waits, read_wait
from loregarden.services.usage_limits import detect_usage_limit, run_usage_limit
from loregarden.services.workflow_state import initial_stages_json
from sqlmodel import Session

#: Codex, blob-mesh-surface review lanes, 2026-12-05 (49 runs): the harness's
#: stderr, which quotes the CLI's last stdout line.
CODEX_QUOTA = (
    "Agent run failed with no error output. Last line of its output: "
    '{"type":"turn.failed","error":{"message":"You\'ve hit your usage limit. Upgrade to Pro '
    "(https://chatgpt.com/explore/pro), visit https://chatgpt.com/codex/settings/usage to "
    'purchase more credits or try again at 5:10 PM."}}'
)
#: Cursor `Auto`, 2026-12-03 (14 runs). The saving figure is replaced.
CURSOR_QUOTA = (
    "ActionRequiredError: You've hit your usage limit You've saved $100 on API model usage "
    "this month with Pro. Switch to a different model or set a Spend Limit to continue with "
    "Auto. Your usage limits will reset when your monthly cycle ends on 12/20/2026.\n"
)
#: Codex on a ChatGPT account asked for `gpt-5.5`, 2026-12-03 (9 runs, read as WORK).
CODEX_MODEL = (
    "Agent run failed with no error output. Last line of its output: "
    '{"type":"turn.failed","error":{"message":"{\\"type\\":\\"error\\",\\"status\\":400,'
    '\\"error\\":{\\"type\\":\\"invalid_request_error\\",\\"message\\":\\"The \'gpt-5.5\' '
    'model is not supported when using Codex with a ChatGPT account.\\",\\"code\\":'
    '\\"model_not_found\\",\\"subreason\\":\\"model_not_in_accessible_catalog\\"}}"}}'
)
COMMANDS = {
    "claude": "claude -p --output-format stream-json",
    "codex": "codex exec --json --model gpt-5.6-terra",
    "cursor": "cursor-agent agent -p",
}
REVIEW = "review"
STAGES = [
    WorkflowStageDef(key="implement", name="Implement", order=1, agent_id="backend_implementer"),
    WorkflowStageDef(
        key=REVIEW,
        name="Review",
        order=2,
        stage_type="parallel",
        agent_id="architecture_reviewer",
        parallel_agents=[
            ParallelAgentSpec(agent_id="architecture_reviewer"),
            ParallelAgentSpec(agent_id="static_qa"),
        ],
    ),
    WorkflowStageDef(key="done", name="Done", order=3, terminal=True),
]


@pytest.fixture(autouse=True)
def every_cli_installed_and_no_env_pin():
    """The suite pins `LOREGARDEN_CLI_ADAPTER` to the stub, a force; lifted here."""
    env = {k: v for k, v in os.environ.items() if k != "LOREGARDEN_CLI_ADAPTER"}
    with (
        patch.dict(os.environ, env, clear=True),
        patch.object(provider_fallback, "adapter_available", return_value=True),
        patch.object(provider_unavailability, "adapter_available", return_value=True),
    ):
        yield


@pytest.fixture(name="new_york")
def new_york_fixture():
    """Codex printed its reset in this machine's zone; pin one so the instant is known."""
    before = os.environ.get("TZ")
    os.environ["TZ"] = "America/New_York"
    time.tzset()
    yield
    if before is None:
        os.environ.pop("TZ", None)
    else:
        os.environ["TZ"] = before
    time.tzset()


def _cursor_quota_still_running() -> tuple[str, datetime]:
    """Cursor's refusal with its cycle end still ahead, and the reset it names.

    For tests that go through the real clock: the recorded 12/20/2026 passed, and
    from 2026-12-21 12:00 UTC the mark they expect to be live had expired.
    """
    ends = (utcnow() + timedelta(days=17)).date()
    text = CURSOR_QUOTA.replace("12/20/2026", f"{ends:%m/%d/%Y}")
    assert text != CURSOR_QUOTA
    return text, datetime.combine(ends + timedelta(days=1), clock_time(12))


def _workspace(session: Session, tmp_path, *, chain: list[str]) -> Workspace:
    template = WorkflowTemplate(
        slug=f"ar-{uuid4()}",
        name="Ar",
        stages_json=json.dumps([stage.model_dump(mode="json") for stage in STAGES]),
        transitions_json=json.dumps(
            [
                {"from": "implement", "to": REVIEW, "when": "pass"},
                {"from": REVIEW, "to": "done", "when": "pass"},
            ]
        ),
    )
    session.add(template)
    session.commit()
    workspace = Workspace(
        slug=f"ar-{uuid4().hex[:8]}",
        name="Ar",
        repo_path=str(tmp_path),
        workflow_template_id=template.id,
        cli_adapter="codex",
        cli_fallback_chain_json=json.dumps(
            [{"adapter": a, "model": "", "effort": ""} for a in chain]
        ),
    )
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


def _ticket(session: Session, workspace: Workspace, stage_key: str) -> Ticket:
    ticket = Ticket(
        external_id=f"ar-{uuid4().hex[:8]}",
        workspace_id=workspace.id,
        title="A ticket",
        state=TicketState.IN_PROGRESS,
        workflow_stage_key=stage_key,
        workflow_stage_status=StageStatus.RUNNING,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    session.add(
        WorkflowInstance(
            ticket_id=ticket.id,
            template_id=workspace.workflow_template_id,
            current_stage_key=stage_key,
            stages_json=initial_stages_json(STAGES),
        )
    )
    session.commit()
    return ticket


@pytest.fixture(name="lone")
def lone_fixture(db_session: Session, tmp_path) -> Workspace:
    """A workspace with no fallback chain, like loregarden, tinkercg and lore-eden."""
    return _workspace(db_session, tmp_path, chain=[])


@pytest.fixture(name="chained")
def chained_fixture(db_session: Session, tmp_path) -> Workspace:
    """blobert's shape: Codex first, then Claude."""
    return _workspace(db_session, tmp_path, chain=["codex", "claude"])


def _failed_run(
    session: Session,
    ticket: Ticket,
    adapter: str,
    stderr: str,
    *,
    stage_key: str = "implement",
    agent_id: str = "",
) -> AgentRun:
    run = OrchestrationService(session).start_run(
        ticket, stage_key=stage_key, agent_id=agent_id or None
    )
    run.command = COMMANDS[adapter]
    run.status = RunStatus.FAILED
    run.failure_kind = classify_run_failure(stderr)
    run.stderr = stderr
    run.finished_at = utcnow()
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _single_stage(session: Session, ticket: Ticket, adapter: str, stderr: str) -> AgentRun:
    run = _failed_run(session, ticket, adapter, stderr)
    advance_stage_after_run(
        OrchestrationService(session), ticket, run, None, RunStatus.FAILED, stderr
    )
    session.refresh(ticket)
    return run


def _parallel(session: Session, ticket: Ticket, adapter: str, stderr: str) -> AgentRun:
    runs = [
        _failed_run(session, ticket, adapter, stderr, stage_key=REVIEW, agent_id=agent)
        for agent in ("architecture_reviewer", "static_qa")
    ]
    orch_run = OrchestrationRun(
        run_code=f"orch_{uuid4().hex[:6]}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=OrchestrationRunStatus.RUNNING,
    )
    session.add(orch_run)
    session.commit()
    session.refresh(orch_run)
    reconcile_parallel_stage(
        session, ticket, orch_run, REVIEW, [member_result_from_run(run) for run in runs]
    )
    session.refresh(ticket)
    return runs[0]


def _writer_ticket(session: Session, workspace: Workspace, writer) -> Ticket:
    return _ticket(session, workspace, REVIEW if writer is _parallel else "implement")


# ---- reading the refusal ------------------------------------------------------------


def test_codexs_clock_time_reset_is_the_next_time_this_machines_clock_reads_it(new_york):
    """16:17 New York on 2026-12-03 named "5:10 PM": 53 minutes later, that day."""
    ended = datetime(2026, 12, 3, 21, 17, tzinfo=timezone.utc)

    limit = run_usage_limit(RunStatus.FAILED, "", CODEX_QUOTA, now=ended)

    assert limit is not None and limit.provider == "codex"
    assert limit.reset_at == datetime(2026, 12, 3, 22, 10, tzinfo=timezone.utc)
    assert limit.reset_text == "5:10 PM."


def test_a_clock_time_already_past_today_is_tomorrows(new_york):
    ended = datetime(2026, 12, 3, 23, 0, tzinfo=timezone.utc)  # 18:00 New York

    limit = run_usage_limit(RunStatus.FAILED, "", CODEX_QUOTA, now=ended)

    assert limit is not None
    assert limit.reset_at == datetime(2026, 12, 4, 22, 10, tzinfo=timezone.utc)


def test_a_bare_hour_with_no_meridiem_resolves_to_no_instant(new_york):
    limit = detect_usage_limit("You've hit your session limit · resets 3")

    assert limit is not None and limit.reset_at is None


def test_cursors_monthly_refusal_resolves_after_its_cycle_has_ended_everywhere():
    limit = run_usage_limit(
        RunStatus.FAILED, "", CURSOR_QUOTA, now=datetime(2026, 12, 3, tzinfo=timezone.utc)
    )

    assert limit is not None
    assert limit.reset_at == datetime(2026, 12, 21, 12, tzinfo=timezone.utc)


def test_a_model_the_plan_lacks_is_the_providers_refusal_and_not_the_work():
    assert model_unavailable("", CODEX_MODEL) == (
        "the account's plan does not include 'gpt-5.5' (model_not_found)"
    )
    assert classify_run_failure(CODEX_MODEL) is BlockKind.HUMAN_ACTION


def test_an_agent_writing_about_model_not_found_is_not_a_refusal():
    """Three live runs carry the phrase in the agent's own transcript, not the CLI's."""
    transcript = "I grepped for model_not_found in provider_errors.py\n" + "x\n" * 3 + "done"

    assert model_unavailable(transcript, "ERROR codex_core::tools::router: exec failed") == ""


# ---- every writer marks the provider ------------------------------------------------


@pytest.mark.parametrize("writer", [_single_stage, _parallel], ids=["single", "lane"])
@pytest.mark.parametrize("chain", [[], ["codex", "claude"]], ids=["no-chain", "chain"])
def test_every_writer_of_an_account_refusal_marks_the_provider(
    db_session: Session, tmp_path, writer, chain
):
    """A quota refusal on a stage run or on review lanes, with or without a chain,
    leaves Codex marked until the reset it named; the invariant then finds nothing."""
    workspace = _workspace(db_session, tmp_path, chain=chain)
    ticket = _writer_ticket(db_session, workspace, writer)

    quota, reset_at = _cursor_quota_still_running()

    writer(db_session, ticket, "cursor", quota)

    mark = live_unavailability(db_session, workspace.id)["cursor"]
    assert mark.cause is ProviderUnavailableCause.USAGE_LIMIT
    assert mark.reset_at == reset_at
    assert unmarked_provider_refusals(db_session) == []


@pytest.mark.parametrize("writer", [_single_stage, _parallel], ids=["single", "lane"])
def test_a_refusal_with_a_chain_moves_the_stage_to_the_next_provider(
    db_session: Session, chained: Workspace, writer
):
    ticket = _writer_ticket(db_session, chained, writer)
    stage = ticket.workflow_stage_key

    writer(db_session, ticket, "codex", CODEX_QUOTA)

    assert ticket.workflow_stage_status is StageStatus.PENDING
    assert ticket.blocking_issues == ""
    assert pending_usage_limit_waits(db_session) == []
    assert tried_providers(db_session, ticket.id, stage) == {
        "codex": ProviderUnavailableCause.USAGE_LIMIT
    }
    choice = resolve_dispatch_choice(
        db_session,
        workspace=chained,
        ticket_adapter="default",
        agent_id="static_qa",
        ticket_id=ticket.id,
        stage_key=stage,
    )
    assert (choice.adapter, choice.switched_from) == ("claude", "codex")


@pytest.mark.parametrize("writer", [_single_stage, _parallel], ids=["single", "lane"])
def test_a_refusal_with_no_chain_parks_the_stage_until_the_reset(
    db_session: Session, lone: Workspace, writer
):
    ticket = _writer_ticket(db_session, lone, writer)

    quota, reset_at = _cursor_quota_still_running()

    writer(db_session, ticket, "cursor", quota)

    assert ticket.workflow_stage_status is StageStatus.BLOCKED
    [marker] = pending_usage_limit_waits(db_session)
    wait = read_wait(marker)
    assert wait is not None
    assert wait.reset_at.replace(tzinfo=None) == reset_at


@pytest.mark.parametrize("writer", [_single_stage, _parallel], ids=["single", "lane"])
def test_a_model_the_plan_lacks_moves_the_stage_when_the_chain_has_another(
    db_session: Session, chained: Workspace, writer
):
    ticket = _writer_ticket(db_session, chained, writer)

    writer(db_session, ticket, "codex", CODEX_MODEL)

    mark = live_unavailability(db_session, chained.id)["codex"]
    assert mark.cause is ProviderUnavailableCause.MODEL_UNAVAILABLE
    assert mark.reset_at is None
    assert ticket.workflow_stage_status is StageStatus.PENDING


@pytest.mark.parametrize("writer", [_single_stage, _parallel], ids=["single", "lane"])
def test_a_model_the_plan_lacks_with_no_chain_blocks_once_for_a_person(
    db_session: Session, lone: Workspace, writer
):
    ticket = _writer_ticket(db_session, lone, writer)

    writer(db_session, ticket, "codex", CODEX_MODEL)

    assert ticket.state is TicketState.BLOCKED
    assert ticket.workflow_stage_status is StageStatus.BLOCKED
    assert ticket.block_kind is BlockKind.HUMAN_ACTION
    assert "'gpt-5.5'" in ticket.blocking_issues
    assert pending_usage_limit_waits(db_session) == []


# ---- a later dispatch is held, not spawned ------------------------------------------


def _dispatch(session: Session, workspace: Workspace) -> tuple[Ticket, AgentRun, AgentRun | None]:
    ticket = _ticket(session, workspace, "implement")
    run = OrchestrationService(session).start_run(ticket, stage_key="implement")
    held = held_for_unavailable_provider(
        session, OrchestrationService(session), run, ticket, workspace
    )
    session.refresh(ticket)
    return ticket, run, held


def test_a_dispatch_onto_a_provider_out_until_a_known_time_is_not_started(
    db_session: Session, lone: Workspace
):
    reset = utcnow() + timedelta(hours=3)
    mark_unavailable(
        db_session,
        workspace_id=lone.id,
        adapter="codex",
        cause=ProviderUnavailableCause.USAGE_LIMIT,
        reset_at=reset,
        detail=CODEX_QUOTA,
    )

    ticket, run, held = _dispatch(db_session, lone)

    assert held is not None and held.status is RunStatus.CANCELLED
    assert held.agent_pid is None
    assert ticket.state is TicketState.BLOCKED
    assert ticket.workflow_stage_status is StageStatus.BLOCKED
    assert "Codex CLI is out of quota until" in ticket.blocking_issues
    [marker] = pending_usage_limit_waits(db_session)
    wait = read_wait(marker)
    assert wait is not None and wait.run_id == run.id
    assert abs(wait.reset_at.replace(tzinfo=timezone.utc) - reset) < timedelta(seconds=1)


def test_a_dispatch_with_no_mark_or_a_mark_with_no_reset_runs(db_session: Session, lone: Workspace):
    _, _, held = _dispatch(db_session, lone)
    assert held is None

    mark_unavailable(
        db_session,
        workspace_id=lone.id,
        adapter="codex",
        cause=ProviderUnavailableCause.MODEL_UNAVAILABLE,
        reset_at=None,
        detail="the account's plan does not include 'gpt-5.5' (model_not_found)",
    )
    _, _, held = _dispatch(db_session, lone)
    assert held is None


def test_a_dispatch_the_chain_routes_around_the_mark_runs(db_session: Session, chained: Workspace):
    mark_unavailable(
        db_session,
        workspace_id=chained.id,
        adapter="codex",
        cause=ProviderUnavailableCause.USAGE_LIMIT,
        reset_at=utcnow() + timedelta(hours=3),
        detail=CODEX_QUOTA,
    )

    _, _, held = _dispatch(db_session, chained)

    assert held is None


# ---- the invariant -----------------------------------------------------------------


def _unrecorded(session: Session, workspace: Workspace, stderr: str, *, ended=None) -> AgentRun:
    ticket = _ticket(session, workspace, "implement")
    run = _failed_run(session, ticket, "cursor", stderr)
    run.finished_at = ended or datetime(2026, 12, 3, 0, 41)
    run.created_at = run.finished_at
    session.add(run)
    session.commit()
    return run


def test_the_invariant_marks_a_refusal_nothing_recorded_until_its_reset(
    db_session: Session, lone: Workspace
):
    run = _unrecorded(db_session, lone, CURSOR_QUOTA)
    now = datetime(2026, 12, 11, tzinfo=timezone.utc)

    with patch("loregarden.services.provider_refusal_invariant.utcnow", return_value=now):
        violations = unmarked_provider_refusals(db_session)
        assert [v.subject_id for v in violations] == [run.id]
        assert mark_unmarked_provider_refusals(db_session, violations) == 1
        assert unmarked_provider_refusals(db_session) == []

    mark = live_unavailability(db_session, lone.id, now=now)["cursor"]
    assert mark.reset_at == datetime(2026, 12, 21, 12)
    assert mark.recorded_run_id == run.id


def test_the_invariant_leaves_a_refusal_whose_reset_passed_or_that_a_success_followed(
    db_session: Session, lone: Workspace
):
    _unrecorded(db_session, lone, CURSOR_QUOTA)
    later = datetime(2026, 12, 22, tzinfo=timezone.utc)
    with patch("loregarden.services.provider_refusal_invariant.utcnow", return_value=later):
        assert unmarked_provider_refusals(db_session) == []

    ticket = _ticket(db_session, lone, "implement")
    ok = OrchestrationService(db_session).start_run(ticket, stage_key="implement")
    ok.command = COMMANDS["cursor"]
    ok.status = RunStatus.SUCCEEDED
    ok.created_at = ok.finished_at = datetime(2026, 12, 5)
    db_session.add(ok)
    db_session.commit()
    now = datetime(2026, 12, 11, tzinfo=timezone.utc)
    with patch("loregarden.services.provider_refusal_invariant.utcnow", return_value=now):
        assert unmarked_provider_refusals(db_session) == []


def test_the_invariant_is_registered():
    assert PROVIDER_REFUSALS_ARE_MARKED in invariant_registry.INVARIANTS
