"""The ticket-checkout release tool's description; schema and handler are an operation.

See `services/operations/ticket_checkout_release_operations.py`.
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.RELEASE_TICKET_CHECKOUT,
        "description": (
            "Remove the checkout of a CLOSED ticket (done or won't-do) whose branch never "
            "landed: the directory goes and its `worktrees` row is settled, while the branch "
            "and every commit on it stay. For a ticket somebody made disposable by hand, "
            "which the ordinary close keeps because nothing on record says its work landed. "
            "Answers `outcome` — `deleted`, `refused` or `parked` — or, where nothing was "
            "looked at, `not_attempted` (`ticket_not_closed`, `workspace_gone`, "
            "`no_active_checkout`, `live_run_holds_it`, with `live_runs` beside it). A "
            "refusal carries `reason`, the premise's own key, and `detail`, its sentence; "
            "the same sentence is written to the row and read back per checkout in Branch "
            "Triage's Worktrees modal. Every premise that can LOSE something still refuses: "
            "uncommitted changes, a commit no branch or tag reaches, and a process still "
            "holding the tree. `discard_uncommitted=true` drops the two about the tree's "
            "contents — it destroys work that exists nowhere else, so it is a person's call "
            "and is refused to an orchestrated run; it never drops the claimant premise and "
            "never reaches an open ticket. It also never drops the ignored-file refusal: a "
            "tree holding something git was told to ignore that nothing regenerates — an "
            "`.env`, a key, a database, a nested repository — is refused on both arms, "
            "because such a file is not the tree's work; remove it yourself, or through "
            "Machine -> Disk, which names what it found. The same question answers for the "
            "repository's main checkout, which this tool cannot reach in any case: ask it "
            "about a ticket's own worktree, never the primary checkout. No `rm -rf`, no "
            "`git worktree remove`, no `git branch -D`, and no wait for the nightly canary."
        ),
    },
]
