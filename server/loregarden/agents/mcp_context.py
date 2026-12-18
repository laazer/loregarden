"""Loregarden MCP prompt context for agent runs."""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from lore_eden.instances.ports import instance_url
from loregarden.config import settings
from loregarden.mcp.caller import (
    CHAT_RUN_ENV,
    CHAT_RUN_HEADER,
    ORCHESTRATED_ENV,
    ORCHESTRATED_HEADER,
    RUN_ID_ENV,
    RUN_ID_HEADER,
)
from loregarden.models.domain import (
    AgentRun,
    CliAdapter,
    ContractAudience,
    ControlPlaneTransport,
    Ticket,
    ToolCallForm,
    WorkflowStageDef,
    Workspace,
)
from loregarden.services.mcp_registry import cli_server_entries
from loregarden.services.sandbox_endpoint import SandboxMcpUrlError, require_this_instance
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import Session

logger = logging.getLogger(__name__)

MCP_DOC_REL = Path("agents/common_assets/loregarden_mcp_v1.md")
MEMORY_DOC_REL = Path("agents/common_assets/memory_protocol_v1.md")
WORKFLOW_ENFORCEMENT_DOC_REL = Path("agents/common_assets/workflow_enforcement_v1.md")
UI_PRIMITIVES_DOC_REL = Path("agents/common_assets/ui_primitives_v1.md")

# Prompt-block caps for the common assets the CLI executor embeds. A doc over its
# cap is cut at a section boundary at runtime and the tail never reaches the agent,
# so `test_common_asset_caps` renders each one against these and fails first.
CONTROL_PLANE_MODULE_CAP = 12000
MEMORY_PROTOCOL_MODULE_CAP = 8000
UI_PRIMITIVES_MODULE_CAP = 6000
STAGE_REPORT_SECTION_TITLE = "STAGE REPORT CONTRACT"
_SECTION_DIVIDER_RE = re.compile(r"^-{20,}\s*$", re.MULTILINE)
MCP_SERVER_NAME = "loregarden"
CLAUDE_MCP_TOOL_PREFIX = f"mcp__{MCP_SERVER_NAME}__"

#: How a CLI-transport run invokes a control-plane tool from Bash. The wrapper
#: runs the tool in-process against the database, so it needs no server.
CLI_TOOL_COMMAND = "./scripts/loregarden-cli.sh mcp call"
#: Where Codex's code mode puts MCP tools: an object inside its `exec` tool,
#: not its visible tool list (`ToolCallForm.MCP_CODE_MODE`).
CODE_MODE_TOOL_NAMESPACE = "tools."
#: How long Codex waits for `scripts/mcp-server.sh` to answer `initialize`. Its own
#: default is 10 s, and the server measured 8.8 s alone on 2026-12-09 (imports
#: ~4.6 s, setup ~3.5 s): a run that misses it has no loregarden tools at all, and
#: 11 Codex stage runs that month looked for them and found none
#: (lg-workflow-integrity-3227).
# ceiling: a server start slower than 60 s on a loaded host — upgrade: start one shared
# stdio server per process and hand Codex its HTTP endpoint instead.
CODEX_MCP_STARTUP_TIMEOUT_SECONDS = 60

#: Where cursor-agent looks for MCP servers, relative to its project root and to
#: the home directory. It has no flag for any other location.
CURSOR_MCP_CONFIG_REL = Path(".cursor/mcp.json")

#: The headers cursor's loregarden entry must send for a run to reach the server
#: as itself. cursor takes no per-run MCP config, so the entry interpolates the
#: identity `_as_supervised` puts in the agent's environment; outside a run the
#: variables are unset, cursor sends the placeholder verbatim, and the server
#: reads that as "not orchestrated, no run" (verified against cursor-agent).
CURSOR_RUN_IDENTITY_HEADERS: dict[str, str] = {
    ORCHESTRATED_HEADER: f"${{env:{ORCHESTRATED_ENV}}}",
    RUN_ID_HEADER: f"${{env:{RUN_ID_ENV}}}",
}

#: The adapters this process actually wires its MCP server into — the union of
#: what ``append_mcp_cli_args`` and ``mcp_cli_env`` configure. Both read it, so
#: "which runs have MCP tools" has one answer rather than two that can drift.
MCP_WIRED_ADAPTERS: frozenset[CliAdapter] = frozenset(
    {CliAdapter.CLAUDE, CliAdapter.CURSOR, CliAdapter.CODEX, CliAdapter.OPENCODE}
)

#: Marks a run of prompt-asset text as belonging to one transport. Written as an
#: HTML comment so the asset still reads as ordinary markdown to a human.
_TRANSPORT_BLOCK_RE = re.compile(
    r"[ \t]*<!--\s*loregarden:transport=(?P<transport>\w+)\s*-->\n"
    r"(?P<body>.*?)"
    r"[ \t]*<!--\s*/loregarden:transport\s*-->\n?",
    re.DOTALL,
)


#: Marks a passage of the stage-report contract as one `ContractAudience`'s rules.
#: Same shape as the transport marker, for the same reason.
_AUDIENCE_BLOCK_RE = re.compile(
    r"[ \t]*<!--\s*loregarden:audience=(?P<audience>\w+)\s*-->\n"
    r"(?P<body>.*?)"
    r"[ \t]*<!--\s*/loregarden:audience\s*-->\n?",
    re.DOTALL,
)


def _adapter_or_none(adapter: str) -> CliAdapter | None:
    """The adapter enum for a raw pin, or None when it names no known runner.

    An operator's ``LOREGARDEN_CLI_ADAPTER`` override is free text, so this has
    to answer "not one of ours" rather than raise.
    """
    try:
        return CliAdapter(adapter)
    except ValueError:
        return None


def resolve_control_plane_transport(
    *, run: AgentRun, adapter: str, project_root: Path
) -> ControlPlaneTransport:
    """The channel ``run`` will actually reach the control plane through.

    Read off the wiring, never off a preference. Four things decide it, and
    each is a fact about this run rather than a policy about a kind of run:

    - An externally driven run is executed by a harness this process never
      spawns, so nothing here attaches an MCP client to it. Whatever that
      harness configures for itself, the control plane cannot assert it — and
      asserting it is what produced a prompt telling the agent to call tools it
      did not have.
    - ``LOREGARDEN_DISABLE_MCP_CLI`` turns the injection off wholesale.
    - Only ``MCP_WIRED_ADAPTERS`` get an MCP server wired in at all; a run on any
      other runner reaches the database through the CLI wrapper.
    - cursor is wired only by its own config files (see
      ``cursor_config_names_loregarden``), so a cursor run started in
      ``project_root`` has MCP tools only when one of them names the server.
    """
    if run.external_harness is not None:
        return ControlPlaneTransport.CLI
    if not mcp_cli_injection_enabled():
        return ControlPlaneTransport.CLI
    resolved = _adapter_or_none(adapter)
    if resolved not in MCP_WIRED_ADAPTERS:
        return ControlPlaneTransport.CLI
    if resolved is CliAdapter.CURSOR and not cursor_config_names_loregarden(project_root):
        return ControlPlaneTransport.CLI
    return ControlPlaneTransport.MCP


class _CursorMcpServer(BaseModel):
    """One server entry in cursor's ``mcp.json``; only its headers are read."""

    model_config = ConfigDict(extra="allow")

    headers: dict[str, str] = {}


class _CursorMcpConfig(BaseModel):
    """The one part of cursor's ``mcp.json`` this process reads."""

    mcpServers: dict[str, dict[str, Any]] = {}  # noqa: N815 - cursor's own key


def cursor_config_names_loregarden(project_root: Path) -> bool:
    """Whether cursor-agent started in ``project_root`` will load this server.

    cursor-agent takes no MCP config flag: it reads ``.cursor/mcp.json`` in its
    project root and in the home directory, and nothing else (``--add-dir`` and
    ``--plugin-dir`` do not register servers for it). ``append_mcp_cli_args``
    can only pre-approve what those files already name. Blobert has neither, so
    every blobert cursor run was told its MCP tools were pre-configured, got
    "MCP server does not exist: loregarden", and improvised raw JSON-RPC.

    An entry that does not forward ``CURSOR_RUN_IDENTITY_HEADERS`` does not
    count: its calls reach the server as no run, so a run's own spec edits read
    as the spec changing under it (lg-work-model-2853 hit the rework cap on
    that) and the stage deny-list never applies. The CLI carries the identity
    in its environment, so that run gets the CLI transport instead.
    """
    return any(
        _names_loregarden(path)
        for path in (project_root / CURSOR_MCP_CONFIG_REL, Path.home() / CURSOR_MCP_CONFIG_REL)
    )


def _names_loregarden(config_path: Path) -> bool:
    try:
        text = config_path.read_text(encoding="utf-8")
    except FileNotFoundError:  # silent-ok: no file is cursor's own "no servers here" answer
        return False
    except OSError:
        logger.warning(
            "Could not read cursor MCP config %s; this run gets the CLI transport",
            config_path,
            exc_info=True,
        )
        return False
    try:
        named = _CursorMcpConfig.model_validate_json(text).mcpServers.get(MCP_SERVER_NAME)
        entry = None if named is None else _CursorMcpServer.model_validate(named)
    except ValidationError:
        # cursor cannot load it either, so the CLI transport is the true answer;
        # the warning is what tells the operator their config is broken.
        logger.warning(
            "Cursor MCP config %s is not valid; this run gets the CLI transport",
            config_path,
            exc_info=True,
        )
        return False
    if entry is None:
        return False
    missing = {
        name: value
        for name, value in CURSOR_RUN_IDENTITY_HEADERS.items()
        if entry.headers.get(name) != value
    }
    if missing:
        logger.warning(
            "Cursor MCP config %s names %s but does not forward the run's identity "
            "(headers %s); this run gets the CLI transport, which carries it",
            config_path,
            MCP_SERVER_NAME,
            json.dumps(missing),
        )
        return False
    return True


def tool_call_form(transport: ControlPlaneTransport, adapter: str) -> ToolCallForm:
    """How a run on ``adapter`` writes a control-plane call over ``transport``."""
    if transport is ControlPlaneTransport.CLI:
        return ToolCallForm.CLI
    if _adapter_or_none(adapter) is CliAdapter.CODEX:
        return ToolCallForm.MCP_CODE_MODE
    return ToolCallForm.MCP_NATIVE


def tool_reference(name: str, form: ToolCallForm) -> str:
    """How the agent invokes control-plane tool ``name``, in its own runner's syntax."""
    if form is ToolCallForm.MCP_CODE_MODE:
        return f"`{CODE_MODE_TOOL_NAMESPACE}{CLAUDE_MCP_TOOL_PREFIX}{name}`"
    if form is ToolCallForm.MCP_NATIVE:
        return f"`{CLAUDE_MCP_TOOL_PREFIX}{name}`"
    return f"`{CLI_TOOL_COMMAND} {name}`"


def _tool_names() -> list[str]:
    from loregarden.mcp.tools import tool_names

    return tool_names()


#: Main's endpoint — what an unconfigured process would hand its agents.
_DEFAULT_MCP_URL = type(settings).model_fields["mcp_url"].default.rstrip("/")


def _configured_mcp_url() -> str:
    """`settings.mcp_url` — except that a sandbox never falls back to main's.

    The default is the live server on :8000. When nothing configured the URL, a
    sandbox points its agents at itself (``dev_port``); with no port either, it
    refuses rather than guess.
    """
    url = settings.mcp_url.rstrip("/")
    if not settings.sandbox or url != _DEFAULT_MCP_URL:
        return url
    if settings.dev_port is not None:
        # A wildcard bind (0.0.0.0) is not an address to connect to; lore-eden
        # maps it to loopback, as it does for the instance registry.
        return f"{instance_url(settings.dev_host, settings.dev_port)}/mcp"
    raise SandboxMcpUrlError(
        "This is a sandbox server with no MCP URL of its own: set LOREGARDEN_MCP_URL "
        "or LOREGARDEN_DEV_PORT, or its agents would write to the live server."
    )


def unverified_api_base_url() -> str:
    """The API base this process would hand out, before any sandbox check.

    What the sandbox boot check probes; everything else calls the resolvers
    below, which in a sandbox also require the probe to have said "this is me".
    """
    explicit = os.environ.get("LOREGARDEN_MCP_URL")
    if explicit:
        return explicit.rstrip("/").removesuffix("/mcp")
    api_base = os.environ.get("LOREGARDEN_API_URL")
    if api_base:
        return api_base.rstrip("/")
    return _configured_mcp_url().removesuffix("/mcp")


def _checked(base: str) -> str:
    if settings.sandbox:
        require_this_instance(base)
    return base


def resolve_mcp_url() -> str:
    explicit = os.environ.get("LOREGARDEN_MCP_URL")
    if explicit:
        _checked(explicit.rstrip("/").removesuffix("/mcp"))
        return explicit.rstrip("/")
    return f"{_checked(unverified_api_base_url())}/mcp"


def resolve_api_base_url() -> str:
    """Base URL of this control plane's HTTP API, for commands run outside it.

    Mirrors ``resolve_mcp_url``'s precedence so a terminal-handoff command and
    its MCP config always point at the same server instance.
    """
    api_base = os.environ.get("LOREGARDEN_API_URL")
    if api_base:
        return _checked(api_base.rstrip("/"))
    return _checked(_configured_mcp_url().removesuffix("/mcp"))


def _default_mcp_transport() -> str:
    explicit = os.environ.get("LOREGARDEN_MCP_TRANSPORT", "").strip().lower()
    if explicit:
        return explicit
    # Stage runs execute while the Loregarden API is up — HTTP avoids stdio cold start.
    return "http"


def _orchestration_headers(
    *, orchestrated: bool, run_id: str, chat_run_id: str = ""
) -> dict[str, str]:
    """What an HTTP MCP client sends to say which supervised run it belongs to.

    The run id rides only beside the orchestrated flag: a chat or terminal
    session has no run whose memory writes it could claim. A chat turn sends its
    own turn's id under a header of its own instead (`mcp.caller.CHAT_RUN_HEADER`).
    """
    if not orchestrated:
        return {CHAT_RUN_HEADER: chat_run_id} if chat_run_id else {}
    headers = {ORCHESTRATED_HEADER: "1"}
    if run_id:
        headers[RUN_ID_HEADER] = run_id
    return headers


def supervised_run_env(run_id: str) -> dict[str, str]:
    """The environment that marks a process as belonging to supervised run ``run_id``.

    Read back by `mcp.caller.orchestrated_from_env` — in the stdio server, and in
    `loregarden mcp call` when an agent falls back to the CLI from its own shell.
    """
    env = {ORCHESTRATED_ENV: "1"}
    if run_id:
        env[RUN_ID_ENV] = run_id
    return env


def chat_turn_env(chat_run_id: str) -> dict[str, str]:
    """The environment that marks a process as belonging to chat turn ``chat_run_id``."""
    return {CHAT_RUN_ENV: chat_run_id} if chat_run_id else {}


def _stdio_server_env(*, orchestrated: bool, run_id: str, chat_run_id: str = "") -> dict[str, str]:
    """The stdio counterpart of `_orchestration_headers`, plus the in-process wiring."""
    env = {
        "LOREGARDEN_MCP_INPROCESS": "1",
        "LOREGARDEN_REPO_ROOT": str(settings.repo_root),
    }
    if orchestrated:
        env.update(supervised_run_env(run_id))
    else:
        env.update(chat_turn_env(chat_run_id))
    return env


def loregarden_mcp_server_entry(
    *, orchestrated: bool = False, run_id: str = "", chat_run_id: str = ""
) -> dict[str, Any]:
    transport = _default_mcp_transport()
    if transport == "http":
        entry: dict[str, Any] = {"type": "http", "url": resolve_mcp_url()}
        headers = _orchestration_headers(
            orchestrated=orchestrated, run_id=run_id, chat_run_id=chat_run_id
        )
        if headers:
            entry["headers"] = headers
        return entry
    script = settings.repo_root / "scripts" / "mcp-server.sh"
    env = _stdio_server_env(orchestrated=orchestrated, run_id=run_id, chat_run_id=chat_run_id)
    return {
        "type": "stdio",
        "command": str(script),
        "args": [],
        "env": env,
    }


def loregarden_mcp_cli_config_json(
    session: Session | None = None,
    *,
    orchestrated: bool = False,
    run_id: str = "",
    granted_servers: Sequence[str] | None = None,
    chat_run_id: str = "",
    project_servers: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Claude Code `--mcp-config` payload (full settings shape with mcpServers).

    Loregarden's own server plus whatever is registered and enabled. Without a
    session the payload is loregarden alone, which is what callers outside a
    request (docs, tests) want and what this always used to return.

    Loregarden's entry is written last on purpose: a registered server may not
    take its name, because losing the control plane's own tools would break the
    workflow the agent is running.

    `orchestrated` marks this config as belonging to a run Loregarden itself
    supervises (see `execute_tool`'s docstring in `mcp/tools.py`) — set it only for
    invocations built by `agents.cli_adapters.resolve_cli_invocation`, never for a
    human terminal handoff or Ticket Studio chat. `run_id` names that run, so a
    memory the agent writes records it as its `origin_ref`.

    ``granted_servers`` restricts the registered servers to an agent's own grant.
    ``None`` means every enabled server, which is what every caller did before
    per-agent grants existed and what stage runs still do.

    ``project_servers`` are the workspace's own ``.mcp.json`` servers, carried
    into the payload for a run isolated with ``--strict-mcp-config`` (which would
    otherwise drop them). Written first, so the registry and loregarden win a
    name clash; not subject to the agent grant, because they never were.
    """
    servers: dict[str, dict] = dict(project_servers or {})
    if session is not None:
        try:
            registered = cli_server_entries(session)
        except Exception:  # noqa: BLE001 - a bad registry must not stop a run
            logger.warning("Could not read the MCP registry; using loregarden only", exc_info=True)
            registered = {}
        if granted_servers is not None:
            allowed = set(granted_servers)
            dropped = sorted(set(registered) - allowed)
            if dropped:
                # An agent narrowed to a server set the operator can see in
                # Studio; say which ones this run will not reach, because the
                # subprocess itself reports nothing about a server it never got.
                logger.info("MCP servers withheld by agent grant: %s", ", ".join(dropped))
            registered = {name: entry for name, entry in registered.items() if name in allowed}
        servers.update(registered)
    servers[MCP_SERVER_NAME] = loregarden_mcp_server_entry(
        orchestrated=orchestrated, run_id=run_id, chat_run_id=chat_run_id
    )
    return json.dumps({"mcpServers": servers})


class _ProjectMcpConfig(BaseModel):
    """The part of a workspace's ``.mcp.json`` an isolated run carries over."""

    model_config = ConfigDict(extra="ignore")

    mcpServers: dict[str, dict[str, Any]] = {}  # noqa: N815 - Claude Code's own key


PROJECT_MCP_CONFIG_NAME = ".mcp.json"


def project_mcp_servers(project_root: Path) -> dict[str, dict[str, Any]] | None:
    """The servers ``project_root/.mcp.json`` declares; ``{}`` when it has none.

    ``None`` means the file exists but could not be read, which is not the same
    answer as "declares nothing": the caller then must not run strict, or the
    workspace's servers would vanish from the run without a word.
    """
    path = project_root / PROJECT_MCP_CONFIG_NAME
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    except OSError:
        logger.warning(
            "Could not read %s; this run keeps your user MCP servers", path, exc_info=True
        )
        return None
    try:
        return _ProjectMcpConfig.model_validate_json(raw).mcpServers
    except ValidationError:
        logger.warning(
            "Could not parse %s; this run keeps your user MCP servers", path, exc_info=True
        )
        return None


def mcp_cli_injection_enabled() -> bool:
    return os.environ.get("LOREGARDEN_DISABLE_MCP_CLI", "").lower() not in {"1", "true", "yes"}


def _opencode_mcp_server_entry(
    *, orchestrated: bool, run_id: str, chat_run_id: str = ""
) -> dict[str, Any]:
    """Loregarden's entry in OpenCode's own MCP config vocabulary.

    OpenCode names the two transports ``remote``/``local`` and puts a stdio
    server's argv in a single ``command`` list with ``environment`` beside it —
    none of which matches the shape ``loregarden_mcp_server_entry`` renders for
    Claude Code. Translating here keeps that difference in one place.
    """
    entry = loregarden_mcp_server_entry(
        orchestrated=orchestrated, run_id=run_id, chat_run_id=chat_run_id
    )
    if entry["type"] == "http":
        remote: dict[str, Any] = {"type": "remote", "url": entry["url"], "enabled": True}
        if entry.get("headers"):
            remote["headers"] = entry["headers"]
        return remote
    return {
        "type": "local",
        "command": [entry["command"], *entry["args"]],
        "enabled": True,
        "environment": entry["env"],
    }


def loregarden_mcp_opencode_config_json(
    *, orchestrated: bool = False, run_id: str = "", chat_run_id: str = ""
) -> str:
    """``OPENCODE_CONFIG_CONTENT`` payload wiring Loregarden's MCP server in.

    OpenCode has no ``--mcp-config`` flag; an inline config is the only per-run
    channel (``opencode mcp add`` writes the operator's own config file, which a
    stage run has no business editing). The registry is deliberately not merged
    in the way ``loregarden_mcp_cli_config_json`` does it: OpenCode reads the
    operator's own config too, so registered servers reach the agent from there
    and duplicating them here would fight that file rather than extend it.
    """
    return json.dumps(
        {
            "mcp": {
                MCP_SERVER_NAME: _opencode_mcp_server_entry(
                    orchestrated=orchestrated, run_id=run_id, chat_run_id=chat_run_id
                )
            }
        }
    )


def mcp_cli_env(
    *, adapter: str, orchestrated: bool = False, run_id: str = "", chat_run_id: str = ""
) -> dict[str, str]:
    """Environment an agent subprocess needs to see Loregarden's MCP server.

    The argv-based counterpart is ``append_mcp_cli_args``; opencode is the one
    adapter that configures MCP through the environment instead, so it is the
    only adapter this returns anything for.
    """
    if not mcp_cli_injection_enabled() or adapter != "opencode":
        return {}
    return {
        "OPENCODE_CONFIG_CONTENT": loregarden_mcp_opencode_config_json(
            orchestrated=orchestrated, run_id=run_id, chat_run_id=chat_run_id
        )
    }


def append_mcp_cli_args(
    argv: list[str],
    *,
    adapter: str,
    session: Session | None = None,
    orchestrated: bool = False,
    run_id: str = "",
    granted_servers: Sequence[str] | None = None,
    chat_run_id: str = "",
    isolate_in: Path | None = None,
) -> None:
    """Inject Loregarden MCP into headless Claude/Cursor/Codex agent subprocesses.

    ``orchestrated=True`` marks pipeline stage runs (denies create_ticket at the
    MCP dispatch layer). Chat surfaces — triage, Home, branch triage, Ticket
    Studio — must pass ``orchestrated=False`` so interactive MCP stays open.
    ``run_id`` names the supervised run, so memory writes record where they came
    from. ``chat_run_id`` names a chat turn instead (never beside ``orchestrated``),
    so a stage that chat checks out is recorded as its own. cursor cannot take it here: it reads its MCP servers from its own
    config, which forwards the run's environment as headers
    (``CURSOR_RUN_IDENTITY_HEADERS``), and receives only ``--approve-mcps``.

    ``granted_servers`` is an agent's per-agent server grant; only the claude
    adapter can express it, because only claude receives the server list as argv.

    opencode is absent by design: it has no MCP flag, so its config rides in the
    subprocess environment instead — see ``mcp_cli_env``.

    ``isolate_in`` (claude only) is the run's working tree. When given, the run
    gets exactly that tree's ``.mcp.json`` servers, the registry and loregarden
    (``--strict-mcp-config``) — not the operator's user-scope servers, which
    are personal, unrelated to the ticket, and cost every turn their tool
    names and instructions. Leave it out for a human's own terminal session.
    """
    if not mcp_cli_injection_enabled():
        return
    if _adapter_or_none(adapter) not in MCP_WIRED_ADAPTERS:
        return
    if adapter == "claude":
        project_servers = project_mcp_servers(isolate_in) if isolate_in is not None else None
        argv.extend(
            [
                "--mcp-config",
                loregarden_mcp_cli_config_json(
                    session,
                    orchestrated=orchestrated,
                    run_id=run_id,
                    granted_servers=granted_servers,
                    chat_run_id=chat_run_id,
                    project_servers=project_servers,
                ),
            ]
        )
        if project_servers is not None:
            argv.append("--strict-mcp-config")
    elif adapter == "cursor" and "--approve-mcps" not in argv:
        argv.append("--approve-mcps")
    elif adapter == "codex":
        # Headless `codex exec` has no interactive MCP approval surface; without
        # in-process + auto-approve, every tool call becomes "user cancelled".
        # Chat and stage runs share that need — only the orchestrated env flag
        # differs (pipeline deny list).
        script = settings.repo_root / "scripts" / "mcp-server.sh"
        env = _stdio_server_env(orchestrated=orchestrated, run_id=run_id, chat_run_id=chat_run_id)
        argv.extend(
            [
                "-c",
                f"mcp_servers.{MCP_SERVER_NAME}.command={json.dumps(str(script))}",
                "-c",
                f"mcp_servers.{MCP_SERVER_NAME}.args=[]",
                "-c",
                f'mcp_servers.{MCP_SERVER_NAME}.default_tools_approval_mode="approve"',
                "-c",
                f"mcp_servers.{MCP_SERVER_NAME}.startup_timeout_sec={CODEX_MCP_STARTUP_TIMEOUT_SECONDS}",
            ]
        )
        for key, value in env.items():
            argv.extend(
                [
                    "-c",
                    f"mcp_servers.{MCP_SERVER_NAME}.env.{key}={json.dumps(value)}",
                ]
            )


def select_transport_blocks(text: str, transport: ControlPlaneTransport) -> str:
    """Keep only the marked passages that are true on ``transport``.

    An unmarked passage is transport-neutral and always survives. A passage
    marked for the other transport is not trimmed for length — it is removed
    because it describes a channel this run does not have.
    """

    def _keep(match: re.Match[str]) -> str:
        if match.group("transport") == transport.value:
            return match.group("body")
        return ""

    return _TRANSPORT_BLOCK_RE.sub(_keep, text).strip()


def load_loregarden_mcp_doc(*, transport: ControlPlaneTransport) -> str:
    """The MCP module, rendered for the channel this run actually has.

    Read from this control plane's own ``agent_context``, never the workspace's:
    it documents this server's tools and transports, so a workspace copy can
    only be a stale fork of it. Blobert's was — no transport blocks and no CLI
    fallback — so its cursor runs were never told the CLI existed.
    """
    path = settings.agent_context_dir / MCP_DOC_REL
    if not path.is_file():
        logger.warning("Loregarden MCP module missing at %s; prompts will omit it", path)
        return ""
    return select_transport_blocks(path.read_text(encoding="utf-8"), transport)


def load_memory_protocol_doc() -> str:
    """The memory module, from this control plane's own ``agent_context``.

    It documents this server's memory tools, so, as with the MCP module, a
    workspace copy can only be a stale fork; blobert's dated from July.
    """
    path = settings.agent_context_dir / MEMORY_DOC_REL
    if not path.is_file():
        logger.warning("Loregarden memory module missing at %s; prompts will omit it", path)
        return ""
    return path.read_text(encoding="utf-8")


def load_ui_primitives_doc(agent_context_dir: Path) -> str:
    path = agent_context_dir / UI_PRIMITIVES_DOC_REL
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8")


def select_audience_blocks(text: str, audience: ContractAudience) -> str:
    """Keep the unmarked passages and the ones marked for ``audience``.

    A marker naming an audience that does not exist would drop its passage for
    every run, which is a prompt quietly missing rules rather than a short one,
    so it raises.
    """
    known = {member.value for member in ContractAudience}

    def _keep(match: re.Match[str]) -> str:
        if match.group("audience") not in known:
            raise ValueError(
                f"stage-report contract names unknown audience {match.group('audience')!r}"
            )
        return match.group("body") if match.group("audience") == audience.value else ""

    return _AUDIENCE_BLOCK_RE.sub(_keep, text)


class StageReportContract(BaseModel):
    """The STAGE REPORT CONTRACT section an agent is given, and where it came from.

    ``text`` is empty only when this control plane's own module has lost the
    section. ``ignored_copy`` is a workspace's own copy of the section, which no
    agent is given (`resolve_stage_report_contract`).
    """

    model_config = ConfigDict(frozen=True)

    text: str
    source: Path | None
    ignored_copy: Path | None = None


def resolve_stage_report_contract(
    agent_context_dir: Path, *, audience: ContractAudience
) -> StageReportContract:
    """This control plane's STAGE REPORT CONTRACT section, whatever the workspace holds.

    The contract describes the report that `stage_report` parses and
    `finding_bar` judges, and both run from this checkout, so the contract has
    to come from here too. A workspace's own copy used to win when it had the
    section. Blobert's was copied in once, when it had none, and never changed
    again; it predates the `findings` rules, so its review agents were never
    told what a reject must carry, and 22 of their rejects on 7 tickets were
    settled as passes for naming no blocking finding.

    A workspace copy that has the section is returned as ``ignored_copy`` so
    the doctor can say it does nothing (`agent_context_dir` is only read for that).
    """
    shared = settings.agent_context_dir / WORKFLOW_ENFORCEMENT_DOC_REL
    own = agent_context_dir / WORKFLOW_ENFORCEMENT_DOC_REL
    text = _contract_section(shared, audience)
    shadow = own.resolve() != shared.resolve() and bool(_contract_section(own, audience))
    return StageReportContract(
        text=text,
        source=shared if text else None,
        ignored_copy=own if shadow else None,
    )


def load_stage_report_contract_doc(agent_context_dir: Path, *, audience: ContractAudience) -> str:
    """Body of the workflow-enforcement module's STAGE REPORT CONTRACT section, for ``audience``.

    Only that section is injected. The rest of the module is v1-era and
    contradicts the run context agents are already given — it points them at
    ticket markdown files that do not exist, and pins a stage enum that predates
    `workflow_templates`, whose values would poison `reroute_to_stage`. Within it,
    the rules only a judging stage uses (findings, rechecks, when a reject
    stands) reach only a judging stage. Always this control plane's copy
    (`resolve_stage_report_contract`).
    """
    return resolve_stage_report_contract(agent_context_dir, audience=audience).text


def _contract_section(path: Path, audience: ContractAudience) -> str:
    if not path.is_file():
        return ""
    # Dividers split the module into alternating title and body chunks, so the
    # section body is the chunk after the one holding the title.
    chunks = _SECTION_DIVIDER_RE.split(path.read_text(encoding="utf-8"))
    for index, chunk in enumerate(chunks[:-1]):
        if chunk.strip().startswith(STAGE_REPORT_SECTION_TITLE):
            return select_audience_blocks(chunks[index + 1], audience).strip()
    return ""


def tool_invocation(name: str, form: ToolCallForm, args: dict[str, str]) -> str:
    """A worked call of ``name`` with real values, in this run's own syntax."""
    if form is ToolCallForm.MCP_CODE_MODE:
        rendered = ", ".join(f"{key}: {json.dumps(value)}" for key, value in args.items())
        return (
            f"`await {CODE_MODE_TOOL_NAMESPACE}{CLAUDE_MCP_TOOL_PREFIX}{name}({{{rendered}}})` "
            "inside `exec`"
        )
    if form is ToolCallForm.MCP_NATIVE:
        rendered = ", ".join(f'`{key}="{value}"`' for key, value in args.items())
        return f"{tool_reference(name, form)} with {rendered}"
    rendered = " ".join(f"{key}={value}" for key, value in args.items())
    return f"`{CLI_TOOL_COMMAND} {name} {rendered}`"


def _transport_header_lines(form: ToolCallForm) -> list[str]:
    """How this run talks to the control plane, stated once, at the top.

    Only one of these is ever rendered. Handing an agent both is what let a
    supervised run be told about a Bash fallback it has no need of, and an
    externally driven one be told to call MCP tools it was never given.
    """
    if form is ToolCallForm.MCP_CODE_MODE:
        return [
            "## Loregarden MCP (required for workflow state)",
            f"The `{MCP_SERVER_NAME}` MCP server is **attached** to this run. Its tools are not "
            "in your visible tool list: Codex's code mode puts them on the `tools` object "
            "inside `exec`, so call them from there — "
            f"`await {CODE_MODE_TOOL_NAMESPACE}{CLAUDE_MCP_TOOL_PREFIX}<tool>({{...}})` "
            f"(example: `await {CODE_MODE_TOOL_NAMESPACE}{CLAUDE_MCP_TOOL_PREFIX}"
            'loregarden_get_ticket({ticket_id: "..."})`).',
            "List them with `ALL_TOOLS.filter(t => t.name.includes("
            f'"{MCP_SERVER_NAME}"))`. Use `{CLI_TOOL_COMMAND}` only if that list is empty or a '
            "call errors: this run's sandbox lets the CLI read the database but not write it.",
            "Do **not** initialize MCP via Bash/curl or manual JSON-RPC.",
            "",
            f"HTTP endpoint (operators only): `{resolve_mcp_url()}`",
        ]
    if form is ToolCallForm.MCP_NATIVE:
        return [
            "## Loregarden MCP (required for workflow state)",
            f"The `{MCP_SERVER_NAME}` MCP server is **pre-configured** for this run — "
            "call native MCP tools directly.",
            f"In Claude Code, tools are named `{CLAUDE_MCP_TOOL_PREFIX}<tool>` "
            f"(example: `{CLAUDE_MCP_TOOL_PREFIX}loregarden_get_ticket`).",
            "Do **not** initialize MCP via Bash/curl or manual JSON-RPC.",
            "",
            f"HTTP endpoint (operators only): `{resolve_mcp_url()}`",
        ]
    return [
        "## Loregarden CLI (required for workflow state)",
        "This run has **no MCP tools attached**. Every control-plane tool is reachable "
        "from Bash instead, and runs in-process against the database — no server has "
        "to be up:",
        "",
        "```bash",
        f"{CLI_TOOL_COMMAND.removesuffix(' call')} list                 # every tool + description",
        f"{CLI_TOOL_COMMAND.removesuffix(' call')} describe <tool>      # its arguments",
        f"{CLI_TOOL_COMMAND} <tool> key=value…",
        "```",
        "",
        "Arguments are `key=value`, typed from each tool's own schema — a wrong name "
        "is rejected with the valid ones, so guess nothing. For a long value "
        "(`content`, artifact bodies) write the text to a file and pass "
        "`content=@path`; never paste a multi-line body onto the command line. "
        "Exit codes: `0` ok, `1` the tool failed, `2` you invoked it wrong.",
        "",
        "Do **not** hand-write JSON-RPC against the HTTP endpoint, and do not give up "
        "on a control-plane write because no MCP tool is listed.",
    ]


def _artifact_section_lines(workspace: Workspace, form: ToolCallForm) -> list[str]:
    return [
        "## Loregarden artifacts (memory, learnings, blog posts, checkpoints)",
        "Workspace-scoped **Obsidian markdown** + optional **SQLite memory graph**. "
        "**Never write files or SQL directly.**",
        f'Always pass `workspace_slug="{workspace.slug}"` on memory tools.',
        "**Discover backends:** "
        + tool_invocation("loregarden_memory_status", form, {"workspace_slug": workspace.slug})
        + " → Obsidian dirs + `memory_sqlite_path` (graph DB for memory/learnings nodes).",
        "SQLite stores `memory` and `learning` nodes in `memory_nodes` + "
        "`memory_relations`. Blog posts and checkpoints are Obsidian-only.",
        f"**Memory:** {tool_reference('loregarden_upsert_memory', form)} · "
        f"**learnings:** {tool_reference('loregarden_append_learning', form)} · "
        f"**blog posts:** {tool_reference('loregarden_upsert_blog_post', form)} · "
        f"**checkpoints:** {tool_reference('loregarden_append_checkpoint', form)} "
        "(see checkpoint protocol module below) · "
        f"**graph links:** {tool_reference('loregarden_create_memory_relation', form)} · "
        f"**search:** {tool_reference('loregarden_search_memory', form)} "
        "(Obsidian + SQLite).",
        "See Memory protocol module below.",
    ]


def build_mcp_run_context(
    *,
    ticket: Ticket,
    run: AgentRun,
    workspace: Workspace,
    stage_def: WorkflowStageDef | None = None,
    transport: ControlPlaneTransport,
    adapter: str,
    offer_stage_ask: bool = False,
) -> str:
    """The control-plane block of a stage prompt, in ``adapter``'s call syntax.

    ``offer_stage_ask`` is False for a judging stage, which the ask tool refuses
    (`services.stages.stage_ask`): telling it about the tool would invite a refusal.
    """
    form = tool_call_form(transport, adapter)
    lines = [
        *_transport_header_lines(form),
        "",
        "**First call — load ticket state (use these exact values):**",
        "- "
        + tool_invocation(
            "loregarden_get_ticket_by_external",
            form,
            {"workspace_slug": workspace.slug, "external_id": ticket.external_id},
        ),
        "- or "
        + tool_invocation("loregarden_get_ticket", form, {"ticket_id": ticket.id})
        + " (UUID), or the same tool with "
        f"`ticket_id={ticket.external_id}` + `workspace_slug={workspace.slug}` (external id)",
        "",
        "**Discover related or other tickets:**",
        "- "
        + tool_invocation("loregarden_list_tickets", form, {"workspace_slug": workspace.slug})
        + " and optional `search`, `parent_external_id`, or `state` filters",
        "- `loregarden_get_ticket` responses include a `hierarchy` block "
        "(parent, siblings, children)",
        *_stage_ask_lines(ticket, form, offer=offer_stage_ask),
        "",
        f"- ticket_id: `{ticket.id}`",
        f"- external_id: `{ticket.external_id}`",
        f"- workspace_slug: `{workspace.slug}`",
        f"- agent_run: `{run.run_code}` · stage `{run.stage_key}` · agent `{run.agent_id}`",
    ]
    if run.orchestration_run_id:
        lines.append(f"- orchestration_run_id: `{run.orchestration_run_id}`")
    lines.extend(
        [
            "",
            "Tickets live in Loregarden's database, not in the repo. Do not search for a ticket",
            "markdown file, and do not write ticket content to one.",
            "",
            "## Stage outcome (stage runs)",
            "This is a **stage run**. Loregarden advances or reroutes from your "
            "`<<<LOREGARDEN_STAGE_REPORT>>>` block when the CLI exits — emit that "
            "sentinel with `pass|fail|needs_rework|blocked` as the last thing in "
            "your response. A clean exit with no report **blocks** the stage.",
            "Do **not** call "
            f"{tool_reference('loregarden_complete_stage', form)} "
            f"or {tool_reference('loregarden_skip_stage', form)} from a stage run — "
            "those are for "
            "the orchestrator / autopilot. To stop on something you cannot get past, "
            "report `blocked` with its `blocked_kind` in the stage report. Attach detail with "
            f"{tool_reference('loregarden_attach_artifact', form)} when needed.",
            "",
            "## Friction",
            "Friction is something that keeps forcing a person to step in: a retry, a "
            "force-release, a command substituted by hand, a re-queue the system should have "
            "done. When you meet it, or stand in for that person, file it once with "
            f"{tool_reference('loregarden_record_friction', form)}, naming the loop in one "
            "sentence you would write the same way next time.",
            "",
            *_artifact_section_lines(workspace, form),
            "",
            "## Handoff artifact (workflow gate)",
            *_handoff_section_lines(stage_def, form),
            "",
            "Available tools: " + ", ".join(_tool_names()),
        ]
    )
    return "\n".join(lines)


def _stage_ask_lines(ticket: Ticket, form: ToolCallForm, *, offer: bool) -> list[str]:
    if not offer:
        return []
    call = tool_invocation(
        "loregarden_ask_earlier_stage",
        form,
        {
            "ticket_id": ticket.external_id,
            "stage_key": "<earlier stage>",
            "question": "<one question>",
        },
    )
    return [
        "",
        "**Ask an earlier stage instead of re-deriving it:** when you need a fact an earlier "
        "stage on this ticket found, or why it decided something, ask its session: " + call + ".",
        "It answers read-only from what it did, within a few minutes; the call waits for it.",
    ]


def _handoff_section_lines(stage_def: WorkflowStageDef | None, form: ToolCallForm) -> list[str]:
    """Handoff instructions for the run's stage.

    A parallel stage's several agents are co-reviewers of one stage, not a chain
    of finishing agents — only the stage boundary itself has a handoff, and it is
    keyed by the stage transition, not by any one reviewer. Telling each parallel
    reviewer to "write a handoff for your pair" makes them invent a downstream
    agent that has no frozen catalog entry (e.g. a code reviewer guessing
    `→ test_breaker`), which the strict handoff gate then rejects. So in a parallel
    stage, direct reviewers to report via the stage report instead of authoring a
    handoff.
    """
    if stage_def is not None and stage_def.stage_type == "parallel":
        return [
            "This is a **parallel review stage** — you are one of several co-reviewers, not the",
            "stage's finishing agent. Do **not** call "
            f"{tool_reference('loregarden_write_handoff', form)}; a parallel reviewer does not own a",
            "`(from_agent → to_agent)` handoff pair, and inventing one is rejected by the workspace",
            "handoff gate. Record your review through the stage report (and "
            f"{tool_reference('loregarden_attach_artifact', form)} for detail); the orchestrator runs",
            "the stage-boundary transition gate for you.",
        ]
    return [
        "**Finishing agents:** write `handoff-latest.yaml` via "
        f"{tool_reference('loregarden_write_handoff', form)} "
        "(structured `checklist`, not hand-written YAML). It renders canonical schema, computes the "
        "counters, validates against the workspace handoff gate, and returns violations on FAIL so you "
        "fix and retry before the orchestrator runs the blocking transition gate. Write the "
        "`(from_agent → to_agent)` pair the run context names under *Your handoff pair*, with the "
        "frozen catalog's exact `item_key`/`item` labels when it has an entry for that pair.",
    ]


def build_mcp_triage_context(
    *, ticket: Ticket, workspace: Workspace, interactive: bool = True
) -> str:
    mcp_url = resolve_mcp_url()
    tool_line = (
        "These MCP tools are wired in and callable directly — use them rather than describing what you would do."
        if interactive
        else "You are advisory in triage — suggest MCP tools the operator or agents should call; do not claim you invoked them."
    )
    return "\n".join(
        [
            "## Loregarden MCP reference",
            f"MCP endpoint: `{mcp_url}`",
            f"ticket_id: `{ticket.id}` · external_id: `{ticket.external_id}` · workspace: `{workspace.slug}`",
            tool_line,
            "Tools: " + ", ".join(_tool_names()),
        ]
    )
