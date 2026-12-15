"""`loregarden_list_blocks` — one named call that answers what the library provides.

This grant IS the pointer. The inventory is deliberately NOT rendered into any
prompt (432 exports across 99 modules would be the whole prompt, and the
control-plane asset has 147 characters of headroom against its cap), so the only
thing telling an agent the catalog exists is this tool's name in the prompt's
control-plane tool list. A tool implemented and not granted reproduces this
ticket's own defect: the answer exists and nothing tells anyone.

**No `inputSchema` here.** The tool runs
`OperationId.BLOCK_CATALOG_READ` (`services/operations/block_catalog_operations.py`),
and an operation's schema is generated from its args model — a schema written
beside the model would be overwritten unread and drift unseen. `mcp/tools.py`
raises at import if one is declared anyway.
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.LIST_BLOCKS.value,
        "description": (
            "What the shared @lore-eden/ui library already provides, so you do not write a "
            "block that exists. Returns {entries, basis}: each entry states what the block "
            "is, the capabilities it covers, its usage contract and the import to write. "
            "`basis.emptiness` distinguishes 'nothing matched' (no_overlap, with "
            "corpus_total above zero) from 'the inventory could not be read' "
            "(unresolved_scope, store_unavailable), and `basis.reason` says which — an "
            "empty list is never proof that no such block exists. Call it before building "
            "any user-facing component."
        ),
    }
]
