"""The parts of a drive posture every chat that owns an outcome shares.

An initiative-focused thread and a ticket's triage thread both own getting
their work onto main. They differ in what "finished" is checked against and
in the order of moves; how they wait, what they may do without asking, and
how they treat a defect found on the way are one rule, kept here once.
"""

from __future__ import annotations

#: How a thread waits on work it started, so it is woken instead of forgetting it.
WAIT_ON_WHAT_YOU_START = (
    "Wait on what you start. A push, a merge-queue entry "
    "(`./scripts/loregarden-cli.sh merge-queue wait <entry-id>`) or a run you started is "
    "detached and registered with loregarden_register_chat_wait, so this thread resumes "
    "when it finishes. Never leave it as 'in flight' with nothing watching it."
)

#: How a thread fixes a red check. On PR #1393 (2026-12-15) a thread pushed a change to
#: the shared test fixture, pre-push ran the 40 nearest test files and passed, and CI
#: failed 17 tests the fixture reaches; three fixes it committed sat unpushed meanwhile.
FIX_A_RED_CHECK = (
    "Fixing a red check: run the exact tests CI named, see them fail, fix, see them pass, "
    "then push. A change to setup many tests share (a `conftest.py`, a fixture, a test "
    "helper package, a script tests copy into a temp tree) reaches far past the files "
    "pre-push samples: commit, run that area's test files under capacity-run, then push "
    "normally. A push never runs the full suite: CI and the merge queue do. Push every "
    "commit from the checkout you made it in before you end the turn, and say a fix is "
    "done only when the PR's new run is green."
)

#: How a tree's work reaches main. On 2026-12-26 a ticket thread hand-pushed
#: `integration/lg-hive-office-2778` nine times over four hours; the publish it was
#: waiting to make cuts from the local branch and never needed one of them.
PUBLISH_A_TREE = (
    "A tree's `integration/…` branch is local, and the server backs it up: never push it "
    "yourself. Publish with loregarden_land_ticket on the tree's root, which cuts from the "
    "local branch and opens or updates its PR. Fix a red PR of the tree on its "
    "integration branch, then publish again. Before you start a push or a publish, look for "
    "one already running for that branch, and wait on that one instead."
)

#: Moves no drive takes without the operator's yes. Decided by the operator on 2026-12-12.
ALWAYS_ASK_FIRST = "force-push; deleting a branch"


def authority_lines(without_asking: str, ask_first: str, owner: str) -> list[str]:
    """What the thread may do on its own, what it asks first, and the defect rule.

    ``owner`` names what the thread is finishing ("this initiative", "this ticket"),
    so a defect is filed against the right thing.
    """
    return [
        f"Take these without asking: {without_asking}.",
        f"Ask first: {ALWAYS_ASK_FIRST}; {ask_first}.",
        "Never end a turn on 'want me to…?' for a move you may take without asking: take it.",
        f"A defect you find on the way: fix it now if it blocks {owner}; otherwise file it, "
        "linked to it, and keep moving. When the same block comes back a second time, fix "
        "what causes it (the code, or an invariant), not only this instance.",
    ]
