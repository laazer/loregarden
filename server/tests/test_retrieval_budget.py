"""`loregarden_find_code`: the index hop is free and opens nothing; whole files are charged.

Driven through `execute_tool`, the call an agent's MCP client makes.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from loregarden.mcp.tool_ids import (
    AUTO_APPROVED_MCP_TOOLS,
    STAGE_DEFAULT_MCP_TOOLS,
    McpTool,
)
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import AgentRun, RetrievalStep, RunRetrieval
from loregarden.services import retrieval_budget
from loregarden.services.retrieval_budget import DOCUMENT_BUDGET, MAX_DOCUMENT_CHARS
from loregarden.services.symbol_map import build_symbol_map
from sqlmodel import Session, select
from tests.retrieval_fixtures import (  # noqa: F401 - fixtures by name
    make_run_fixture,
    session_fixture,
)
from tests.symbol_map_repos import _commit, _init, _write

AGENTS_MD = """# Map

## WHERE TO LOOK

| Task | Location | Notes |
|------|----------|-------|
| Migration registry | `pkg/f0.py` | `thing_0` |
"""


@pytest.fixture
def repo(tmp_path) -> Path:
    root = _init(tmp_path / "repo")
    for n in range(DOCUMENT_BUDGET + 2):
        _write(root, f"pkg/f{n}.py", f"def thing_{n}():\n    return {n}\n")
    _write(root, "AGENTS.md", AGENTS_MD)
    _commit(root, "seed")
    return root


@pytest.fixture
def run(session, make_run, repo):
    run = make_run()
    run.start_repo_path = str(repo)
    session.add(run)
    session.commit()
    build_symbol_map(session, run.workspace_id, repo)
    return run


def call(session, run, **arguments) -> dict:
    return json.loads(
        execute_tool(
            session,
            McpTool.FIND_CODE.value,
            arguments,
            orchestrated=True,
            run_id=run.id if run else "",
        )
    )


def files(*numbers: int) -> list[str]:
    return [f"pkg/f{n}.py" for n in numbers]


def ledger(session) -> list[RunRetrieval]:
    return list(session.exec(select(RunRetrieval).order_by(RunRetrieval.created_at)).all())


def test_every_stage_is_offered_it_without_an_approval():
    assert McpTool.FIND_CODE in STAGE_DEFAULT_MCP_TOOLS
    assert McpTool.FIND_CODE in AUTO_APPROVED_MCP_TOOLS


def test_the_index_answers_with_a_place_and_opens_no_source_file(session, run, monkeypatch):
    opened: list[str] = []
    real = Path.read_text

    def watch(self, *args, **kwargs):
        opened.append(self.name)
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", watch)
    reply = call(session, run, query="thing_1")

    assert reply["candidates"] == [
        {"path": "pkg/f1.py", "line": 1, "name": "pkg.f1.thing_1", "what": "function"}
    ]
    assert reply["index_state"] == "matches"
    assert not [name for name in opened if name.endswith(".py")]
    assert reply["documents_remaining"] == DOCUMENT_BUDGET
    (row,) = ledger(session)
    assert (row.run_id, row.step, row.documents_granted) == (run.id, RetrievalStep.INDEX, 0)


def test_a_path_answers_with_its_outline(session, run):
    reply = call(session, run, query="./pkg/f2.py")
    assert [found["name"] for found in reply["candidates"]] == ["pkg.f2.thing_2"]


@pytest.fixture
def unindexed_run(session, make_run, repo):
    """A run in the same tree with NO map built for it.

    Added by lg-code-knowledge-1146: since criterion 9 the AGENTS.md task
    table is consulted only where the index read established nothing, so the
    arm that still reaches it needs a checkout with no partition.
    """
    run = make_run()
    run.start_repo_path = str(repo)
    session.add(run)
    session.commit()
    return run


def test_a_task_in_words_reaches_the_repositorys_own_map(session, unindexed_run):
    """Migrated by lg-code-knowledge-1146, criterion 9, assertion UNCHANGED.

    What moved is which checkout it runs against. `find_candidates` now spends
    the AGENTS.md task table only where `MapRead.outcome` says the read
    established nothing; a CURRENT index that does not hold the query has
    answered, and guessing from the task table on top of an answer is the
    collapse that criterion exists to stop. A checkout with no partition is
    exactly that "established nothing", and AGENTS.md is the only answer
    there is.

    **The cost this records.** On a checkout whose index IS current — every
    healthy repository, most of the time — a task asked in words now gets no
    task-table answer at all, because a phrase is never a symbol name and the
    index therefore "answers" every one of them with zero rows. Criterion 9
    names that trade and `test_symbol_map_read_outcome.py
    ::test_a_fresh_index_with_no_such_symbol_does_not_spend_the_fallback`
    pins it; it is raised as an operator question rather than decided here.
    """
    reply = call(session, unindexed_run, query="where is the migration registry")
    assert reply["candidates"] == [
        {"path": "pkg/f0.py", "line": 0, "name": "", "what": "Migration registry"}
    ]


def test_a_name_the_index_does_not_hold_suggests_near_ones(session, run):
    reply = call(session, run, query="thing_11")
    assert reply["candidates"] == []
    assert "thing_1" in reply["did_you_mean"]


def test_more_matches_than_fit_are_counted(session, run, monkeypatch):
    monkeypatch.setattr(retrieval_budget, "MAX_CANDIDATES", 0)
    assert call(session, run, query="thing_1")["omitted"] == 1


def test_no_more_than_the_budget_is_ever_returned(session, run):
    first = call(session, run, read=files(*range(DOCUMENT_BUDGET + 2)))
    assert [doc["path"] for doc in first["documents"]] == files(*range(DOCUMENT_BUDGET))
    assert first["documents"][0]["text"] == "def thing_0():\n    return 0\n"
    assert first["refused"] == files(DOCUMENT_BUDGET, DOCUMENT_BUDGET + 1)
    assert first["documents_remaining"] == 0

    again = call(session, run, read=files(0))
    assert (again["documents"], again["refused"]) == ([], files(0))
    assert "sed -n" in again["note"]
    assert [(r.documents_granted, r.documents_refused) for r in ledger(session)] == [
        (DOCUMENT_BUDGET, 2),
        (0, 1),
    ]


def test_reads_at_the_same_moment_cannot_overspend(session, run, isolated_db):
    """Each call has its own session, as each MCP request does."""
    together = Barrier(DOCUMENT_BUDGET + 2)

    def read(number: int) -> int:
        with Session(isolated_db) as own:
            together.wait()
            return len(call(own, run_ref, read=files(number))["documents"])

    run_ref = AgentRun(id=run.id, run_code="", workspace_id="", agent_id="", stage_key="")
    with ThreadPoolExecutor(DOCUMENT_BUDGET + 2) as pool:
        granted = list(pool.map(read, range(DOCUMENT_BUDGET + 2)))
    assert sum(granted) == DOCUMENT_BUDGET


def test_the_budget_is_each_runs_own(session, run, make_run):
    call(session, run, read=files(*range(DOCUMENT_BUDGET)))
    other = make_run()
    other.start_repo_path = run.start_repo_path
    session.add(other)
    session.commit()
    assert len(call(session, other, read=files(0))["documents"]) == 1


def test_a_path_that_returns_nothing_costs_nothing(session, run, repo, tmp_path):
    (tmp_path / "secret.txt").write_text("outside the checkout")
    (repo / "blob.bin").write_bytes(b"\xff\xfe\x00")
    asked = ["pkg/missing.py", "../secret.txt", str(tmp_path / "secret.txt"), "blob.bin", "pkg"]
    reply = call(session, run, read=asked)
    assert (reply["documents"], reply["unreadable"]) == ([], asked)
    assert reply["documents_remaining"] == DOCUMENT_BUDGET


def test_a_repeated_path_is_charged_once(session, run):
    reply = call(session, run, read=files(0, 0))
    assert reply["documents_remaining"] == DOCUMENT_BUDGET - 1


def test_files_too_big_to_share_a_reply_are_deferred_uncharged(session, run, repo):
    for name in ("big1.txt", "big2.txt"):
        (repo / name).write_text("x" * (MAX_DOCUMENT_CHARS - 10))
    (repo / "huge.txt").write_text("line\n" * MAX_DOCUMENT_CHARS)
    reply = call(session, run, read=["big1.txt", "big2.txt"])
    assert ([doc["path"] for doc in reply["documents"]], reply["deferred"]) == (
        ["big1.txt"],
        ["big2.txt"],
    )
    assert reply["documents_remaining"] == DOCUMENT_BUDGET - 1

    (huge,) = call(session, run, read=["huge.txt"])["documents"]
    assert huge["truncated"] and huge["lines"] == MAX_DOCUMENT_CHARS


def test_a_caller_with_no_run_gets_no_unmetered_documents(session, run):
    with pytest.raises(ValueError, match="no document budget to charge"):
        call(session, None, read=files(0))
    assert ledger(session) == []


@pytest.mark.parametrize("arguments", [{}, {"query": "x", "read": ["a"]}])
def test_a_call_takes_one_step(session, run, arguments):
    with pytest.raises(ValueError, match="not both"):
        call(session, run, **arguments)
