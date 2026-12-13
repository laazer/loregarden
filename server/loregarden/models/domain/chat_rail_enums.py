"""Operator chat-rail vocabularies: the rails, whether a turn can act and why
not, attachments, asides, and Ticket Studio prompt and session states."""

from enum import Enum, StrEnum


class ChatAttachmentKind(StrEnum):
    """How a file attached to a chat turn reaches the agent.

    ``TEXT`` is inlined into the prompt, so every adapter can read it. ``IMAGE``
    is handed over by path and needs an adapter that can open files outside the
    workspace — today that is only claude, via ``--add-dir``.
    """

    TEXT = "text"
    IMAGE = "image"


class TicketStudioSessionStatus(str, Enum):
    DRAFT = "draft"
    COMMITTED = "committed"


class BtwStatus(str, Enum):
    """Lifecycle of an aside asked while a run is working.

    Escalation is deliberately not a state here: a question can be put to the
    working agent before or after the observer answers it, so it is an
    independent fact (``escalated_at``) rather than a point on this line.
    """

    PENDING = "pending"
    ANSWERED = "answered"
    FAILED = "failed"


class ChatSurface(StrEnum):
    """An operator-facing chat rail.

    Home and ticket triage are the same agent answering in two places; the
    surface is what tells a shared prompt block which one it is rendering for.
    Branch triage and Ticket Studio are declared but not yet routed through the
    shared blocks — they adopt them by passing their own member.
    """

    HOME = "home"
    TICKET_TRIAGE = "ticket_triage"
    BRANCH_TRIAGE = "branch_triage"
    TICKET_STUDIO = "ticket_studio"
    INITIATIVE_PLANNER = "initiative_planner"


class ChatMode(StrEnum):
    """Whether a chat rail's next turn can change anything.

    The operator-facing counterpart of ``TurnIntent``: the same two states, but
    published on a snapshot so the UI can say which one it is *before* a message
    is sent, rather than after the reply comes back read-only.
    """

    ACT = "act"
    ADVISORY = "advisory"


class ChatAdvisoryCause(StrEnum):
    """Why a rail cannot act. One member per real cause, not a catch-all.

    A single "advisory" bit told an operator that something was wrong and
    nothing about what — and two of these causes were decided per turn and never
    reached the snapshot at all, so the UI could promise a rail could act and
    then run it read-only. Each member carries a distinct remediation; see
    ``services.chat_mode``.
    """

    #: The resolved adapter has neither a permission bridge nor a writable
    #: oneshot path (opencode, local, or an unrecognised id).
    ADAPTER_CANNOT_EXECUTE = "adapter_cannot_execute"
    #: The adapter has a write path but only reaches it with permission bypass
    #: on. Distinct from ADAPTER_CANNOT_EXECUTE: the tool is capable, the
    #: configuration is not letting it, and those need different advice.
    ADAPTER_NEEDS_PERMISSION_BYPASS = "adapter_needs_permission_bypass"
    #: Branch triage on a branch with no worktree. Writes need somewhere to land.
    BRANCH_NOT_CHECKED_OUT = "branch_not_checked_out"
    #: A bridge-capable turn with no AgentRun to hang approvals on. Internal —
    #: the operator cannot fix this one, so the UI says so rather than
    #: suggesting a knob that will not help.
    NO_RUN_FOR_APPROVALS = "no_run_for_approvals"
    #: A surface that is read-only by construction rather than by capability:
    #: diff review and the branch-triage message path both answer from the
    #: record. Not a fault, and not something to fix.
    SURFACE_IS_READ_ONLY = "surface_is_read_only"
    #: A BTW aside — answered by an observer reading the run's log. Read-only by
    #: design, and the one advisory state that is working as intended.
    ASIDE_OBSERVER = "aside_observer"
    #: Ticket triage while a stage agent is writing in the same worktree. The
    #: turn answers but does not act, so the two cannot collide. Clears itself
    #: when that run finishes.
    STAGE_RUN_IN_FLIGHT = "stage_run_in_flight"
    #: A research thread: searches and reads other projects, records what it
    #: finds, and never edits code. Working as intended, like ASIDE_OBSERVER.
    RESEARCH_THREAD = "research_thread"
    #: A research thread on an adapter that cannot be held to read-only tools.
    ADAPTER_CANNOT_RESEARCH = "adapter_cannot_research"


class StudioPromptMode(StrEnum):
    """Which instructions close a Ticket Studio scoper prompt."""

    CHAT = "chat"
    CLARIFY = "clarify"
    SCOPE = "scope"
    SURVEY = "survey"
