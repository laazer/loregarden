"""`agent_runs.stdout` is stored compacted and bounded (lg-workflow-integrity-3066)."""

from __future__ import annotations

import json

import pytest
from loregarden.core.transcript_compaction import (
    MAX_STRING_CHARS,
    MAX_TRANSCRIPT_BYTES,
    compact_transcript,
)
from loregarden.db.session import JOURNAL_SIZE_LIMIT_BYTES
from loregarden.models.domain import AgentRun, RunStatus
from loregarden.services.artifact_service import extract_pytest_sections_from_stream_json
from loregarden.services.invariants import run_invariant
from loregarden.services.stages.stage_report import final_agent_message, result_envelope
from loregarden.services.transcript_invariant import (
    REPAIR_BATCH,
    STORED_TRANSCRIPTS_ARE_BOUNDED,
    oversized_transcripts,
)
from loregarden.testing.factories import make_agent_run, make_workspace
from sqlalchemy import insert, text, update
from sqlmodel import Session, create_engine

PYTEST_SUMMARY = "===== 41 passed, 2 failed in 3.21s ====="
REPORT = '{"status": "pass", "summary": "' + "r" * 30_000 + '"}'


def _line(event: dict) -> str:
    return json.dumps(event, separators=(",", ":"))


def _bash_call(tool_id: str, command: str) -> str:
    return _line(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"type": "text", "text": "Running the suite. " + "t" * 25_000},
                    {
                        "type": "tool_use",
                        "id": tool_id,
                        "name": "Bash",
                        "input": {"command": command},
                    },
                ]
            },
        }
    )


def _write_call(tool_id: str, path: str, body: str) -> str:
    return _line(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {
                        "type": "tool_use",
                        "id": tool_id,
                        "name": "Write",
                        "input": {"file_path": path, "content": body},
                    }
                ]
            },
        }
    )


def _tool_result(tool_id: str, output: str) -> str:
    return _line(
        {
            "type": "user",
            "message": {
                "content": [{"type": "tool_result", "tool_use_id": tool_id, "content": output}]
            },
            "tool_use_result": {"stdout": output, "stderr": ""},
        }
    )


def _delta(token: str) -> str:
    return _line(
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "delta": {"type": "text_delta", "text": token},
            },
        }
    )


def _result() -> str:
    return _line(
        {"type": "result", "subtype": "success", "result": REPORT, "usage": {"input_tokens": 7}}
    )


def _transcript(*, tool_calls: int = 3, output_chars: int = 200_000) -> str:
    """A claude stream-json transcript with the shape measured on the live database."""
    lines = [_line({"type": "system", "subtype": "init"})]
    for n in range(tool_calls):
        tool_id = f"toolu_{n}"
        lines += [_delta("tok") for _ in range(20)]
        lines.append(_bash_call(tool_id, "uv run pytest -q"))
        output = "tests/test_a.py::test_x PASSED\n" + "x" * output_chars + "\n" + PYTEST_SUMMARY
        lines.append(_tool_result(tool_id, output))
    lines.append(_write_call("toolu_w", "server/loregarden/new_module.py", "y" * 100_000))
    lines.append(_tool_result("toolu_w", "File created"))
    lines.append(_result())
    return "\n".join(lines)


def _events(text_: str) -> list[dict]:
    events = []
    for line in text_.splitlines():
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except ValueError:
                continue
    return events


# -- what compaction keeps and cuts -------------------------------------------


def test_stream_deltas_and_the_tool_use_result_echo_are_dropped():
    compacted = _events(compact_transcript(_transcript()))
    assert not [e for e in compacted if e["type"] == "stream_event"]
    assert not [e for e in compacted if "tool_use_result" in e]


def test_long_tool_output_keeps_its_head_and_its_tail():
    compacted = _events(compact_transcript(_transcript()))
    results = [
        block["content"]
        for e in compacted
        if e["type"] == "user"
        for block in e["message"]["content"]
    ]
    long_ones = [r for r in results if "PASSED" in r]
    assert long_ones
    for output in long_ones:
        assert len(output) <= MAX_STRING_CHARS
        assert output.startswith("tests/test_a.py::test_x PASSED")
        assert output.endswith(PYTEST_SUMMARY)


def test_the_result_envelope_survives_byte_for_byte():
    original = _transcript()
    compacted = compact_transcript(original)
    assert _result() in compacted.splitlines()
    assert final_agent_message(compacted) == final_agent_message(original) == REPORT
    assert result_envelope(compacted) == result_envelope(original)


def test_assistant_text_is_whole_and_tool_inputs_keep_their_paths():
    compacted = _events(compact_transcript(_transcript()))
    blocks = [b for e in compacted if e["type"] == "assistant" for b in e["message"]["content"]]
    texts = [b["text"] for b in blocks if b["type"] == "text"]
    assert texts and all(len(t) > MAX_STRING_CHARS for t in texts)
    writes = [b["input"] for b in blocks if b["type"] == "tool_use" and b["name"] == "Write"]
    assert writes[0]["file_path"] == "server/loregarden/new_module.py"
    assert len(writes[0]["content"]) <= MAX_STRING_CHARS
    bash = [
        b["input"]["command"] for b in blocks if b["type"] == "tool_use" and b["name"] == "Bash"
    ]
    assert bash == ["uv run pytest -q"] * 3


def test_test_output_is_still_found_in_a_compacted_transcript():
    sections = extract_pytest_sections_from_stream_json(compact_transcript(_transcript()))
    assert [command for command, _ in sections] == ["uv run pytest -q"] * 3
    assert all(PYTEST_SUMMARY in content for _, content in sections)


def test_other_clis_keep_what_they_said_and_lose_long_tool_output():
    said = "z" * 40_000
    codex = "\n".join(
        [
            _line({"type": "item.completed", "item": {"type": "agent_message", "text": said}}),
            _line(
                {
                    "type": "item.completed",
                    "item": {"type": "command_execution", "aggregated_output": "o" * 90_000},
                }
            ),
            "plain " + "p" * 50_000,
        ]
    )
    events = _events(compact_transcript(codex))
    assert events[0]["item"]["text"] == said
    assert len(events[1]["item"]["aggregated_output"]) <= MAX_STRING_CHARS
    assert len(compact_transcript(codex).splitlines()[-1]) <= MAX_STRING_CHARS


def test_an_unchanged_line_is_kept_as_the_cli_wrote_it():
    spaced = '{"type": "system",   "subtype": "init"}'
    assert compact_transcript(spaced) == spaced


@pytest.mark.parametrize("tool_calls", [3, 120])
def test_compaction_is_idempotent(tool_calls):
    once = compact_transcript(_transcript(tool_calls=tool_calls))
    assert compact_transcript(once) == once


def test_a_transcript_over_the_bound_loses_its_middle_and_keeps_its_end():
    original = _transcript(tool_calls=200)
    compacted = compact_transcript(original)
    assert len(compacted.encode("utf-8")) <= MAX_TRANSCRIPT_BYTES
    lines = compacted.splitlines()
    assert lines[0] == _line({"type": "system", "subtype": "init"})
    assert lines[-1] == _result()
    assert any("cut from the middle of the stored transcript" in line for line in lines)


def test_a_result_line_larger_than_the_bound_is_cut_and_stays_cut():
    huge = _line({"type": "result", "result": "q" * (MAX_TRANSCRIPT_BYTES + 10)})
    compacted = compact_transcript(huge)
    assert len(compacted.encode("utf-8")) <= MAX_TRANSCRIPT_BYTES
    assert compact_transcript(compacted) == compacted


def test_empty_and_small_outputs_are_untouched():
    assert compact_transcript("") == ""
    assert compact_transcript("ok\n") == "ok\n"


# -- the guard: every ORM write --------------------------------------------------


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


def _stored(session: Session, run_id: str) -> str:
    return session.exec(
        text("SELECT stdout FROM agent_runs WHERE id = :id"), params={"id": run_id}
    ).one()[0]


def test_every_orm_write_of_stdout_is_compacted_and_bounded(session):
    """Each way the code writes `stdout`: insert, attribute update, Core update and insert."""
    workspace = make_workspace(session)
    raw = _transcript(tool_calls=200)
    compacted = compact_transcript(raw)

    inserted = make_agent_run(session, workspace_id=workspace.id, run_code="R-1", stdout=raw)

    assigned = make_agent_run(session, workspace_id=workspace.id, run_code="R-2")
    assigned.stdout = raw
    session.add(assigned)
    session.commit()

    core_updated = make_agent_run(session, workspace_id=workspace.id, run_code="R-3")
    session.exec(update(AgentRun).where(AgentRun.id == core_updated.id).values(stdout=raw))
    session.commit()

    core_inserted_id = "core-inserted"
    session.exec(
        insert(AgentRun).values(
            id=core_inserted_id,
            run_code="R-5",
            workspace_id=workspace.id,
            agent_id="a",
            skill_name="s",
            stage_key="k",
            status=RunStatus.SUCCEEDED,
            command="",
            stdout=raw,
            stderr="",
        )
    )
    session.commit()

    for run_id in (inserted.id, assigned.id, core_updated.id, core_inserted_id):
        stored = _stored(session, run_id)
        assert stored == compacted
        assert len(stored.encode("utf-8")) <= MAX_TRANSCRIPT_BYTES


# -- the invariant -------------------------------------------------------------


def _bypass(session: Session, run_id: str, value: str) -> None:
    """Write around the column type, as a raw statement or a pre-guard build did."""
    session.exec(
        text("UPDATE agent_runs SET stdout = :v WHERE id = :id"), params={"v": value, "id": run_id}
    )
    session.commit()


def test_the_invariant_finds_an_oversized_settled_transcript_and_compacts_it(session):
    workspace = make_workspace(session)
    raw = _transcript(tool_calls=200)
    settled = make_agent_run(
        session, workspace_id=workspace.id, run_code="R-1", status=RunStatus.SUCCEEDED
    )
    running = make_agent_run(
        session, workspace_id=workspace.id, run_code="R-2", status=RunStatus.RUNNING
    )
    _bypass(session, settled.id, raw)
    _bypass(session, running.id, raw)

    assert [v.subject_id for v in oversized_transcripts(session)] == [settled.id]

    check = run_invariant(session, STORED_TRANSCRIPTS_ARE_BOUNDED)
    assert (check.found, check.repaired) == (1, 1)
    assert _stored(session, settled.id) == compact_transcript(raw)
    assert _stored(session, running.id) == raw
    assert oversized_transcripts(session) == []


def test_a_repair_pass_compacts_at_most_one_batch(session):
    workspace = make_workspace(session)
    oversized = "p" * (MAX_TRANSCRIPT_BYTES + 1)
    for n in range(REPAIR_BATCH + 3):
        run = make_agent_run(
            session, workspace_id=workspace.id, run_code=f"R-{n}", status=RunStatus.FAILED
        )
        _bypass(session, run.id, oversized)

    first = run_invariant(session, STORED_TRANSCRIPTS_ARE_BOUNDED)
    assert (first.found, first.repaired) == (REPAIR_BATCH + 3, REPAIR_BATCH)
    second = run_invariant(session, STORED_TRANSCRIPTS_ARE_BOUNDED)
    assert (second.found, second.repaired) == (3, 3)


# -- the WAL -------------------------------------------------------------------


def test_every_file_connection_limits_its_journal(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'wal.db'}")
    with engine.connect() as conn:
        assert conn.exec_driver_sql("PRAGMA journal_mode").scalar() == "wal"
        assert (
            conn.exec_driver_sql("PRAGMA journal_size_limit").scalar() == JOURNAL_SIZE_LIMIT_BYTES
        )
