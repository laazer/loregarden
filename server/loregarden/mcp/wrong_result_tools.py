"""`loregarden_record_wrong_result`: a correctness defect in work the pipeline completed.

The tool is MCP's spelling of the `wrong_result_record` operation
(`services/operations/wrong_result_operations.py`), so its arguments and its
schema come from that operation's args model and nothing here restates them.

The description spells out the two things an agent gets wrong by default: a
defect NO criterion covered is the case the instrument was written for and is
filed with `criterion` blank rather than by naming the nearest criterion, and
filing one never reopens or re-states the ticket it names.
"""

from __future__ import annotations

from typing import Any

from loregarden.mcp.tool_ids import McpTool
from loregarden.models.domain.wrong_result_enums import DiscoveredBy

_ROUTES = ", ".join(member.value for member in DiscoveredBy)

WRONG_RESULT_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": McpTool.RECORD_WRONG_RESULT,
        "description": (
            "File a wrong result: a correctness defect in work this pipeline already "
            "COMPLETED — a ticket whose stages passed, that landed, and whose output turned "
            "out to be wrong. This is the OUTCOME record, the twin of `record_friction`'s "
            "EFFORT record, and the two are never the same row: file friction when a person "
            "had to step in, and file this when nobody had to and the result was wrong "
            "anyway. Files during any run and MOVES NOTHING: it never reopens, re-states or "
            "re-stages the ticket it names, and never touches its criterion settlements — it "
            "is evidence, not a workflow transition. Identity is the STATEMENT SCOPED TO ITS "
            "TICKET, so file the same `what_was_wrong` sentence every time the same defect "
            "recurs and the filings merge into one row. `completed_by` is what completed the "
            "work, in CriterionSettlement.settled_by's spelling verbatim: `run:<run_code>`, "
            "`operator` or `control_plane` — not an agent id and not a stage. `criterion` is "
            "the ticket's OWN criterion text that the work claimed to satisfy; naming one the "
            "ticket does not have is refused, and LEAVING IT BLANK IS CORRECT AND EXPECTED "
            "when no criterion covered the defect — that case is what this instrument exists "
            "for, it is counted as uncovered, and it is never refused. Do not reach for the "
            f"nearest criterion instead. `discovered_by` is how it was actually found: {_ROUTES} "
            "— use `unclassified` when none of the five fits, which is a successful filing and "
            "the signal to revise the set. `could_a_check_have_caught_it` is its OWN answer "
            "beside that route, because the same route carries either."
        ),
    }
]
