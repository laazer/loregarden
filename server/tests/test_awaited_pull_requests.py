"""A ticket can wait for a pull request loregarden does not run, and resumes when it merges.

lmkr-proof-three-33's visual review needed a fix on a hand-pushed lore-eden
branch. With no ticket for that fix there was nothing to link, so the review
re-ran into the same wall until the rework cap blocked it. These pin the wait's
record, what each GitHub answer does to it, the hold while it is open, and the
stage report that starts it.
"""

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from loregarden.db.migration_utils import table_columns
from loregarden.db.versions.ticket_waits import m_ticket_waits
from loregarden.db.versions.ticket_waits_pull_request import m_ticket_waits_pull_request
from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    OrchestrationDriver,
    OrchestrationRun,
    OrchestrationRunStatus,
    OrchestratorDecision,
    RunStatus,
    StageStatus,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.wait_tables import (
    AwaitedPullRequestState,
    ParkWait,
    TicketWait,
    WaitKind,
    WaitSettlement,
)
from loregarden.services import awaited_pull_request_read, awaited_pull_requests
from loregarden.services.awaited_pull_requests import check_awaited_pull_requests
from loregarden.services.builtin_orchestrator import BuiltinOrchestrator
from loregarden.services.ci_poll_scheduler import WorkspacePoll, _check_awaited
from loregarden.services.dependency_hold import (
    DependencyHold,
    admit_named_start,
    refuse_held_dispatch,
)
from loregarden.services.dependency_release import mark_parked_waits, releasable_tickets
from loregarden.services.github_pr_listing import GitHubReadError
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.runs.run_completion import advance_stage_after_run
from loregarden.services.seed import seed_database
from loregarden.services.stages.stage_report import StageReport
from loregarden.services.tickets.pull_request_ref import (
    PullRequestRefError,
    parse_pull_request_ref,
)
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from loregarden.services.tickets.ticket_state_service import choose
from loregarden.services.tickets.ticket_waits import (
    WaitRefused,
    open_wait,
    park_wait,
    replace_wait,
)
from loregarden.services.wait_wake import wake_due_waits
from loregarden.services.waiting_board import waiting_board
from loregarden.services.workflow_state import set_stage_status
from sqlalchemy import create_engine, text
from sqlmodel import Session, select
from tests.factories import make_workspace_ticket
from tests.history_helpers import decision_kinds, decision_payloads
from tests.test_parallel_stage_reroute import _setup_script_review_ticket, _stage_report

STAGE = "implement"
PR = "laazer/lore-eden#92"
BRANCH = "laazer/lore-eden@fix/instance-launch"
URL = "https://github.com/laazer/lore-eden/pull/92"


def _gh_pr(state: str, *, number: int = 92, closed_at=None, fork: bool = False) -> dict:
    return {
        "number": number,
        "url": f"https://github.com/laazer/lore-eden/pull/{number}",
        "title": "Strip the activated venv",
        "state": state,
        "closedAt": closed_at.isoformat() if closed_at else None,
        "isCrossRepository": fork,
    }


class _GitHub:
    """What `gh` answers, and every argv it was asked with."""

    def __init__(self) -> None:
        self.answer: object = _gh_pr("OPEN")
        self.asked: list[list[str]] = []

    def __call__(self, _root, args, _timeout) -> str:
        self.asked.append(args)
        if isinstance(self.answer, Exception):
            raise self.answer
        return json.dumps(self.answer)


@pytest.fixture
def github():
    gh = _GitHub()
    with (
        patch.object(awaited_pull_request_read, "read_gh", gh),
        patch.object(awaited_pull_requests, "schedule_interrupted_resumes") as resumed,
    ):
        gh.resumed = resumed
        yield gh


@pytest.fixture
def running(db_session: Session) -> tuple[Ticket, AgentRun]:
    """A ticket whose `implement` run just finished under a builtin drive that has ended."""
    seed_database(db_session)
    ticket = make_workspace_ticket(db_session, "awaits-pr")
    orch = OrchestrationService(db_session)
    orch.ensure_workflow_instance(ticket, commit=True)
    instance, stages = orch._resolve_stages(ticket)
    for stage in stages[: [s.key for s in stages].index(STAGE)]:
        set_stage_status(ticket, instance, stages, stage.key, StageStatus.DONE)
    db_session.add(instance)
    ticket.workflow_stage_key = STAGE
    ticket.workflow_stage_status = StageStatus.RUNNING
    ticket.state = TicketState.IN_PROGRESS
    run = _stage_run(ticket, "run_awaits")
    db_session.add_all([ticket, run])
    db_session.add(_drive(ticket, OrchestrationRunStatus.SUCCEEDED))
    db_session.commit()
    return ticket, run


def _stage_run(ticket: Ticket, run_code: str) -> AgentRun:
    return AgentRun(
        run_code=run_code,
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="implementer",
        stage_key=STAGE,
        status=RunStatus.SUCCEEDED,
    )


def _drive(
    ticket: Ticket,
    status: OrchestrationRunStatus,
    driver: OrchestrationDriver = OrchestrationDriver.BUILTIN_AUTOPILOT,
) -> OrchestrationRun:
    return OrchestrationRun(
        run_code=f"orch_{status.value}_{driver.value}",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        status=status,
        driver=driver,
    )


def _report(*refs: str) -> StageReport:
    return StageReport(
        status="blocked",
        confidence=0.9,
        reroute_to_stage=None,
        reroute_context="The launcher leaks a venv; the fix is in lore-eden.",
        blocked_kind=BlockKind.TICKETS,
        waiting_on=list(refs),
    )


def _finish(session: Session, ticket: Ticket, run: AgentRun, report: StageReport) -> None:
    advance_stage_after_run(
        OrchestrationService(session), ticket, run, report, RunStatus.SUCCEEDED, ""
    )
    session.commit()
    session.refresh(ticket)


def _park(session: Session, ticket: Ticket, ref: str = PR) -> TicketWait:
    wait = ParkWait(kind=WaitKind.EXTERNAL, reason="needs the launcher fix", waits_for_pr=ref)
    choose(session, ticket, TicketState.PARKED, actor="test", wait=wait)
    session.commit()
    row = open_wait(session, ticket.id)
    assert row is not None
    return row


def _check(session: Session, ticket: Ticket, tmp_path):
    workspace = session.get(Workspace, ticket.workspace_id)
    checked = check_awaited_pull_requests(session, workspace, tmp_path)
    session.refresh(ticket)
    return checked


def test_the_migration_gives_an_existing_waits_table_the_models_columns():
    """Tests build tables from the models, so only a table made before them shows a bad ALTER."""
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE tickets (id VARCHAR PRIMARY KEY)"))
        m_ticket_waits(conn)
        assert "waits_for_pr" not in table_columns(conn, "ticket_waits")
        m_ticket_waits_pull_request(conn)
        m_ticket_waits_pull_request(conn)
        assert set(table_columns(conn, "ticket_waits")) == {
            column.name for column in TicketWait.__table__.columns
        }


# --- naming a pull request ---------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "canonical"),
    [
        (URL, PR),
        (f"{URL}/files?w=1#diff", PR),
        (PR, PR),
        (BRANCH, BRANCH),
        ("https://github.com/laazer/lore-eden/tree/fix/instance-launch", BRANCH),
    ],
)
def test_every_way_to_name_a_pull_request_reads_as_one(text, canonical):
    assert str(parse_pull_request_ref(text)) == canonical


@pytest.mark.parametrize(
    "text",
    ["#92", "lore-eden#92", "laazer/lore-eden", "-R/x#1", "a/b@--web", "a/b#0", "a/b@x y", ""],
)
def test_text_that_names_no_pull_request_is_refused(text):
    with pytest.raises(PullRequestRefError):
        parse_pull_request_ref(text)


def test_a_pull_request_makes_the_wait_external_and_excludes_a_ticket():
    assert park_wait(reason="r", waits_for_pr=URL) == ParkWait(
        kind=WaitKind.EXTERNAL, reason="r", waits_for_pr=PR
    )
    with pytest.raises(WaitRefused, match="not both"):
        park_wait(reason="r", waits_for_pr=URL, waits_for_ticket_id="t")
    with pytest.raises(WaitRefused, match="external"):
        park_wait(reason="r", waits_for_pr=URL, kind=WaitKind.PERSON)
    with pytest.raises(WaitRefused, match="owner/repo#91"):
        park_wait(reason="r", waits_for_pr="#92")


def test_the_ticket_write_parks_on_a_pull_request(client, db_session, running):
    ticket, _ = running
    res = client.patch(
        f"/api/tickets/{ticket.id}",
        json={"state": "parked", "wait_reason": "launcher fix", "waits_for_pr": URL},
    )
    assert res.status_code == 200, res.text
    db_session.expire_all()
    assert open_wait(db_session, ticket.id).waits_for_pr == PR


# --- what each answer does ---------------------------------------------------------


def test_a_merge_resumes_the_ticket_at_the_stage_it_stopped_on(
    db_session, running, github, tmp_path
):
    ticket, run = running
    _finish(db_session, ticket, run, _report(URL))
    assert _check(db_session, ticket, tmp_path).released == []
    assert ticket.state is TicketState.PARKED

    github.answer = _gh_pr("MERGED", closed_at=utcnow())
    assert _check(db_session, ticket, tmp_path).released == [ticket.external_id]

    assert ticket.state is TicketState.IN_PROGRESS
    assert ticket.workflow_stage_key == STAGE
    assert ticket.workflow_stage_status is StageStatus.PENDING
    (requests,) = github.resumed.call_args.args
    assert [request.ticket_id for request in requests] == [ticket.id]
    [wait] = db_session.exec(select(TicketWait).where(TicketWait.ticket_id == ticket.id)).all()
    assert wait.settled_how is WaitSettlement.REACHED
    assert OrchestratorDecision.RELEASED_ON_PULL_REQUEST.value in decision_kinds(
        db_session, ticket.id
    )
    # Settled, so the next tick asks nothing and starts nothing twice.
    asked = len(github.asked)
    assert _check(db_session, ticket, tmp_path).released == []
    assert len(github.asked) == asked


def test_a_ticket_that_never_ran_goes_back_to_the_backlog(db_session, github, tmp_path):
    seed_database(db_session)
    ticket = make_workspace_ticket(db_session, "never-ran")
    _park(db_session, ticket)
    github.answer = _gh_pr("MERGED", closed_at=utcnow())

    assert _check(db_session, ticket, tmp_path).released == ["never-ran"]

    assert ticket.state is TicketState.BACKLOG
    assert f"{PR} merged" in decision_payloads(db_session, ticket.id)[-1]["reason"]
    assert github.resumed.call_args.args == ([],)


@pytest.mark.parametrize(
    ("answer", "state", "group"),
    [
        (_gh_pr("OPEN"), AwaitedPullRequestState.OPEN, "outside"),
        # It will not arrive, so it is the person's to decide.
        (_gh_pr("CLOSED", closed_at=utcnow()), AwaitedPullRequestState.CLOSED, "you"),
        (GitHubReadError("no access"), AwaitedPullRequestState.UNREADABLE, "outside"),
        (_gh_pr("DRAFTISH"), AwaitedPullRequestState.UNREADABLE, "outside"),
    ],
)
def test_anything_but_a_merge_leaves_it_parked_and_shows_why(
    db_session, running, github, tmp_path, answer, state, group
):
    ticket, _ = running
    _park(db_session, ticket)
    github.answer = answer

    checked = _check(db_session, ticket, tmp_path)

    assert checked.released == [] and ticket.state is TicketState.PARKED
    assert bool(checked.errors) == (state is AwaitedPullRequestState.UNREADABLE)
    board = waiting_board(db_session, db_session.get(Workspace, ticket.workspace_id))
    (row,) = [r for r in board["groups"][group] if r["ticket"]["id"] == ticket.id]
    shown = row["wait"]["pull_request"]
    assert (shown["ref"], shown["state"]) == (PR, state.value)
    assert bool(shown["detail"]) == (state is AwaitedPullRequestState.UNREADABLE)


def test_an_unreadable_answer_keeps_the_pull_request_already_known(
    db_session, running, github, tmp_path
):
    ticket, _ = running
    wait = _park(db_session, ticket)
    _check(db_session, ticket, tmp_path)
    github.answer = GitHubReadError("rate limited")
    _check(db_session, ticket, tmp_path)
    db_session.refresh(wait)
    assert (wait.pr_url, wait.pr_detail) == (URL, "rate limited")


def test_the_ci_poll_reports_a_pull_request_it_cannot_read(db_session, running, github):
    ticket, _ = running
    _park(db_session, ticket)
    github.answer = GitHubReadError("no access")
    workspace = db_session.get(Workspace, ticket.workspace_id)
    poll = WorkspacePoll(slug=workspace.slug)

    _check_awaited(db_session, workspace, poll)

    assert poll.errors == [
        f"{ticket.external_id} waits for {PR}, which could not be read: no access"
    ]


# --- a branch's pull request -------------------------------------------------------


def test_a_branch_waits_for_the_pull_request_opened_from_it(db_session, running, github, tmp_path):
    ticket, _ = running
    wait = _park(db_session, ticket, BRANCH)
    before, after = wait.created_at - timedelta(days=1), utcnow() + timedelta(seconds=1)

    def state_after(*prs: dict) -> AwaitedPullRequestState:
        github.answer = list(prs)
        _check(db_session, ticket, tmp_path)
        db_session.refresh(wait)
        return wait.pr_state

    assert state_after() is AwaitedPullRequestState.NOT_OPENED
    # A reused branch's earlier merge is not the one waited for, and says so.
    assert (
        state_after(_gh_pr("MERGED", number=80, closed_at=before))
        is AwaitedPullRequestState.NOT_OPENED
    )
    assert "laazer/lore-eden#80" in wait.pr_detail
    # Nor is a stranger's fork with a branch of the same name.
    assert (
        state_after(_gh_pr("MERGED", closed_at=after, fork=True))
        is AwaitedPullRequestState.NOT_OPENED
    )
    # Closed and opened again: the open one is the one to wait for.
    assert (
        state_after(_gh_pr("CLOSED", number=92, closed_at=after), _gh_pr("OPEN", number=91))
        is AwaitedPullRequestState.OPEN
    )
    assert ticket.state is TicketState.PARKED
    assert state_after(_gh_pr("MERGED", closed_at=after)) is AwaitedPullRequestState.MERGED
    assert ticket.state is TicketState.IN_PROGRESS
    assert "--head=fix/instance-launch" in github.asked[-1]


def test_rewording_the_wait_keeps_when_it_began_and_what_github_said(
    db_session, running, github, tmp_path
):
    """A branch's merge counts from the wait's start; a new start would miss one since."""
    ticket, _ = running
    before = _park(db_session, ticket, BRANCH)
    github.answer = [_gh_pr("OPEN")]
    _check(db_session, ticket, tmp_path)
    began = before.created_at

    replace_wait(
        db_session, ticket, park_wait(reason="reworded", waits_for_pr=BRANCH), actor="human"
    )
    db_session.commit()

    now = open_wait(db_session, ticket.id)
    assert (now.reason, now.created_at, now.pr_url) == ("reworded", began, URL)


# --- the hold ----------------------------------------------------------------------


def test_a_parked_ticket_is_held_until_a_person_starts_it(db_session, running):
    ticket, _ = running
    _park(db_session, ticket)
    with pytest.raises(DependencyHold, match="laazer/lore-eden#92 to merge"):
        refuse_held_dispatch(db_session, ticket, stage_key=STAGE)
    # A tool call that starts a stage by name is held like any dispatch.
    with pytest.raises(DependencyHold):
        admit_named_start(
            db_session, ticket, stage_key=STAGE, ignore_prerequisites=False, actor="mcp"
        )
    assert ticket.state is TicketState.PARKED

    admit_named_start(
        db_session,
        ticket,
        stage_key=STAGE,
        ignore_prerequisites=False,
        actor="operator",
        by_person=True,
    )

    assert ticket.state is TicketState.IN_PROGRESS
    refuse_held_dispatch(db_session, ticket, stage_key=STAGE)


def test_landed_prerequisites_do_not_end_a_wait_on_a_pull_request(db_session, running):
    ticket, _ = running
    prerequisite = make_workspace_ticket(db_session, "also-waits")
    TicketDependencyService(db_session).add_dependency(ticket.id, prerequisite.id)
    # Tagged while it waited on the ticket, then parked on the pull request.
    ticket.state = TicketState.PARKED
    db_session.add(ticket)
    db_session.commit()
    mark_parked_waits(db_session)
    replace_wait(db_session, ticket, park_wait(reason="r", waits_for_pr=PR), actor="human")
    prerequisite.state = TicketState.WONT_DO
    db_session.add(prerequisite)
    db_session.commit()

    assert releasable_tickets(db_session) == []


def test_a_merge_waits_for_a_live_drive_and_hands_back_to_an_external_harness(
    db_session, running, github, tmp_path
):
    ticket, _ = running
    _park(db_session, ticket)
    drive = _drive(ticket, OrchestrationRunStatus.RUNNING)
    db_session.add(drive)
    db_session.commit()
    github.answer = _gh_pr("MERGED", closed_at=utcnow())
    # Still on the ticket: it stops at its next boundary, then a later pass resumes.
    assert _check(db_session, ticket, tmp_path).released == []
    assert ticket.state is TicketState.PARKED

    drive.driver = OrchestrationDriver.EXTERNAL_MCP
    db_session.add(drive)
    db_session.commit()
    assert _check(db_session, ticket, tmp_path).released == [ticket.external_id]
    assert ticket.state is TicketState.IN_PROGRESS
    assert github.resumed.call_args.args == ([],), "never a second driver beside the harness"


def test_a_dated_pull_request_wait_wakes_on_its_day(db_session, running):
    ticket, _ = running
    wait = _park(db_session, ticket)
    wait.wake_at = utcnow() - timedelta(minutes=1)
    db_session.add(wait)
    db_session.commit()
    assert wake_due_waits(db_session) == [ticket.external_id]


# --- the stage report --------------------------------------------------------------


def test_a_stage_that_names_a_pull_request_parks_instead_of_blocking(db_session, running):
    ticket, run = running
    _finish(db_session, ticket, run, _report(BRANCH))

    assert ticket.state is TicketState.PARKED
    assert ticket.workflow_stage_status is StageStatus.PENDING
    assert ticket.block_kind is None and ticket.blocking_issues == ""
    wait = open_wait(db_session, ticket.id)
    assert wait.waits_for_pr == BRANCH and "leaks a venv" in wait.reason
    kinds = decision_kinds(db_session, ticket.id)
    assert OrchestratorDecision.PARKED_ON_PULL_REQUEST.value in kinds
    assert OrchestratorDecision.DISPATCHED_REPAIR.value not in kinds


def test_waiting_again_for_what_already_merged_blocks_rather_than_looping(
    db_session, running, github, tmp_path
):
    """The branch was waited for; its merged PR, named by number, is the same wait."""
    ticket, run = running
    _finish(db_session, ticket, run, _report(BRANCH))
    github.answer = [_gh_pr("MERGED", closed_at=utcnow() + timedelta(seconds=1))]
    _check(db_session, ticket, tmp_path)

    again = _stage_run(ticket, "run_again")
    db_session.add(again)
    db_session.commit()
    _finish(db_session, ticket, again, _report("Laazer/lore-eden#92"))

    assert ticket.state is not TicketState.PARKED
    assert "Laazer/lore-eden#92 already merged" in ticket.blocking_issues


def test_a_malformed_pull_request_blocks_and_says_so(db_session, running):
    ticket, run = running
    _finish(db_session, ticket, run, _report("laazer/lore-eden"))
    assert ticket.state is not TicketState.PARKED
    assert "could not wait for a pull request: 'laazer/lore-eden'" in ticket.blocking_issues


@pytest.mark.parametrize("other_lens", ["pass", "needs_rework"])
def test_a_review_lens_waiting_on_a_pull_request_spends_no_rework_round(
    db_session, monkeypatch, other_lens
):
    from loregarden.agents.executors.cli import CliAgentExecutor

    ticket, orch_run, stage = _setup_script_review_ticket(db_session)
    waits = _stage_report("blocked", 0.9, reroute_context="venv leak").replace(
        '"status"', f'"blocked_kind": "tickets", "waiting_on": ["{PR}"], "status"', 1
    )

    def fake_execute(self, run: AgentRun, worker_ticket: Ticket, **kwargs):
        run.status = RunStatus.SUCCEEDED
        run.stdout = waits if run.agent_id == "static_qa" else _stage_report(other_lens, 0.9)
        run.stderr = ""
        self.session.add(run)
        self.session.commit()
        return run

    monkeypatch.setattr(CliAgentExecutor, "execute", fake_execute)
    ok, _ = BuiltinOrchestrator(db_session)._execute_parallel_stage(
        ticket, orch_run, stage, "script_review"
    )

    assert ok is True
    db_session.refresh(ticket)
    if other_lens == "needs_rework":
        # Work an agent can do now comes first; the wait is named again after it.
        assert ticket.state is not TicketState.PARKED
        assert ticket.workflow_stage_key != "script_review"
        return
    assert ticket.state is TicketState.PARKED
    assert (ticket.workflow_stage_key, ticket.workflow_stage_status) == (
        "script_review",
        StageStatus.PENDING,
    )
    # The drive that ran it stops here rather than running the lens again.
    with pytest.raises(DependencyHold):
        refuse_held_dispatch(db_session, ticket, stage_key="script_review")
