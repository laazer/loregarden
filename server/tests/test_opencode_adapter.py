"""The OpenCode adapter — invocation shape, MCP-by-environment, and discovery.

OpenCode is the one adapter whose MCP config does not travel in argv, so these
cover the environment channel as carefully as the flags.
"""

from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from unittest.mock import MagicMock, patch

import pytest
from loregarden.agents.cli_adapters import (
    build_triage_invocation,
    render_terminal_handoff_command,
    resolve_cli_invocation,
    resolve_terminal_handoff_invocation,
)
from loregarden.agents.cli_invocation import STATE_BINDING_ENV_VARS, CliInvocation, invocation_env
from loregarden.mcp.caller import ORCHESTRATED_ENV
from loregarden.models.domain import Workspace
from loregarden.models.domain.enums import DiscoveryStatus
from loregarden.services import discovery_cache
from loregarden.services.cli_settings import (
    OPENCODE_EFFORT_OPTIONS,
    adapter_available,
    resolve_effort_for_adapter,
    resolve_model_for_adapter,
)
from loregarden.services.discovery_cache import ProbeCache, join_probes
from loregarden.services.opencode_discovery import (
    DISCOVERY_TIMEOUT_SECONDS,
    FAILURE_CACHE_TTL_SECONDS,
    _parse_models_output,
    list_opencode_models,
    opencode_model_options,
)
from loregarden.services.runs.run_log_stream import format_stream_payload


@pytest.fixture(autouse=True)
def _workspace_picks_the_adapter(monkeypatch):
    """conftest pins LOREGARDEN_CLI_ADAPTER=local session-wide, and the env tier
    outranks everything — clear it so these tests exercise the workspace pin."""
    monkeypatch.delenv("LOREGARDEN_CLI_ADAPTER", raising=False)


def _workspace(**kwargs) -> Workspace:
    return Workspace(slug="ws", name="ws", cli_adapter="opencode", **kwargs)


def _stage_invocation(tmp_path: Path, workspace: Workspace) -> CliInvocation:
    return resolve_cli_invocation(
        agent_id="implementer",
        prompt="do the stage",
        prompt_file=tmp_path / "prompt.md",
        skill_name="implement",
        workspace_root=tmp_path,
        workspace=workspace,
    )


def test_stage_invocation_streams_json_and_feeds_the_prompt_on_stdin(tmp_path):
    invocation = _stage_invocation(tmp_path, _workspace())

    assert invocation.adapter == "opencode"
    assert invocation.argv[1] == "run"
    assert "--format" in invocation.argv
    assert invocation.argv[invocation.argv.index("--format") + 1] == "json"
    assert invocation.argv[invocation.argv.index("--dir") + 1] == str(tmp_path)
    # A stage prompt runs tens of KB; it must not become an argv token.
    assert invocation.stdin_prompt == "do the stage"
    assert "do the stage" not in invocation.argv


def test_model_and_effort_pins_become_model_and_variant(tmp_path):
    workspace = _workspace(opencode_model="opencode/nemotron", opencode_effort="high")

    argv = _stage_invocation(tmp_path, workspace).argv

    assert argv[argv.index("--model") + 1] == "opencode/nemotron"
    assert argv[argv.index("--variant") + 1] == "high"


def test_effort_pin_is_per_adapter(tmp_path):
    workspace = _workspace(claude_effort="xhigh", opencode_effort="max")

    assert resolve_effort_for_adapter("opencode", workspace) == "max"
    assert resolve_effort_for_adapter("claude", workspace) == "xhigh"


def test_unknown_effort_level_is_dropped_rather_than_forwarded():
    # `xhigh` is a Claude rung with no OpenCode counterpart.
    workspace = _workspace(opencode_effort="xhigh")

    assert resolve_effort_for_adapter("opencode", workspace) == ""
    assert "xhigh" not in {opt["id"] for opt in OPENCODE_EFFORT_OPTIONS}


def test_model_resolution_walks_the_shared_precedence_chain():
    workspace = _workspace(opencode_model="ws/model")

    assert resolve_model_for_adapter("opencode", workspace) == "ws/model"
    assert (
        resolve_model_for_adapter("opencode", workspace, ticket_model="ticket/model")
        == "ticket/model"
    )
    with mock.patch.dict(os.environ, {"LOREGARDEN_OPENCODE_MODEL": "env/model"}):
        assert (
            resolve_model_for_adapter("opencode", workspace, ticket_model="ticket/model")
            == "env/model"
        )


def test_mcp_config_rides_in_the_environment_not_argv(tmp_path):
    invocation = _stage_invocation(tmp_path, _workspace())

    # OpenCode has no --mcp-config flag; the config is only reachable via env.
    assert not any(token.startswith("--mcp") for token in invocation.argv)
    config = json.loads(invocation.env["OPENCODE_CONFIG_CONTENT"])
    assert config["mcp"]["loregarden"]["type"] == "remote"
    assert config["mcp"]["loregarden"]["enabled"] is True


def test_stage_runs_are_marked_orchestrated_and_chat_turns_are_not(tmp_path):
    stage = _stage_invocation(tmp_path, _workspace())
    triage = build_triage_invocation(
        agent_id="triage",
        adapter="opencode",
        prompt="what is going on",
        prompt_file=tmp_path / "prompt.md",
        skill_name="",
        workspace_root=tmp_path,
        workspace=_workspace(),
    )

    stage_entry = json.loads(stage.env["OPENCODE_CONFIG_CONTENT"])["mcp"]["loregarden"]
    triage_entry = json.loads(triage.env["OPENCODE_CONFIG_CONTENT"])["mcp"]["loregarden"]

    assert stage_entry["headers"] == {"X-Loregarden-Orchestrated": "1"}
    assert "headers" not in triage_entry


def test_disabling_mcp_injection_clears_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_DISABLE_MCP_CLI", "1")

    invocation = _stage_invocation(tmp_path, _workspace())

    assert "OPENCODE_CONFIG_CONTENT" not in invocation.env
    assert "OPENCODE_CONFIG_CONTENT" not in invocation_env(invocation)
    # The run's identity stays: with no MCP wired, its CLI fallback is the only
    # channel it has, and that is exactly where the identity is read.
    assert invocation.env[ORCHESTRATED_ENV] == "1"


def test_invocation_env_overlays_rather_than_replaces_the_environment(tmp_path):
    invocation = _stage_invocation(tmp_path, _workspace())

    resolved = invocation_env(invocation)

    assert "OPENCODE_CONFIG_CONTENT" in resolved
    # Everything the supervising process exports must survive the overlay, or the
    # agent loses PATH and the CLI cannot spawn its own tools.
    assert resolved["PATH"] == os.environ["PATH"]


def test_invocation_env_drops_the_bindings_to_this_servers_state(tmp_path, monkeypatch):
    """An agent that boots the app itself must not land on the production DB."""
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", "/srv/loregarden")
    monkeypatch.setenv("LOREGARDEN_DATABASE_URL", "sqlite:////srv/loregarden/data/loregarden.db")
    monkeypatch.setenv("LOREGARDEN_MEMORY_SQLITE_URL", "sqlite:////srv/loregarden/data/memory.db")
    monkeypatch.setenv("LOREGARDEN_CLAUDE_MODEL", "claude-sonnet-5")

    resolved = invocation_env(_stage_invocation(tmp_path, _workspace()))

    for name in STATE_BINDING_ENV_VARS:
        assert name not in resolved
    # Only the state bindings go; the adapter knobs an agent's CLI reads stay.
    assert resolved["LOREGARDEN_CLAUDE_MODEL"] == "claude-sonnet-5"
    assert resolved["PATH"] == os.environ["PATH"]


def test_invocation_env_drops_the_servers_own_virtualenv(tmp_path, monkeypatch):
    """poetry and uv obey VIRTUAL_ENV over the agent's own project: a loremaker
    verify run's `poetry run pytest` used loregarden's venv and collected nothing."""
    monkeypatch.setenv("VIRTUAL_ENV", "/srv/loregarden/server/.venv")

    resolved = invocation_env(_stage_invocation(tmp_path, _workspace()))

    assert "VIRTUAL_ENV" not in resolved
    assert resolved["PATH"] == os.environ["PATH"]


def test_permission_bypass_is_opt_in(tmp_path, monkeypatch):
    """`--auto` is opencode's own flag (opencode.ai/docs/cli). These assertions
    named Claude Code's `--dangerously-skip-permissions` until it was noticed
    that opencode has no such flag — so the bypass never took, and the tests
    were green because they agreed with the bug."""
    monkeypatch.delenv("LOREGARDEN_ALLOW_PERMISSION_BYPASS", raising=False)
    assert "--auto" not in _stage_invocation(tmp_path, _workspace()).argv

    monkeypatch.setenv("LOREGARDEN_ALLOW_PERMISSION_BYPASS", "1")
    assert "--auto" in _stage_invocation(tmp_path, _workspace()).argv


def test_read_only_triage_never_skips_permissions(tmp_path, monkeypatch):
    monkeypatch.setenv("LOREGARDEN_ALLOW_PERMISSION_BYPASS", "1")

    invocation = build_triage_invocation(
        agent_id="triage",
        adapter="opencode",
        prompt="just look",
        prompt_file=tmp_path / "prompt.md",
        skill_name="",
        workspace_root=tmp_path,
        workspace=_workspace(),
        read_only=True,
    )

    assert "--auto" not in invocation.argv


def test_terminal_handoff_attaches_the_prompt_file_and_carries_its_env(tmp_path):
    prompt_file = tmp_path / "prompt.md"

    invocation = resolve_terminal_handoff_invocation(
        agent_id="implementer",
        prompt="do the stage",
        prompt_file=prompt_file,
        skill_name="implement",
        workspace_root=tmp_path,
        workspace=_workspace(),
    )

    # A pasted command has no stdin producer, so the prompt must reach the CLI by
    # path — and the caller only writes that file when use_prompt_file is set.
    assert invocation.use_prompt_file is True
    assert invocation.stdin_prompt is None
    assert invocation.argv[invocation.argv.index("--file") + 1] == str(prompt_file)

    command = render_terminal_handoff_command(invocation)
    assert command.startswith("OPENCODE_CONFIG_CONTENT=")


# ---------------------------------------------------------------------------
# Model discovery. Criteria B1, B2, B8, B9, A0b, A0c.
# ---------------------------------------------------------------------------


#: The module's own 0.25s join is a real UX budget, and a loaded machine starts a
#: mocked probe's thread later than that. See test_lmstudio_discovery.
PATIENT_JOIN = 5.0
#: How long a hanging CLI hangs, so how long a caller that waits for it waits.
HANG_SECONDS = 20.0


def _cache(join_timeout_seconds: float) -> ProbeCache[str]:
    return ProbeCache(
        label="opencode",
        probe_budget_seconds=DISCOVERY_TIMEOUT_SECONDS,
        success_ttl_seconds=300.0,
        failure_ttl_seconds=FAILURE_CACHE_TTL_SECONDS,
        join_timeout_seconds=join_timeout_seconds,
    )


@pytest.fixture(autouse=True)
def _no_memoized_catalog(monkeypatch):
    """Each test gets its own cache, which waits for its probe.

    The catalog is process-wide, so one test's answer must not serve the next.
    `monkeypatch` because the impatient tests swap with it, and one undo stack
    is the only way both swaps unwind in order.
    """
    monkeypatch.setattr("loregarden.services.opencode_discovery._CACHE", _cache(PATIENT_JOIN))
    yield
    join_probes(timeout=5.0)


def _impatient_cache() -> ProbeCache[str]:
    """A cache that gives up on the join almost at once, so "in flight" is testable."""
    return _cache(0.02)


def test_parse_models_output_keeps_provider_qualified_ids_only():
    raw = "\n".join(
        [
            "opencode/nemotron-3.5-lightning-free",
            "  anthropic/claude-opus-5  ",
            "opencode/nemotron-3.5-lightning-free",  # duplicate
            "not a model id",
            "bare-id-without-provider",
            "",
        ]
    )

    assert _parse_models_output(raw) == [
        "opencode/nemotron-3.5-lightning-free",
        "anthropic/claude-opus-5",
    ]


def test_an_absent_cli_is_unavailable_with_the_install_hint():
    """B8. The picker's whole error copy is this sentence, verbatim."""
    with patch("loregarden.services.opencode_discovery.resolve_opencode_binary", return_value=None):
        answer = list_opencode_models()
        options, discovery = opencode_model_options()

    assert answer.found == []
    assert answer.status == DiscoveryStatus.UNAVAILABLE
    assert answer.detail == (
        "OpenCode CLI not found. Install OpenCode, or set LOREGARDEN_OPENCODE_BIN."
    )
    # Unresolved, so there is no path to name — the literal command instead.
    assert discovery["target"] == "opencode"
    assert discovery["status"] == DiscoveryStatus.UNAVAILABLE
    assert discovery["detail"] == answer.detail
    # The picker still offers the "use the profile default" row.
    assert options == [{"id": "", "label": "Default (OpenCode profile)"}]


def test_a_cli_that_times_out_names_its_budget():
    with (
        patch(
            "loregarden.services.opencode_discovery.resolve_opencode_binary",
            return_value="/bin/opencode",
        ),
        patch(
            "loregarden.services.opencode_discovery.subprocess.run",
            side_effect=subprocess.TimeoutExpired(cmd="opencode", timeout=45.0),
        ),
    ):
        answer = list_opencode_models()

    assert answer.status == DiscoveryStatus.UNAVAILABLE
    assert answer.detail == "`opencode models` did not answer within 45s."
    assert answer.target == "/bin/opencode"


def test_a_cli_that_cannot_be_run_reports_why():
    with (
        patch(
            "loregarden.services.opencode_discovery.resolve_opencode_binary",
            return_value="/bin/opencode",
        ),
        patch(
            "loregarden.services.opencode_discovery.subprocess.run",
            side_effect=OSError("Permission denied"),
        ),
    ):
        answer = list_opencode_models()

    assert answer.status == DiscoveryStatus.UNAVAILABLE
    assert answer.detail == "`opencode models` could not be run: Permission denied."


def test_a_cli_that_answered_with_nothing_is_not_a_failure():
    """A3. OpenCode signed in to no provider has an empty catalogue, not a broken one."""
    with (
        patch(
            "loregarden.services.opencode_discovery.resolve_opencode_binary",
            return_value="/bin/opencode",
        ),
        patch(
            "loregarden.services.opencode_discovery.subprocess.run",
            return_value=MagicMock(stdout="", stderr="", returncode=0),
        ),
    ):
        answer = list_opencode_models()
        options, discovery = opencode_model_options()

    assert answer.found == []
    assert answer.status == DiscoveryStatus.FRESH
    assert answer.detail == ""
    assert discovery == {
        "status": DiscoveryStatus.FRESH,
        "detail": "",
        "target": "/bin/opencode",
    }
    assert len(options) == 1


def test_every_failure_detail_is_short_enough_for_the_field_hint():
    """R2-r1. ``detail`` is rendered verbatim beneath the model field."""
    long_reason = "x" * 500
    with (
        patch(
            "loregarden.services.opencode_discovery.resolve_opencode_binary",
            return_value="/bin/opencode",
        ),
        patch(
            "loregarden.services.opencode_discovery.subprocess.run",
            side_effect=OSError(long_reason),
        ),
    ):
        answer = list_opencode_models()

    assert len(answer.detail) <= 200
    assert "Traceback" not in answer.detail


def test_discovery_reads_the_cli_catalog():
    completed = MagicMock(stdout="opencode/a\nopencode/b\n")
    with (
        patch(
            "loregarden.services.opencode_discovery.resolve_opencode_binary",
            return_value="/bin/opencode",
        ),
        patch("loregarden.services.opencode_discovery.subprocess.run", return_value=completed),
    ):
        options, discovery = opencode_model_options()

    assert options == [
        {"id": "", "label": "Default (OpenCode profile)"},
        {"id": "opencode/a", "label": "opencode/a"},
        {"id": "opencode/b", "label": "opencode/b"},
    ]
    assert discovery["status"] == DiscoveryStatus.FRESH
    assert discovery["detail"] == ""


def test_discovery_waits_long_enough_for_the_cli_to_answer():
    # B9. `opencode models` refreshes every authenticated provider over the
    # network first; it measured ~15s locally, and the old 12s budget expired
    # every time, leaving the picker permanently empty on a healthy install.
    # Lowering this on the existing evidence is the named regression — it needs
    # its own ticket and its own measurement.
    assert DISCOVERY_TIMEOUT_SECONDS == 45.0


def test_discovery_runs_the_cli_once_and_reuses_the_catalog():
    completed = MagicMock(stdout="opencode/a\n")
    with (
        patch(
            "loregarden.services.opencode_discovery.resolve_opencode_binary",
            return_value="/bin/opencode",
        ),
        patch(
            "loregarden.services.opencode_discovery.subprocess.run", return_value=completed
        ) as run,
    ):
        assert list_opencode_models().found == ["opencode/a"]
        assert list_opencode_models().found == ["opencode/a"]

    # A ~15s subprocess per runtime-options request would stall the settings modal.
    assert run.call_count == 1


def test_cached_catalog_cannot_be_mutated_by_a_caller():
    completed = MagicMock(stdout="opencode/a\n")
    with (
        patch(
            "loregarden.services.opencode_discovery.resolve_opencode_binary",
            return_value="/bin/opencode",
        ),
        patch("loregarden.services.opencode_discovery.subprocess.run", return_value=completed),
    ):
        first = list_opencode_models().found
        first.append("opencode/injected")

        assert list_opencode_models().found == ["opencode/a"]


def test_a_failed_probe_is_retried_sooner_than_a_successful_one():
    # The module's own TTLs, against the cache's clock stepped past the failure
    # TTL rather than slept past a shortened one: a sleep is late on a loaded
    # machine, and a 10ms TTL is not one production holds an answer for.
    now = [1_000.0]
    with (
        patch.object(discovery_cache, "time", SimpleNamespace(monotonic=lambda: now[0])),
        patch(
            "loregarden.services.opencode_discovery.resolve_opencode_binary",
            return_value="/bin/opencode",
        ),
        patch(
            "loregarden.services.opencode_discovery.subprocess.run",
            side_effect=[
                subprocess.TimeoutExpired(cmd="opencode", timeout=1),
                MagicMock(stdout="opencode/a\n"),
            ],
        ),
    ):
        # Authenticating a provider must not take five minutes to show up.
        assert list_opencode_models().found == []
        now[0] += FAILURE_CACHE_TTL_SECONDS + 1
        assert list_opencode_models().found == ["opencode/a"]
        # The success is held: a third probe would find no answer left to give.
        now[0] += FAILURE_CACHE_TTL_SECONDS + 1
        assert list_opencode_models().found == ["opencode/a"]


def test_a_cold_probe_reports_probing_with_the_binary_it_is_probing(monkeypatch):
    """B2/B3 at the module seam: the payload names what it is waiting on.

    This is the state that used to be indistinguishable from "OpenCode is not
    installed", which is the regression the ticket's own history records.
    """
    monkeypatch.setattr("loregarden.services.opencode_discovery._CACHE", _impatient_cache())
    probing = threading.Event()
    release = threading.Event()

    def hanging_cli(*args, **kwargs):
        probing.set()
        assert release.wait(timeout=HANG_SECONDS), "the probe was never released"
        return MagicMock(stdout="opencode/a\n")

    with (
        patch(
            "loregarden.services.opencode_discovery.resolve_opencode_binary",
            return_value="/bin/opencode",
        ),
        patch("loregarden.services.opencode_discovery.subprocess.run", side_effect=hanging_cli),
    ):
        try:
            started = time.monotonic()
            options, discovery = opencode_model_options()
            waited = time.monotonic() - started
            assert probing.wait(timeout=5), "the probe never reached the CLI"
        finally:
            release.set()

    assert waited < HANG_SECONDS, f"a cold render waited {waited:.2f}s for the CLI"
    assert discovery["status"] == DiscoveryStatus.PROBING
    assert discovery["detail"] == ""
    # U4's copy is "Discovering OpenCode models…", and the empty state needs a
    # target to name, so it is populated before the probe has answered.
    assert discovery["target"] == "/bin/opencode"
    assert options == [{"id": "", "label": "Default (OpenCode profile)"}]


def test_a_caller_is_not_made_to_wait_for_an_in_flight_probe(monkeypatch):
    """A0b, re-verified. `opencode models` can hang for the whole 45s budget.

    `runtime_options_payload` used to run inside a request holding a database
    connection, so callers that queued behind the probe held one each. Fifteen
    of them exhausted the pool and the API stopped answering anything —
    `/health` included — with `QueuePool limit of size 5 overflow 10 reached`.
    """
    monkeypatch.setattr("loregarden.services.opencode_discovery._CACHE", _impatient_cache())
    probing = threading.Event()
    release = threading.Event()

    def hanging_cli(*args, **kwargs):
        probing.set()
        assert release.wait(timeout=HANG_SECONDS), "the second caller never returned"
        return MagicMock(stdout="opencode/a\n")

    with (
        patch(
            "loregarden.services.opencode_discovery.resolve_opencode_binary",
            return_value="/bin/opencode",
        ),
        patch("loregarden.services.opencode_discovery.subprocess.run", side_effect=hanging_cli),
    ):
        list_opencode_models()
        try:
            assert probing.wait(timeout=5), "the probe never reached the CLI"

            started = time.monotonic()
            answer = list_opencode_models()
            waited = time.monotonic() - started
        finally:
            release.set()
        join_probes(timeout=10.0)

        assert waited < HANG_SECONDS, f"the second caller waited {waited:.2f}s behind the probe"
        assert answer.status == DiscoveryStatus.PROBING
        assert list_opencode_models().found == ["opencode/a"]


def test_a_hung_cli_cannot_be_probed_back_to_back():
    # A0c. A hang burns the full budget before it fails. Holding that failure for
    # less time than the budget itself means the next request starts probing as
    # the last one gives up, so a probe is always in flight.
    assert FAILURE_CACHE_TTL_SECONDS > DISCOVERY_TIMEOUT_SECONDS


def test_adapter_availability_follows_the_binary(monkeypatch, tmp_path):
    monkeypatch.setenv("LOREGARDEN_OPENCODE_BIN", str(tmp_path / "nope"))
    assert adapter_available("opencode") is False


def test_run_log_reads_opencode_events_not_claude_field_names():
    text_event = {
        "type": "text",
        "sessionID": "ses_1",
        "part": {"type": "text", "text": "the answer"},
    }
    tool_event = {
        "type": "tool_use",
        "sessionID": "ses_1",
        "part": {"type": "tool", "tool": "read"},
    }

    assert format_stream_payload(text_event) == ("OUT", "the answer")
    assert format_stream_payload(tool_event)[0] == "TOOL"
    assert "read" in format_stream_payload(tool_event)[1]


def test_claude_tool_events_still_use_their_own_shape():
    # `tool_use` is a type name both CLIs spend; only OpenCode's carries sessionID.
    claude_event = {"type": "tool_use", "tool_name": "Bash"}

    assert format_stream_payload(claude_event)[1].endswith("Bash")
