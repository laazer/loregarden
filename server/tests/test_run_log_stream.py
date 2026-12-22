import json
from unittest import mock

import pytest
from loregarden.models.domain import Artifact, RunStatus, Ticket
from loregarden.services.artifact_service import load_run_log
from loregarden.services.runs.run_log_stream import RunLogStreamer, format_stream_payload
from loregarden.services.seed import seed_database
from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool
from tests.factories import make_agent_run


def test_format_stream_payload_assistant_text():
    payload = {
        "type": "assistant",
        "message": {"content": [{"type": "text", "text": "Planning the implementation"}]},
    }
    assert format_stream_payload(payload) == ("OUT", "Planning the implementation")


def test_format_stream_payload_codex_json_events():
    assert format_stream_payload({"type": "thread.started", "thread_id": "abc"}) == (
        "SYS",
        "codex thread · abc",
    )
    assert format_stream_payload(
        {
            "type": "item.started",
            "item": {"type": "command_execution", "command": "pytest -q"},
        }
    ) == ("TOOL", "$ pytest -q")
    assert format_stream_payload(
        {
            "type": "item.completed",
            "item": {"type": "agent_message", "text": "Done."},
        }
    ) == ("OUT", "Done.")
    assert format_stream_payload(
        {
            "type": "turn.completed",
            "usage": {"input_tokens": 10, "output_tokens": 4},
        }
    ) == ("SYS", "codex turn done · in=10 out=4")
    # A read-only command that succeeded keeps its shape, not its contents.
    assert format_stream_payload(
        {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "command": "ls",
                "status": "completed",
                "aggregated_output": "a\nb\n",
            },
        }
    ) == ("TOOL", "$ ls · completed · 2 lines, 3 B")
    # A command whose output is the finding keeps the body.
    assert format_stream_payload(
        {
            "type": "item.completed",
            "item": {
                "type": "command_execution",
                "command": "pytest -q",
                "status": "failed",
                "aggregated_output": "1 failed\n",
            },
        }
    ) == ("TOOL", "$ pytest -q · failed\n1 failed")


def test_run_log_streamer_updates_cmd_after_bootstrap():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    import loregarden.services.runs.run_log_stream as stream_mod

    original_engine = stream_mod.engine
    stream_mod.engine = engine
    try:
        with Session(engine) as session:
            seed_database(session)
            ticket = session.exec(select(Ticket).limit(1)).first()
            assert ticket

            make_agent_run(
                session,
                run_id="run_cmd",
                run_code="run_cmd",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            bootstrap = RunLogStreamer(
                run_id="run_cmd",
                ticket_id=ticket.id,
                run_code="run_cmd",
                agent_id="static_qa",
                skill_name="run_tests",
            )
            bootstrap.start("Queuing agent…")

            make_agent_run(
                session,
                run_id="run_cmd",
                run_code="run_cmd",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            executor = RunLogStreamer(
                run_id="run_cmd",
                ticket_id=ticket.id,
                run_code="run_cmd",
                agent_id="static_qa",
                skill_name="run_tests",
            )
            executor.start("claude -p execute tests")

            artifact = session.exec(
                select(Artifact).where(Artifact.run_id == "run_cmd", Artifact.kind == "log")
            ).first()
            assert artifact is not None
            content = load_run_log(session, artifact.run_id)
            cmd_lines = [line for line in content["lines"] if line["tag"] == "CMD"]
            assert cmd_lines
            assert cmd_lines[-1]["text"] == "claude -p execute tests"
    finally:
        stream_mod.engine = original_engine


def test_run_log_streamer_accumulates_stream_deltas():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    import loregarden.services.runs.run_log_stream as stream_mod

    original_engine = stream_mod.engine
    stream_mod.engine = engine
    try:
        with Session(engine) as session:
            seed_database(session)
            ticket = session.exec(select(Ticket).limit(1)).first()
            assert ticket

            make_agent_run(
                session,
                run_id="run_stream",
                run_code="run_stream",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            streamer = RunLogStreamer(
                run_id="run_stream",
                ticket_id=ticket.id,
                run_code="run_stream",
                agent_id="static_qa",
                skill_name="run_tests",
            )
            streamer.append_stream_line(
                json.dumps({"type": "content_block_delta", "delta": {"text": "Hello "}})
            )
            streamer.append_stream_line(
                json.dumps({"type": "content_block_delta", "delta": {"text": "world"}})
            )
            streamer.append_stream_line(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {"content": [{"type": "text", "text": "Hello world"}]},
                    }
                )
            )

            artifact = session.exec(
                select(Artifact).where(Artifact.run_id == "run_stream", Artifact.kind == "log")
            ).first()
            assert artifact is not None
            content = load_run_log(session, artifact.run_id)
            out_lines = [line for line in content["lines"] if line["tag"] == "OUT"]
            assert out_lines
            assert out_lines[-1]["text"] == "Hello world"
            assert content["live"] == "Hello world"
    finally:
        stream_mod.engine = original_engine


def test_run_log_streamer_coalesces_cursor_partial_assistant_tokens():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    import loregarden.services.runs.run_log_stream as stream_mod

    original_engine = stream_mod.engine
    stream_mod.engine = engine
    try:
        with Session(engine) as session:
            seed_database(session)
            ticket = session.exec(select(Ticket).limit(1)).first()
            assert ticket

            first = (
                "I need to take a closer look at the code before deciding how "
                "startup recovery should work."
            )
            remainder = " Then I will inspect the tests."
            complete = first + remainder
            make_agent_run(
                session,
                run_id="run_cursor_partial",
                run_code="run_cursor_partial",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            streamer = RunLogStreamer(
                run_id="run_cursor_partial",
                ticket_id=ticket.id,
                run_code="run_cursor_partial",
                agent_id="planner",
                skill_name="plan",
                partial_output=True,
            )
            for index, token in enumerate(complete.split(" ")):
                prefix = "" if index == 0 else " "
                streamer.append_stream_line(
                    json.dumps(
                        {
                            "type": "assistant",
                            "message": {"content": [{"type": "text", "text": f"{prefix}{token}"}]},
                        }
                    )
                )

            artifact = session.exec(
                select(Artifact).where(
                    Artifact.run_id == "run_cursor_partial", Artifact.kind == "log"
                )
            ).first()
            assert artifact is not None
            content = load_run_log(session, artifact.run_id)
            out_lines = [line for line in content["lines"] if line["tag"] == "OUT"]
            assert [line["text"] for line in out_lines] == [first]
            assert content["live"] == remainder.strip()

            streamer.append_stream_line(json.dumps({"type": "result", "result": complete}))
            session.refresh(artifact)
            content = load_run_log(session, artifact.run_id)
            out_lines = [line for line in content["lines"] if line["tag"] == "OUT"]
            assert [line["text"] for line in out_lines] == [first, remainder.strip()]
            assert content["live"] is None
    finally:
        stream_mod.engine = original_engine


def test_run_log_streamer_coalesces_cursor_thinking_deltas():
    """Cursor stream-partial-output emits thinking subtype=delta token events.

    These used to fall through format_stream_payload's generic text handler and
    flush one OUT line per word. They coalesce now, and land under THINK — the
    channel that says this is the model reasoning, not its answer.
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    import loregarden.services.runs.run_log_stream as stream_mod

    original_engine = stream_mod.engine
    stream_mod.engine = engine
    try:
        with Session(engine) as session:
            seed_database(session)
            ticket = session.exec(select(Ticket).limit(1)).first()
            assert ticket

            title_chunk = "**Organizing ticket processes**\n\nI"
            body = "need to start with the MCP ticket. Is there a workflow module already embedded?"
            make_agent_run(
                session,
                run_id="run_cursor_thinking",
                run_code="run_cursor_thinking",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            streamer = RunLogStreamer(
                run_id="run_cursor_thinking",
                ticket_id=ticket.id,
                run_code="run_cursor_thinking",
                agent_id="planner",
                skill_name="plan",
                partial_output=True,
            )
            # First delta includes the thinking title + paragraph break + first word,
            # matching real cursor-agent stream-json.
            deltas = [
                title_chunk,
                " need",
                " to",
                " start",
                " with",
                " the",
                " MCP",
                " ticket",
                ".",
                " Is",
                " there",
                " a",
                " workflow",
                " module",
                " already",
                " embedded",
                "?",
            ]
            for text in deltas:
                streamer.append_stream_line(
                    json.dumps({"type": "thinking", "subtype": "delta", "text": text})
                )

            artifact = session.exec(
                select(Artifact).where(
                    Artifact.run_id == "run_cursor_thinking", Artifact.kind == "log"
                )
            ).first()
            assert artifact is not None
            content = load_run_log(session, artifact.run_id)
            think_texts = [line["text"] for line in content["lines"] if line["tag"] == "THINK"]
            assert think_texts == [title_chunk, body]
            assert not any(line["tag"] == "OUT" for line in content["lines"])
            assert not any(text in {"need", "to", "start", "MCP"} for text in think_texts)
            assert content["live"] is None

            streamer.append_stream_line(json.dumps({"type": "thinking", "subtype": "completed"}))
            session.refresh(artifact)
            content = load_run_log(session, artifact.run_id)
            think_texts = [line["text"] for line in content["lines"] if line["tag"] == "THINK"]
            assert think_texts == [title_chunk, body]
            assert content["live"] is None
    finally:
        stream_mod.engine = original_engine


def test_format_stream_payload_ignores_thinking_deltas():
    assert format_stream_payload({"type": "thinking", "subtype": "delta", "text": " need"}) is None


def test_run_log_streamer_drops_repeated_cursor_message_snapshot():
    """Cursor closes a partial-output message by re-emitting it whole.

    The token deltas already streamed it, so appending the snapshot printed every
    assistant message twice.
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    import loregarden.services.runs.run_log_stream as stream_mod

    original_engine = stream_mod.engine
    stream_mod.engine = engine
    try:
        with Session(engine) as session:
            seed_database(session)
            ticket = session.exec(select(Ticket).limit(1)).first()
            assert ticket

            message = "Plan attached as artifact abc123. No files changed."
            make_agent_run(
                session,
                run_id="run_snapshot",
                run_code="run_snapshot",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            streamer = RunLogStreamer(
                run_id="run_snapshot",
                ticket_id=ticket.id,
                run_code="run_snapshot",
                agent_id="planner",
                skill_name="plan",
                partial_output=True,
            )

            def assistant(text: str) -> str:
                return json.dumps(
                    {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}
                )

            for index, token in enumerate(message.split(" ")):
                streamer.append_stream_line(assistant(token if index == 0 else f" {token}"))
            # cursor's terminal snapshot for the same message
            streamer.append_stream_line(assistant(message))
            streamer.append_stream_line(json.dumps({"type": "result", "result": message}))

            artifact = session.exec(
                select(Artifact).where(Artifact.run_id == "run_snapshot", Artifact.kind == "log")
            ).first()
            assert artifact is not None
            content = load_run_log(session, artifact.run_id)
            out_text = "".join(line["text"] for line in content["lines"] if line["tag"] == "OUT")
            assert out_text.count("Plan attached as artifact") == 1
            assert out_text == message
    finally:
        stream_mod.engine = original_engine


def test_run_log_streamer_finalize_is_idempotent():
    """The executor and run_completion both finalize the same run.

    The second call must not append a second terminal marker or repeat stderr.
    """
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    import loregarden.services.runs.run_log_stream as stream_mod

    original_engine = stream_mod.engine
    stream_mod.engine = engine
    try:
        with Session(engine) as session:
            seed_database(session)
            ticket = session.exec(select(Ticket).limit(1)).first()
            assert ticket

            make_agent_run(
                session,
                run_id="run_finalize",
                run_code="run_finalize",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            streamer = RunLogStreamer(
                run_id="run_finalize",
                ticket_id=ticket.id,
                run_code="run_finalize",
                agent_id="planner",
                skill_name="plan",
            )
            streamer.start("cursor-agent agent -p")
            streamer.finalize(status=RunStatus.FAILED, stderr="boom")

            make_agent_run(
                session,
                run_id="run_finalize",
                run_code="run_finalize",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            second = RunLogStreamer(
                run_id="run_finalize",
                ticket_id=ticket.id,
                run_code="run_finalize",
                agent_id="planner",
                skill_name="plan",
            )
            second._hydrate()
            second.finalize(status=RunStatus.FAILED, stderr="boom")

            artifact = session.exec(
                select(Artifact).where(Artifact.run_id == "run_finalize", Artifact.kind == "log")
            ).first()
            assert artifact is not None
            content = load_run_log(session, artifact.run_id)
            tags = [line["tag"] for line in content["lines"]]
            assert tags.count("FAIL") == 1
            assert [line["text"] for line in content["lines"] if line["tag"] == "ERR"] == ["boom"]
    finally:
        stream_mod.engine = original_engine


def test_run_log_streamer_persists_live_log():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    import loregarden.services.runs.run_log_stream as stream_mod

    original_engine = stream_mod.engine
    stream_mod.engine = engine
    try:
        with Session(engine) as session:
            seed_database(session)
            ticket = session.exec(select(Ticket).limit(1)).first()
            assert ticket

            make_agent_run(
                session,
                run_id="run_test",
                run_code="run_test",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            streamer = RunLogStreamer(
                run_id="run_test",
                ticket_id=ticket.id,
                run_code="run_test",
                agent_id="planner",
                skill_name="plan",
            )
            streamer.start("claude -p hello")
            streamer.append("OUT", "first line", force=True)
            streamer.set_live("thinking…")

            artifact = session.exec(
                select(Artifact).where(Artifact.run_id == "run_test", Artifact.kind == "log")
            ).first()
            assert artifact is not None
            content = load_run_log(session, artifact.run_id)
            assert content["live"] == "thinking…"
            assert any(line["text"] == "first line" for line in content["lines"])
    finally:
        stream_mod.engine = original_engine


def test_run_log_streamer_keeps_buffer_on_non_json_line():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    import loregarden.services.runs.run_log_stream as stream_mod

    original_engine = stream_mod.engine
    stream_mod.engine = engine
    try:
        with Session(engine) as session:
            seed_database(session)
            ticket = session.exec(select(Ticket).limit(1)).first()
            assert ticket

            make_agent_run(
                session,
                run_id="run_mixed",
                run_code="run_mixed",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            streamer = RunLogStreamer(
                run_id="run_mixed",
                ticket_id=ticket.id,
                run_code="run_mixed",
                agent_id="static_qa",
                skill_name="run_tests",
            )
            streamer.append_stream_line(
                json.dumps({"type": "content_block_delta", "delta": {"text": "Hello world. "}})
            )
            streamer.append_stream_line("plain stderr note")

            artifact = session.exec(
                select(Artifact).where(Artifact.run_id == "run_mixed", Artifact.kind == "log")
            ).first()
            assert artifact is not None
            content = load_run_log(session, artifact.run_id)
            out_lines = [line for line in content["lines"] if line["tag"] == "OUT"]
            assert out_lines
            assert out_lines[0]["text"] == "Hello world."
            assert out_lines[-1]["text"] == "plain stderr note"
    finally:
        stream_mod.engine = original_engine


def test_run_log_streamer_assistant_does_not_truncate_delta_buffer():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    import loregarden.services.runs.run_log_stream as stream_mod

    original_engine = stream_mod.engine
    stream_mod.engine = engine
    try:
        with Session(engine) as session:
            seed_database(session)
            ticket = session.exec(select(Ticket).limit(1)).first()
            assert ticket

            long_text = "### Verified\n- item one\n- item two\n- item three"
            make_agent_run(
                session,
                run_id="run_assistant",
                run_code="run_assistant",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            streamer = RunLogStreamer(
                run_id="run_assistant",
                ticket_id=ticket.id,
                run_code="run_assistant",
                agent_id="static_qa",
                skill_name="run_tests",
            )
            for chunk in ["### Verified\n", "- item one\n", "- item two\n", "- item three"]:
                streamer.append_stream_line(
                    json.dumps({"type": "content_block_delta", "delta": {"text": chunk}})
                )
            streamer.append_stream_line(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {"content": [{"type": "text", "text": "### Verified"}]},
                    }
                )
            )

            artifact = session.exec(
                select(Artifact).where(Artifact.run_id == "run_assistant", Artifact.kind == "log")
            ).first()
            assert artifact is not None
            content = load_run_log(session, artifact.run_id)
            out_lines = [line for line in content["lines"] if line["tag"] == "OUT"]
            assert out_lines
            assert out_lines[-1]["text"] == long_text
    finally:
        stream_mod.engine = original_engine


def test_run_log_streamer_persists_long_output():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    import loregarden.services.runs.run_log_stream as stream_mod

    original_engine = stream_mod.engine
    stream_mod.engine = engine
    try:
        with Session(engine) as session:
            seed_database(session)
            ticket = session.exec(select(Ticket).limit(1)).first()
            assert ticket

            long_text = "x" * 5000
            make_agent_run(
                session,
                run_id="run_long",
                run_code="run_long",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            streamer = RunLogStreamer(
                run_id="run_long",
                ticket_id=ticket.id,
                run_code="run_long",
                agent_id="static_qa",
                skill_name="run_tests",
            )
            streamer.append_stream_line(
                json.dumps({"type": "content_block_delta", "delta": {"text": long_text}})
            )
            streamer.finalize(status=RunStatus.SUCCEEDED)

            artifact = session.exec(
                select(Artifact).where(Artifact.run_id == "run_long", Artifact.kind == "log")
            ).first()
            assert artifact is not None
            content = load_run_log(session, artifact.run_id)
            out_text = "".join(line["text"] for line in content["lines"] if line["tag"] == "OUT")
            assert out_text == long_text
    finally:
        stream_mod.engine = original_engine


def test_assistant_message_separates_reasoning_from_answer():
    """Thinking and text used to be joined into one OUT line.

    Every reader downstream then had to treat reasoning as output — including
    `extract_triage_reply`, which showed it to the operator as the reply.
    """
    assert format_stream_payload(
        {
            "type": "assistant",
            "message": {"content": [{"thinking": "Weighing two options."}]},
        }
    ) == ("THINK", "Weighing two options.")
    assert format_stream_payload(
        {
            "type": "assistant",
            "message": {
                "content": [
                    {"thinking": "Weighing two options."},
                    {"text": "Picked the second."},
                ]
            },
        }
    ) == ("OUT", "Picked the second.")


def test_content_block_delta_separates_reasoning_from_answer():
    assert format_stream_payload({"type": "content_block_delta", "delta": {"thinking": "hm"}}) == (
        "THINK",
        "hm",
    )
    assert format_stream_payload({"type": "content_block_delta", "delta": {"text": "hi"}}) == (
        "OUT",
        "hi",
    )


def test_thinking_and_answer_in_one_message_land_on_their_own_channels():
    """A message carrying both used to write the answer under whichever tag the
    buffer happened to be holding."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    import loregarden.services.runs.run_log_stream as stream_mod

    original_engine = stream_mod.engine
    stream_mod.engine = engine
    try:
        with Session(engine) as session:
            seed_database(session)
            ticket = session.exec(select(Ticket).limit(1)).first()
            assert ticket
            make_agent_run(
                session,
                run_id="run_mixed",
                run_code="run_mixed",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            streamer = RunLogStreamer(
                run_id="run_mixed",
                ticket_id=ticket.id,
                run_code="run_mixed",
                agent_id="planner",
                skill_name="plan",
                partial_output=True,
            )
            streamer.append_stream_line(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "content": [
                                {"thinking": "Two options, and the second is cheaper."},
                                {"text": "Taking the second option."},
                            ]
                        },
                    }
                )
            )
            streamer.finalize(status=RunStatus.SUCCEEDED)

            artifact = session.exec(
                select(Artifact).where(Artifact.run_id == "run_mixed", Artifact.kind == "log")
            ).first()
            assert artifact is not None
            lines = load_run_log(session, artifact.run_id)["lines"]
            assert [line["text"] for line in lines if line["tag"] == "THINK"] == [
                "Two options, and the second is cheaper."
            ]
            assert [line["text"] for line in lines if line["tag"] == "OUT"] == [
                "Taking the second option."
            ]
    finally:
        stream_mod.engine = original_engine


def test_user_event_logs_a_tool_result_not_a_python_repr():
    """`{'role': 'user', ...}` used to reach the log through `str()` on a dict.

    Measured over 300 run logs that was 1.6M characters — a third of the whole
    corpus — in the one shape neither a reader nor a JSON parser can take.
    """
    line = format_stream_payload(
        {
            "type": "user",
            "message": {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "toolu_1",
                        "content": [{"type": "text", "text": '{"ticket_id": "abc"}'}],
                    }
                ],
            },
        }
    )
    assert line == ("TOOL", 'result\n{"ticket_id": "abc"}')


def test_user_event_records_the_prompt_by_size():
    """The opening prompt is the run's input, and rebuildable from the ticket."""
    line = format_stream_payload(
        {
            "type": "user",
            "message": {"role": "user", "content": [{"type": "text", "text": "x" * 2048}]},
        }
    )
    assert line == ("SYS", "prompt · 2.0 KB")


def test_user_event_reads_a_string_tool_result():
    line = format_stream_payload(
        {
            "type": "user",
            "message": {
                "content": [{"type": "tool_result", "tool_use_id": "t", "content": "a.ts\nb.ts"}]
            },
        }
    )
    assert line == ("TOOL", "result\na.ts\nb.ts")


def test_an_uncharacterised_envelope_is_dropped_rather_than_stringified():
    """A container reaching the fallback is an event nobody has modelled. Its
    `repr` is not a reading of it, so there is nothing to log."""
    assert format_stream_payload({"type": "mystery", "message": {"role": "user"}}) is None
    assert format_stream_payload({"type": "mystery", "text": ["a", "b"]}) is None
    # A string still comes through: an uncharacterised *text* stream is worth
    # keeping verbatim.
    assert format_stream_payload({"type": "mystery", "text": "raw"}) == ("OUT", "raw")


def test_run_log_streamer_logs_each_tool_call_after_the_text_that_led_to_it():
    """Claude runs logged results only; the call that produced them was dropped."""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)

    import loregarden.services.runs.run_log_stream as stream_mod

    original_engine = stream_mod.engine
    stream_mod.engine = engine
    try:
        with Session(engine) as session:
            seed_database(session)
            ticket = session.exec(select(Ticket).limit(1)).first()
            assert ticket
            make_agent_run(
                session,
                run_id="run_calls",
                run_code="run_calls",
                ticket_id=ticket.id,
                workspace_id=ticket.workspace_id,
            )
            streamer = RunLogStreamer(
                run_id="run_calls",
                ticket_id=ticket.id,
                run_code="run_calls",
                agent_id="static_qa",
                skill_name="run_tests",
            )
            streamer.append_stream_line(
                json.dumps(
                    {
                        "type": "assistant",
                        "message": {
                            "content": [
                                {"type": "text", "text": "Reading it."},
                                {
                                    "type": "tool_use",
                                    "name": "Read",
                                    "input": {"file_path": "/r/a/b.py"},
                                },
                            ]
                        },
                    }
                )
            )
            streamer.finalize(status=RunStatus.SUCCEEDED)
            content = load_run_log(session, "run_calls")
            pairs = [(line["tag"], line["text"]) for line in content["lines"]]
            assert pairs.index(("OUT", "Reading it.")) < pairs.index(
                ("TOOL", "call · Read · a/b.py")
            )
    finally:
        stream_mod.engine = original_engine


# --- the closing `result` event ---------------------------------------------------


class _Stream:
    """A streamer on a throwaway database, read back the way the run log is."""

    def __init__(self, session: Session, ticket: Ticket, *, partial_output: bool) -> None:
        self.session = session
        make_agent_run(
            session,
            run_id="run_result",
            run_code="run_result",
            ticket_id=ticket.id,
            workspace_id=ticket.workspace_id,
        )
        self.streamer = RunLogStreamer(
            run_id="run_result",
            ticket_id=ticket.id,
            run_code="run_result",
            agent_id="planner",
            skill_name="plan",
            partial_output=partial_output,
        )

    def send(self, payload: dict) -> None:
        self.streamer.append_stream_line(json.dumps(payload))

    def token(self, text: str) -> None:
        self.send({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}})

    def result(self, result) -> None:
        self.send({"type": "result", "result": result})

    def lines(self, tag: str) -> list[str]:
        # No log at all is what a run that has written nothing yet reads back.
        content = load_run_log(self.session, "run_result") or {"lines": []}
        return [line["text"] for line in content["lines"] if line["tag"] == tag]

    def live(self):
        return load_run_log(self.session, "run_result")["live"]


@pytest.fixture(name="stream_db")
def stream_db_fixture():
    import loregarden.services.runs.run_log_stream as stream_mod

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    with mock.patch.object(stream_mod, "engine", engine), Session(engine) as session:
        seed_database(session)
        ticket = session.exec(select(Ticket).limit(1)).first()
        assert ticket
        yield session, ticket


@pytest.fixture(name="partial")
def partial_fixture(stream_db):
    return _Stream(*stream_db, partial_output=True)


@pytest.fixture(name="whole")
def whole_fixture(stream_db):
    return _Stream(*stream_db, partial_output=False)


def test_a_partial_result_adds_only_what_the_tokens_had_not_shown(partial):
    partial.token("Hello")
    partial.token(" there")
    partial.result("Hello there, and the rest")

    assert partial.lines("OUT") == ["Hello there, and the rest"]
    assert partial.live() is None


def test_a_partial_result_that_is_not_the_streamed_text_adds_nothing(partial):
    partial.token("Hello")
    partial.token(" there")
    partial.result("Something else entirely")

    assert partial.lines("OUT") == ["Hello there"]


def test_each_partial_message_starts_fresh_after_its_result(partial):
    partial.token("Same words")
    partial.result("Same words")
    partial.token("Same words")
    partial.token(" again")
    partial.result("Same words again, finished")

    assert partial.lines("OUT") == ["Same words", "Same words again, finished"]


def test_a_result_repeating_the_streamed_deltas_is_written_once(whole):
    for word in ("Final", " answer"):
        whole.send({"type": "content_block_delta", "delta": {"text": word}})
    assert whole.live() == "Final answer"

    whole.result("  Final answer  ")

    assert whole.lines("OUT") == ["Final answer"]
    assert whole.live() is None


@pytest.mark.parametrize(
    "result", [{"text": "From a dict"}, {"output": "From a dict"}], ids=["text", "output"]
)
def test_a_dict_result_writes_its_text(whole, result):
    whole.result(result)
    assert whole.lines("OUT") == ["From a dict"]


@pytest.mark.parametrize(
    "result", [{}, {"text": ""}, "   ", None], ids=["empty", "blank", "ws", "none"]
)
def test_a_result_with_no_text_writes_no_output(whole, result):
    whole.result(result)
    assert whole.lines("OUT") == []


def test_reasoning_buffered_when_the_result_arrives_keeps_its_channel(whole):
    whole.send({"type": "content_block_delta", "delta": {"thinking": "Weighing it"}})
    whole.result({})

    assert whole.lines("THINK") == ["Weighing it"]
    assert whole.lines("OUT") == []
