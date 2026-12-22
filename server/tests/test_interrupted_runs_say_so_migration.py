"""The rows a reload mislabelled before `usage_absent` read the streamed log."""

from __future__ import annotations

import pytest
from loregarden.db.versions import interrupted_runs_say_so
from loregarden.models.domain import AgentRun, RunLogLine, RunStatus, RunUsageStatus
from loregarden.services.interruption_messages import INTERRUPTED_RUN_MESSAGE
from sqlmodel import Session
from tests.factories import make_agent_run, make_workspace

INIT = ("SYS", "session init · claude-sonnet-5")
WAITING = ("SYS", "Waiting for host capacity (0.25 cpus, 768 MB)")


@pytest.mark.parametrize(
    ("line", "stderr", "expected"),
    [
        pytest.param(INIT, INTERRUPTED_RUN_MESSAGE, "interrupted", id="live-when-killed"),
        pytest.param(("TOOL", "call"), INTERRUPTED_RUN_MESSAGE, "interrupted", id="tool-call"),
        pytest.param(WAITING, INTERRUPTED_RUN_MESSAGE, "not_run", id="never-started"),
        pytest.param(INIT, "Failed to spawn agent CLI", "not_run", id="not-an-interruption"),
    ],
)
def test_only_an_interrupted_run_with_a_live_agent_is_relabelled(
    db_session: Session, line, stderr, expected
):
    run = make_agent_run(
        db_session,
        workspace_id=make_workspace(db_session).id,
        run_code="RUN-MIGRATE",
        status=RunStatus.FAILED,
    )
    run.usage_status, run.stderr = RunUsageStatus.NOT_RUN, stderr
    db_session.add(run)
    db_session.add(RunLogLine(run_id=run.id, seq=1, tag=line[0], text=line[1]))
    db_session.commit()

    for _ in range(2):  # re-runnable
        interrupted_runs_say_so.m_interrupted_runs_say_so(db_session.connection())
    db_session.commit()
    db_session.expire_all()

    assert db_session.get(AgentRun, run.id).usage_status.value == expected
