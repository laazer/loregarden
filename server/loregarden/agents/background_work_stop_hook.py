"""Claude Code ``Stop`` hook for one-shot turns that act: no ending on unfinished work.

A one-shot turn's process exits when the turn ends, and a command it left in the
background dies with it. Of the 12 merge turns refused for changing nothing
between 2026-12-10 and 2026-12-29, 6 had ended "waiting" for their own test run,
each spending one of the tip's two attempts. Stage runs were already held by
``stage_report_stop_hook``; a merge turn writes no stage report, so it had no hook.

This asks only whether anything is still running. ``MAX_BLOCKS`` bounds the
refusals, so a task that never ends cannot hold the turn past them; the turn's
own timeout bounds the total.

Wired in by ``cli_hook_settings.chat_hook_settings``; run as
``python -m loregarden.agents.background_work_stop_hook``.
"""

from __future__ import annotations

import json
import sys

from loregarden.agents.stage_report_stop_hook import (
    MAX_BLOCKS,
    StopHookInput,
    count_refusal,
    running_tasks,
)
from pydantic import ValidationError


def refusal(hook_input: StopHookInput) -> str:
    """Why the turn may not end yet; "" when nothing is running."""
    running = running_tasks(hook_input)
    if not running:
        return ""
    return (
        "Ending your turn ends this process, stops what is still running and loses its result: "
        f"nothing will notify you afterwards. Still running in the background: {running}. "
        "Wait for it now in the foreground and read its output, or stop it if you do not need "
        "it. Then act on the result: stage the fix, or say what a person must decide."
    )


def main(stdin_text: str) -> str:
    """The hook's stdout for ``stdin_text``: a block decision, or "" to allow."""
    try:
        hook_input = StopHookInput.model_validate_json(stdin_text)
    except ValidationError as exc:
        # Fail open: refusing on input we cannot read could trap the turn until its timeout.
        print(f"background-work stop hook: unreadable hook input: {exc}", file=sys.stderr)
        return ""
    reason = refusal(hook_input)
    if not reason or count_refusal(hook_input.session_id) > MAX_BLOCKS:
        return ""
    return json.dumps({"decision": "block", "reason": reason})


if __name__ == "__main__":
    sys.stdout.write(main(sys.stdin.read()))
