"""Workspace CLI runtime settings — adapter, model, and reasoning-effort selection.

One precedence chain, one resolver. Surfaces (stage runs, triage, ticket studio,
terminal handoff) all call ``resolve_model_for_adapter`` and
``resolve_effort_for_adapter`` for whichever adapter ``resolve_effective_adapter``
selected — they do not each invent their own.

Effort is stored per adapter rather than shared, because the ladders differ
(`xhigh` means nothing to LM Studio) and so does the delivery mechanism: Claude
Code has a `--effort` flag, cursor takes a bracket parameter on a parameterized
model id, LM Studio reads OpenAI's `reasoning_effort` request field, and opencode
takes `--variant`.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import PurePath

from loregarden.config import settings
from loregarden.models.domain import (
    CliAdapter,
    Ticket,
    Workspace,
    WorkspaceRuntimeSettings,
    WorkspaceRuntimeUpdate,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.adapter_binaries import ADAPTER_BINARIES
from loregarden.services.codex_model_availability import require_available_codex_model
from loregarden.services.image_input import image_input_adapter, image_input_reroute_note
from sqlmodel import Session

CLI_ADAPTER_OPTIONS: list[dict[str, str]] = [
    {"id": "default", "label": "Workspace default"},
    {"id": "local", "label": "Local stub (dev/tests)"},
    {"id": "claude", "label": "Claude Code"},
    {"id": "cursor", "label": "Cursor Agent"},
    {"id": "codex", "label": "Codex CLI"},
    {"id": "lmstudio", "label": "LM Studio"},
    {"id": "opencode", "label": "OpenCode"},
]

#: `AgentRun.command` carries this instead of an argv when a harness outside this process ran the
#: turn. Mirrors `external_harness.EXTERNAL_HARNESS_COMMAND_PREFIX`, spelled here rather than
#: imported because that module imports half the service layer and this one is a leaf.
_EXTERNAL_HARNESS_PREFIX = "[external-harness] "

#: Each adapter's binary name, for reading a command backwards. Built from `ADAPTER_BINARIES`
#: so the two sides cannot drift: `cursor-agent` is the binary, `cursor` is the adapter id, and
#: both spellings occur in the live `command` column.
_ADAPTER_BY_TOKEN: dict[str, str] = {
    **{binary: adapter for adapter, (binary, _env) in ADAPTER_BINARIES.items()},
    **{adapter: adapter for adapter in ADAPTER_BINARIES},
}


def adapter_for_command(command: str) -> str:
    """Which CLI ran an agent turn, read from the argv the run recorded.

    No column records the adapter, so `AgentRun.command` is the only evidence — which is the
    point: a workspace or ticket pin can override an agent's configured adapter, and this is what
    actually ran. The Hive map needs it to tell "this adapter writes no tool-call lines" from
    "this run has made no call yet" (lg-hive-office-2784, S7).

    `""` means no adapter could be resolved, and is an answer rather than a failure: 790 of 6,211
    live rows carry an empty command, and S7 renders them `activity unknown — adapter not
    recorded`. A guess would be worse than nothing, so only the *first* word is read (a Claude
    command naming `cursor-agent` in a `--add-dir` path is still a Claude run) and only an exact
    binary or adapter name resolves — `claudette`, `my-claude-wrapper` and `claude.backup` are all
    `""`, which a substring or suffix-tolerant test would claim for Claude.

    `[external-harness] claude_code` resolves to `""` on purpose. The prefix is followed by an
    `ExternalHarness` value, not a binary, so `claude_code` names no adapter — and those 367 runs
    stream nothing into `run_log_lines` (0 of them carry one `call ·` line), so unknown activity
    is the honest reading. Mapping it through to `claude` would render every one `no calls yet`.
    """
    tokens = command.removeprefix(_EXTERNAL_HARNESS_PREFIX).split()
    if not tokens:
        return ""
    return _ADAPTER_BY_TOKEN.get(PurePath(tokens[0]).name, "")


def adapter_available(adapter: str) -> bool:
    """Whether the adapter's CLI can be spawned on this machine."""
    binary = ADAPTER_BINARIES.get(adapter)
    if binary is None:
        return True
    name, env_key = binary
    override = os.environ.get(env_key)
    if override:
        return bool(shutil.which(override) or os.path.exists(override))
    return shutil.which(name) is not None


def cli_adapter_options() -> list[dict[str, str | bool]]:
    """Adapter catalogue annotated with local CLI availability."""
    return [{**opt, "available": adapter_available(opt["id"])} for opt in CLI_ADAPTER_OPTIONS]


# Pinned ids are what `claude --model` accepts: a floating alias, or a model's
# full name. Aliases track the newest release in their tier; a pinned id keeps a
# run reproducible across a model launch. Retired ids are deliberately absent —
# a pin the CLI can no longer resolve fails the run, so they are worse than the
# alias they used to mean.
CLAUDE_MODEL_OPTIONS: list[dict[str, str]] = [
    {"id": "", "label": "Default (Claude Code profile)"},
    {"id": "opus", "label": "Opus — latest alias"},
    {"id": "sonnet", "label": "Sonnet — latest alias"},
    {"id": "haiku", "label": "Haiku — latest alias"},
    {"id": "fable", "label": "Fable — latest alias"},
    {"id": "claude-opus-5", "label": "Claude Opus 5 (pinned)"},
    {"id": "claude-sonnet-5", "label": "Claude Sonnet 5 (pinned)"},
    {"id": "claude-fable-5", "label": "Claude Fable 5 (pinned)"},
    {"id": "claude-opus-4-8", "label": "Claude Opus 4.8 (pinned)"},
    {"id": "claude-haiku-4-5-20251001", "label": "Claude Haiku 4.5 (pinned)"},
]

# ``supports_effort`` marks cursor's *parameterized* models — the only ones whose
# id accepts a bracket override (``claude-opus-4-8[effort=high]``, per
# `cursor-agent --help`). Appending brackets to a plain id like ``gpt-5`` makes
# the CLI reject the model, so the effort pin is gated on this flag rather than
# applied to whatever id happens to be selected.
CURSOR_MODEL_OPTIONS: list[dict[str, str | bool]] = [
    {"id": "", "label": "Default (Cursor profile)", "supports_effort": False},
    {"id": "claude-opus-4-8", "label": "Claude Opus 4.8", "supports_effort": True},
    {"id": "sonnet-4", "label": "Sonnet 4", "supports_effort": False},
    {"id": "sonnet-4-thinking", "label": "Sonnet 4 Thinking", "supports_effort": False},
    {"id": "gpt-5", "label": "GPT-5", "supports_effort": False},
]

CURSOR_EFFORT_MODELS = frozenset(
    str(opt["id"]) for opt in CURSOR_MODEL_OPTIONS if opt.get("supports_effort")
)

CODEX_MODEL_OPTIONS: list[dict[str, str]] = [
    {"id": "", "label": "Default (Codex profile)"},
]
# Live pins come from ``codex_discovery.codex_model_options`` (``codex debug models``).
# The static list above is only the empty "use profile default" row used when
# discovery finds nothing — never a hard-coded model id that ChatGPT/API accounts
# may reject.

OPENCODE_MODEL_OPTIONS: list[dict[str, str]] = [
    {"id": "", "label": "Default (OpenCode profile)"},
]
# Same arrangement, live list from ``opencode_discovery.opencode_model_options``.
# OpenCode ids are ``provider/model`` and depend on which providers the operator
# has authenticated, so there is no static id worth shipping here either.

# Effort ladders differ by provider, so they are catalogued per adapter rather
# than shared. Claude Code takes `--effort` natively; cursor expresses it as a
# bracket parameter on a parameterized model id; LM Studio is OpenAI-compatible,
# where the field is `reasoning_effort` and only the classic three levels are
# standard.
CLAUDE_EFFORT_OPTIONS: list[dict[str, str]] = [
    {"id": "", "label": "Default (Claude Code decides)"},
    {"id": "low", "label": "Low — scoped, latency-sensitive work"},
    {"id": "medium", "label": "Medium — cost-conscious balance"},
    {"id": "high", "label": "High — Claude Code default"},
    {"id": "xhigh", "label": "Extra high — best for coding/agentic"},
    {"id": "max", "label": "Max — correctness over cost"},
]

CURSOR_EFFORT_OPTIONS: list[dict[str, str]] = [
    {"id": "", "label": "Default (Cursor decides)"},
    {"id": "low", "label": "Low"},
    {"id": "medium", "label": "Medium"},
    {"id": "high", "label": "High"},
]

LMSTUDIO_EFFORT_OPTIONS: list[dict[str, str]] = [
    {"id": "", "label": "Default (model's own setting)"},
    {"id": "low", "label": "Low"},
    {"id": "medium", "label": "Medium"},
    {"id": "high", "label": "High"},
]

# `opencode run --variant` is described by the CLI as "provider-specific reasoning
# effort, e.g. high, max, minimal". OpenCode drops a variant the selected model
# does not define rather than erroring, so an unsupported level costs the run
# nothing — unlike claude/cursor, where a bad value fails the invocation.
OPENCODE_EFFORT_OPTIONS: list[dict[str, str]] = [
    {"id": "", "label": "Default (model's own variant)"},
    {"id": "minimal", "label": "Minimal"},
    {"id": "low", "label": "Low"},
    {"id": "medium", "label": "Medium"},
    {"id": "high", "label": "High"},
    {"id": "max", "label": "Max"},
]

EFFORT_OPTIONS_BY_ADAPTER: dict[str, list[dict[str, str]]] = {
    "claude": CLAUDE_EFFORT_OPTIONS,
    "cursor": CURSOR_EFFORT_OPTIONS,
    "lmstudio": LMSTUDIO_EFFORT_OPTIONS,
    "opencode": OPENCODE_EFFORT_OPTIONS,
}

VALID_CLI_ADAPTERS = {opt["id"] for opt in CLI_ADAPTER_OPTIONS}
_ADAPTER_LABELS = {opt["id"]: opt["label"] for opt in CLI_ADAPTER_OPTIONS}


def adapter_label(adapter: str) -> str:
    """The adapter's name as the settings UI spells it, or the id when unknown."""
    return _ADAPTER_LABELS.get(adapter, adapter)


#: The adapter id that means "no opinion — inherit from the level below".
#: Not a provider; it is the absence of a choice, spelled so a stored setting can
#: hold it. See `pinned_adapter`.
#: Spelled as the bare value, not ``CliAdapter.DEFAULT``: ``CliAdapter`` is a
#: ``str, Enum``, whose ``str()`` renders the member name rather than the value,
#: and ``pinned_adapter`` puts this through ``str()``.
INHERIT_ADAPTER = "default"

# Adapters that take a ``--model`` / model-id pin. local does not.
MODEL_PIN_ADAPTERS = frozenset({"claude", "cursor", "codex", "lmstudio", "opencode"})

# Adapters with a reasoning-effort control. Same set today, but the two are
# distinct concepts — keep them separate so adding a model-only adapter does not
# silently claim effort support.
EFFORT_PIN_ADAPTERS = frozenset(EFFORT_OPTIONS_BY_ADAPTER)


@dataclass(frozen=True)
class WorkspaceCliSettings:
    cli_adapter: str = "default"
    claude_model: str = ""
    cursor_model: str = ""
    codex_model: str = ""
    lmstudio_base_url: str = ""
    lmstudio_model: str = ""
    lmstudio_max_iterations: int = 0
    opencode_model: str = ""
    claude_effort: str = ""
    cursor_effort: str = ""
    lmstudio_effort: str = ""
    opencode_effort: str = ""


def workspace_cli_settings(workspace: Workspace | None) -> WorkspaceCliSettings:
    if not workspace:
        return WorkspaceCliSettings()
    return WorkspaceCliSettings(
        cli_adapter=workspace.cli_adapter or "default",
        claude_model=workspace.claude_model or "",
        cursor_model=workspace.cursor_model or "",
        codex_model=workspace.codex_model or "",
        lmstudio_base_url=workspace.lmstudio_base_url or "",
        lmstudio_model=workspace.lmstudio_model or "",
        lmstudio_max_iterations=workspace.lmstudio_max_iterations or 0,
        opencode_model=workspace.opencode_model or "",
        claude_effort=workspace.claude_effort or "",
        cursor_effort=workspace.cursor_effort or "",
        lmstudio_effort=workspace.lmstudio_effort or "",
        opencode_effort=workspace.opencode_effort or "",
    )


def resolve_effective_adapter(
    *,
    workspace: Workspace | None,
    ticket_adapter: str = "default",
    agent_id: str = "",
) -> str:
    """The harness a turn runs on: env, then ticket, then workspace, then process.

    ``agent_id`` names the agent of a stage run. An agent that judges images is
    moved off a tier's harness that would not show it the pixels
    (`services.image_input`); the env override, an explicit force, still wins.
    """
    env_override = os.environ.get("LOREGARDEN_CLI_ADAPTER")
    if env_override:
        return env_override
    return image_input_adapter(agent_id, _tiers_adapter(workspace, ticket_adapter))


def _tiers_adapter(workspace: Workspace | None, ticket_adapter: str) -> str:
    """The harness the ticket, workspace and process tiers pick, in that order."""
    if ticket_adapter and ticket_adapter != CliAdapter.DEFAULT:
        return ticket_adapter

    ws = workspace_cli_settings(workspace)
    if ws.cli_adapter and ws.cli_adapter != CliAdapter.DEFAULT:
        return ws.cli_adapter

    return settings.cli_adapter


def image_reroute_note_for_run(
    *, workspace: Workspace | None, ticket_adapter: str, agent_id: str
) -> str:
    """The run-log line saying an image-judging agent was moved to claude, or ""."""
    if os.environ.get("LOREGARDEN_CLI_ADAPTER"):
        return ""
    return image_input_reroute_note(agent_id, _tiers_adapter(workspace, ticket_adapter))


def adapter_pin_source(*, workspace: Workspace | None, ticket_adapter: str = "default") -> str:
    """Which tier pinned the adapter. Walks the same chain as
    ``resolve_effective_adapter``. Last tier is ``process`` (settings.cli_adapter).
    """
    if os.environ.get("LOREGARDEN_CLI_ADAPTER"):
        return "env"
    if ticket_adapter and ticket_adapter != CliAdapter.DEFAULT:
        return "ticket"
    ws = workspace_cli_settings(workspace)
    if ws.cli_adapter and ws.cli_adapter != CliAdapter.DEFAULT:
        return "workspace"
    return "process"


def adapter_override_warning(
    *,
    agent_id: str,
    selected_adapter: str,
    dropped_model: str,
) -> str:
    """Say, in a run's log, that a Claude-authored model pin was dropped.

    Remaining ``default_model`` / stage ``model`` / ``claude_model`` pins are
    Claude-authored until lg-protocol-executors-981: they apply iff the selected
    harness is claude. Silent when nothing was dropped or the pin still applies.
    """
    if not dropped_model or adapter_model_pins_apply(
        pin_adapter=CliAdapter.CLAUDE, selected_adapter=selected_adapter
    ):
        return ""
    return (
        f"Agent '{agent_id}' model pin '{dropped_model}' does not apply to "
        f"{selected_adapter} and was dropped."
    )


#: Interactive chat rails do not inherit ``workspace.cli_adapter``. Callers pass
#: this as ``surface_default`` so an unpinned Home / branch-triage / ticket-triage
#: session stays on Claude rather than the pipeline process default (local).
CHAT_SURFACE_DEFAULT = CliAdapter.CLAUDE


def resolve_chat_adapter(*, surface_default: str, override_json: str = "") -> str:
    """The adapter for an interactive chat surface — the workspace pipeline
    adapter deliberately does not reach it.

    A workspace's ``cli_adapter`` is a throughput and cost decision about
    unattended pipeline runs. A chat rail is the opposite situation: an operator
    is sitting in front of it, and an adapter without the permission bridge costs
    them the whole interactive surface — inbox approvals, streamed thinking,
    steering — so the rail can only answer, never act on anything that needs a
    decision. Inheriting that choice is what made ticket triage feel powerless on
    a codex workspace.

    Only an explicit, deliberate override reaches chat: the global
    ``LOREGARDEN_CLI_ADAPTER`` env pin, or the surface's own runtime override
    blob (a ticket's ``triage_runtime_json``). Otherwise ``surface_default``
    wins (callers pass ``CHAT_SURFACE_DEFAULT``).
    """
    env_override = os.environ.get("LOREGARDEN_CLI_ADAPTER")
    if env_override:
        return env_override

    return (
        pinned_adapter(json.loads(override_json or "{}")) or surface_default or settings.cli_adapter
    )


def pinned_adapter(overrides: dict) -> str:
    """The adapter a runtime-override blob actually pins, or "" when it defers.

    ``INHERIT_ADAPTER`` and a missing key mean the same thing — "no opinion, use
    whatever the surface would have used" — and every caller has to collapse the
    two before it can ask "was an adapter chosen here?".
    """
    adapter = str(overrides.get("cli_adapter") or INHERIT_ADAPTER)
    return "" if adapter == INHERIT_ADAPTER else adapter


def _first_set(*values: str) -> str:
    for value in values:
        if value:
            return value
    return ""


def adapter_model_pins_apply(*, pin_adapter: str, selected_adapter: str) -> bool:
    """Whether a model pin was authored against the selected harness.

    Remaining ``default_model`` / stage ``model`` / ``claude_model`` pins are
    Claude-authored until lg-protocol-executors-981; callers pass
    ``CliAdapter.CLAUDE``. Empty or inherit (``default``) is not a pin.
    """
    return (
        bool(pin_adapter) and pin_adapter != CliAdapter.DEFAULT and pin_adapter == selected_adapter
    )


def ticket_model_for_adapter(
    adapter: str,
    *,
    claude_model: str = "",
    cursor_model: str = "",
    codex_model: str = "",
    lmstudio_model: str = "",
    opencode_model: str = "",
) -> str:
    """Pick the ticket-runtime model field that matches the selected adapter."""
    if adapter == CliAdapter.CLAUDE:
        return claude_model
    if adapter == CliAdapter.CURSOR:
        return cursor_model
    if adapter == CliAdapter.CODEX:
        return codex_model
    if adapter == CliAdapter.LMSTUDIO:
        return lmstudio_model
    if adapter == CliAdapter.OPENCODE:
        return opencode_model
    return ""


def ticket_effort_for_adapter(
    adapter: str,
    *,
    claude_effort: str = "",
    cursor_effort: str = "",
    lmstudio_effort: str = "",
    opencode_effort: str = "",
) -> str:
    """Pick the ticket-runtime effort field that matches the selected adapter."""
    if adapter == CliAdapter.CLAUDE:
        return claude_effort
    if adapter == CliAdapter.CURSOR:
        return cursor_effort
    if adapter == CliAdapter.LMSTUDIO:
        return lmstudio_effort
    if adapter == CliAdapter.OPENCODE:
        return opencode_effort
    return ""


def resolve_model_for_adapter(
    adapter: str,
    workspace: Workspace | None,
    *,
    ticket_model: str = "",
    stage_model: str = "",
    agent_model: str = "",
    fallback_model: str = "",
) -> str:
    """Resolve the model id for one concrete adapter.

    Precedence (shared by every surface): env → ticket → stage → agent →
    workspace → global settings. Callers must only pass stage/agent pins that
    belong to this adapter (see ``adapter_model_pins_apply``).

    ``fallback_model`` is a fallback-chain entry's own model
    (`services.provider_fallback`). It takes the workspace tier, ahead of the
    workspace's own field for this adapter, so env and ticket pins still win.
    """
    if adapter not in MODEL_PIN_ADAPTERS:
        return ""

    ws = workspace_cli_settings(workspace)
    if adapter == CliAdapter.CLAUDE:
        return _first_set(
            os.environ.get("LOREGARDEN_CLAUDE_MODEL", ""),
            ticket_model,
            stage_model,
            agent_model,
            fallback_model or ws.claude_model,
            settings.claude_model,
        )
    if adapter == CliAdapter.CURSOR:
        return _first_set(
            os.environ.get("LOREGARDEN_CURSOR_MODEL", ""),
            ticket_model,
            stage_model,
            agent_model,
            fallback_model or ws.cursor_model,
            settings.cursor_model,
        )
    if adapter == CliAdapter.CODEX:
        return _first_set(
            os.environ.get("LOREGARDEN_CODEX_MODEL", ""),
            ticket_model,
            stage_model,
            agent_model,
            fallback_model or ws.codex_model,
            settings.codex_model,
        )
    if adapter == CliAdapter.OPENCODE:
        return _first_set(
            os.environ.get("LOREGARDEN_OPENCODE_MODEL", ""),
            ticket_model,
            stage_model,
            agent_model,
            fallback_model or ws.opencode_model,
            settings.opencode_model,
        )
    # lmstudio
    return _first_set(
        os.environ.get("LOREGARDEN_LMSTUDIO_MODEL", ""),
        ticket_model,
        stage_model,
        agent_model,
        fallback_model or ws.lmstudio_model,
        settings.lmstudio_model,
    )


def resolve_effort_for_adapter(
    adapter: str,
    workspace: Workspace | None,
    *,
    ticket_effort: str = "",
    fallback_effort: str = "",
) -> str:
    """Resolve the reasoning-effort level for one concrete adapter.

    ``fallback_effort`` takes the workspace tier, as ``fallback_model`` does.

    Same precedence chain as ``resolve_model_for_adapter`` minus the stage/agent
    tiers, which carry no effort pin. An unsupported level is dropped rather than
    forwarded: the CLIs reject an unknown value outright, and silently running at
    the provider default beats failing every run in the workspace.
    """
    if adapter not in EFFORT_PIN_ADAPTERS:
        return ""

    ws = workspace_cli_settings(workspace)
    env_key = f"LOREGARDEN_{adapter.upper()}_EFFORT"
    if adapter == CliAdapter.CLAUDE:
        resolved = _first_set(
            os.environ.get(env_key, ""),
            ticket_effort,
            fallback_effort or ws.claude_effort,
            settings.claude_effort,
        )
    elif adapter == CliAdapter.CURSOR:
        resolved = _first_set(
            os.environ.get(env_key, ""),
            ticket_effort,
            fallback_effort or ws.cursor_effort,
            settings.cursor_effort,
        )
    elif adapter == CliAdapter.OPENCODE:
        resolved = _first_set(
            os.environ.get(env_key, ""),
            ticket_effort,
            fallback_effort or ws.opencode_effort,
            settings.opencode_effort,
        )
    else:
        resolved = _first_set(
            os.environ.get(env_key, ""),
            ticket_effort,
            fallback_effort or ws.lmstudio_effort,
            settings.lmstudio_effort,
        )

    valid = {opt["id"] for opt in EFFORT_OPTIONS_BY_ADAPTER[adapter]}
    return resolved if resolved in valid else ""


def apply_cursor_effort(model: str, effort: str) -> str:
    """Fold an effort level into a cursor model id as a bracket parameter.

    Cursor has no `--effort` flag; a parameterized model takes overrides inline
    (``claude-opus-4-8[effort=high]``). Only ids known to be parameterized are
    rewritten — brackets on a plain id make `cursor-agent` reject the model — and
    an id the operator already bracketed themselves is left alone.
    """
    if not model or not effort or "[" in model:
        return model
    if model not in CURSOR_EFFORT_MODELS:
        return model
    return f"{model}[effort={effort}]"


def resolve_claude_model(
    workspace: Workspace | None,
    *,
    ticket_model: str = "",
    stage_model: str = "",
    agent_model: str = "",
) -> str:
    return resolve_model_for_adapter(
        "claude",
        workspace,
        ticket_model=ticket_model,
        stage_model=stage_model,
        agent_model=agent_model,
    )


# Models too weak to reliably drive Loregarden MCP tool calls. run_43ea0c: a
# haiku learning agent could not invoke the loregarden_* tools (tried them as
# shell commands, then fell back to hand-writing a LEARNINGS.md file).
WEAK_MCP_CLAUDE_MODELS = ("haiku",)

#: What a chat turn runs on when nothing names a model: no env, agent or workspace
#: pin. It was `haiku`, so a workspace that set no model (loremaker) had its ticket
#: threads driven by the model named above as too weak for the tools they exist to
#: call: 13 turns on 4 tickets to 2026-12-24 guessed at the block, asked the
#: operator what only a tool could answer, and named an unrelated PR as the fix.
DEFAULT_CHAT_CLAUDE_MODEL = "sonnet"


def weak_mcp_model_warning(model: str, adapter: str) -> str | None:
    """Return a warning if a claude agent that must drive MCP tools is pinned to a
    model too weak to call them reliably; otherwise None."""
    if adapter != CliAdapter.CLAUDE or not model:
        return None
    lowered = model.lower()
    if any(weak in lowered for weak in WEAK_MCP_CLAUDE_MODELS):
        return (
            f"Model '{model}' may be too weak to reliably drive Loregarden MCP tools "
            "(loregarden_* calls). Consider sonnet or stronger for stages that call MCP tools."
        )
    return None


def resolve_cursor_model(
    workspace: Workspace | None,
    *,
    ticket_model: str = "",
    stage_model: str = "",
    agent_model: str = "",
) -> str:
    return resolve_model_for_adapter(
        "cursor",
        workspace,
        ticket_model=ticket_model,
        stage_model=stage_model,
        agent_model=agent_model,
    )


def resolve_lmstudio_base_url(workspace: Workspace | None) -> str:
    env_url = os.environ.get("LOREGARDEN_LMSTUDIO_BASE_URL")
    if env_url:
        return env_url
    ws = workspace_cli_settings(workspace)
    return ws.lmstudio_base_url or settings.lmstudio_base_url


#: A cap above this is not a configuration, it is a runaway. Each iteration is a
#: full model conversation, so the ceiling is about spend as much as time.
MAX_LMSTUDIO_ITERATIONS = 20


def resolve_lmstudio_max_iterations(workspace: Workspace | None) -> int:
    """How many fresh-context iterations one LM Studio stage may take.

    Env, then workspace, then the global default — the same precedence as
    `resolve_lmstudio_base_url` beside it.

    Validated HERE rather than where it is used, because a nonsense value should
    fail at the moment somebody configures it, not several minutes into a stage
    that then has no bound at all. A zero, a negative, a word, or a number past
    `MAX_LMSTUDIO_ITERATIONS` are all refused rather than clamped: silently
    substituting a different number for the one an operator wrote is how a
    setting stops meaning what it says.
    """
    raw = os.environ.get("LOREGARDEN_LMSTUDIO_MAX_ITERATIONS")
    source = "LOREGARDEN_LMSTUDIO_MAX_ITERATIONS"
    if raw is None:
        workspace_value = workspace_cli_settings(workspace).lmstudio_max_iterations
        if workspace_value:
            raw, source = str(workspace_value), "the workspace setting"
        else:
            return settings.lmstudio_max_iterations

    try:
        value = int(raw)
    except ValueError:
        raise ValueError(f"{source} must be a whole number of iterations, got {raw!r}.") from None
    if value < 1 or value > MAX_LMSTUDIO_ITERATIONS:
        raise ValueError(f"{source} must be between 1 and {MAX_LMSTUDIO_ITERATIONS}, got {value}.")
    return value


def resolve_lmstudio_model(
    workspace: Workspace | None,
    *,
    ticket_model: str = "",
    stage_model: str = "",
    agent_model: str = "",
) -> str:
    return resolve_model_for_adapter(
        "lmstudio",
        workspace,
        ticket_model=ticket_model,
        stage_model=stage_model,
        agent_model=agent_model,
    )


RUNTIME_OVERRIDE_FIELDS = (
    "claude_model",
    "cursor_model",
    "codex_model",
    "lmstudio_base_url",
    "lmstudio_model",
    "opencode_model",
    "claude_effort",
    "cursor_effort",
    "lmstudio_effort",
    "opencode_effort",
)


def parse_runtime_settings(runtime_json: str) -> WorkspaceRuntimeSettings:
    """Read one of the `*_runtime_json` override blobs (orchestration, triage, studio…)."""
    data = json.loads(runtime_json or "{}")
    return WorkspaceRuntimeSettings(
        cli_adapter=str(data.get("cli_adapter") or "default"),
        claude_model=str(data.get("claude_model") or ""),
        cursor_model=str(data.get("cursor_model") or ""),
        codex_model=str(data.get("codex_model") or ""),
        lmstudio_base_url=str(data.get("lmstudio_base_url") or ""),
        lmstudio_model=str(data.get("lmstudio_model") or ""),
        opencode_model=str(data.get("opencode_model") or ""),
        claude_effort=str(data.get("claude_effort") or ""),
        cursor_effort=str(data.get("cursor_effort") or ""),
        lmstudio_effort=str(data.get("lmstudio_effort") or ""),
        opencode_effort=str(data.get("opencode_effort") or ""),
    )


def apply_runtime_overrides(workspace: Workspace, runtime_json: str) -> Workspace:
    """Layer a runtime override blob onto a workspace, ignoring unset fields.

    Returns a copy: callers pass the result to an agent invocation rather than persisting it,
    so the stored workspace defaults stay intact.
    """
    overrides = json.loads(runtime_json or "{}")
    if not overrides:
        return workspace
    data = workspace.model_dump()
    adapter = pinned_adapter(overrides)
    if adapter:
        data["cli_adapter"] = adapter
    for field in RUNTIME_OVERRIDE_FIELDS:
        value = str(overrides.get(field) or "").strip()
        if value:
            data[field] = value
    return Workspace.model_validate(data)


def validated_effort_pins(body: WorkspaceRuntimeUpdate) -> dict[str, str]:
    """The three effort pins, stripped, or ``ValueError`` naming the bad field.

    Rejecting at the write rather than at the run: the resolver drops an unknown
    level silently, which is the right thing mid-run but would leave an operator
    staring at a saved setting that never takes effect.
    """
    pins = {
        "claude_effort": body.claude_effort.strip(),
        "cursor_effort": body.cursor_effort.strip(),
        "lmstudio_effort": body.lmstudio_effort.strip(),
        "opencode_effort": body.opencode_effort.strip(),
    }
    for field, value in pins.items():
        adapter = field.removesuffix("_effort")
        if value not in {opt["id"] for opt in EFFORT_OPTIONS_BY_ADAPTER[adapter]}:
            raise ValueError(f"Invalid {field}: {value}")
    return pins


def runtime_override_json(body: WorkspaceRuntimeUpdate) -> str:
    """A validated override blob for one of the `*_runtime_json` columns.

    ``ValueError`` names the bad field, so a write endpoint can answer 400 rather
    than store a pin the resolver would drop at run time.
    """
    if body.cli_adapter not in VALID_CLI_ADAPTERS:
        raise ValueError(f"Invalid cli_adapter: {body.cli_adapter}")
    efforts = validated_effort_pins(body)
    return json.dumps(
        {
            **runtime_model_pins(body),
            "opencode_model": body.opencode_model.strip(),
            **efforts,
        }
    )


def runtime_model_pins(body: WorkspaceRuntimeUpdate) -> dict[str, str]:
    """The adapter and per-adapter model pins of an override, trimmed.

    Raises when the codex model is not one this machine offers. The caller
    checks `cli_adapter` against `VALID_CLI_ADAPTERS` first.
    """
    return {
        "cli_adapter": body.cli_adapter,
        "claude_model": body.claude_model.strip(),
        "cursor_model": body.cursor_model.strip(),
        "codex_model": require_available_codex_model(body.codex_model),
        "lmstudio_base_url": body.lmstudio_base_url.strip(),
        "lmstudio_model": body.lmstudio_model.strip(),
    }


def get_ticket_orchestration_runtime(ticket: Ticket) -> WorkspaceRuntimeSettings:
    return parse_runtime_settings(ticket.orchestration_runtime_json)


def set_ticket_orchestration_runtime(
    session: Session,
    ticket: Ticket,
    body: WorkspaceRuntimeUpdate,
) -> WorkspaceRuntimeSettings:
    ticket.orchestration_runtime_json = runtime_override_json(body)
    ticket.updated_at = utcnow()
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return get_ticket_orchestration_runtime(ticket)


def _effective_source(*tiers: tuple[str, str]) -> tuple[str, str]:
    """First (value, source) pair with a non-empty value, else ("", "cli-default")."""
    for value, source in tiers:
        if value:
            return value, source
    return "", "cli-default"


def resolve_runtime_effective(
    workspace: Workspace | None,
    *,
    ticket_runtime: WorkspaceRuntimeSettings | None = None,
) -> dict:
    """What a run started right now would actually invoke, and which tier decided it.

    The selects show what an operator *pinned*, which is usually "Default" — that
    label alone never says which model the CLI will pick or where the choice came
    from. This reports the resolved values so the UI can show the run that would
    happen instead of the empty pin that hides it.
    """
    ticket = ticket_runtime or WorkspaceRuntimeSettings()
    ws = workspace_cli_settings(workspace)

    adapter_source = adapter_pin_source(workspace=workspace, ticket_adapter=ticket.cli_adapter)
    adapter = resolve_effective_adapter(workspace=workspace, ticket_adapter=ticket.cli_adapter)

    model = resolve_model_for_adapter(
        adapter,
        workspace,
        ticket_model=ticket_model_for_adapter(
            adapter,
            claude_model=ticket.claude_model,
            cursor_model=ticket.cursor_model,
            codex_model=ticket.codex_model,
            lmstudio_model=ticket.lmstudio_model,
            opencode_model=ticket.opencode_model,
        ),
    )
    effort = resolve_effort_for_adapter(
        adapter,
        workspace,
        ticket_effort=ticket_effort_for_adapter(
            adapter,
            claude_effort=ticket.claude_effort,
            cursor_effort=ticket.cursor_effort,
            lmstudio_effort=ticket.lmstudio_effort,
            opencode_effort=ticket.opencode_effort,
        ),
    )

    # Which tier supplied the model/effort, recomputed the same way the resolvers
    # walk their chains. Stage and agent pins are excluded: they belong to a run
    # that does not exist yet.
    model_source = _effective_source(
        (os.environ.get(f"LOREGARDEN_{adapter.upper()}_MODEL", ""), "env"),
        (
            ticket_model_for_adapter(
                adapter,
                claude_model=ticket.claude_model,
                cursor_model=ticket.cursor_model,
                codex_model=ticket.codex_model,
                lmstudio_model=ticket.lmstudio_model,
                opencode_model=ticket.opencode_model,
            ),
            "ticket",
        ),
        (
            ticket_model_for_adapter(
                adapter,
                claude_model=ws.claude_model,
                cursor_model=ws.cursor_model,
                codex_model=ws.codex_model,
                lmstudio_model=ws.lmstudio_model,
                opencode_model=ws.opencode_model,
            ),
            "workspace",
        ),
        (model, "global"),
    )[1]
    effort_source = _effective_source(
        (os.environ.get(f"LOREGARDEN_{adapter.upper()}_EFFORT", ""), "env"),
        (
            ticket_effort_for_adapter(
                adapter,
                claude_effort=ticket.claude_effort,
                cursor_effort=ticket.cursor_effort,
                lmstudio_effort=ticket.lmstudio_effort,
                opencode_effort=ticket.opencode_effort,
            ),
            "ticket",
        ),
        (
            ticket_effort_for_adapter(
                adapter,
                claude_effort=ws.claude_effort,
                cursor_effort=ws.cursor_effort,
                lmstudio_effort=ws.lmstudio_effort,
                opencode_effort=ws.opencode_effort,
            ),
            "workspace",
        ),
        (effort, "global"),
    )[1]

    return {
        "cli_adapter": adapter,
        "cli_adapter_source": adapter_source,
        "model": model,
        "model_source": model_source if model else "cli-default",
        "effort": effort,
        "effort_source": effort_source if effort else "cli-default",
        "supports_model": adapter in MODEL_PIN_ADAPTERS,
        "supports_effort": adapter in EFFORT_PIN_ADAPTERS,
    }
