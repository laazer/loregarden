"""How a run reaches the control plane, and how its prompt writes a call to it."""

from enum import Enum


class ControlPlaneTransport(str, Enum):
    """How a run actually reaches Loregarden — the channel its prompt must describe.

    Not a preference and not a pin: it is resolved from the wiring the control
    plane performed for that run. ``MCP`` means this process attached its MCP
    server to the agent's session, so native tools exist. ``CLI`` means it did
    not, and the agent's way in is ``scripts/loregarden-cli.sh mcp call``, which
    runs the same tools in-process against the database.

    A prompt rendered for the wrong one is not merely verbose — it instructs the
    agent in a protocol it does not have.
    """

    MCP = "mcp"
    CLI = "cli"


class ToolCallForm(str, Enum):
    """How an agent writes a call to a control-plane tool: what its prompt must show.

    The transport says whether MCP tools exist; this says how the agent's runner
    exposes them. Codex's code mode keeps MCP tools out of its visible tool list:
    they are reachable only as ``tools.mcp__loregarden__<tool>(...)`` inside its
    ``exec`` tool. A Codex run handed only the Claude Code name looked them up in
    90 of 123 stage runs and went to the CLI wrapper in the rest, where its
    sandbox can read the database but not write it (lg-workflow-integrity-3227).
    """

    #: A tool of the agent's own, named ``mcp__loregarden__<tool>`` (Claude Code, cursor).
    MCP_NATIVE = "mcp_native"
    #: Codex code mode: ``tools.mcp__loregarden__<tool>({...})`` inside ``exec``.
    MCP_CODE_MODE = "mcp_code_mode"
    #: ``scripts/loregarden-cli.sh mcp call <tool>`` from the shell.
    CLI = "cli"

    @property
    def transport(self) -> ControlPlaneTransport:
        if self is ToolCallForm.CLI:
            return ControlPlaneTransport.CLI
        return ControlPlaneTransport.MCP
