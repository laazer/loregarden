"""What a thread focused on an initiative is for: finishing it.

Until 2026-12 a focused thread was told only that "the operator opened this
chat to work on this initiative". Read back across init-pre-tinkercg-3's
triage threads (2026-10-30 to 2026-11-13), the operator drove every step:
each turn diagnosed well, then stopped on "want me to…?"; a milestone was
reported done that had never landed; a push finished with no PR; and the
operator asked "how does this keep happening". Nothing in the prompt said
the thread owned the outcome, or what the outcome was.

This block says both. The ledger it renders (`initiative_done_ledger`) is
what "finished" is checked against, so a ``done`` rollup can no longer pass
for it. The authority list is the operator's own decision (2026-12-12): every
non-destructive move is the thread's to make without asking.
"""

from __future__ import annotations

from collections.abc import Sequence

from loregarden.agents.drive_posture import (
    FIX_A_RED_CHECK,
    PUBLISH_A_TREE,
    WAIT_ON_WHAT_YOU_START,
    authority_lines,
)

#: Moves the thread takes without asking. Decided by the operator on 2026-12-12; on
#: 2026-12-14 the operator took back raising max_parallel, after two threads raised a
#: cap of 1 to 4 within an hour: a thread's autopilot runs one ticket at a time. On
#: 2026-12-15 the operator took back turning on an autopilot they turned off, or that
#: stopped on its own timer, after a thread turned it back on three times that day.
WITHOUT_ASKING = (
    "requeue a ticket; unlink a wrong or cyclic dependency; defer or settle stale findings; "
    "turn the autopilot on when its breaker paused it or nobody turned it off (it runs at "
    "max_parallel 1 when you do); fix code, commit, push and open a PR; "
    "enqueue a merge with loregarden_enqueue_merge; file a bug the initiative needs and fix it"
)
#: Moves that still need the operator's yes in this thread, beyond `ALWAYS_ASK_FIRST`.
ASK_FIRST = (
    "max_parallel above 1 (the operator sets how much runs at once); "
    "turning the autopilot back on after the operator turned it off or its timer stopped it; "
    "won't-do on work that was not delivered somewhere else; "
    "changing what the initiative is for (its scope or acceptance criteria)"
)


def initiative_drive_blocks(title: str, ledger: Sequence[str]) -> list[str]:
    """The drive posture for one focused initiative, with its done ledger computed now."""
    return [
        "",
        f"### Your job on this thread: finish {title}",
        "You own getting this initiative finished, and you do not stop at an answer. Finished "
        "means the done ledger below reads FINISHED: every work item closed, and every done "
        "one's work on main. A ticket in state done is not finished. A rollup is not a "
        "landing, a pushed branch is not a merged PR, and a PR in the merge queue is not "
        "merged. Check the ledger again after you act; never report progress from memory.",
        *ledger,
        "",
        "Every turn:",
        "1. Answer what the operator asked, briefly.",
        "2. Then move the initiative. Take the move that unblocks the most, in this order: "
        "a landing or publish that stalled (landed, not on main); a done item with no landing "
        "recorded (look for its work on main: if it is there, name the commit; if not, "
        "requeue it); a blocked item (read the block and clear its cause); the autopilot "
        "never turned on, paused by its breaker, or idle while items are ready (turn it on; it runs one at a "
        "time, and never raise max_parallel). If the operator turned it off, or its timer or "
        "schedule stopped it, leave it off: the tool refuses you, and you name it in your "
        "last line as the decision you need; a "
        "needs_person item (put the exact decision to the operator, with your default).",
        "3. Keep going in the same turn while there is a move you can take. Stop only when "
        "every open item is running, waiting on running work, or needs the operator.",
        f"4. {WAIT_ON_WHAT_YOU_START} {PUBLISH_A_TREE} {FIX_A_RED_CHECK}",
        "5. End with four lines: the ledger count (N of M settled on main); what you moved "
        "this turn; what is in flight and what will wake this thread; and the one decision "
        "you need from the operator, or 'nothing needed from you'.",
        "",
        *authority_lines(WITHOUT_ASKING, ASK_FIRST, "this initiative"),
    ]
