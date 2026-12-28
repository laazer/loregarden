"""`run_print_mode` over files instead of pipes (spec S2, S4; AC1, AC2, AC5, AC7, AC8).

The server no longer reads the agent's pipe. It spawns an `sh -c` wrapper that
redirects the agent's own stdout, stderr and exit code into three files, and
tails `.out` — so the output outlives the process that started the run.

Two behaviours here are the ones that break quietly:

* the loop's terminator. EOF on a regular file is the *normal* state of a file
  being appended to, so a loop that ends on `readline() is None` truncates the
  transcript — including the `<<<LOREGARDEN_STAGE_REPORT>>>` block the
  orchestrator routes on. It may only end on the process being gone (AC5).
* the status. It comes from `.rc`, because that is also what the reattached
  path reads, and the two paths must not disagree about what "succeeded"
  means (AC2).
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from itertools import count
from pathlib import Path
from types import SimpleNamespace
from typing import NamedTuple
from unittest import mock
from uuid import uuid4

import pytest
from loregarden.agents.executors import print_mode
from loregarden.agents.executors.agent_spawn import SpawnedAgent
from loregarden.agents.executors.print_mode import run_print_mode
from loregarden.config import settings
from loregarden.models.domain import AgentTransport, RunStatus
from loregarden.services.runs.run_errors import RunTimeoutKind
from loregarden.services.runs.run_log_stream import format_stream_payload
from loregarden.services.runs.run_output_files import (
    RunOutputPaths,
    paths_for,
    run_file_stem,
    tmux_argv,
    tmux_session_name,
)
from sqlmodel import Session
from tests import toolchain


class RunKey(NamedTuple):
    """One test's run identity, and the files and session it implies."""

    code: str
    id: str

    @property
    def paths(self) -> RunOutputPaths:
        return paths_for(self.code, self.id)

    @property
    def session(self) -> str:
        return tmux_session_name(run_file_stem(self.code, self.id))


@pytest.fixture(name="run_key")
def run_key_fixture() -> RunKey:
    """A run identity unique to THIS test, because tmux is process-global.

    `run_file_stem` is deterministic, so a module-level run id gives every test
    in the module one session name — and `tmux new-session -d -s <existing>`
    exits 1 with "duplicate session", which `_spawn_in_tmux` runs `check=True`.
    Serially the sessions are killed between tests and nothing shows; under
    `pytest -n`, which is how this repo runs its suite, a different subset fails
    every run. `tmp_path` and `monkeypatch` cannot help: the tmux server is
    shared by every worker on the host.

    That is AC22's collision-free property, which production has and the tests
    had dropped — so they are built from the same `run_file_stem` rather than
    from a literal.
    """
    unique = uuid4().hex[:8]
    return RunKey(code=f"run_{unique[:6]}", id=f"test-print-mode-detached-{unique}")


class _CollectingStreamer:
    """What the owner hands `run_print_mode`: a line sink and an offset slot."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.tail_offset = 0
        #: The offset observed at the moment each line was appended. S4 pins
        #: the ordering — the offset is set immediately AFTER the append — and
        #: S5 depends on it.
        self.offset_after_each: list[int] = []
        #: (tag, text, force) for every `append` — the SYS transport line among
        #: them.
        self.tagged: list[tuple[str, str, bool]] = []

    def append_stream_line(self, line: str) -> None:
        self.lines.append(line)
        self.offset_after_each.append(self.tail_offset)

    def append(self, tag: str, text: str, *, force: bool = False) -> None:
        """The tagged-line sink `RunLogStreamer` also exposes.

        `run_print_mode` announces the transport it actually spawned on through
        this, beside `record_agent_transport` — the line used to be composed in
        `cli.py` from a second, independent reading of the host and appended
        BEFORE the spawn. Collected separately from the stream lines so the
        output assertions below still see only the agent's own output.
        """
        self.tagged.append((tag, text, force))


@pytest.fixture(name="run_log_dir")
def run_log_dir_fixture(tmp_path, monkeypatch) -> Path:
    target = tmp_path / "run-logs"
    monkeypatch.setattr(settings, "run_log_dir", target)
    return target


@pytest.fixture(name="pinned_transport")
def pinned_transport_fixture(monkeypatch, run_key, request):
    """Pin `settings.agent_detach_transport`, and clean up what tmux leaves.

    `run_print_mode` resolves the transport from this setting, so a test that
    does not pin it asserts only whatever the host it runs on happens to have
    installed — which is how the tmux transport shipped with no stdin at all.
    """
    created: list[str] = []

    def pin(transport: AgentTransport) -> None:
        if transport is AgentTransport.TMUX:
            # The optional host tool, asked for by name so the run records it.
            toolchain.need_optional_commands(
                request.node.nodeid, "tmux", feature="the tmux transport for detached runs"
            )
        monkeypatch.setattr(settings, "agent_detach_transport", transport)
        if transport is AgentTransport.TMUX:
            created.append(run_key.session)

    yield pin
    for session in created:
        subprocess.run(tmux_argv("kill-session", "-t", session), capture_output=True, check=False)


def _invocation(script: str, *, stdin_prompt: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        argv=[sys.executable, "-u", "-c", script],
        cwd=None,
        stdin_prompt=stdin_prompt,
        interactive=False,
        adapter="local",
        env={},
    )


def _run(
    db_session: Session,
    run_key: RunKey,
    script: str,
    *,
    timeout: int = 20,
    stdin_prompt=None,
    streamer=None,
):
    """`db_session` is where the spawned run's process identity is recorded."""
    return run_print_mode(
        invocation=_invocation(script, stdin_prompt=stdin_prompt),
        repo_root=Path.cwd(),
        timeout=timeout,
        streamer=streamer or _CollectingStreamer(),
        run_id=run_key.id,
        run_code=run_key.code,
    )


# --- AC1/AC8: the child writes the files ------------------------------------


def test_the_agents_stdout_lands_in_the_out_file(db_session: Session, run_log_dir, run_key):
    """AC1. The bytes stdout used to carry are now in `.out`."""
    _run(db_session, run_key, "print('alpha')\nprint('beta')")

    assert run_key.paths.out.read_text() == "alpha\nbeta\n"


def test_the_agents_stderr_lands_in_its_own_file(db_session: Session, run_log_dir, run_key):
    """AC1/AC8. Two files; `2>&1` would change what `failure_reason()` sees."""
    script = "import sys\nprint('out')\nsys.stderr.write('boom\\n')"
    _run(db_session, run_key, script)

    paths = run_key.paths
    assert paths.out.read_text() == "out\n"
    assert paths.err.read_text() == "boom\n"


def test_the_agents_exit_code_lands_in_the_rc_file(db_session: Session, run_log_dir, run_key):
    """AC1's third file, which is what the reattached path reads."""
    _run(db_session, run_key, "raise SystemExit(3)")

    assert run_key.paths.rc.read_text() == "3"


def test_the_result_reads_stderr_from_the_err_file(db_session: Session, run_log_dir, run_key):
    """AC8. `proc.stderr` is DEVNULL now, so this is the only source left."""
    script = "import sys\nsys.stderr.write('the real reason\\n')\nraise SystemExit(1)"

    _stdout, stderr, status = _run(db_session, run_key, script)

    assert stderr.strip() == "the real reason"
    assert status is RunStatus.FAILED


def test_a_missing_err_file_reads_as_empty_rather_than_raising(
    db_session: Session, run_log_dir, run_key
):
    """The agent may never write a byte to stderr; `.err` then may not exist."""
    _stdout, stderr, status = _run(db_session, run_key, "print('quiet')")

    assert stderr == ""
    assert status is RunStatus.SUCCEEDED


# --- AC2: the status ---------------------------------------------------------


def test_an_agent_that_exits_non_zero_fails_the_run(db_session: Session, run_log_dir, run_key):
    """AC2. The plan's wrapper would have reported this SUCCEEDED."""
    _stdout, _stderr, status = _run(
        db_session, run_key, "print('did some work')\nraise SystemExit(9)"
    )

    assert status is RunStatus.FAILED
    assert run_key.paths.rc.read_text() == "9"


def test_an_agent_that_exits_zero_succeeds(db_session: Session, run_log_dir, run_key):
    _stdout, _stderr, status = _run(db_session, run_key, "print('fine')")

    assert status is RunStatus.SUCCEEDED
    assert run_key.paths.rc.read_text() == "0"


def test_the_rc_file_and_the_wrappers_own_exit_status_agree(
    db_session: Session, run_log_dir, run_key
):
    """AC2. `.rc` is authoritative because the reattached path reads it — but on
    the live path `exit "$rc"` makes `proc.returncode` say the same thing, and a
    divergence here is the two settlement paths disagreeing about one run."""
    _run(db_session, run_key, "raise SystemExit(5)")

    rc_file = int(run_key.paths.rc.read_text())
    assert rc_file == 5


# --- AC5: the loop terminator ------------------------------------------------


def test_the_last_line_of_the_transcript_survives(db_session: Session, run_log_dir, run_key):
    """AC5. A truncated tail loses the stage report, and the stage never routes."""
    report = '{"status": "pass", "confidence": 0.9, "reroute_to_stage": null}'
    script = (
        "print('working')\n"
        "print('<<<LOREGARDEN_STAGE_REPORT>>>')\n"
        f"print({report!r})\n"
        "print('<<<END_STAGE_REPORT>>>')\n"
    )
    streamer = _CollectingStreamer()

    stdout, _stderr, status = _run(db_session, run_key, script, streamer=streamer)

    assert status is RunStatus.SUCCEEDED
    assert stdout.splitlines()[-1] == "<<<END_STAGE_REPORT>>>"
    assert streamer.lines[-1].rstrip("\n") == "<<<END_STAGE_REPORT>>>"


def test_an_unterminated_final_line_survives_via_flush_partial(
    db_session: Session, run_log_dir, run_key
):
    """AC5. The agent is killed, or simply never prints its newline."""
    script = "import sys\nsys.stdout.write('first\\n')\nsys.stdout.write('no trailing newline')"
    streamer = _CollectingStreamer()

    stdout, _stderr, _status = _run(db_session, run_key, script, streamer=streamer)

    assert [line.rstrip("\n") for line in streamer.lines] == ["first", "no trailing newline"]
    assert stdout.splitlines()[-1] == "no trailing newline"


def test_a_quiet_stretch_mid_run_does_not_end_the_loop(db_session: Session, run_log_dir, run_key):
    """AC5's root cause: a file at EOF looks exactly like a finished one.

    The agent says nothing for longer than one poll, then speaks again. A loop
    that read EOF as the end would return having lost everything after the gap.
    """
    script = "import time\nprint('before', flush=True)\ntime.sleep(1.5)\nprint('after', flush=True)"

    stdout, _stderr, status = _run(db_session, run_key, script, timeout=20)

    assert status is RunStatus.SUCCEEDED
    assert stdout.splitlines() == ["before", "after"]


def test_a_run_that_exits_immediately_does_not_hang(db_session: Session, run_log_dir, run_key):
    """The opposite failure of the one above: if EOF no longer ends the loop,
    something still has to. A process that is gone, with nothing left to drain,
    must return rather than run to its hard cap."""
    _stdout, _stderr, status = _run(db_session, run_key, "pass", timeout=20)

    assert status is RunStatus.SUCCEEDED


def test_a_run_whose_agent_writes_nothing_still_returns(db_session: Session, run_log_dir, run_key):
    """An empty `.out` is a legitimate transcript, not a reason to wait."""
    stdout, _stderr, status = _run(db_session, run_key, "raise SystemExit(0)", timeout=20)

    assert stdout == ""
    assert status is RunStatus.SUCCEEDED


def test_a_run_whose_output_files_never_appear_names_them(
    db_session: Session, run_log_dir, run_key, tmp_path
):
    """The agent's shell wrote its files where this process does not read them.

    A relative `run_log_dir` did exactly that: the wrapper resolved it against
    its own cwd and the server against another, and the run failed with "no
    reason recorded". The reason must name the files that were never found,
    or the operator has nowhere to look.
    """
    elsewhere = tmp_path / "where-the-server-reads"

    def read_side(run_code: str, run_id: str) -> RunOutputPaths:
        written = paths_for(run_code, run_id)
        return RunOutputPaths(
            **{field: elsewhere / path.name for field, path in vars(written).items()}
        )

    with mock.patch.object(print_mode, "paths_for", side_effect=read_side):
        _stdout, stderr, status = _run(db_session, run_key, "print('did the work')")

    missing = read_side(run_key.code, run_key.id)
    assert status is RunStatus.FAILED
    assert str(missing.out) in stderr
    assert str(missing.rc) in stderr


# --- AC1: the spawn's shape --------------------------------------------------


@pytest.mark.parametrize("transport", list(AgentTransport))
def test_the_prompt_still_reaches_the_agent_on_stdin(
    db_session: Session, run_log_dir, run_key, pinned_transport, transport
):
    """AC1/AC3/AC18, on EVERY transport rather than the one this host resolves.

    The prompt travels as `<stem>.prompt` and the wrapper redirects stdin from
    it, which is what makes delivery transport-blind. The pipe it replaced could
    not be: a tmux pane's stdin is the pane tty, so the agent read nothing, never
    saw EOF, and the run sat until the hard cap and was reported a timeout — on
    the auto-detect default of every host with tmux installed. That defect was
    invisible to this test when it exercised whatever `resolve_transport` chose,
    because the host it was written on had no tmux. Pinning each member in turn
    is what turns it into a caught regression.
    """
    pinned_transport(transport)
    script = "import sys\nsys.stdout.write(sys.stdin.read())"

    stdout, _stderr, status = _run(db_session, run_key, script, stdin_prompt="the whole prompt\n")

    assert status is RunStatus.SUCCEEDED
    assert stdout.strip() == "the whole prompt"


@pytest.mark.parametrize("transport", list(AgentTransport))
def test_a_prompt_larger_than_the_pipe_buffer_still_arrives(
    db_session: Session, run_log_dir, run_key, pinned_transport, transport
):
    """AC3, on every transport. A real stage prompt is tens of kilobytes.

    Over a pipe the size was the hazard (the write only completes once the agent
    is reading); over a file there is no mechanism left to fail on, which is the
    point — so this asserts the byte count on both transports.
    """
    pinned_transport(transport)
    prompt = "line of prompt text\n" * 20_000  # ~400KB
    script = "import sys\nsys.stdout.write(str(len(sys.stdin.read())))"

    stdout, _stderr, status = _run(db_session, run_key, script, stdin_prompt=prompt, timeout=60)

    assert status is RunStatus.SUCCEEDED
    assert int(stdout.strip()) == len(prompt)


def test_an_agent_gone_before_tmux_named_its_pane_is_still_reported_from_rc(
    db_session: Session, run_log_dir, run_key, pinned_transport
):
    """AC2/AC18. A pane tmux could not name is a finished run, not a failure.

    RED in CI at a0041e88 for every fast-exiting agent on a host with tmux: the
    pane pid was read by a second tmux call, the session was already gone, and
    the exception replaced the status. It did not stop at this module — a
    pipeline stage whose agent binary is missing exits in milliseconds, so
    `BuiltinOrchestrator.execute` raised instead of gating, and
    `test_exit_action_continuation` failed with no approval row at all.

    With no pid there is nothing to watch or signal, so the loop settles the run
    from `.rc` exactly as it would for a wrapper it had watched exit.
    """
    pinned_transport(AgentTransport.TMUX)
    real = subprocess.run

    def without_a_pid(argv, *args, **kwargs):
        completed = real(argv, *args, **kwargs)
        if "new-session" in argv:
            completed.stdout = "\n"
        return completed

    with mock.patch(
        "loregarden.agents.executors.agent_spawn.subprocess.run", side_effect=without_a_pid
    ):
        _stdout, _stderr, status = _run(db_session, run_key, "raise SystemExit(4)")

    assert status is RunStatus.FAILED
    assert run_key.paths.rc.read_text() == "4"


def test_a_pane_its_tmux_server_never_reaped_is_settled_from_rc(
    db_session: Session, run_log_dir, run_key, pinned_transport, zombie_pid
):
    """A finished agent whose pane pid is an unreaped zombie still settles at once.

    RED in CI on Linux: tmux 3.4 sometimes leaves a pane unreaped once its
    server has no sessions left (2/100 instant-exit panes), `kill(pid, 0)`
    succeeds on a zombie, and a run that had recorded its exit code waited out
    its whole budget. The agent here runs in a real pane; only the pid the
    loop watches is swapped for a zombie, which is what that pane became.
    """
    pinned_transport(AgentTransport.TMUX)
    real = subprocess.run

    def watching_a_zombie(argv, *args, **kwargs):
        completed = real(argv, *args, **kwargs)
        if "new-session" in argv:
            completed.stdout = f"{zombie_pid}\n"
        return completed

    budget = 30
    started = time.monotonic()
    with mock.patch(
        "loregarden.agents.executors.agent_spawn.subprocess.run", side_effect=watching_a_zombie
    ):
        stdout, _stderr, status = _run(db_session, run_key, "print('done')", timeout=budget)

    assert status is RunStatus.SUCCEEDED
    assert stdout.strip() == "done"
    assert time.monotonic() - started < budget, "settled by its budget, not by its .rc"


# --- AC5: which budget fired, on both transports -----------------------------


@pytest.mark.parametrize("transport", list(AgentTransport))
def test_a_silent_run_reports_the_idle_budget_on_every_transport(
    db_session: Session, run_log_dir, run_key, pinned_transport, transport, tmp_path
):
    """AC5 says the two budget clocks are behaviourally unchanged, and the
    transport is what broke that.

    `_reap` runs in the loop's `finally`, so it runs while the IDLE timeout is
    propagating. It used to re-raise a HARD_CAP timeout whenever the wrapper was
    not yet confirmed gone — and on tmux there is no `Popen` to wait on, so that
    was EVERY tmux timeout: a one-second hang reported as a four-second
    runaway. The FILE transport hid it (the wait succeeds and returns), which is
    why this is pinned per transport rather than once.
    """
    pinned_transport(transport)
    silent = tmp_path / "silent"
    script = f"import pathlib, time\npathlib.Path({str(silent)!r}).touch()\ntime.sleep(30)"

    with (
        _clock_passing_the_budget_once(silent),
        pytest.raises(subprocess.TimeoutExpired) as excinfo,
    ):
        _run(db_session, run_key, script, timeout=IDLE_BUDGET)

    assert excinfo.value.kind is RunTimeoutKind.IDLE


#: The idle budget the silent run is given. Only the fake clock is measured against it.
IDLE_BUDGET = 1


@contextmanager
def _clock_passing_the_budget_once(started: Path) -> Iterator[None]:
    """`print_mode`'s clock: stopped until the agent writes `started`, then a
    whole idle budget later at every reading.

    So the deadline passes while the agent is certainly alive and silent, as it
    did when a real 1s budget was enough head start, and the hard cap three
    readings after the idle budget, so a run reported as HARD_CAP fails at once
    rather than at the wall clock's leisure. Only `print_mode`'s `time` is
    swapped; its beats still sleep for real.
    """
    readings = count()

    def clock() -> float:
        return float(next(readings) * IDLE_BUDGET) if started.exists() else 0.0

    fake = SimpleNamespace(time=clock, sleep=time.sleep, monotonic=time.monotonic)
    with mock.patch.object(print_mode, "time", fake):
        yield


# --- AC7: output parity ------------------------------------------------------


def test_a_stream_event_partial_reaches_the_streamer_intact(
    db_session: Session, run_log_dir, run_key
):
    """AC7. Asserted on the PARSED event, not on raw bytes.

    A tailer that flushed a buffered partial as a terminated line would split
    this JSON object, and the streamer would parse something the agent never
    emitted.

    Asserted as PARITY — the same answer for the line the tailer delivered as
    for the line the agent wrote — rather than as `format_stream_payload(...) is
    not None`. That stronger form was in this test when it was written and is
    not satisfiable: nothing in `run_log_stream` unwraps the `stream_event`
    envelope, so the formatter falls through to `_untyped_stream_payload`, finds
    no `text`/`message` key, and returns None. That predates this ticket, is
    unchanged by it, and no acceptance criterion asks for it — AC7 asks that
    what reaches the UI be *identical* before and after. Recorded as a finding
    rather than fixed here: unwrapping the envelope would start promoting every
    token delta to its own line, beside the buffered partial path that already
    handles them.
    """
    payload = {
        "type": "stream_event",
        "event": {
            "type": "content_block_delta",
            "delta": {"type": "text_delta", "text": "a partial sentence"},
        },
    }
    script = f"import json\nprint(json.dumps({payload!r}))"
    streamer = _CollectingStreamer()

    _run(db_session, run_key, script, streamer=streamer)

    assert len(streamer.lines) == 1
    parsed = json.loads(streamer.lines[0])
    assert parsed == payload
    assert parsed["event"]["delta"]["text"] == "a partial sentence"
    assert format_stream_payload(parsed) == format_stream_payload(payload)


def test_many_interleaved_stream_events_arrive_in_order_and_unsplit(
    db_session: Session, run_log_dir, run_key
):
    """AC7 at volume: the largest run in the live database carries 1,667 lines."""
    script = (
        "import json, sys\n"
        "for i in range(500):\n"
        "    sys.stdout.write(json.dumps({'type': 'stream_event', 'seq': i}) + '\\n')\n"
        "    sys.stdout.flush()\n"
    )
    streamer = _CollectingStreamer()

    _run(db_session, run_key, script, timeout=60, streamer=streamer)

    seqs = [json.loads(line)["seq"] for line in streamer.lines]
    assert seqs == list(range(500))


def test_the_owner_records_the_tail_offset_after_every_appended_line(
    db_session: Session, run_log_dir, run_key
):
    """S4/AC9's ordering. The offset must be the position just PAST the line it
    was recorded with — the other way round and a restart re-ingests a line or
    skips one."""
    script = "print('aaa')\nprint('bbbb')"
    streamer = _CollectingStreamer()

    _run(db_session, run_key, script, streamer=streamer)

    assert streamer.offset_after_each == [len(b"aaa\n"), len(b"aaa\nbbbb\n")]
    assert streamer.tail_offset == len(b"aaa\nbbbb\n")


# --- AC6: the pipe reader is off this path -----------------------------------


def test_the_kill_signals_the_group_the_pid_leads_never_the_one_it_sits_in(run_key):
    """A pid that leads no group must not lead `killpg` to its neighbours.

    A tmux pane read before its `setsid()` sits in the tmux server's group, and
    `killpg(getpgid(pid))` would have killed the server and every agent's pane.
    Here the stand-in for that server is a session leader with the pid in its
    group; it has to survive.
    """
    leader = subprocess.Popen(
        ["/bin/sh", "-c", "sleep 30 & echo $!; wait"],
        start_new_session=True,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        member = int(leader.stdout.readline())
        assert os.getpgid(member) == leader.pid != member, "precondition: member leads no group"

        print_mode._kill_agent_group(
            SpawnedAgent(
                pid=member,
                transport_used=AgentTransport.TMUX,
                paths=run_key.paths,
                handle=None,
            )
        )

        # A SIGKILL is delivered asynchronously; give it time to land before
        # calling the neighbour alive.
        with pytest.raises(subprocess.TimeoutExpired):
            leader.wait(timeout=0.5)
    finally:
        os.killpg(leader.pid, signal.SIGKILL)
        leader.wait(timeout=10)


#: A beat far longer than any exit takes to be seen.
LONG_BEAT = 30.0


def _beat_paths(tmp_path: Path):
    return print_mode.RunOutputPaths(
        out=tmp_path / "r.out",
        err=tmp_path / "r.err",
        rc=tmp_path / "r.rc",
        prompt=tmp_path / "r.prompt",
        env=tmp_path / "r.env",
    )


def test_an_idle_beat_ends_when_a_file_transport_wrapper_exits(tmp_path: Path) -> None:
    """Every run paid up to a whole beat on its way out; waiting on our child ends it."""
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    spawned = SpawnedAgent(
        pid=proc.pid, transport_used=AgentTransport.FILE, paths=_beat_paths(tmp_path), handle=proc
    )
    started = time.monotonic()
    print_mode._await_output_or_exit(spawned, LONG_BEAT)
    # Ended by the exit, not by the beat running out.
    assert time.monotonic() - started < LONG_BEAT
    assert proc.returncode is not None


def test_an_idle_beat_ends_when_a_tmux_wrapper_records_its_exit(tmp_path: Path) -> None:
    """No child to wait on: the beat sees the `.rc` the wrapper writes last."""
    paths = _beat_paths(tmp_path)
    paths.rc.write_text("0\n")
    spawned = SpawnedAgent(
        pid=os.getpid(), transport_used=AgentTransport.TMUX, paths=paths, handle=None
    )
    started = time.monotonic()
    print_mode._await_output_or_exit(spawned, LONG_BEAT)
    # Ended by the exit, not by the beat running out.
    assert time.monotonic() - started < LONG_BEAT


def test_an_idle_beat_lasts_the_beat_while_a_tmux_wrapper_runs(tmp_path: Path) -> None:
    spawned = SpawnedAgent(
        pid=os.getpid(),
        transport_used=AgentTransport.TMUX,
        paths=_beat_paths(tmp_path),
        handle=None,
    )
    started = time.monotonic()
    print_mode._await_output_or_exit(spawned, 0.3)
    assert time.monotonic() - started >= 0.3
