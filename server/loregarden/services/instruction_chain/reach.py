"""Sourced table of instruction, settings, and MCP files each harness reads.

Every row names its harness, file pattern, discovery scope, optional env-var
override, documentation URL (or 'observed: ...' when no doc covers it), and a
boolean `verified` flag. Rules that cannot be sourced from documentation are
kept with `verified=False`, never dropped.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

HarnessName = Literal["claude", "cursor", "codex", "opencode"]
ReachScope = Literal[
    "checkout_chain",
    "every_ancestor",
    "git_root_to_cwd",
    "home",
    "managed_policy",
]


@dataclass(frozen=True)
class HarnessReachRow:
    harness: HarnessName
    pattern: str
    scope: ReachScope
    source: str
    verified: bool
    local: bool = False
    env_override: str | None = None
    env_subpath: str | None = None
    platform: str | None = None


_CLAUDE_MEMORY_DOC = "https://docs.anthropic.com/en/docs/claude-code/memory"
_CLAUDE_SETTINGS_DOC = "https://docs.anthropic.com/en/docs/claude-code/settings"
_CLAUDE_MCP_DOC = "https://docs.anthropic.com/en/docs/claude-code/mcp"
_CODEX_DOC = "https://github.com/openai/codex#memory-with-docs"
_CURSOR_RULES_DOC = "https://docs.cursor.com/context/rules"
_CURSOR_MCP_DOC = "https://docs.cursor.com/context/model-context-protocol"
_OPENCODE_RULES_DOC = "https://opencode.ai/docs/rules/"


HARNESS_REACH: tuple[HarnessReachRow, ...] = (
    # --- Claude Code ---
    HarnessReachRow(
        harness="claude",
        pattern="CLAUDE.md",
        scope="every_ancestor",
        source=_CLAUDE_MEMORY_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="claude",
        pattern="CLAUDE.local.md",
        scope="every_ancestor",
        source=_CLAUDE_MEMORY_DOC,
        verified=True,
        local=True,
    ),
    HarnessReachRow(
        harness="claude",
        pattern=".claude/CLAUDE.md",
        scope="checkout_chain",
        source=_CLAUDE_MEMORY_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="claude",
        pattern=".claude/settings.json",
        scope="checkout_chain",
        source=_CLAUDE_SETTINGS_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="claude",
        pattern=".claude/settings.local.json",
        scope="checkout_chain",
        source=_CLAUDE_SETTINGS_DOC,
        verified=True,
        local=True,
    ),
    HarnessReachRow(
        harness="claude",
        pattern=".mcp.json",
        scope="checkout_chain",
        source=_CLAUDE_MCP_DOC,
        verified=True,
    ),
    # The memory doc's "Choose where to put CLAUDE.md files" table gives project
    # instructions as "./CLAUDE.md or ./.claude/CLAUDE.md. See AGENTS.md for when
    # ./AGENTS.md loads instead of or alongside them". Without this row, a stray
    # AGENTS.md is filtered straight out of a claude run's disclosure line.
    HarnessReachRow(
        harness="claude",
        pattern="AGENTS.md",
        scope="checkout_chain",
        source=_CLAUDE_MEMORY_DOC,
        verified=True,
    ),
    # Same doc, "Organize rules with `.claude/rules/`": every .md under it is
    # discovered recursively, and a rule with no `paths` frontmatter "loaded at
    # launch with the same priority as `.claude/CLAUDE.md`".
    HarnessReachRow(
        harness="claude",
        pattern=".claude/rules/**/*.md",
        scope="checkout_chain",
        source=_CLAUDE_MEMORY_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="claude",
        pattern=".claude/CLAUDE.md",
        scope="home",
        env_override="CLAUDE_CONFIG_DIR",
        env_subpath="CLAUDE.md",
        source=_CLAUDE_MEMORY_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="claude",
        pattern=".claude/settings.json",
        scope="home",
        env_override="CLAUDE_CONFIG_DIR",
        env_subpath="settings.json",
        source=_CLAUDE_SETTINGS_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="claude",
        pattern="/Library/Application Support/ClaudeCode/CLAUDE.md",
        scope="managed_policy",
        platform="darwin",
        source=_CLAUDE_MEMORY_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="claude",
        pattern="/etc/claude-code/CLAUDE.md",
        scope="managed_policy",
        platform="linux",
        source=_CLAUDE_MEMORY_DOC,
        verified=True,
    ),
    # --- Codex ---
    HarnessReachRow(
        harness="codex",
        pattern="AGENTS.md",
        scope="git_root_to_cwd",
        source=_CODEX_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="codex",
        pattern="AGENTS.override.md",
        scope="git_root_to_cwd",
        source=_CODEX_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="codex",
        pattern=".codex/AGENTS.md",
        scope="home",
        env_override="CODEX_HOME",
        env_subpath="AGENTS.md",
        source=_CODEX_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="codex",
        pattern=".codex/AGENTS.override.md",
        scope="home",
        env_override="CODEX_HOME",
        env_subpath="AGENTS.override.md",
        source=_CODEX_DOC,
        verified=True,
    ),
    # --- Cursor ---
    HarnessReachRow(
        harness="cursor",
        pattern="AGENTS.md",
        scope="checkout_chain",
        source=_CURSOR_RULES_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="cursor",
        pattern="CLAUDE.md",
        scope="checkout_chain",
        source="observed: cursor CLI reads workspace CLAUDE.md",
        verified=False,
    ),
    HarnessReachRow(
        harness="cursor",
        pattern=".cursor/rules/*.mdc",
        scope="checkout_chain",
        source=_CURSOR_RULES_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="cursor",
        pattern=".cursor/mcp.json",
        scope="checkout_chain",
        source=_CURSOR_MCP_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="cursor",
        pattern="AGENTS.md",
        scope="home",
        source="observed: run_431e81 received ~/AGENTS.md outside worktree",
        verified=False,
    ),
    HarnessReachRow(
        harness="cursor",
        pattern=".cursor/rules/*.mdc",
        scope="home",
        source="observed: run_431e81 received ~/.cursor/rules/entry.mdc",
        verified=False,
    ),
    HarnessReachRow(
        harness="cursor",
        pattern=".cursor/mcp.json",
        scope="home",
        source=_CURSOR_MCP_DOC,
        verified=True,
    ),
    # --- OpenCode ---
    HarnessReachRow(
        harness="opencode",
        pattern="AGENTS.md",
        scope="git_root_to_cwd",
        source=_OPENCODE_RULES_DOC,
        verified=True,
    ),
    HarnessReachRow(
        harness="opencode",
        pattern="CLAUDE.md",
        scope="git_root_to_cwd",
        source=_OPENCODE_RULES_DOC,
        verified=True,
    ),
)
