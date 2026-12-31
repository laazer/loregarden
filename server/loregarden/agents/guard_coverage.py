"""Which runtime guard is missing from which way of launching an agent, and why.

A guard is wired into one launch builder at a time, so a new one reached the path
its incident happened on and nobody asked about the rest: merge turns had neither
the HTTP guard nor a hold on background work, and 6 of the 12 merge turns refused
for changing nothing between 2026-12-10 and 2026-12-29 had ended waiting on their
own test run (lg-workflow-integrity-3566).

``guard_gap`` answers for every guard on every path, and `test_guard_coverage`
compares each answer with the hooks that path's builder really installs. A new
guard, path or adapter fails there until it is enforced or given a reason here.
A reason is a claim about the path, so write one a reviewer can check.
"""

from __future__ import annotations

from enum import Enum

from loregarden.agents.cli_hook_settings import STASH_GUARD_UNSUPPORTED
from loregarden.models.domain import CliAdapter


class RuntimeGuard(str, Enum):
    """A rule a hook enforces while the agent runs."""

    SHARED_STASH = "shared_stash"
    UNLEASED_SUITE = "unleased_suite"
    HOOK_BYPASS = "hook_bypass"
    BROAD_KILL = "broad_kill"
    CONTROL_PLANE_HTTP = "control_plane_http"
    OPERATOR_COMMANDS = "operator_commands"
    """The commands the operator's own checks refuse (`rule_command_guard`)."""
    BACKGROUND_WORK = "background_work"
    """The turn may not end while a command it started still runs."""
    STAGE_REPORT = "stage_report"
    """The turn may not end before its stage report is out."""


#: Operator-facing rule sentences. Two already lived as member docstrings; the
#: other five are the prohibition each hook actually refuses. A guard with no
#: sentence is no rule of its own: `OPERATOR_COMMANDS` carries rules people wrote.
GUARD_RULE_TEXT: dict[RuntimeGuard, str] = {
    RuntimeGuard.SHARED_STASH: "Do not take or move entries on the shared git stash.",
    RuntimeGuard.UNLEASED_SUITE: "Do not start a parallel test suite without a capacity lease.",
    RuntimeGuard.HOOK_BYPASS: "Do not skip this repository's git hooks.",
    RuntimeGuard.BROAD_KILL: "Do not kill processes that belong to another session's push.",
    RuntimeGuard.CONTROL_PLANE_HTTP: "Do not call this control plane's HTTP API from the shell.",
    RuntimeGuard.BACKGROUND_WORK: "The turn may not end while a command it started still runs.",
    RuntimeGuard.STAGE_REPORT: "The turn may not end before its stage report is out.",
}


class LaunchPath(str, Enum):
    """A way this control plane starts an agent."""

    STAGE = "stage"
    CHAT = "chat"
    """A one-shot or bridged turn whose product is its reply."""
    MERGE_TURN = "merge_turn"
    """A one-shot turn judged on the work it leaves (`CliAgentProfile.judged_on_work`)."""
    STAGE_ASK = "stage_ask"
    HANDOFF = "handoff"
    """A command a person pastes into their own terminal."""


#: The shell guards every run with a hook gets, whoever is watching it.
_EVERY_SHELL = frozenset(
    {
        RuntimeGuard.SHARED_STASH,
        RuntimeGuard.UNLEASED_SUITE,
        RuntimeGuard.HOOK_BYPASS,
        RuntimeGuard.BROAD_KILL,
    }
)

#: Guards on a shell command, as opposed to guards on ending the turn.
#: `OPERATOR_COMMANDS` needs the run's own checks in its environment, which a
#: command somebody pastes into a terminal is not given.
SHELL_GUARDS = _EVERY_SHELL | {
    RuntimeGuard.CONTROL_PLANE_HTTP,
    RuntimeGuard.OPERATOR_COMMANDS,
}

_NO_SHELL: dict[CliAdapter, str] = {
    CliAdapter.LMSTUDIO: "its tools are this server's MCP tools; it has no shell and no hooks",
    CliAdapter.LOCAL: "it runs no model and no commands",
}

_NO_STOP_HOOK: dict[CliAdapter, str] = {
    CliAdapter.CURSOR: "the cursor plugin wires no stop hook; a stage run that ends with no "
    "report is resumed once instead (`report_resume`)",
    CliAdapter.CODEX: "codex exec is given no stop hook",
    CliAdapter.OPENCODE: "opencode run is given no stop hook",
}

_CHAT_GAPS: dict[RuntimeGuard, str] = {
    RuntimeGuard.CONTROL_PLANE_HTTP: "a chat turn may use the API as the person it answers would",
    RuntimeGuard.BACKGROUND_WORK: "a chat turn answers a person and may leave work running",
}


def guard_gap(guard: RuntimeGuard, path: LaunchPath, adapter: CliAdapter) -> str:
    """Why ``guard`` does not hold on ``path`` run by ``adapter``, or "" when it does."""
    if adapter in _NO_SHELL:
        return _NO_SHELL[adapter]
    if guard is RuntimeGuard.STAGE_REPORT and path is not LaunchPath.STAGE:
        return "only a stage run writes a stage report"
    if path is LaunchPath.STAGE_ASK:
        return "its tools are read-only: it has no shell, so nothing to refuse or wait for"
    if path is LaunchPath.HANDOFF and (adapter is CliAdapter.CLAUDE or guard not in _EVERY_SHELL):
        return "a person starts it in their own terminal, watches it and can stop it"
    if path is LaunchPath.CHAT and guard in _CHAT_GAPS:
        return _CHAT_GAPS[guard]
    if guard in SHELL_GUARDS:
        return STASH_GUARD_UNSUPPORTED[adapter]
    return _NO_STOP_HOOK.get(adapter, "")
