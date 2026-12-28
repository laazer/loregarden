"""A session and runs in it, for the read-budget and tree-scan suites."""

from __future__ import annotations

from collections.abc import Callable
from itertools import count

import pytest
from loregarden.models.domain import AgentRun, Workspace
from sqlmodel import Session


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="make_run")
def make_run_fixture(session: Session) -> Callable[[], AgentRun]:
    workspace = Workspace(slug="retrieval", name="retrieval", repo_path="")
    session.add(workspace)
    session.commit()
    numbers = count(1)

    def make() -> AgentRun:
        run = AgentRun(
            run_code=f"run_{next(numbers):06d}",
            workspace_id=workspace.id,
            agent_id="planner",
            stage_key="plan",
        )
        session.add(run)
        session.commit()
        return run

    return make
