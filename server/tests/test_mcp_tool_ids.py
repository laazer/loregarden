"""McpTool StrEnum is the single catalog for Loregarden MCP tool ids."""

from loregarden.mcp.tool_ids import (
    AUTO_APPROVED_MCP_TOOLS,
    MEMORY_DEFAULT_MCP_TOOLS,
    ORCHESTRATED_DENIAL_REASONS,
    ORCHESTRATED_DENIED_MCP_ARGUMENTS,
    ORCHESTRATED_DENIED_MCP_TOOLS,
    STAGE_DEFAULT_MCP_TOOLS,
    TICKET_STUDIO_MCP_TOOLS,
    McpTool,
)
from loregarden.mcp.tools import tool_names


def test_mcp_tool_enum_covers_every_registered_tool():
    registered = set(tool_names())
    enumerated = {tool.value for tool in McpTool}
    assert enumerated == registered


def test_policy_sets_only_reference_known_tools():
    known = set(McpTool)
    for group in (
        STAGE_DEFAULT_MCP_TOOLS,
        MEMORY_DEFAULT_MCP_TOOLS,
        TICKET_STUDIO_MCP_TOOLS,
        AUTO_APPROVED_MCP_TOOLS,
        ORCHESTRATED_DENIED_MCP_TOOLS,
    ):
        assert set(group) <= known


def test_str_enum_membership_accepts_bare_tool_names():
    assert McpTool.START_ORCHESTRATION in ORCHESTRATED_DENIED_MCP_TOOLS
    assert "loregarden_start_orchestration" in ORCHESTRATED_DENIED_MCP_TOOLS
    assert "loregarden_create_ticket" not in AUTO_APPROVED_MCP_TOOLS
    assert "loregarden_attach_evidence" in AUTO_APPROVED_MCP_TOOLS


def test_register_chat_wait_is_auto_approved_orchestrated_denied_not_stage_default():
    """R2.5. Inbox click would expire the turn; orchestrated must not get it."""
    assert McpTool.REGISTER_CHAT_WAIT in AUTO_APPROVED_MCP_TOOLS
    assert McpTool.REGISTER_CHAT_WAIT in ORCHESTRATED_DENIED_MCP_TOOLS
    assert McpTool.REGISTER_CHAT_WAIT not in STAGE_DEFAULT_MCP_TOOLS


def test_every_denied_argument_says_why_it_is_denied():
    """The reason is the whole value of the refusal, so the two tables are one.

    A tool with denied arguments and no reason refuses with a sentence that does
    not describe it, which is what one shared "it would clear the circuit
    breaker" message did to every tool added after `start_stage`.
    """
    assert set(ORCHESTRATED_DENIED_MCP_ARGUMENTS) == set(ORCHESTRATED_DENIAL_REASONS)
    assert all(reason.strip() for reason in ORCHESTRATED_DENIAL_REASONS.values())
