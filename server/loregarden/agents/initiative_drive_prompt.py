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

#: Moves the thread takes without asking. Decided by the operator on 2026-12-12.
WITHOUT_ASKING = (
    "requeue a ticket; unlink a wrong or cyclic dependency; defer or settle stale findings; "
    "turn the autopilot on or raise its max_parallel; fix code, commit, push and open a PR; "
    "enqueue a merge with loregarden_enqueue_merge; file a bug the initiative needs and fix it"
)
#: Moves that still need the operator's yes in this thread.
ASK_FIRST = (
    "force-push; deleting a branch; won't-do on work that was not delivered somewhere else; "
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
        "requeue it); a blocked item (read the block and clear its cause); the autopilot off, "
        "paused, or idle while items are ready (turn it on, or raise max_parallel); a "
        "needs_person item (put the exact decision to the operator, with your default).",
        "3. Keep going in the same turn while there is a move you can take. Stop only when "
        "every open item is running, waiting on running work, or needs the operator.",
        "4. Wait on what you start. A push, a merge-queue entry "
        "(`./scripts/loregarden-cli.sh merge-queue wait <entry-id>`) or a run you started is "
        "detached and registered with loregarden_register_chat_wait, so this thread resumes "
        "when it finishes. Never leave it as 'in flight' with nothing watching it.",
        "5. End with four lines: the ledger count (N of M settled on main); what you moved "
        "this turn; what is in flight and what will wake this thread; and the one decision "
        "you need from the operator, or 'nothing needed from you'.",
        "",
        f"Take these without asking: {WITHOUT_ASKING}.",
        f"Ask first: {ASK_FIRST}.",
        "Never end a turn on 'want me to…?' for a move you may take without asking: take it.",
        "A defect you find on the way: fix it now if it blocks this initiative; otherwise file "
        "it as a member of the initiative and keep moving. When the same block comes back a "
        "second time, fix what causes it (the code, or an invariant), not only this instance.",
    ]
