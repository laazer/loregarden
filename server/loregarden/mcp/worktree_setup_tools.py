"""The worktree setup tools' descriptions; their schemas and handlers are operations.

See `services/operations/worktree_setup_operations.py`.
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.WORKTREE_SETUP,
        "description": (
            "Show how a workspace's fresh ticket worktrees get their Python environments: "
            "`detected` is what its tracked lockfiles call for (uv.lock: uv sync --frozen "
            "--all-extras; poetry.lock: poetry install into the tree), `stored` is the "
            "workspace's own override, and `runs` says which one is used."
        ),
    },
    {
        "name": McpTool.SET_WORKTREE_SETUP,
        "description": (
            "Replace the commands that provision every fresh worktree of a workspace "
            "(`steps`, whole and in order: each {dir, command (argv, no shell), env}). "
            "They replace detection entirely; [] goes back to it. Applies to the next tree, "
            "and to existing trees at their next stage."
        ),
    },
]
