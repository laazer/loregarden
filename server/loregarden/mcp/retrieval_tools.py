"""`loregarden_find_code`: the index first, then whole files against a budget.

Runs `OperationId.CODE_RETRIEVE`, whose args model is the tool's schema.
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool
from loregarden.services.retrieval_budget import DOCUMENT_BUDGET

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.FIND_CODE.value,
        "description": (
            "Find where code is before searching for it. `query` (a symbol name, a "
            "repo-relative path, or a task in a few words) answers with paths and lines from "
            "the index, opens no file and is free. `read` returns whole files, at most "
            f"{DOCUMENT_BUDGET} per run; past that it returns none and says so. `index_state` "
            "other than `matches` means the index is behind this checkout. A recursive search "
            "of the whole tree instead of this is recorded on the run with the files it covered."
        ),
    }
]
