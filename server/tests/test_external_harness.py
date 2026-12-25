"""Running a ticket from a harness outside this control plane.

The operator copies a prompt into their own Claude Code / Codex session; that
session drives the ticket over MCP. Three things have to hold for the results to
be worth anything: the run is attributed to the harness, it is timed, and it
never touches the lane queue — it spawns nothing on this machine.
"""

import json
from datetime import datetime, timezone
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from loregarden.core.workflow_terminal import find_terminal_stage
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import (
    AgentRun,
    ExternalHarness,
    OrchestrationRun,
    OrchestrationRunStatus,
    QueuedRun,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    WorkItemType,
)
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.services.acceptance_criteria import serialize_criteria
from loregarden.services.external_harness import (
    _FINISHED_MESSAGE,
    EXTERNAL_HARNESS_COMMAND_PREFIX,
    begin_external_stage,
    build_external_harness_prompt,
    finish_external_stage,
    start_external_orchestration,
)
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.oversized_ticket_split import (
    SPLIT_AT_ACCEPTANCE_CRITERIA,
    TICKET_SPLIT_CLI_PROFILE,
    split_child_type,
)
from loregarden.services.runs.run_interruption import (
    INTERRUPTED_RUN_MESSAGE,
    SUPERSEDED_RUN_MESSAGE,
)
from loregarden.services.runs.run_service import (
    fail_interrupted_orchestration_runs,
    fail_interrupted_runs,
)
from loregarden.services.workflow_service import resolve_ticket_stages
from loregarden.services.workflow_state import set_stage_status
from loregarden.testing.factories import findings_fragment
from sqlalchemy import update
from sqlmodel import Session, select

TICKET_SLUG = "03-wire-cli-agent-runner"

PASSING_REPORT = """
Did the work.

<<<LOREGARDEN_STAGE_REPORT>>>
{"status": "pass", "confidence": 0.9}
<<<END_STAGE_REPORT>>>
"""


def _ticket(session: Session) -> Ticket:
    return session.exec(select(Ticket).where(Ticket.legacy_external_id == TICKET_SLUG)).first()


def test_prompt_names_the_harness_and_the_calls_that_record_progress(db_session: Session):
    view = build_external_harness_prompt(
        db_session, _ticket(db_session), harness=ExternalHarness.CODEX
    )

    assert view.harness == ExternalHarness.CODEX
    prompt = view.prompt
    # The identity that makes the run comparable, and the tools that record it.
    assert 'external_harness="codex"' in prompt
    assert "loregarden_start_orchestration" in prompt
    assert "loregarden_begin_external_stage" in prompt
    assert "loregarden_finish_external_stage" in prompt
    assert "loregarden_complete_orchestration" in prompt
    assert view.ticket_id in prompt
    assert view.external_id in prompt


def test_copying_a_prompt_starts_nothing(client: TestClient, db_session: Session):
    ticket = _ticket(db_session)
    before = len(db_session.exec(select(OrchestrationRun)).all())

    response = client.post(
        f"/api/tickets/{ticket.id}/external_harness_prompt",
        json={"harness": "claude_code"},
    )

    assert response.status_code == 200
    assert response.json()["harness"] == "claude_code"
    # A prompt copied and never pasted must not leave a run open, or its start
    # time would be when the operator clicked a menu item.
    assert len(db_session.exec(select(OrchestrationRun)).all()) == before


def test_external_orchestration_never_reserves_a_lane(db_session: Session):
    ticket = _ticket(db_session)

    def _fail(*args, **kwargs):
        raise AssertionError("an external-harness run must not go through admission")

    with patch("loregarden.services.operations.run_callbacks.start_orchestration_admitted", _fail):
        payload = json.loads(
            execute_tool(
                db_session,
                "loregarden_start_orchestration",
                {"ticket_id": ticket.id, "external_harness": "claude_code"},
            )
        )

    assert payload["external_harness"] == "claude_code"
    assert payload["status"] == OrchestrationRunStatus.RUNNING.value
    assert payload["started_at"]
    assert db_session.exec(select(QueuedRun).where(QueuedRun.ticket_id == ticket.id)).all() == []


def test_the_stage_pair_is_reachable_over_mcp(db_session: Session):
    """The harness only ever reaches these through the MCP transport."""
    ticket = _ticket(db_session)
    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CODEX)

    stage = json.loads(
        execute_tool(db_session, "loregarden_begin_external_stage", {"run_id": orch_run.id})
    )
    assert len(stage["runs"]) == 1
    assert stage["runs"][0]["agent_run_id"]
    assert stage["runs"][0]["prompt"]

    result = json.loads(
        execute_tool(
            db_session,
            "loregarden_finish_external_stage",
            {"agent_run_id": stage["runs"][0]["agent_run_id"], "transcript": PASSING_REPORT},
        )
    )
    assert result["status"] == RunStatus.SUCCEEDED.value
    assert result["finished_at"]


def test_stage_round_trip_is_attributed_and_timed(db_session: Session):
    ticket = _ticket(db_session)
    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CLAUDE_CODE)

    stage = begin_external_stage(db_session, orch_run)
    assert len(stage.runs) == 1
    assert stage.runs[0].agent_run_id
    assert stage.runs[0].prompt
    assert stage.stage_key

    run = db_session.get(AgentRun, stage.runs[0].agent_run_id)
    assert run.external_harness == ExternalHarness.CLAUDE_CODE
    assert run.command.startswith(EXTERNAL_HARNESS_COMMAND_PREFIX)
    assert run.orchestration_run_id == orch_run.id

    result = finish_external_stage(db_session, run, transcript=PASSING_REPORT)

    assert result.status == RunStatus.SUCCEEDED
    assert result.duration_seconds >= 0
    assert result.finished_at is not None
    # The stage report routed the workflow, exactly as it would for a supervised run.
    assert result.workflow_stage_status == StageStatus.DONE
    assert not result.blocking_issues


def test_a_stage_report_that_rejects_reroutes_the_same_way(db_session: Session):
    ticket = _ticket(db_session)
    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CODEX)
    stage = begin_external_stage(db_session, orch_run)
    run = db_session.get(AgentRun, stage.runs[0].agent_run_id)

    result = finish_external_stage(
        db_session,
        run,
        transcript=(
            "<<<LOREGARDEN_STAGE_REPORT>>>\n"
            f'{{"status": "needs_rework", "reroute_context": "tests miss the reported case"{findings_fragment("needs_rework")}}}\n'
            "<<<END_STAGE_REPORT>>>\n"
        ),
    )

    assert result.status == RunStatus.SUCCEEDED
    assert result.workflow_stage_status != StageStatus.DONE


def test_the_restart_reapers_leave_external_runs_alone(db_session: Session):
    """A harness in someone's terminal is not orphaned by this server restarting."""
    ticket = _ticket(db_session)
    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CLAUDE_CODE)
    stage = begin_external_stage(db_session, orch_run)

    fail_interrupted_runs(db_session)
    fail_interrupted_orchestration_runs(db_session)

    run = db_session.get(AgentRun, stage.runs[0].agent_run_id)
    db_session.refresh(run)
    db_session.refresh(orch_run)
    assert run.status == RunStatus.RUNNING
    assert orch_run.status == OrchestrationRunStatus.RUNNING


def _checked_out_external_run(session: Session) -> tuple[Ticket, OrchestrationRun, AgentRun]:
    """One external-harness stage, checked out and still RUNNING."""
    ticket = _ticket(session)
    orch_run = start_external_orchestration(session, ticket, harness=ExternalHarness.CLAUDE_CODE)
    stage = begin_external_stage(session, orch_run)
    run = session.get(AgentRun, stage.runs[0].agent_run_id)
    assert run.status == RunStatus.RUNNING
    return ticket, orch_run, run


def _park_stage(session: Session, ticket: Ticket, stage_key: str, status: StageStatus) -> None:
    """Move the stage cursor off RUNNING, so the next checkout is a fresh attempt."""
    instance, _ = OrchestrationService(session).ensure_workflow_instance(ticket)
    _, stages = resolve_ticket_stages(session, ticket)
    set_stage_status(ticket, instance, stages, stage_key, status)
    session.add(ticket)
    session.add(instance)
    session.commit()


def test_a_superseded_predecessor_is_not_blamed_on_a_server_reload(db_session: Session):
    """No restart happened, so the run must not be told one did.

    A fresh checkout of a stage whose previous run is still RUNNING supersedes
    that run — `start_run_async`'s ticket+stage-scoped reap claims external runs
    deliberately. The forensics on this ticket show the predecessor's
    `finished_at` equal to the successor's `created_at` to the second, with
    lifetimes of 8 and 17 seconds: a supersession wearing a reload's message.
    """
    ticket, orch_run, predecessor = _checked_out_external_run(db_session)
    _park_stage(db_session, ticket, predecessor.stage_key, StageStatus.BLOCKED)

    successor = begin_external_stage(db_session, orch_run, stage_key=predecessor.stage_key)

    assert successor.runs
    assert successor.runs[0].agent_run_id != predecessor.id
    db_session.refresh(predecessor)
    reason = predecessor.stderr or ""
    # Equality against the constant, not a substring of it: no production code
    # reads a word out of this text — `blocked_by_interruption` compares the
    # whole string against `INTERRUPTION_MESSAGES` — so pinning the wording
    # would fail on a reword that changed nothing, and would pass a message that
    # merely happened to contain "supersede".
    assert reason == SUPERSEDED_RUN_MESSAGE, (
        f"the superseded run says {reason!r}; nothing restarted, so it must carry "
        "the message that names the re-checkout that claimed it"
    )
    assert reason != INTERRUPTED_RUN_MESSAGE


def test_a_superseded_predecessor_is_still_settled(db_session: Session):
    """The trap in the obvious fix, pinned.

    `complete_orchestration` does not settle child runs, and the lapse sweep
    only reaches this row once its two-hour lease is up — so deleting this reap
    to silence the false label would hold the lane and every future drain open
    for that long, reading as a live agent throughout. A re-checkout knows the
    predecessor is finished with now; it must not leave the row saying otherwise.
    """
    ticket, orch_run, predecessor = _checked_out_external_run(db_session)
    _park_stage(db_session, ticket, predecessor.stage_key, StageStatus.BLOCKED)

    begin_external_stage(db_session, orch_run, stage_key=predecessor.stage_key)

    db_session.refresh(predecessor)
    assert predecessor.status not in (RunStatus.RUNNING, RunStatus.AWAITING_PERMISSION), (
        "the superseded run was left in flight — nothing settles an external-harness "
        "run until its two-hour lease lapses"
    )
    assert predecessor.finished_at is not None


def test_resuming_a_single_agent_stage_does_not_reap_the_run_it_resumes(db_session: Session):
    """The guard the parallel path already has (`_begin_parallel_stage`).

    A stage still RUNNING that is checked out again is being *re-served*, not
    restarted: the run the harness is asking about is the one it already holds.
    Reaping it kills live work and hands the harness a second run for a stage
    that can only have one.
    """
    _ticket_row, orch_run, run = _checked_out_external_run(db_session)

    resumed = begin_external_stage(db_session, orch_run, stage_key=run.stage_key)

    db_session.refresh(run)
    assert run.status == RunStatus.RUNNING, (
        f"a resume settled the run it was resuming as {run.status}: {run.stderr!r}"
    )
    assert not run.stderr
    in_flight = db_session.exec(
        select(AgentRun).where(
            AgentRun.ticket_id == run.ticket_id,
            AgentRun.stage_key == run.stage_key,
            AgentRun.status == RunStatus.RUNNING,
        )
    ).all()
    assert len(in_flight) == 1, (
        "a resume created a second in-flight run for a single-agent stage; the "
        "parallel path re-serves the member already in flight instead"
    )
    assert resumed.runs and resumed.runs[0].agent_run_id == run.id


def test_a_resume_never_adopts_a_run_this_process_supervises(db_session: Session):
    """A resume may only re-serve a run the harness path already owns.

    Stamping `external_harness` onto a supervised run double-books it: the
    control plane's own thread is still working it, while the harness has been
    handed the same run to work as well. It also swaps its lease — the thread
    renewing it every 120 seconds no longer counts, the run is judged against the
    two-hour external lease nothing here renews, and with no `handoff_pid` the
    drain filter stops counting it too.
    """
    ticket = _ticket(db_session)
    supervised = OrchestrationService(db_session).start_run(ticket)
    assert supervised.status == RunStatus.RUNNING
    assert supervised.external_harness is None
    stage_key = supervised.stage_key
    assert OrchestrationService(db_session).stage_status(ticket, stage_key) == StageStatus.RUNNING

    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CLAUDE_CODE)
    view = begin_external_stage(db_session, orch_run, stage_key=stage_key)

    db_session.refresh(supervised)
    assert supervised.external_harness is None, (
        "a resume claimed a run this process supervises; the thread renewing it "
        "stops counting once the row reads as externally harnessed"
    )
    assert [r.agent_run_id for r in view.runs] != [supervised.id], (
        "the harness was handed the run the control plane is already working"
    )
    assert supervised.status not in (RunStatus.RUNNING, RunStatus.AWAITING_PERMISSION), (
        f"the superseded supervised run was left in flight as {supervised.status}"
    )


def test_a_resume_leaves_no_sibling_run_in_flight(db_session: Session):
    """Whatever a resume does not adopt has to be settled.

    The unscoped restart sweep exempts an external run, and with no
    `handoff_pid` the only thing left to settle a sibling is its own two-hour
    lease. A sibling left RUNNING by a resume holds its stage for that long.
    """
    ticket, orch_run, first = _checked_out_external_run(db_session)
    sibling = AgentRun(
        run_code=f"{first.run_code}-sib",
        ticket_id=first.ticket_id,
        workspace_id=first.workspace_id,
        orchestration_run_id=first.orchestration_run_id,
        agent_id=first.agent_id,
        external_harness=first.external_harness,
        stage_key=first.stage_key,
        status=RunStatus.RUNNING,
        started_at=datetime.now(timezone.utc),
    )
    db_session.add(sibling)
    db_session.commit()

    begin_external_stage(db_session, orch_run, stage_key=first.stage_key)

    db_session.refresh(first)
    db_session.refresh(sibling)
    left_running = [
        run
        for run in (first, sibling)
        if run.status in (RunStatus.RUNNING, RunStatus.AWAITING_PERMISSION)
    ]
    assert not left_running, (
        "a resume left an in-flight run on a single-agent stage; a run it did "
        "not adopt is left to its own two-hour lease — the unscoped sweep exempts "
        "external runs and with no pid nothing else judges one sooner. Ambiguity "
        "must settle every candidate, not all but one."
    )


def test_finishing_a_run_no_harness_checked_out_is_refused(db_session: Session):
    """A supervised run must not settle through the external path."""
    run = OrchestrationService(db_session).start_run(_ticket(db_session))

    with pytest.raises(ValueError, match="external harness"):
        finish_external_stage(db_session, run, transcript=PASSING_REPORT)


def test_a_state_locked_ticket_still_reports_its_finished_workflow(db_session: Session):
    """The stage map, not the ticket row, decides whether anything is left to run.

    `state_locked` holds `ticket.state` wherever it was — a mid-run write can
    leave it `in_progress` with every stage DONE. Answering from the ticket row
    then reported the terminal stage as a human approval gate, and an autonomous
    harness told to wait for the inbox waits forever: no approval exists, and
    none is ever going to.
    """
    ticket = _ticket(db_session)
    instance, _ = OrchestrationService(db_session).ensure_workflow_instance(ticket)
    _, stages = resolve_ticket_stages(db_session, ticket)
    terminal = find_terminal_stage(stages)
    assert terminal is not None

    for stage in stages:
        if stage.key != terminal.key:
            set_stage_status(ticket, instance, stages, stage.key, StageStatus.DONE)
    ticket.state = TicketState.IN_PROGRESS
    ticket.state_locked = True
    db_session.add(ticket)
    db_session.add(instance)
    db_session.commit()

    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CLAUDE_CODE)
    view = begin_external_stage(db_session, orch_run)

    db_session.refresh(ticket)
    assert ticket.state not in CLOSED_TICKET_STATES
    assert view.runs == []
    assert view.message == _FINISHED_MESSAGE


def test_a_harness_reports_its_own_usage_and_changed_paths_over_mcp(db_session: Session):
    """There is no adapter on this path, so nothing here read a usage event or
    diffed the tree. Every externally driven run before this reported neither —
    0 of the 22 runs on ticket 181 had changed paths recorded — which is why
    the harness has to be able to say so itself.
    """
    ticket = _ticket(db_session)
    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CLAUDE_CODE)
    stage = json.loads(
        execute_tool(db_session, "loregarden_begin_external_stage", {"run_id": orch_run.id})
    )
    agent_run_id = stage["runs"][0]["agent_run_id"]

    execute_tool(
        db_session,
        "loregarden_finish_external_stage",
        {
            "agent_run_id": agent_run_id,
            "transcript": PASSING_REPORT,
            "input_tokens": 12_000,
            "output_tokens": 3_400,
            "cache_read_tokens": 88_000,
            "cache_write_tokens": 0,
            "model": "claude-opus-5",
            "effort": "high",
            "changed_paths": ["server/loregarden/api/runs.py", "server/tests/test_runs.py"],
        },
    )

    run = db_session.get(AgentRun, agent_run_id)
    db_session.refresh(run)
    assert run.input_tokens == 12_000
    assert run.output_tokens == 3_400
    assert run.cache_read_tokens == 88_000
    assert run.cache_write_tokens == 0
    assert run.model == "claude-opus-5"
    assert run.effort == "high"
    assert json.loads(run.changed_paths_json) == [
        "server/loregarden/api/runs.py",
        "server/tests/test_runs.py",
    ]


def test_a_harness_that_reports_nothing_leaves_the_figures_unmeasured(db_session: Session):
    """Silence must not be recorded as zero. A harness that cannot read its own
    usage leaves NULL behind, and NULL is what keeps it out of a cost average.
    """
    ticket = _ticket(db_session)
    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CODEX)
    stage = json.loads(
        execute_tool(db_session, "loregarden_begin_external_stage", {"run_id": orch_run.id})
    )
    agent_run_id = stage["runs"][0]["agent_run_id"]

    execute_tool(
        db_session,
        "loregarden_finish_external_stage",
        {"agent_run_id": agent_run_id, "transcript": PASSING_REPORT},
    )

    run = db_session.get(AgentRun, agent_run_id)
    db_session.refresh(run)
    assert run.input_tokens is None
    assert run.output_tokens is None
    assert run.model is None
    assert run.effort is None


def test_a_harness_reporting_a_genuine_zero_is_not_recorded_as_unmeasured(db_session: Session):
    """The other half of the same distinction, on the surface an outside
    harness actually uses: a reported 0 is stored as 0, not dropped to NULL."""
    ticket = _ticket(db_session)
    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CODEX)
    stage = json.loads(
        execute_tool(db_session, "loregarden_begin_external_stage", {"run_id": orch_run.id})
    )
    agent_run_id = stage["runs"][0]["agent_run_id"]

    execute_tool(
        db_session,
        "loregarden_finish_external_stage",
        {
            "agent_run_id": agent_run_id,
            "transcript": PASSING_REPORT,
            "input_tokens": 0,
            "output_tokens": 0,
        },
    )

    run = db_session.get(AgentRun, agent_run_id)
    db_session.refresh(run)
    assert run.input_tokens == 0
    assert run.output_tokens == 0


# ---------------------------------------------------------------------------
# lg-milestone-that-917: the tree the harness is checked out into.
#
# 401 of 2437 agent runs have taken this path (203 in October 2026), and until
# now every one of them was handed the ticket's worktree exactly as the last
# stage left it — never brought up to the ticket's target branch. The harness
# then commits on a base that cannot see a prerequisite that landed since the
# tree was cut, which is the defect; and nothing in the view it reads said so.
# ---------------------------------------------------------------------------


@pytest.fixture(name="harness_repo")
def harness_repo_fixture(tmp_path):
    from tests.worktree_helpers import make_repo

    return make_repo(tmp_path / "harness", name="project")


@pytest.fixture(name="harness_workspace")
def harness_workspace_fixture(db_session: Session, harness_repo):
    from uuid import uuid4

    from loregarden.models.domain import Workspace

    ws = Workspace(slug=f"harness-{uuid4()}", name="Harness", repo_path=str(harness_repo))
    db_session.add(ws)
    db_session.commit()
    db_session.refresh(ws)
    return ws


@pytest.fixture(name="harness_ticket")
def harness_ticket_fixture(db_session: Session, harness_workspace):
    from tests.worktree_helpers import make_agent_stage_ticket

    return make_agent_stage_ticket(
        db_session, harness_workspace, external_id="lg-harness-917", stage_key="work"
    )


@pytest.fixture(name="harness_worktree")
def harness_worktree_fixture(db_session: Session, harness_workspace, harness_ticket, harness_repo):
    from tests.worktree_helpers import cut_ticket_worktree

    return cut_ticket_worktree(db_session, harness_workspace, harness_ticket, harness_repo)


def _harness_target(db_session, ticket, workspace, repo) -> str:
    from pathlib import Path

    from loregarden.services.target_branch import resolve_target_branch

    return resolve_target_branch(db_session, ticket, workspace, repo_root=Path(repo))


def _begin(db_session, ticket):
    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CLAUDE_CODE)
    return begin_external_stage(db_session, orch_run), orch_run


def test_a_checked_out_stage_names_the_branch_its_tree_was_brought_up_to(
    db_session: Session, harness_workspace, harness_ticket, harness_worktree, harness_repo
):
    """AC14, success. The harness is told which branch the tree it was given
    carries, so a run's results are comparable against a supervised run's
    rather than against an unknown base."""
    from pathlib import Path

    from tests.worktree_helpers import commit_on

    target = _harness_target(db_session, harness_ticket, harness_workspace, harness_repo)
    commit_on(Path(harness_repo), target, "sibling.txt", "landed after the tree was cut\n")

    view, _orch_run = _begin(db_session, harness_ticket)

    run_view = view.runs[0]
    assert run_view.repo_path == str(harness_worktree)
    assert run_view.target_branch == target
    assert run_view.tree_warning == "", "a refreshed tree has nothing to warn about"
    assert (harness_worktree / "sibling.txt").exists(), "and the tree really was refreshed"


def test_a_stale_tree_tells_the_harness_in_the_prompt_as_well_as_the_view(
    db_session: Session, harness_workspace, harness_ticket, harness_worktree, harness_repo
):
    """AC14, degraded. An agent that reads only the prompt — which is most of
    them, since the prompt is what gets pasted — has to learn its base is stale
    *before* it commits. A field on a view it never reads is the same silence
    this ticket is about, one layer further out.
    """
    from pathlib import Path

    from tests.worktree_helpers import commit_on, git

    target = _harness_target(db_session, harness_ticket, harness_workspace, harness_repo)
    commit_on(Path(harness_repo), target, "sibling.txt", "landed after the tree was cut\n")
    (harness_worktree / "in-flight.txt").write_text("a previous stage is mid-edit\n")
    assert git(harness_worktree, "status", "--porcelain").stdout.strip(), (
        "fixture: the tree must be dirty for the refresh to be skipped"
    )

    view, _orch_run = _begin(db_session, harness_ticket)

    run_view = view.runs[0]
    assert run_view.target_branch == target
    assert run_view.tree_warning, "a tree that was not refreshed must say so"
    assert str(harness_worktree) in run_view.tree_warning
    assert target in run_view.tree_warning
    assert run_view.tree_warning in run_view.prompt, (
        "the warning reached the view but not the prompt the agent actually reads"
    )


@pytest.mark.slow(
    reason=(
        "the conflict it drives is a real one: the harness fixtures build a repository and "
        "a linked worktree, the test commits divergent history on both sides, and "
        "`_checked_out_run_view` then runs a real merge and aborts it — about 1.8s of call "
        "against a 2s stage budget with no load factor, and 2.8s on a loaded runner. The "
        "same ~35 service-side git calls per phase the sibling conflict test was marked for "
        "(486eb2007d); nothing in the body is shared-able, since the one assertion is about "
        "the text the MCP boundary carries out of that merge"
    )
)
def test_a_conflicting_refresh_reaches_the_harness_as_a_tool_error(
    db_session: Session, harness_workspace, harness_ticket, harness_worktree, harness_repo
):
    """AC14, failure. `_checked_out_run_view` has no handler of its own; the
    MCP boundary turns any tool exception into an `isError` result, so the one
    thing that has to hold is that the text it carries is the same readable
    sentence the route returns — not a `RuntimeError` repr, and not git's whole
    merge output.
    """
    from pathlib import Path

    from loregarden.mcp.protocol import handle_request
    from tests.worktree_helpers import commit_on, git

    target = _harness_target(db_session, harness_ticket, harness_workspace, harness_repo)
    (harness_worktree / "shared.txt").write_text("the ticket's version\n")
    git(harness_worktree, "add", "-A")
    git(harness_worktree, "commit", "-q", "-m", "ticket side")
    commit_on(Path(harness_repo), target, "shared.txt", "a sibling's version\n")
    orch_run = start_external_orchestration(
        db_session, harness_ticket, harness=ExternalHarness.CLAUDE_CODE
    )

    response = handle_request(
        db_session,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "loregarden_begin_external_stage",
                "arguments": {"run_id": orch_run.id},
            },
        },
    )

    result = response["result"]
    assert result.get("isError") is True, result
    text = result["content"][0]["text"]
    first = text.partition(". ")[0]
    assert harness_ticket.external_id in first, text
    assert str(harness_worktree) in first, text
    assert target in first, text
    assert len(first.replace(str(harness_worktree), "")) <= 160, f"{len(first)}: {first}"
    for noise in ("CONFLICT", "Automatic merge failed", "<<<<<<<"):
        assert noise not in first, f"git's merge output reached the harness's first line: {first}"


# --- lg-milestone-that-977: the settle, measured through the MCP boundary -----
#
# Every existing settle test injects the failure with `_raising_resolution` and
# calls `begin_external_stage` directly. The strand this ticket was filed for
# was measured on the other route: a real conflicting tree, driven through MCP
# `tools/call`. These two cross that route and read the post-failure state, so
# a regression there stops being invisible. Nothing on the resolution, refresh
# or render path is patched — a test that passes with the refresh stubbed does
# not cover the route the strand was measured on.


def _harness_stage_run_ids(db_session: Session, ticket, stage_key: str = "work") -> set[str]:
    """The ids of every run stamped for this ticket on `stage_key`, ever.

    Deliberate selection, not `[0]` of an unordered query: the stage has more
    than one `AgentRun` row over these tests' lives — the worktree fixture
    opens one of its own with no stage key, and the retry test drives three
    begins — so the run a call stamped is the one that was not there before it.

    Stage-scoped for a second reason the spec asked to be named rather than
    patched out: `ensure_ticket_branch` gives the conflict a `MergeTurnSeat`,
    and each failing pass leaves an `integration-merge` run of its own behind
    ("the merge turn left conflicts unresolved in: shared.txt"). The seat does
    not rescue the conflict — no merge agent can run here — so the refresh still
    raises, which is what these tests are about; its runs belong to another
    stage and are not this handoff's to settle.
    """
    return {
        run.id
        for run in db_session.exec(
            select(AgentRun).where(AgentRun.ticket_id == ticket.id, AgentRun.stage_key == stage_key)
        )
    }


def _conflicting_tree(db_session: Session, workspace, ticket, worktree, repo) -> str:
    """A genuine git merge conflict between the ticket's branch and its target.

    Built the way `test_a_conflicting_refresh_reaches_the_harness_as_a_tool_error`
    builds it — `shared.txt` committed on both sides with different content —
    so the refresh fails inside git rather than inside a patch. Returns the
    target branch.
    """
    from pathlib import Path

    from tests.worktree_helpers import commit_on, git

    target = _harness_target(db_session, ticket, workspace, repo)
    (worktree / "shared.txt").write_text("the ticket's version\n")
    git(worktree, "add", "-A")
    git(worktree, "commit", "-q", "-m", "ticket side")
    commit_on(Path(repo), target, "shared.txt", "a sibling's version\n")
    return target


def _begin_over_mcp(db_session: Session, orch_run) -> dict:
    """`loregarden_begin_external_stage` through `tools/call`, as a harness calls it."""
    from loregarden.mcp.protocol import handle_request

    response = handle_request(
        db_session,
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "loregarden_begin_external_stage",
                "arguments": {"run_id": orch_run.id},
            },
        },
    )
    return response["result"]


def _settles_for(db_session: Session, ticket, run) -> list[dict]:
    """The `SETTLED_FAILED_HANDOFF` decisions recorded for exactly this run.

    Keyed on `run_code` rather than counted, because these tests drive the
    boundary more than once: a count would be satisfied by one settle recorded
    twice, and what has to hold is that *each* run the handoff stamped left a
    line of its own.
    """
    from loregarden.models.domain import OrchestratorDecision
    from tests.history_helpers import decision_payloads

    return [
        payload
        for payload in decision_payloads(db_session, ticket.id)
        if payload["decision"] == OrchestratorDecision.SETTLED_FAILED_HANDOFF
        and payload.get("run_code") == run.run_code
    ]


def _resolve_the_conflict(worktree, target: str) -> None:
    """Merge `target` into the ticket's branch by hand and commit the resolution.

    Of the two routes the spec offered this is the assertable one: the
    resolution commit makes `target` an ancestor of the branch HEAD, so
    `ensure_ticket_branch`'s early return fires and the refresh has nothing left
    to merge. Checked three ways before the caller relies on it — the merge
    really did conflict, the target really is an ancestor now, and the tree is
    clean rather than dirty (a dirty tree *skips* the refresh, which would pass
    the caller's assertion for the wrong reason).
    """
    import subprocess

    from tests.worktree_helpers import git

    merge = subprocess.run(
        ["git", "merge", "--no-edit", target],
        cwd=worktree,
        capture_output=True,
        text=True,
        check=False,
    )
    assert merge.returncode != 0, (
        f"fixture: the merge this test exists to resolve succeeded on its own: {merge.stdout}"
    )
    (worktree / "shared.txt").write_text("resolved: both versions\n")
    git(worktree, "add", "-A")
    git(worktree, "commit", "-q", "--no-edit")
    resolved = subprocess.run(
        ["git", "merge-base", "--is-ancestor", target, "HEAD"],
        cwd=worktree,
        capture_output=True,
        text=True,
        check=False,
    )
    assert resolved.returncode == 0, (
        "fixture: the resolution commit did not make the target an ancestor of the "
        "branch, so a third begin would fail for the setup's reasons and not the code's"
    )
    assert not git(worktree, "status", "--porcelain").stdout.strip(), (
        "fixture: the worktree is dirty, which skips the refresh rather than exercising it"
    )


@pytest.mark.slow(
    reason=(
        "the same real conflicting merge as the test above, and it must be its own: that one "
        "asserts the sentence the harness is told, this one the four rows left behind "
        "(run FAILED, stage PENDING, dispatch refunded, decision recorded), and a shared "
        "checkout cannot produce both failures. Measured 2.0s of call on a quiet machine, "
        "2.3s under load, against a 2s budget with no load factor"
    )
)
def test_a_conflicting_refresh_over_mcp_leaves_nothing_of_the_stage_it_opened(
    db_session: Session, harness_workspace, harness_ticket, harness_worktree, harness_repo
):
    """The post-failure state, not only the error text.

    The existing conflict test asserts what the harness was *told* and passes
    while leaving the stage looking live — which is exactly the strand this
    ticket was filed for. The boundary stamps a run RUNNING and charges the
    stage's dispatch budget before it tries to prepare the tree, so when the
    preparation fails all three have to come back: the run FAILED carrying the
    whole failure text, the stage PENDING rather than RUNNING, and the charge
    refunded. The decision is the fourth, because a stage that moved for no
    recorded reason is the operator's problem either way.
    """
    from loregarden.services.stages.stage_retry_budget import count_stage_dispatches

    _conflicting_tree(db_session, harness_workspace, harness_ticket, harness_worktree, harness_repo)
    orch_run = start_external_orchestration(
        db_session, harness_ticket, harness=ExternalHarness.CLAUDE_CODE
    )
    before = _harness_stage_run_ids(db_session, harness_ticket)

    result = _begin_over_mcp(db_session, orch_run)

    assert result.get("isError") is True, result
    stamped = _harness_stage_run_ids(db_session, harness_ticket) - before
    assert len(stamped) == 1, (
        f"the call stamped {len(stamped)} runs on 'work'; this test reads exactly the one it opened"
    )
    run = db_session.get(AgentRun, stamped.pop())
    db_session.refresh(run)
    assert run.status == RunStatus.FAILED, (
        f"the run this handoff stamped RUNNING was left {run.status}: nothing else "
        "ever settles an external-harness run"
    )
    stderr = run.stderr or ""
    assert stderr.partition(". ")[0] == result["content"][0]["text"].partition(". ")[0], (
        "the operator reading the run and the harness reading the tool error were told two "
        f"different things failed: {stderr!r} vs {result['content'][0]['text']!r}"
    )
    assert "CONFLICT" in stderr, (
        f"git's own output is what an operator needs to resolve this, and it is not on the "
        f"run: {stderr!r}"
    )
    assert "CONFLICT" not in stderr.partition(". ")[0], (
        "git's merge output reached the lead sentence; the whole text belongs on stderr "
        "*behind* the readable lead, not inside it"
    )
    assert (
        OrchestrationService(db_session).stage_status(harness_ticket, "work") == StageStatus.PENDING
    ), "the stage was left looking live with nothing running it"
    assert count_stage_dispatches(db_session, harness_ticket.id, "work") == 0, (
        "the dispatch charged for a run that never attempted the work was not handed back"
    )
    settles = _settles_for(db_session, harness_ticket, run)
    assert len(settles) == 1, (
        "a dispatch that never attempted the work settled without recording a decision "
        f"for {run.run_code}"
    )


@pytest.mark.slow(
    reason=(
        "its three phases are three real `begin_external_stage` calls over a real "
        "worktree, and the conflict and its resolution are real git merges: 150 git "
        "processes, measured 4.0s of call on main before this branch touched the file "
        "and 4.7s on it. Each phase asserts a different thing (the settle, that a "
        "second begin opens its own run rather than re-serving the settled one, and "
        "that the stage was never spent), so there is no phase to drop and nothing "
        "left to share -- the one checkout is already shared"
    )
)
def test_a_settled_conflict_leaves_the_stage_retryable_rather_than_wedged(
    db_session: Session, harness_workspace, harness_ticket, harness_worktree, harness_repo
):
    """Settled is only half of it; the other half is that begin works again.

    Three phases, one causal chain. The mechanism is the resumed gate —
    `stage_status(ticket, target_key) == StageStatus.RUNNING` — which the
    settle makes false by writing PENDING, so a second begin takes the
    fresh-attempt arm instead of re-serving the run the first one left. A
    **different run id** is the proof of that; asserting only "it failed again"
    would pass on either branch, including the wedged one this ticket was filed
    for. Phase three resolves the conflict for real and shows the stage was
    never spent: the harness gets a live run on the target it asked for.
    """
    from loregarden.services.stages.stage_retry_budget import count_stage_dispatches

    target = _conflicting_tree(
        db_session, harness_workspace, harness_ticket, harness_worktree, harness_repo
    )

    # Phase 1 — the first begin fails and settles.
    first_orch = start_external_orchestration(
        db_session, harness_ticket, harness=ExternalHarness.CLAUDE_CODE
    )
    before_first = _harness_stage_run_ids(db_session, harness_ticket)
    first_result = _begin_over_mcp(db_session, first_orch)
    assert first_result.get("isError") is True, first_result
    first_stamped = _harness_stage_run_ids(db_session, harness_ticket) - before_first
    assert len(first_stamped) == 1, first_stamped
    first_run = db_session.get(AgentRun, first_stamped.pop())
    db_session.refresh(first_run)
    assert first_run.status == RunStatus.FAILED, first_run.status
    # Attributed, not assumed. Every handoff `ValueError` reaches the harness as
    # an `isError` — an unknown agent, an unreadable profile — so `isError` alone
    # does not say the conflict is what failed, and a fixture that stopped
    # producing one would leave these three phases passing over nothing
    # (lg-milestone-that-975 is that failure mode, and it is why the lead sentence
    # no longer claims a conflict for every `ValueError`).
    assert "CONFLICT" in (first_run.stderr or ""), (
        f"the first begin failed for something other than the tree: {first_run.stderr!r}"
    )
    assert (
        OrchestrationService(db_session).stage_status(harness_ticket, "work") == StageStatus.PENDING
    )
    assert count_stage_dispatches(db_session, harness_ticket.id, "work") == 0
    assert len(_settles_for(db_session, harness_ticket, first_run)) == 1

    # Phase 2 — a second begin takes the fresh arm, not `_resumable_stage_run`.
    before_second = _harness_stage_run_ids(db_session, harness_ticket)
    second_result = _begin_over_mcp(db_session, first_orch)
    assert second_result.get("isError") is True, second_result
    second_stamped = _harness_stage_run_ids(db_session, harness_ticket) - before_second
    assert len(second_stamped) == 1, (
        "the second begin re-served the run the first one left instead of opening its own: "
        f"{second_stamped}"
    )
    second_run = db_session.get(AgentRun, second_stamped.pop())
    db_session.refresh(second_run)
    assert second_run.id != first_run.id, (
        "the settled run was re-served, so the stage is wedged: `_resumable_stage_run` can "
        "only be reached while the stage reads RUNNING, which the settle is supposed to clear"
    )
    assert second_run.status == RunStatus.FAILED, second_run.status
    assert "CONFLICT" in (second_run.stderr or ""), (
        f"the second begin failed for something other than the tree: {second_run.stderr!r}"
    )
    db_session.refresh(first_run)
    assert first_run.status == RunStatus.FAILED, first_run.status
    assert (
        OrchestrationService(db_session).stage_status(harness_ticket, "work") == StageStatus.PENDING
    ), "a second failed attempt left the stage live"
    # The spec could only infer this one from the single-settle coverage: that
    # *consecutive* settles each hand back their own charge, so the stage retry
    # breaker does not refuse the retry the settle just advertised. Measured
    # here instead, and it is the second settle's own decision line that says
    # the second one happened at all.
    assert count_stage_dispatches(db_session, harness_ticket.id, "work") == 0, (
        "the second settle kept the charge for work that never started, so the retry "
        "the first settle advertised is spent against the stage's budget"
    )
    assert len(_settles_for(db_session, harness_ticket, second_run)) == 1, (
        f"the second settle left no line of its own for {second_run.run_code}"
    )

    # Phase 3 — resolve the conflict for real, then begin again.
    _resolve_the_conflict(harness_worktree, target)

    before_third = _harness_stage_run_ids(db_session, harness_ticket)
    third_result = _begin_over_mcp(db_session, first_orch)
    assert not third_result.get("isError"), third_result
    view = json.loads(third_result["content"][0]["text"])
    assert len(view["runs"]) == 1, view
    assert view["runs"][0]["target_branch"] == target, view
    third_run = db_session.get(AgentRun, view["runs"][0]["agent_run_id"])
    db_session.refresh(third_run)
    assert third_run.status == RunStatus.RUNNING, (
        f"the harness was handed a run in {third_run.status}: a settled stage that cannot "
        "be redispatched is wedged by a slower route"
    )
    assert third_run.id not in before_third, "the third begin re-served an already-settled run"
    # One, and it is the live run's: the two settles handed their own charges
    # back and the retry they advertised was charged like any other dispatch, so
    # the stage's budget still counts. The positive counterpart to the two
    # `== 0`s above — without it a settle that left the counter permanently
    # unable to charge would read as "refunded" at every phase.
    assert count_stage_dispatches(db_session, harness_ticket.id, "work") == 1, (
        "the attempt that is actually running was never charged, so two settles left the "
        "stage a budget nothing can spend"
    )


# --- lg-milestone-that-917, test-break: said once, and only when it is true ----


def test_a_refreshed_tree_makes_no_claim_about_a_stale_base_in_the_prompt(
    db_session: Session, harness_workspace, harness_ticket, harness_worktree, harness_repo
):
    """AC14's other direction. The sentence is a warning, so it has to be absent
    when there is nothing to warn about: an implementation that appends the
    status to every prompt unconditionally — the cheap way to satisfy the
    degraded test — teaches every harness run to distrust a base that is in
    fact current, and the one run whose base really is stale then reads like
    all the others.
    """
    from pathlib import Path

    from tests.worktree_helpers import commit_on

    target = _harness_target(db_session, harness_ticket, harness_workspace, harness_repo)
    commit_on(Path(harness_repo), target, "sibling.txt", "landed after the tree was cut\n")

    view, _orch_run = _begin(db_session, harness_ticket)

    run_view = view.runs[0]
    assert run_view.tree_warning == ""
    for claim in ("was not brought up to", "commits behind", "could not be checked"):
        assert claim not in run_view.prompt, (
            f"a current tree's prompt claims a stale base: {claim!r}"
        )


def test_the_stale_base_sentence_appears_once_in_the_prompt_not_per_section(
    db_session: Session, harness_workspace, harness_ticket, harness_worktree, harness_repo
):
    """AC14. The prompt is the surface an agent actually reads, and it is tens
    of KB long; a sentence repeated per section is how a real instruction stops
    being read. Once, in the prompt, carrying the same text as the view.
    """
    from pathlib import Path

    from tests.worktree_helpers import commit_on, git

    target = _harness_target(db_session, harness_ticket, harness_workspace, harness_repo)
    commit_on(Path(harness_repo), target, "sibling.txt", "landed after the tree was cut\n")
    (harness_worktree / "in-flight.txt").write_text("a previous stage is mid-edit\n")
    assert git(harness_worktree, "status", "--porcelain").stdout.strip(), "fixture: dirty tree"

    view, _orch_run = _begin(db_session, harness_ticket)

    run_view = view.runs[0]
    assert run_view.tree_warning
    assert run_view.prompt.count(run_view.tree_warning) == 1, (
        f"the warning appears {run_view.prompt.count(run_view.tree_warning)} times in the prompt"
    )


# The builtin driver's aggregator rule holds for an external harness too: an
# oversized ticket is split when its stage is asked for, and a ticket whose
# children carry the work never checks out a stage of its own.


def _split_reply(ticket: Ticket, groups: list[list[str]]) -> str:
    child_type = split_child_type(ticket.work_item_type)
    return json.dumps(
        {
            "children": [
                {
                    "external_id": f"part-{i}",
                    "title": f"Part {i}",
                    "work_item_type": child_type.value,
                    "description": f"Part {i}.",
                    "acceptance_criteria": group,
                    "priority": 2,
                    "children": [],
                }
                for i, group in enumerate(groups, start=1)
            ]
        }
    )


def test_an_oversized_ticket_is_split_when_a_harness_asks_for_its_stage(
    db_session: Session, monkeypatch
):
    ticket = _ticket(db_session)
    # A bug, the type 32 of the live database's 67 oversized tickets have.
    ticket.work_item_type = WorkItemType.BUG
    criteria = [f"criterion {n}" for n in range(1, SPLIT_AT_ACCEPTANCE_CRITERIA + 2)]
    ticket.acceptance_criteria_json = serialize_criteria(criteria)
    db_session.add(ticket)
    db_session.commit()
    monkeypatch.setenv(
        TICKET_SPLIT_CLI_PROFILE.stub_env, _split_reply(ticket, [criteria[:8], criteria[8:]])
    )
    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CLAUDE_CODE)

    stage = begin_external_stage(db_session, orch_run)

    assert stage.runs == []
    children = db_session.exec(select(Ticket).where(Ticket.parent_ticket_id == ticket.id)).all()
    parts = [c for c in children if not c.is_integration_review]
    assert len(parts) == 2
    assert all(part.external_id in stage.message for part in parts)
    assert db_session.exec(select(AgentRun).where(AgentRun.ticket_id == ticket.id)).all() == []


def test_a_parent_whose_children_are_done_finalizes_instead_of_serving_a_stage(
    db_session: Session,
):
    ticket = _ticket(db_session)
    child = Ticket(
        workspace_id=ticket.workspace_id,
        external_id="harness-child-done",
        title="Done child",
        work_item_type=WorkItemType.TASK,
        state=TicketState.DONE,
    )
    db_session.add(child)
    db_session.commit()
    # The parent edge is planted with a Core UPDATE, outside the ORM flush
    # `started_brick_children_guard` listens on: `_ticket` has already walked the
    # parent's stage map, so this reconstructs a child that was refined before
    # anything ran rather than adding one to a running brick, which AC4 refuses
    # (proven in test_started_brick_children.py).
    db_session.exec(update(Ticket).where(Ticket.id == child.id).values(parent_ticket_id=ticket.id))
    db_session.commit()
    orch_run = start_external_orchestration(db_session, ticket, harness=ExternalHarness.CLAUDE_CODE)

    stage = begin_external_stage(db_session, orch_run)
    db_session.refresh(ticket)

    assert stage.runs == []
    assert stage.message == _FINISHED_MESSAGE
    assert ticket.state == TicketState.DONE
