"""How an orchestrated claude prompt reaches the agent: on stdin, never in argv.

A stage run is spawned in a tmux pane, and tmux refuses a `new-session` command
past its imsg limit (16 000 characters accepted, 20 000 refused; measured
2026-10-24, see `test_cursor_prompt_transport`). Cursor's prompt was moved to
stdin then; claude's rework resume was not. `claude_resume_invocation` put every
earlier round's rework feedback in argv as the turn's positional prompt, so a
ticket that had bounced a few times died at spawn with `tmux said: command too
long`: five tickets between 2026-11-13 and 2026-12-08, blob-sprite-studio-224's
visual-review resume at 25 924 characters among them.

The second half enumerates every invocation builder in the adapter layer, so a new
one has to say how its prompt travels before the suite goes green.
"""

from __future__ import annotations

import inspect
import os
import stat
import subprocess
import typing
from collections.abc import Callable
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.agents import (
    cli_adapters,
    cli_claude,
    cli_codex,
    cli_cursor,
    cli_invocation,
    cli_local_runners,
    cli_opencode,
)
from loregarden.agents.cli_adapters import resolve_cli_invocation, session_resume_invocation
from loregarden.agents.cli_claude import claude_resume_invocation, claude_stage_ask_invocation
from loregarden.agents.cli_cursor import cursor_resume_invocation
from loregarden.agents.cli_invocation import CliInvocation
from loregarden.agents.executors.agent_spawn import _under_env
from loregarden.models.domain import TicketState
from loregarden.models.domain.enums import ArtifactKind, StageBudgetArtifactKind, utcnow
from loregarden.services.launch_length_invariant import (
    TMUX_REFUSED_LENGTH,
    tickets_blocked_by_a_refused_launch,
)
from loregarden.services.runs.run_output_files import (
    RunOutputPaths,
    wrap_for_files,
    write_prompt_file,
)
from loregarden.testing.factories import make_artifact, make_ticket, make_workspace
from sqlmodel import Session

#: The bound every orchestrated pane command is held under: the largest
#: `tmux new-session` command measured to go through (see the module docstring).
TMUX_COMMAND_LIMIT = 16_000

#: Five rounds of accumulated rework feedback, past tmux's 20 000-character
#: refusal on its own, before any flag is added.
REWORK_FEEDBACK = "Round feedback: the loop seam still pops at frame 7.\n" + (
    "A finding the reviewer named, with the files it read and why it rejected. " * 400
)
assert len(REWORK_FEEDBACK) > 20_000

SESSION = "74ab96e1-8601-4095-a72a-081282be9865"
WORKSPACE = Path("/tmp/loregarden-claude-workspace")
PROMPT_FILE = Path("/tmp/loregarden-claude-workspace/stage-prompt.md")


@pytest.fixture(name="run_paths")
def run_paths_fixture(tmp_path: Path) -> RunOutputPaths:
    return RunOutputPaths(
        out=tmp_path / "run.out",
        err=tmp_path / "run.err",
        rc=tmp_path / "run.rc",
        prompt=tmp_path / "run.prompt",
        env=tmp_path / "run.env",
    )


def _claude_print_stage_invocation() -> CliInvocation:
    """What a claude stage run is dispatched with under permission bypass.

    The suite pins `LOREGARDEN_CLI_ADAPTER=local`; resolve past the pin.
    """
    with (
        patch("loregarden.agents.cli_adapters.resolve_effective_adapter", return_value="claude"),
        patch("loregarden.agents.cli_adapters.permission_bypass_enabled", return_value=True),
    ):
        return resolve_cli_invocation(
            agent_id="visual_qa",
            prompt="the rendered stage prompt",
            prompt_file=PROMPT_FILE,
            skill_name="",
            workspace_root=WORKSPACE,
            run_id="run-1",
        )


def _pane_command(invocation: CliInvocation, paths: RunOutputPaths) -> str:
    """The `sh -c` command `spawn_agent` hands `tmux new-session`."""
    wrapped = wrap_for_files(
        invocation.argv,
        paths,
        stdin_from_prompt=bool(invocation.stdin_prompt),
        cwd=invocation.cwd,
    )
    return " ".join(_under_env(paths, wrapped))


def _argv_chars(invocation: CliInvocation) -> int:
    return sum(len(element) + 1 for element in invocation.argv)


def _carries(invocation: CliInvocation, text: str) -> bool:
    return any(text[:60] in element for element in invocation.argv)


class TestClaudeResume:
    def test_a_long_rework_resume_stays_under_the_tmux_limit_and_names_its_session(
        self, run_paths: RunOutputPaths
    ):
        fresh = _claude_print_stage_invocation()
        resumed = session_resume_invocation(
            fresh, session_id=SESSION, prompt=REWORK_FEEDBACK, system_prompt_file=PROMPT_FILE
        )

        assert not _carries(resumed, REWORK_FEEDBACK)
        assert len(_pane_command(resumed, run_paths)) < TMUX_COMMAND_LIMIT
        assert resumed.argv[resumed.argv.index("-p") + 1 : resumed.argv.index("-p") + 3] == [
            "--resume",
            SESSION,
        ]
        assert resumed.stdin_prompt == REWORK_FEEDBACK

    def test_the_resume_adds_only_the_session_flag_to_argv(self):
        fresh = _claude_print_stage_invocation()
        resumed = claude_resume_invocation(fresh, session_id=SESSION, prompt=REWORK_FEEDBACK)
        assert sorted(set(resumed.argv) - set(fresh.argv)) == sorted({"--resume", SESSION})
        assert len(resumed.argv) == len(fresh.argv) + 2

    def test_the_fresh_turn_sends_its_user_prompt_on_stdin_too(self):
        fresh = _claude_print_stage_invocation()
        assert fresh.stdin_prompt == cli_claude.DEFAULT_CLAUDE_USER_PROMPT
        assert not _carries(fresh, cli_claude.DEFAULT_CLAUDE_USER_PROMPT)

    def test_the_whole_prompt_reaches_the_cli_through_the_spawn_wrapper(
        self, tmp_path: Path, run_paths: RunOutputPaths, monkeypatch: pytest.MonkeyPatch
    ):
        """End to end through the wrapper `spawn_agent` runs: a stand-in `claude`
        echoes its stdin, and every character of the feedback comes back."""
        fake = tmp_path / "claude"
        fake.write_text("#!/bin/sh\ncat\n", encoding="utf-8")
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        monkeypatch.setenv("LOREGARDEN_CLAUDE_BIN", str(fake))
        resumed = claude_resume_invocation(
            _claude_print_stage_invocation(), session_id=SESSION, prompt=REWORK_FEEDBACK
        )
        assert resumed.stdin_prompt is not None
        write_prompt_file(run_paths, resumed.stdin_prompt)

        done = subprocess.run(
            wrap_for_files(resumed.argv, run_paths, stdin_from_prompt=True, cwd=str(tmp_path)),
            env={**os.environ},
            check=False,
            timeout=30,
        )

        assert done.returncode == 0, run_paths.err.read_text(encoding="utf-8")
        assert run_paths.out.read_text(encoding="utf-8") == REWORK_FEEDBACK

    def test_an_interactive_resume_leaves_the_prompt_to_the_bridge(self):
        fresh = CliInvocation(
            argv=["claude", "--input-format", "stream-json"], interactive=True, adapter="claude"
        )
        resumed = claude_resume_invocation(fresh, session_id=SESSION, prompt=REWORK_FEEDBACK)
        assert resumed.argv == [*fresh.argv, "--resume", SESSION]
        assert resumed.stdin_prompt is None


class TestStageAsk:
    def test_the_question_travels_on_stdin(self):
        question = "Which frame did you key the seam on? " + "context " * 3_000
        invocation = claude_stage_ask_invocation(
            session_id=SESSION,
            prompt=question,
            cwd=WORKSPACE,
            system_prompt_file=PROMPT_FILE,
            model="claude-opus-5",
            max_budget_usd="0.50",
        )
        assert not _carries(invocation, question)
        assert invocation.stdin_prompt == question
        assert _argv_chars(invocation) < TMUX_COMMAND_LIMIT


# ---- every builder says how its prompt travels ------------------------------------

#: A prompt each builder must keep out of argv; past tmux's limit on its own.
LONG_PROMPT = "Do the stage.\n" + ("A line of rendered role file, asset or finding. " * 500)
assert len(LONG_PROMPT) > 20_000


def _stage_run(adapter: str) -> Callable[[], CliInvocation]:
    def build() -> CliInvocation:
        with (
            patch("loregarden.agents.cli_adapters.resolve_effective_adapter", return_value=adapter),
            patch("loregarden.agents.cli_adapters.permission_bypass_enabled", return_value=True),
            patch("loregarden.agents.cli_cursor.permission_bypass_enabled", return_value=True),
            patch("loregarden.agents.cli_opencode.permission_bypass_enabled", return_value=True),
        ):
            return resolve_cli_invocation(
                agent_id="implementer",
                prompt=LONG_PROMPT,
                prompt_file=PROMPT_FILE,
                skill_name="",
                workspace_root=WORKSPACE,
                run_id="run-1",
            )

    return build


def _claude_resume() -> CliInvocation:
    return claude_resume_invocation(_stage_run("claude")(), session_id=SESSION, prompt=LONG_PROMPT)


def _cursor_resume() -> CliInvocation:
    return cursor_resume_invocation(_stage_run("cursor")(), session_id=SESSION, prompt=LONG_PROMPT)


def _session_resume() -> CliInvocation:
    return session_resume_invocation(_stage_run("claude")(), session_id=SESSION, prompt=LONG_PROMPT)


def _interactive() -> CliInvocation:
    with patch("loregarden.agents.cli_adapters.permission_bypass_enabled", return_value=False):
        return cli_claude.build_interactive_invocation(
            adapter="claude", prompt_file=PROMPT_FILE, workspace_root=WORKSPACE, run_id="run-1"
        )


def _stage_ask() -> CliInvocation:
    return claude_stage_ask_invocation(
        session_id=SESSION,
        prompt=LONG_PROMPT,
        cwd=WORKSPACE,
        system_prompt_file=PROMPT_FILE,
        model="",
        max_budget_usd="0.50",
    )


#: Builders that launch an orchestrated turn, each built with `LONG_PROMPT`. The
#: interactive one carries no prompt at all: the permission bridge sends it as
#: stream-json on the process's stdin.
LAUNCHES: dict[str, Callable[[], CliInvocation]] = {
    "resolve_cli_invocation[claude]": _stage_run("claude"),
    "resolve_cli_invocation[cursor]": _stage_run("cursor"),
    "resolve_cli_invocation[codex]": _stage_run("codex"),
    "resolve_cli_invocation[opencode]": _stage_run("opencode"),
    "resolve_cli_invocation[lmstudio]": _stage_run("lmstudio"),
    "resolve_cli_invocation[local]": _stage_run("local"),
    "claude_resume_invocation": _claude_resume,
    "cursor_resume_invocation": _cursor_resume,
    "session_resume_invocation": _session_resume,
    "claude_stage_ask_invocation": _stage_ask,
    "build_interactive_invocation": _interactive,
}

#: Which `LAUNCHES` entry exercises each builder. A private builder is reached
#: through the public one that dispatches to it.
COVERED_BY: dict[str, str] = {
    "resolve_cli_invocation": "resolve_cli_invocation[claude]",
    "_as_supervised": "resolve_cli_invocation[claude]",
    "claude_print_invocation": "resolve_cli_invocation[claude]",
    "cursor_print_invocation": "resolve_cli_invocation[cursor]",
    "codex_invocation": "resolve_cli_invocation[codex]",
    "opencode_invocation": "resolve_cli_invocation[opencode]",
    "lmstudio_invocation": "resolve_cli_invocation[lmstudio]",
    "local_invocation": "resolve_cli_invocation[local]",
    "claude_resume_invocation": "claude_resume_invocation",
    "cursor_resume_invocation": "cursor_resume_invocation",
    "session_resume_invocation": "session_resume_invocation",
    "claude_stage_ask_invocation": "claude_stage_ask_invocation",
    "build_interactive_invocation": "build_interactive_invocation",
}

#: Builders that never launch an orchestrated turn in a tmux pane, and why.
NOT_A_STAGE_LAUNCH: dict[str, str] = {
    "env_command_override": (
        "an operator's own LOREGARDEN_AGENT_<ID>_CMD template; they chose whether it "
        "names {prompt} or {prompt_file}"
    ),
    "resolve_terminal_handoff_invocation": (
        "a command a human pastes into their own terminal; cursor's prompt is redirected "
        "from a file (test_cursor_prompt_transport), claude's is a short constant"
    ),
    "claude_terminal_handoff_invocation": (
        "the interactive REPL a human drives; its only positional is a short constant "
        "that starts the turn"
    ),
    "build_triage_invocation": (
        "a chat turn, run by cli_agent_runner through Popen, never in a tmux pane"
    ),
    "claude_triage_invocation": "a chat turn, reached only through build_triage_invocation",
    "cursor_triage_invocation": "a chat turn, reached only through build_triage_invocation",
}


#: The dispatcher and every per-provider module it chooses among.
_ADAPTER_MODULES = (
    cli_adapters,
    cli_claude,
    cli_codex,
    cli_cursor,
    cli_invocation,
    cli_local_runners,
    cli_opencode,
)


def _builders() -> set[str]:
    """Every function in the adapter layer that returns a `CliInvocation`."""
    found = set()
    for module in _ADAPTER_MODULES:
        for name, fn in inspect.getmembers(module, inspect.isfunction):
            if fn.__module__ != module.__name__:
                continue
            returned = inspect.signature(fn, eval_str=True).return_annotation
            if returned is CliInvocation or CliInvocation in typing.get_args(returned):
                found.add(name)
    return found


def test_every_invocation_builder_says_how_its_prompt_travels():
    """A new builder fails here until it is listed: covered by a launch, or not one."""
    builders = _builders()
    assert builders, "found no builders; the enumeration itself is broken"
    assert not set(COVERED_BY) & set(NOT_A_STAGE_LAUNCH)
    assert builders == set(COVERED_BY) | set(NOT_A_STAGE_LAUNCH)
    assert set(COVERED_BY.values()) <= set(LAUNCHES)


@pytest.mark.parametrize("launch", sorted(LAUNCHES))
def test_no_orchestrated_launch_carries_its_prompt_in_argv(launch: str, run_paths: RunOutputPaths):
    invocation = LAUNCHES[launch]()

    assert not _carries(invocation, LONG_PROMPT), f"{launch} put the prompt in argv"
    assert len(_pane_command(invocation, run_paths)) < TMUX_COMMAND_LIMIT
    # Delivered whole, by one of the two channels that have no length limit.
    on_stdin = invocation.stdin_prompt is not None and LONG_PROMPT in invocation.stdin_prompt
    assert on_stdin or str(PROMPT_FILE) in invocation.argv, f"{launch} dropped the prompt"


# ---- the re-entry detector --------------------------------------------------------


def _artifact(session: Session, ticket_id: str, kind: StrEnum, message: str, minutes_ago: int):
    make_artifact(
        session,
        ticket_id=ticket_id,
        kind=kind,
        title=kind.value,
        content={"message": message},
        created_at=utcnow() - timedelta(minutes=minutes_ago),
    )


def _blocked(session: Session, external_id: str):
    workspace = make_workspace(session, slug="detector")
    return make_ticket(
        session, workspace_id=workspace.id, external_id=external_id, state=TicketState.BLOCKED
    )


REFUSED = f"Command '['tmux', ...]' returned non-zero exit status 1. {TMUX_REFUSED_LENGTH}"
LEFT_IN_FLIGHT = "Parent orchestration is already terminal; this run was left in flight."


def test_a_ticket_whose_last_dispatch_tmux_refused_is_reported(db_session):
    """The orphan sweep's error lands after tmux's and must not hide it."""
    stuck = _blocked(db_session, "lg-stuck-1")
    _artifact(db_session, stuck.id, StageBudgetArtifactKind.DISPATCH, "", 6)
    _artifact(db_session, stuck.id, ArtifactKind.ERROR, REFUSED, 5)
    _artifact(db_session, stuck.id, ArtifactKind.ERROR, LEFT_IN_FLIGHT, 4)

    # Refused once, then dispatched again and failed on its own terms.
    moved_on = _blocked(db_session, "lg-moved-2")
    _artifact(db_session, moved_on.id, StageBudgetArtifactKind.DISPATCH, "", 9)
    _artifact(db_session, moved_on.id, ArtifactKind.ERROR, REFUSED, 8)
    _artifact(db_session, moved_on.id, StageBudgetArtifactKind.DISPATCH, "", 3)
    _artifact(db_session, moved_on.id, ArtifactKind.ERROR, "the agent's own failure", 2)

    other = _blocked(db_session, "lg-other-3")
    _artifact(db_session, other.id, StageBudgetArtifactKind.DISPATCH, "", 3)
    _artifact(db_session, other.id, ArtifactKind.ERROR, "the agent's own failure", 2)

    found = tickets_blocked_by_a_refused_launch(db_session)

    assert [violation.subject_id for violation in found] == [stuck.id]
