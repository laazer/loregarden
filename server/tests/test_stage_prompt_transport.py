"""A stage prompt describes the channel its run actually has, and nothing else.

The defect these pin: every stage prompt carried the MCP protocol — tool names,
transport, when-to-use tables — whether or not the run receiving it had MCP tools
at all. An externally driven run has none, so it was told to call tools it did
not have and then corrected by whatever harness happened to be driving it.
"""

import json
import os
import re
from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents.executors.cli import CliAgentExecutor
from loregarden.agents.mcp_context import (
    CLAUDE_MCP_TOOL_PREFIX,
    CLI_TOOL_COMMAND,
    CURSOR_MCP_CONFIG_REL,
    CURSOR_RUN_IDENTITY_HEADERS,
    cursor_config_names_loregarden,
    load_loregarden_mcp_doc,
    resolve_control_plane_transport,
    supervised_run_env,
    tool_call_form,
)
from loregarden.config import settings
from loregarden.mcp.caller import ORCHESTRATED_HEADER, RUN_ID_HEADER
from loregarden.models.domain import (
    AgentRun,
    ControlPlaneTransport,
    ExternalHarness,
    MemoryBriefingAssembly,
    Ticket,
    ToolCallForm,
    Workspace,
)
from loregarden.services.code_map import MAP_FILENAME
from loregarden.services.seed import seed_database
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from loregarden.services.workspace_paths import resolve_agent_context_dir, resolve_workspace_root
from sqlmodel import Session, SQLModel, create_engine, select
from sqlmodel.pool import StaticPool
from tests.repo_paths import REPO_ROOT

_AGENT = {"role_file": "agents/9_static_qa/static_qa_v1.md", "adapter": "claude"}


def _session() -> Session:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(engine)
    session = Session(engine)
    seed_database(session)
    return session


def _render(session: Session, *, harness: ExternalHarness | None) -> str:
    ticket = session.exec(
        select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
    ).first()
    assert ticket
    workspace = session.get(Workspace, ticket.workspace_id)
    run = AgentRun(
        run_code="run_transport",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="static_qa",
        skill_name="",
        stage_key="testing",
        external_harness=harness,
    )
    executor = CliAgentExecutor(session)
    return executor._build_prompt(
        ticket,
        run,
        _AGENT,
        resolve_agent_context_dir(workspace),
        workspace,
        executor._resolve_stage_def(ticket, run),
        assembly_source=MemoryBriefingAssembly.DISPATCH,
    )


def _run(*, harness: ExternalHarness | None = None) -> AgentRun:
    return AgentRun(
        run_code="run_t",
        ticket_id="t",
        workspace_id="ws",
        agent_id="static_qa",
        stage_key="testing",
        external_harness=harness,
    )


def _sections(prompt: str) -> dict[str, str]:
    parts = re.split(r"^(#{1,3} .+)$", prompt, flags=re.MULTILINE)
    sections: dict[str, str] = {}
    for index in range(1, len(parts), 2):
        sections[parts[index].strip()] = parts[index + 1]
    return sections


def test_a_cli_transport_run_is_not_told_to_call_mcp_tools():
    """The falsehood, in the direction it actually shipped."""
    with mock.patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": "claude"}):
        with _session() as session:
            prompt = _render(session, harness=ExternalHarness.CLAUDE_CODE)

    assert f"{CLAUDE_MCP_TOOL_PREFIX}loregarden_" not in prompt
    assert "MCP server is **pre-configured**" not in prompt
    assert CLI_TOOL_COMMAND in prompt
    assert "no MCP tools attached" in prompt


def test_a_supervised_run_is_still_told_to_call_mcp_tools():
    """The other direction: trimming must not strip a run's real protocol."""
    with mock.patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": "claude"}):
        with _session() as session:
            prompt = _render(session, harness=None)

    assert f"{CLAUDE_MCP_TOOL_PREFIX}loregarden_get_ticket" in prompt
    assert "MCP server is **pre-configured**" in prompt
    assert "no MCP tools attached" not in prompt


#: A control-plane tool name, with Codex code mode's `tools.` prefix when present.
_TOOL_NAME = re.compile(r"(tools\.)?mcp__loregarden__loregarden_\w+")


def _named_tools(prompt: str) -> tuple[list[str], list[str]]:
    """Control-plane tool names in ``prompt``: (code-mode, bare). The shared MCP
    module lists Claude Code's naming on its own labelled line; that line is the
    reference table, not an instruction, and is left out."""
    code_mode: list[str] = []
    bare: list[str] = []
    for line in prompt.splitlines():
        if line.lstrip("- ").startswith("**Claude Code tool names:**"):
            continue
        for match in _TOOL_NAME.finditer(line):
            (code_mode if match.group(1) else bare).append(match.group(0))
    return code_mode, bare


def test_a_codex_run_is_shown_its_tools_where_code_mode_puts_them():
    """Codex's code mode keeps MCP tools out of its visible tool list. Handed only
    Claude Code's names, a third of its stage runs went to the CLI wrapper, whose
    sandbox could not write the database (lg-workflow-integrity-3227)."""
    with mock.patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": "codex"}):
        with _session() as session:
            prompt = _render(session, harness=None)

    code_mode, bare = _named_tools(prompt)
    assert bare == [], "every call a Codex run is shown is one it can make"
    assert f"{CLI_TOOL_COMMAND} loregarden_" not in prompt, "nor sent to the read-only CLI"
    assert "tools.mcp__loregarden__loregarden_get_ticket_by_external" in code_mode
    assert re.search(
        r"`await tools\.mcp__loregarden__loregarden_get_ticket_by_external\("
        r'\{workspace_slug: "[^"]+", external_id: "[^"]+"\}\)` inside `exec`',
        prompt,
    ), "the first call is worked in the syntax exec runs"
    assert 'ALL_TOOLS.filter(t => t.name.includes("loregarden"))' in prompt
    assert "no MCP tools attached" not in prompt


def test_a_claude_run_is_not_shown_code_mode_calls():
    with mock.patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": "claude"}):
        with _session() as session:
            prompt = _render(session, harness=None)

    code_mode, bare = _named_tools(prompt)
    assert code_mode == []
    assert f"{CLAUDE_MCP_TOOL_PREFIX}loregarden_get_ticket_by_external" in bare
    assert "ALL_TOOLS" not in prompt


@pytest.mark.parametrize(
    ("transport", "adapter", "form"),
    [
        (ControlPlaneTransport.MCP, "codex", ToolCallForm.MCP_CODE_MODE),
        (ControlPlaneTransport.MCP, "claude", ToolCallForm.MCP_NATIVE),
        (ControlPlaneTransport.MCP, "cursor", ToolCallForm.MCP_NATIVE),
        (ControlPlaneTransport.CLI, "codex", ToolCallForm.CLI),
        (ControlPlaneTransport.CLI, "claude", ToolCallForm.CLI),
    ],
)
def test_the_call_form_follows_the_runner_on_the_transport_the_run_has(transport, adapter, form):
    assert tool_call_form(transport, adapter) is form
    assert form.transport is transport


def test_transport_is_read_off_the_wiring_not_off_the_kind_of_run():
    """ "External runs get the short version" would be the same defect reversed.

    A supervised run on a runner this process wires no MCP server into, or with
    injection switched off, reaches the control plane over the CLI too.
    """
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("LOREGARDEN_DISABLE_MCP_CLI", None)
        assert (
            resolve_control_plane_transport(run=_run(), adapter="claude", project_root=Path("."))
            is ControlPlaneTransport.MCP
        )
        assert (
            resolve_control_plane_transport(run=_run(), adapter="lmstudio", project_root=Path("."))
            is ControlPlaneTransport.CLI
        )
        assert (
            resolve_control_plane_transport(
                run=_run(), adapter="not-a-runner", project_root=Path(".")
            )
            is ControlPlaneTransport.CLI
        )

    with mock.patch.dict(os.environ, {"LOREGARDEN_DISABLE_MCP_CLI": "1"}):
        assert (
            resolve_control_plane_transport(run=_run(), adapter="claude", project_root=Path("."))
            is ControlPlaneTransport.CLI
        )


def test_the_ticket_specific_sections_are_identical_across_transports():
    """Transport decides how the agent reports, never what the stage is for.

    Shrinking the plan, description, criteria or run context is how a later
    stage starts re-deriving what an earlier one settled.
    """
    with mock.patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": "claude"}):
        with _session() as session:
            mcp_sections = _sections(_render(session, harness=None))
        with _session() as session:
            cli_sections = _sections(_render(session, harness=ExternalHarness.CLAUDE_CODE))

    for title in (
        "## Description",
        "## Acceptance Criteria",
        "## Loregarden run context (authoritative for this run)",
    ):
        assert title in mcp_sections, f"{title} missing from the supervised prompt"
        assert mcp_sections[title] == cli_sections[title]


def test_the_repository_map_is_reachable_where_the_prompt_points():
    """What moved out of the prompt has to still be findable by the agent."""
    with mock.patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": "claude"}):
        with _session() as session:
            ticket = session.exec(
                select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
            ).first()
            workspace = session.get(Workspace, ticket.workspace_id)
            repo_root = resolve_workspace_root(workspace)
            prompt = _render(session, harness=None)

    reference = _sections(prompt)["## Repository map"]
    assert MAP_FILENAME in reference
    # The pointer is only worth anything if the file it names is really there,
    # with the two sections it claims.
    named = Path(repo_root) / MAP_FILENAME
    assert named.is_file()
    text = named.read_text(encoding="utf-8")
    assert "## STRUCTURE" in text
    assert "## WHERE TO LOOK" in text
    # …and the map itself is no longer copied in beside the pointer.
    assert "### Repository structure" not in prompt


def _cursor_transport(project_root: Path, home: Path) -> ControlPlaneTransport:
    with mock.patch.dict(os.environ, {"HOME": str(home)}):
        os.environ.pop("LOREGARDEN_DISABLE_MCP_CLI", None)
        return resolve_control_plane_transport(
            run=_run(), adapter="cursor", project_root=project_root
        )


def _write_cursor_config(root: Path, body: str) -> None:
    (root / ".cursor").mkdir(parents=True, exist_ok=True)
    (root / ".cursor" / "mcp.json").write_text(body, encoding="utf-8")


def test_a_cursor_run_with_no_loregarden_config_gets_the_cli_transport(tmp_path):
    """cursor-agent reads only its own mcp.json files, so neither naming the
    server means the run has no MCP tools — blobert's case, where every run was
    told the server was pre-configured and got "MCP server does not exist"."""
    project, home = tmp_path / "project", tmp_path / "home"
    project.mkdir()
    home.mkdir()
    _write_cursor_config(home, '{"mcpServers": {"github": {"type": "http", "url": "x"}}}')

    assert _cursor_transport(project, home) is ControlPlaneTransport.CLI


def _cursor_entry(headers: dict[str, str]) -> str:
    server = {"type": "http", "url": "http://127.0.0.1:8000/mcp", "headers": headers}
    return json.dumps({"mcpServers": {"loregarden": server}})


def test_a_cursor_run_gets_mcp_when_either_config_names_the_server(tmp_path):
    entry = _cursor_entry(CURSOR_RUN_IDENTITY_HEADERS)
    in_project, bare_home = tmp_path / "p1", tmp_path / "h1"
    bare_project, in_home = tmp_path / "p2", tmp_path / "h2"
    for d in (in_project, bare_home, bare_project, in_home):
        d.mkdir()
    _write_cursor_config(in_project, entry)
    _write_cursor_config(in_home, entry)

    assert _cursor_transport(in_project, bare_home) is ControlPlaneTransport.MCP
    assert _cursor_transport(bare_project, in_home) is ControlPlaneTransport.MCP


def test_a_cursor_config_that_drops_the_run_identity_gets_the_cli_and_says_so(tmp_path, caplog):
    """Its calls would reach the server as no run: the run's own criteria edits
    then read as the spec changing under it, and the stage re-runs until the
    rework cap (lg-work-model-2853). The CLI carries the identity in its env."""
    project, home = tmp_path / "project", tmp_path / "home"
    project.mkdir()
    home.mkdir()
    _write_cursor_config(project, _cursor_entry({}))

    with caplog.at_level("WARNING", logger="loregarden.agents.mcp_context"):
        assert _cursor_transport(project, home) is ControlPlaneTransport.CLI
    assert any(RUN_ID_HEADER in r.getMessage() for r in caplog.records)


def test_the_checked_in_cursor_config_sends_the_headers_the_server_reads_for_a_run():
    """cursor interpolates ``${env:NAME}`` in headers; with the environment a
    supervised run's process gets, the checked-in entry sends exactly what
    `api/mcp.py` reads as that run."""
    assert cursor_config_names_loregarden(REPO_ROOT)

    config = json.loads((REPO_ROOT / CURSOR_MCP_CONFIG_REL).read_text(encoding="utf-8"))
    env = supervised_run_env("run-123")
    sent = {
        name: re.sub(r"\$\{env:(\w+)\}", lambda m: env.get(m.group(1), m.group(0)), value)
        for name, value in config["mcpServers"]["loregarden"]["headers"].items()
    }
    assert sent == {ORCHESTRATED_HEADER: "1", RUN_ID_HEADER: "run-123"}


def test_an_unreadable_cursor_config_falls_back_to_cli_and_says_so(tmp_path, caplog):
    """cursor cannot load a broken file either, so CLI is the true answer — but
    the operator has to hear that their config is broken."""
    project, home = tmp_path / "project", tmp_path / "home"
    project.mkdir()
    home.mkdir()
    _write_cursor_config(project, '{"mcpServers": ["loregarden"]}')

    with caplog.at_level("WARNING", logger="loregarden.agents.mcp_context"):
        assert _cursor_transport(project, home) is ControlPlaneTransport.CLI
    assert any(".cursor/mcp.json" in r.getMessage() for r in caplog.records)


def test_the_cursor_check_reads_the_root_the_run_executes_in():
    """The prompt is built for the ticket's own root, where cursor-agent runs."""
    seen: list[Path] = []

    def _record(project_root: Path) -> bool:
        seen.append(project_root)
        return False

    with (
        mock.patch.dict(os.environ, {"LOREGARDEN_CLI_ADAPTER": "cursor"}),
        mock.patch(
            "loregarden.agents.mcp_context.cursor_config_names_loregarden", side_effect=_record
        ),
        _session() as session,
    ):
        prompt = _render(session, harness=None)
        ticket = session.exec(
            select(Ticket).where(Ticket.legacy_external_id == "03-wire-cli-agent-runner")
        ).first()
        assert ticket
        expected = resolve_ticket_root(session, ticket, session.get(Workspace, ticket.workspace_id))

    assert seen == [expected]
    assert CLI_TOOL_COMMAND in prompt
    assert "MCP server is **pre-configured**" not in prompt


def test_the_mcp_module_comes_from_the_control_plane_not_the_workspace(tmp_path):
    """A workspace's copy is a stale fork: blobert's had no CLI fallback at all."""
    doc = tmp_path / "agents" / "common_assets" / "loregarden_mcp_v1.md"
    doc.parent.mkdir(parents=True)
    doc.write_text(
        "shared\n<!-- loregarden:transport=cli -->\nCONTROL-PLANE-CLI\n<!-- /loregarden:transport -->\n",
        encoding="utf-8",
    )
    with mock.patch.object(settings, "agent_context_dir", tmp_path):
        assert "CONTROL-PLANE-CLI" in load_loregarden_mcp_doc(transport=ControlPlaneTransport.CLI)
