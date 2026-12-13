"""Why a ticket is blocked, in a vocabulary that says who can unblock it.

Every block used to collapse into one state whose only reader was a person:
a lease expiry, a test the agent could not crack, and a spec bar that tripped
all looked the same, and each cost the same three turns — ask what happened,
ask for the fix, requeue by hand (lg-workflow-integrity-749). The kind is what
lets the control plane act on the first two itself and turn the third into a
question with options.
"""

from __future__ import annotations

import re
from enum import StrEnum


class BlockKind(StrEnum):
    """Who can unblock this. Closed: a member added here is a policy added
    in `services.block_classification` and a reader change in the client."""

    #: The control plane or the environment failed, not the work: a lease
    #: expired, the parent was reaped, no report was parsed, preflight failed,
    #: a gate tool crashed. Classified by the control plane itself — it wrote
    #: the failure — and fixable without a person.
    HARNESS = "harness"
    #: The agent stopped on something an agent can still do: a failing test it
    #: could not crack, a gap it could have assumed past, a missing dependency.
    #: A repair run's territory (750).
    WORK = "work"
    #: A choice only a person should make — a spec bar tripped, two valid
    #: approaches, an ambiguous criterion. Becomes an approval WITH OPTIONS;
    #: the answer is a checkpoint and the ticket requeues itself.
    DECISION = "decision"
    #: A person's hands are needed: credentials, hardware, an external
    #: account. The existing human-action ladder (460) handles it.
    HUMAN_ACTION = "human_action"
    #: Another ticket has to move first; nothing is owed on this one. Written
    #: only by the rollup (`services.tickets.ticket_rollup`), on a parent that is
    #: blocked because a child is. Never a stage report's word: an agent that
    #: names it names no ticket, and the badge would point nowhere.
    TICKETS = "tickets"
    #: The ticket's branch cannot take its target: work that landed before it
    #: collides with its own. Not an agent's stage to repair (re-running the
    #: stage hits the same checkout); the merge turn (`branch_takes_target`) is
    #: how it clears, and a person resolves it once that turn's attempts are spent.
    CONFLICT = "conflict"
    #: The gate is holding for questions agents asked on this ticket, each
    #: already in the inbox (`services.operator_questions`). No card of its
    #: own and no repair turn: answering the last one requeues the gate.
    ANSWERS = "answers"


class BlockedOn(StrEnum):
    """What a stuck ticket is waiting for, as the operator sorts it — derived.

    `BlockKind` is the stored, fine-grained cause on a blocked ticket. This is
    the coarser question the board and the filter ask, and it also covers a
    backlog ticket held by an unmet prerequisite, which is never `blocked`
    (`services.blocked_on`).
    """

    #: A person must act: a decision, a human action, or a block nothing has
    #: classified yet.
    PERSON = "person"
    #: Another ticket must move first: a blocked child, or an unmet prerequisite.
    TICKETS = "tickets"
    #: A re-run can still clear it (`harness`, `work`, with a retry left:
    #: `services.agent_retry`). One with none left is a person's.
    AGENT = "agent"


class AgentRetry(StrEnum):
    """Who starts the re-run that clears a block `BlockedOn.AGENT` names — derived
    (`services.agent_retry`). Either way nothing is owed but, at most, one click."""

    #: The initiative autopilot covering it retries it on its next tick.
    AUTOMATIC = "automatic"
    #: Nothing will start it on its own; running the blocked stage does.
    ON_REQUEST = "on_request"


class WaitingReason(StrEnum):
    """Why a ticket waits on another one, for the "Waiting on" line."""

    #: A blocked descendant, which rolled this parent up to blocked.
    BLOCKED_CHILD = "blocked_child"
    #: A prerequisite (`ticket_dependencies`) that has not finished.
    PREREQUISITE = "prerequisite"


#: What `record_blocking_issue` leaves inline when the real message went to an
#: error artifact — classifying this text would call every long block `work`.
#: New writes name the Timeline tab; rows stored before the Errors tab merged
#: into it still carry the legacy wording, so both must be recognised. Here
#: rather than in `services.block_classification` because the closed-workflow
#: guard (`db/`) reads them too, and `db/` imports nothing from `services`.
BLOCKING_POINTER_PHRASE = "hit a blocking issue — see the Timeline tab"
LEGACY_BLOCKING_POINTER_PHRASE = "hit a blocking issue — see the Errors tab"
BLOCKING_POINTER_PHRASES = (BLOCKING_POINTER_PHRASE, LEGACY_BLOCKING_POINTER_PHRASE)


def is_block_pointer(text: str) -> bool:
    """True when `text` is a block's pointer to its error, not words of its own."""
    return any(phrase in text for phrase in BLOCKING_POINTER_PHRASES)


#: The pointers writers put where a block's words go, matched whole. With them
#: taken out, a reason with no word left names no cause: "Transition gate
#: failed at 'implement' — see the Timeline tab for details." was all
#: blob-mesh-surface-92 said, and a usage limit read "Stage 'triage' hit a
#: blocking issue" on six tickets for two months (lg-tickets-reach-2976).
_POINTER_SENTENCES = re.compile(
    r"(?:Stage '[^']*'|This stage) hit a blocking issue — see the (?:Timeline|Errors) tab"
    r"(?: for (?:details|the rest))?\.?"
    r"|Transition gate failed at '[^']*' — see the Timeline tab for details\.?"
)
_WORD = re.compile(r"\w")


def names_a_cause(text: str) -> bool:
    """Whether a block reason says anything beyond pointing at the Timeline tab.

    Box-drawing, ellipses and brackets are not words, so lefthook's banner cut
    off before its first word ("╭──────… (Stage 'x' hit a blocking issue …)")
    names no cause either.
    """
    return bool(_WORD.search(_POINTER_SENTENCES.sub(" ", text)))
