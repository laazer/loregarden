"""A stage run whose spawn raises is settled with the spawn's own words.

blob-sprite-studio-224's run_1f828e and run_54ab16 died because tmux refused
their launch command as too long. `TmuxSpawnError` is a `CalledProcessError`,
which the executor did not catch: it escaped to the orchestration's run
boundary, which blocked the ticket with `Command …[cut]`, and the run stayed in
flight until the orphan sweep failed it as "left in flight". The tmux reason
reached no run at all, and its error artifact was filed under the run before.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.executors import stage_turn
from loregarden.agents.executors.agent_spawn import AgentSpawnError, TmuxSpawnError
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.config import settings
from loregarden.models.domain import AgentRun, Artifact, BlockKind, RunStatus, Ticket
from loregarden.models.domain.enums import ArtifactKind
from loregarden.services.artifact_service import record_blocking_issue
from loregarden.services.hold_line import ERROR_MESSAGE_LIMIT, truncate_for_storage
from loregarden.services.interruption_messages import ORPHAN_OF_TERMINAL_ORCH_MESSAGE
from loregarden.services.launch_length_invariant import TMUX_REFUSED_LENGTH
from loregarden.services.runs.run_failure import EXECUTOR_RAISED_PREFIX, SPAWN_FAILED_PREFIX
from sqlmodel import Session, select
from tests.factories import make_workspace_ticket

#: The pane command tmux refused: the argv carries all of it.
_LONG_ARGV = ["tmux", "-L", "loregarden", "new-session", "-d", "-s", "lg-run_x", "x" * 20_000]


def _refused() -> TmuxSpawnError:
    return TmuxSpawnError(1, _LONG_ARGV, "", "command too long\n")


@pytest.fixture(autouse=True)
def run_log_dir(tmp_path: Path):
    target = tmp_path / "run-logs"
    with mock.patch.object(settings, "run_log_dir", target):
        yield target


@pytest.fixture
def ticket(db_session: Session) -> Ticket:
    return make_workspace_ticket(db_session, "spawn-failure")


@pytest.fixture
def run(db_session: Session, ticket: Ticket) -> AgentRun:
    row = AgentRun(
        run_code="run_spawn",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="backend_implementer",
        stage_key="implement",
        status=RunStatus.RUNNING,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def _run_errors(session: Session, run: AgentRun) -> list[str]:
    rows = session.exec(
        select(Artifact).where(Artifact.run_id == run.id, Artifact.kind == ArtifactKind.ERROR)
    ).all()
    return [json.loads(row.content_json)["message"] for row in rows]


def test_a_refused_tmux_spawn_fails_the_run_with_what_tmux_said(
    db_session: Session, ticket: Ticket, run: AgentRun
) -> None:
    """Settled by the executor, as a harness failure, with the error filed
    against this run — before any sweep could reach it."""
    with mock.patch.object(stage_turn, "run_print_mode", side_effect=_refused()):
        completed = CliAgentExecutor(db_session).execute(run, ticket, advance_workflow=False)

    db_session.refresh(completed)
    assert completed.status is RunStatus.FAILED
    assert completed.failure_kind is BlockKind.HARNESS
    assert completed.stderr.startswith(SPAWN_FAILED_PREFIX)
    assert TMUX_REFUSED_LENGTH in completed.stderr
    assert completed.stderr != ORPHAN_OF_TERMINAL_ORCH_MESSAGE
    assert any(TMUX_REFUSED_LENGTH in message for message in _run_errors(db_session, run))


def test_a_spawn_whose_pane_never_leads_its_group_fails_the_run_as_a_spawn_failure(
    db_session: Session, ticket: Ticket, run: AgentRun
) -> None:
    """The other spawn failure, `_await_session_leader`'s, was a bare
    `SubprocessError` and escaped the same way."""
    lost = AgentSpawnError("tmux pane 4242 of session lg-run_x did not become a session leader")
    with mock.patch.object(stage_turn, "run_print_mode", side_effect=lost):
        completed = CliAgentExecutor(db_session).execute(run, ticket, advance_workflow=False)

    db_session.refresh(completed)
    assert completed.status is RunStatus.FAILED
    assert completed.failure_kind is BlockKind.HARNESS
    assert completed.stderr == f"{SPAWN_FAILED_PREFIX}{lost}"


def test_an_exception_the_executor_did_not_expect_still_settles_its_run(
    db_session: Session, ticket: Ticket, run: AgentRun
) -> None:
    """Re-raised for the caller's boundary, but the run is FAILED with the
    exception's text first, so the orphan sweep finds nothing to fail."""
    boom = RuntimeError("the stage turn fell over")
    with (
        mock.patch.object(stage_turn, "run_print_mode", side_effect=boom),
        pytest.raises(RuntimeError, match="fell over"),
    ):
        CliAgentExecutor(db_session).execute(run, ticket)

    db_session.refresh(run)
    assert run.status is RunStatus.FAILED
    assert run.failure_kind is BlockKind.HARNESS
    assert run.stderr == f"{EXECUTOR_RAISED_PREFIX}RuntimeError: the stage turn fell over"
    assert any("fell over" in message for message in _run_errors(db_session, run))


def test_the_tmux_refusal_survives_the_stored_width() -> None:
    """The orchestration's error_message: the reason, not `Command …[cut]`."""
    stored = truncate_for_storage(f"{SPAWN_FAILED_PREFIX}{_refused()}")

    assert len(stored) <= ERROR_MESSAGE_LIMIT
    assert TMUX_REFUSED_LENGTH in stored
    assert "x" * 100 not in stored, "the argv is not repeated in the message"


def test_a_block_files_its_error_against_the_run_it_names_and_keeps_the_others(
    db_session: Session, ticket: Ticket, run: AgentRun
) -> None:
    """A block's long message was upserted over the ticket's oldest error,
    inheriting that row's run id: run_54ab16's tmux refusal was filed under the
    run before it, and run_1f828e's was overwritten by it."""
    earlier = Artifact(
        ticket_id=ticket.id,
        run_id=run.id,
        kind=ArtifactKind.ERROR,
        title="Run run_spawn failed",
        content_json=json.dumps({"message": "the earlier run's own failure"}),
    )
    db_session.add(earlier)
    db_session.commit()

    record_blocking_issue(db_session, ticket, run_id=None, stage_key="implement", message="y" * 500)

    rows = db_session.exec(
        select(Artifact).where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.ERROR)
    ).all()
    by_message = {json.loads(row.content_json)["message"]: row for row in rows}
    assert by_message["the earlier run's own failure"].run_id == run.id
    assert by_message["y" * 500].run_id is None
