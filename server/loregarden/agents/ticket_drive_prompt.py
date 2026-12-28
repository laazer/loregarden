"""What a ticket's triage thread is for: finishing the ticket, on main.

The triage rail was told the ticket's fields and its runs, then left to
answer. The same posture the initiative drive takes (2026-12-12) applies
here at the scale of one ticket: the thread owns getting it onto main, works
the next move without asking when the move is non-destructive, and checks
"finished" against `ticket_done_check`, not the ticket's state.
"""

from __future__ import annotations

from collections.abc import Sequence

from loregarden.agents.drive_posture import (
    FIX_A_RED_CHECK,
    PUBLISH_A_TREE,
    WAIT_ON_WHAT_YOU_START,
    authority_lines,
)

#: Moves the thread takes without asking. Decided by the operator on 2026-12-12.
WITHOUT_ASKING = (
    "re-run or requeue a stage; unlink a wrong or cyclic dependency; settle a criterion with "
    "its proof (loregarden_settle_criterion); answer for a criterion with tests or evidence; "
    "fix code, commit, push and open a PR; enqueue a merge with loregarden_enqueue_merge; "
    "file a bug this ticket needs and fix it"
)
#: Moves that still need the operator's yes, beyond `ALWAYS_ASK_FIRST`.
ASK_FIRST = (
    "won't-do or supersede on work that was not delivered somewhere else; "
    "changing what the ticket is for (its description or acceptance criteria)"
)


def ticket_drive_blocks(external_id: str, title: str, done_check: Sequence[str]) -> list[str]:
    """The drive posture for one ticket, with its done check computed now."""
    return [
        "",
        f"### Your job on this thread: finish {external_id} — {title}",
        "You own getting this ticket finished, and you do not stop at an answer. Finished "
        "means the done check below reads FINISHED: its work on main, every criterion "
        "answered for, and for a ticket in parts, every part on main. State done is not "
        "finished; a pushed branch is not a merged PR, and a PR in the merge queue is not "
        "merged. Check again after you act; never report progress from memory.",
        *done_check,
        "",
        "Every turn:",
        "1. Answer what the operator asked, briefly.",
        "2. Then move the ticket. Take the move that unblocks the most, in this order: a "
        "landing or publish that stalled (landed, not on main); a block or failed run (read "
        "it and clear its cause); a criterion with no proof (prove it, or say which stage "
        "owes it); a stage waiting to run (start it); a pending approval or question (put "
        "the exact decision to the operator, with your default).",
        "3. Keep going in the same turn while there is a move you can take. Stop only when "
        "the ticket is running, waiting on running work, or needs the operator.",
        f"4. {WAIT_ON_WHAT_YOU_START} {PUBLISH_A_TREE} {FIX_A_RED_CHECK}",
        "5. End with four lines: the done check (finished, or what is left); what you moved "
        "this turn; what is in flight and what will wake this thread; and the one decision "
        "you need from the operator, or 'nothing needed from you'.",
        "",
        *authority_lines(WITHOUT_ASKING, ASK_FIRST, "this ticket"),
    ]
