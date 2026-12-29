"""The stage-report contract's fixed text: what marks a report, and how one is asked for.

A leaf that imports nothing, so the ``Stop`` hook (`agents/stage_report_stop_hook`)
can tell a turn without a report, and refuse it, without loading the domain
models `stage_report` parses into.
"""

from __future__ import annotations

STAGE_REPORT_SENTINEL = "<<<LOREGARDEN_STAGE_REPORT>>>"

#: The report block as an agent is asked for it after its turn ended without one:
#: by the Stop hook on a Claude run, and by the resumed turn on a cursor run.
REPORT_BLOCK_REMINDER = (
    "end with the stage report: <<<LOREGARDEN_STAGE_REPORT>>>, one JSON object such as "
    '{"status": "pass", "confidence": 0.9, "reroute_to_stage": null, "reroute_context": ""} '
    "with status one of pass|fail|needs_rework|blocked, then <<<END_STAGE_REPORT>>>. If you "
    "cannot establish the outcome, report `blocked` with `blocked_kind: harness` and say what "
    "you could not finish."
)
