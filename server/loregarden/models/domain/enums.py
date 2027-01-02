"""Enums and shared helpers for the domain models."""

from datetime import datetime, timezone
from enum import Enum, StrEnum

# Re-exported so `models.domain.enums` stays the one address for a domain
# vocabulary; each topic module next door owns one domain's vocabularies.
from loregarden.models.domain.agent_tool_enums import *  # noqa: F401,F403
from loregarden.models.domain.artifact_kind_enums import *  # noqa: F401,F403
from loregarden.models.domain.chat_rail_enums import *  # noqa: F401,F403
from loregarden.models.domain.doctor_enums import (
    DoctorCheck as DoctorCheck,
)
from loregarden.models.domain.doctor_enums import (
    DoctorStatus as DoctorStatus,
)
from loregarden.models.domain.gate_enums import *  # noqa: F401,F403
from loregarden.models.domain.memory_enums import (
    MemoryBriefingAssembly as MemoryBriefingAssembly,
)
from loregarden.models.domain.memory_enums import (
    MemoryBriefingOutcome as MemoryBriefingOutcome,
)
from loregarden.models.domain.memory_enums import (
    MemoryReadFailure as MemoryReadFailure,
)
from loregarden.models.domain.memory_enums import (
    MemoryStoreKind as MemoryStoreKind,
)
from loregarden.models.domain.memory_enums import (
    MemoryStoreState as MemoryStoreState,
)
from loregarden.models.domain.memory_enums import (
    RetrievalEmptiness as RetrievalEmptiness,
)
from loregarden.models.domain.monitor_enums import *  # noqa: F401,F403
from loregarden.models.domain.reference_enums import *  # noqa: F401,F403
from loregarden.models.domain.run_enums import *  # noqa: F401,F403
from loregarden.models.domain.studio_prompt_enums import *  # noqa: F401,F403
from loregarden.models.domain.transport_enums import (
    ControlPlaneTransport as ControlPlaneTransport,
)
from loregarden.models.domain.transport_enums import (
    ToolCallForm as ToolCallForm,
)
from loregarden.models.domain.workbench_enums import *  # noqa: F401,F403
from sqlalchemy import Column
from sqlalchemy import Enum as SAEnum


# Public because two modules in this package now build enum columns with it —
# `tables` and `queue_tables`. A leading underscore said "detail of this module",
# which stopped being true when the queue tables moved out (667).
def str_enum_column(
    enum_cls: type[Enum],
    default: Enum | None = None,
    *,
    index: bool = False,
    nullable: bool = False,
) -> Column:
    """Store the enum's *value*, not its member name.

    SQLAlchemy defaults to persisting names, which leaves a schema where one column
    reads ``blocked`` and its neighbour ``BLOCKED``. Every enum column here goes
    through this helper so the convention is uniform — a mixed schema is what let a
    single hand-written row take down every endpoint that listed tickets.

    ``default`` is omitted for columns the caller must always supply. ``nullable``
    is for a column whose absence is itself the fact — a run with no external
    harness ran on the control plane's own agents.
    """
    return Column(
        SAEnum(enum_cls, values_callable=lambda choices: [c.value for c in choices]),
        nullable=nullable,
        default=default.value if default is not None else None,
        index=index,
    )


def utcnow() -> datetime:
    """The clock every stored timestamp is stamped from: aware UTC.

    SQLAlchemy's SQLite ``DateTime`` drops the tzinfo on write, so the column
    holds naive UTC text (``2026-10-12 18:24:30.375613``) and reads back naive.
    ``datetime.now()`` is naive *local* time and lands in the same column
    looking identical, hours off; a raw ``sqlite3`` bind of an aware value
    stores ``+00:00``, which no ORM write produces. Stamp through this, and
    write through the ORM.
    """
    return datetime.now(timezone.utc)


def comparable_utc(value: datetime) -> datetime:
    """One instant for ordering, whether SQLite returned naive or aware.

    Naive values are UTC: that is how ``utcnow`` writes, and how SQLite
    round-trips an aware datetime by dropping tzinfo. Comparing the raw
    column raises TypeError once a ticket mixes both.
    """
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class TicketState(str, Enum):
    BACKLOG = "backlog"
    IN_PROGRESS = "in_progress"
    BLOCKED = "blocked"
    #: Waiting on a person, and deliberately not holding anything up.
    #:
    #: BLOCKED means "this run stopped and someone should look", and a parent
    #: waits for it — correctly, because a blocked child usually means the work
    #: cannot proceed. PARKED means "a person owes this, carry on without it":
    #: the subtree steps over it and keeps dispatching siblings, while the
    #: ticket stays outstanding and its parent stays incomplete.
    #:
    #: The distinction is the whole point. On blobert milestone 14, ticket 22
    #: reported `blocked` for GPU timings a headless agent cannot capture —
    #: exactly as the stage-report contract prescribes — and took milestone 14,
    #: feature 15, capability 21 and 30 unrelated backlog tickets down with it
    #: (lg-workflow-integrity-449).
    PARKED = "parked"
    DONE = "done"
    WONT_DO = "wont_do"


class TicketActivity(StrEnum):
    """What is executing on a ticket right now — derived, never a column.

    ``TicketState.IN_PROGRESS`` means started-and-unfinished, which most of the
    board is; it does not mean an agent is on it. This is the orthogonal axis,
    computed from the run tables by ``services.tickets.ticket_activity``.
    """

    RUNNING = "running"
    AWAITING = "awaiting"
    QUEUED = "queued"
    IDLE = "idle"


class PrListingState(StrEnum):
    """Whether a repository's pull-request listing is every PR it has.

    Read from GitHub's own page boundary, never from a row count: ``COMPLETE``
    means the last page said there was no next page, so a branch missing from
    the listing has no PR. ``INCOMPLETE`` means pages remained when reading
    stopped, and ``UNAVAILABLE`` means not one page was read; in both, a
    missing branch's PR status is unknown, which is not the same as none.
    """

    COMPLETE = "complete"
    INCOMPLETE = "incomplete"
    UNAVAILABLE = "unavailable"


class ShipReason(StrEnum):
    """Why a done ticket's ship is not green.

    ``FAILING`` and ``PENDING`` are the carrying pull request's required-check
    rollup; ``NEVER_REACHED_REMOTE`` is a finished tree with no pull request in
    any state and no remote ref, so nothing was ever published to judge.
    """

    FAILING = "failing"
    PENDING = "pending"
    NEVER_REACHED_REMOTE = "never_reached_remote"
    #: GitHub refused to run the carrying pull request's checks, so nothing
    #: judged the code. Never ``FAILING``: that claims the code failed.
    NEVER_STARTED = "never_started"


class Delivery(StrEnum):
    """Where a ticket's work stands against the base (`services.base_delivery`).

    ``done`` says the pipeline finished and the work landed, usually on the
    tree's integration branch. Only a publish and a merged PR put it on the
    base, so the two are reported apart rather than read off ``done``.
    """

    #: Nothing recorded as landed: no `landed_sha`.
    NOT_LANDED = "not_landed"
    #: Landed, and a commit on the base holds it (`on_base_sha`).
    ON_BASE = "on_base"
    #: Landed, and the base has not been seen holding it yet.
    LANDED_NOT_ON_BASE = "landed_not_on_base"


class CompatibilityPosture(str, Enum):
    """How much freedom an agent has to change existing interfaces and tests.

    Agents used to be told, unconditionally, to "maintain backward compatibility"
    — so they defended consumers that do not exist and contorted code around tests
    that encoded the wrong behaviour, rather than fixing the design. This makes the
    obligation an explicit, per-work-item decision instead of a hardcoded default.
    """

    GREENFIELD = "greenfield"
    INTERNAL = "internal"
    PUBLIC = "public"


DEFAULT_COMPATIBILITY_POSTURE = CompatibilityPosture.INTERNAL

# Agent-facing contract for each posture. This text is injected verbatim into the run
# context, so it is the operative instruction — keep it imperative and unambiguous.
COMPATIBILITY_POSTURE_CONTRACT: dict[CompatibilityPosture, str] = {
    CompatibilityPosture.GREENFIELD: (
        "This work has no consumers outside this repository, and nothing depends on its "
        "current interfaces.\n"
        "- Delete, rename and reshape freely. Prefer the correct design over the compatible one.\n"
        "- Do NOT add compatibility shims, deprecation windows, aliases, or dual code paths.\n"
        "- Do NOT preserve an interface merely because it exists.\n"
        "- Tests: an existing test has no special authority here. If a test encodes behaviour "
        "the spec no longer wants, change or delete it and say so — do not contort the "
        "implementation to satisfy it."
    ),
    CompatibilityPosture.INTERNAL: (
        "This work has consumers, but every one of them lives in this repository.\n"
        "- Break interfaces freely when the design is better for it — but migrate EVERY caller "
        "in the same change. Leave nothing behind.\n"
        "- Do NOT add compatibility shims, deprecation windows, or dual code paths to avoid "
        "updating a caller. Update the caller.\n"
        "- Tests: update every test the change affects, in the same change. If a test encodes "
        "behaviour the spec no longer wants, change it and say so — do not contort the "
        "implementation to satisfy it.\n"
        "- A change that leaves a caller or a test broken is incomplete, not compatible."
    ),
    CompatibilityPosture.PUBLIC: (
        "This work has consumers outside this repository that you cannot update.\n"
        "- Preserve existing behaviour and interfaces. Deprecate before removing.\n"
        "- Compatibility shims are appropriate here.\n"
        "- Tests: existing tests encode the contract those consumers rely on. Do not weaken or "
        "delete them to make a change pass; if one genuinely must change, call it out explicitly "
        "as a breaking change."
    ),
}


class StageStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    BLOCKED = "blocked"
    AWAITING = "awaiting"
    DONE = "done"
    WONT_DO = "wont_do"


class DiscoveryStatus(StrEnum):
    """What a model-discovery probe can tell a caller right now.

    ``probing`` and ``unavailable`` used to be the same answer — an empty list —
    which made "the catalogue has not arrived" indistinguishable from "the CLI is
    not installed". The picker then asserted the second whenever the first was
    true, which is what left it permanently empty.
    """

    PROBING = "probing"
    FRESH = "fresh"
    STALE = "stale"
    UNAVAILABLE = "unavailable"


class SnapshotPhase(str, Enum):
    """The two copies `loregarden sandbox snapshot` makes, in order.

    Named because the original failure was one line of SQLite wording that said
    which *library call* failed and not which copy — and the two have very
    different costs, the database being a measured ~4 minutes against a memory
    graph's fraction of a second. Every human line the snapshot prints carries
    one of these as its prefix.
    """

    #: The review screenshots, copied first and cheapest. It prints no line of
    #: its own on the happy path — AC4 fixes the two prefixes a *human line* may
    #: carry — but a failure here is labelled like any other, because an
    #: unlabelled one reached the operator as a raw `shutil.Error` tuple repr.
    CAPTURES = "captures"
    DATABASE = "database"
    MEMORY = "memory"


class MemoryGraphStatus(str, Enum):
    """What became of one workspace directory's memory graph in a snapshot.

    ABSENT and UNREADABLE are deliberately distinct: a workspace that has
    recorded no memories has no graph and that is normal, while a graph file
    that exists and is not a database is the fault worth naming.
    """

    COPIED = "copied"
    ABSENT = "absent"
    UNREADABLE = "unreadable"


class PortabilityState(str, Enum):
    """Where a branch stands against its remote, reported rather than judged —
    PUSH_REQUIRED is the normal state in the middle of a ticket."""

    #: No remote, or no upstream for this branch.
    LOCAL_ONLY = "local_only"
    #: Ahead of upstream: work exists only on this machine.
    PUSH_REQUIRED = "push_required"
    #: Ahead and behind. Landing this needs a decision, not a push.
    REMOTE_DIVERGED = "remote_diverged"
    #: In sync with upstream.
    REMOTE_READY = "remote_ready"


class ClaimCertainty(str, Enum):
    """How much weight a handoff checklist item's claim carries.

    Items used to carry a free-text `evidence` string, and the met-counter
    treated any non-empty string as proof. "ran the suite, all green" satisfied
    it exactly as well as an attached test artifact did, which is how a stage
    claims a suite nobody ran.

    Three levels, not AHP+'s six. STALE is missing on purpose: it is not a claim
    anyone makes, it is something that happens to a claim when the code moves
    underneath it, and it is derived at read time (see
    `services.handoff_certainty.ClaimStanding`). CONFLICTED needs two claims to
    compare and nothing here writes a second one yet.
    """

    #: An evidence artifact on this ticket backs it.
    VERIFIED = "verified"
    #: A human approved it. Not artifact-backed, but not the agent's own word.
    USER_CONFIRMED = "user_confirmed"
    #: The agent believes it and has no artifact. The default, and deliberately
    #: the weak claim — an omitted certainty must never read as proof.
    INFERRED = "inferred"


class BoundaryVerdict(str, Enum):
    """How the tree a stage is about to run on compares to the one its
    predecessor attested against. See `services.handoff_boundary`.

    Three of these proceed and three do not, but none of them mean "broken" on
    their own — a mismatch is far more often a human working in the same
    checkout than a damaged ticket.
    """

    #: Same checkout, same branch, same commit.
    MATCH = "match"
    #: One side recorded no boundary: a handoff written before boundaries
    #: existed, or a repo that could not be read. Not the same claim as a
    #: mismatch, and the reason enforcement can be switched on at all.
    UNKNOWN = "unknown"
    #: Same checkout and branch, receiver's HEAD descends from the sender's.
    #: The ordinary case between stages, since the orchestrator commits.
    ADVANCED = "advanced"
    #: Same branch, receiver's HEAD is not a descendant — a force-push, a reset,
    #: or a squash-merge that landed underneath the ticket.
    DIVERGED = "diverged"
    #: A different branch than the sender attested against.
    BRANCH_CHANGED = "branch_changed"
    #: A different checkout entirely, or one that no longer contains the
    #: sender's commit — the worktree case, in both directions.
    REPO_CHANGED = "repo_changed"


class ApprovalKind(str, Enum):
    WORKFLOW_GATE = "workflow_gate"
    CLI_PERMISSION = "cli_permission"
    CLI_QUESTION = "cli_question"
    #: Work only a person can finish, handed over with whatever the agent
    #: managed to prepare for them (lg-workflow-integrity-460).
    HUMAN_ACTION = "human_action"
    #: The rework loop hit its cap or stopped converging, and the control plane
    #: is asking a person which way the work should go. Resolved through the
    #: same routing machinery as WORKFLOW_GATE — approve to accept the stage and
    #: carry on, reject (optionally naming a stage) to send the work back — but
    #: deliberately a kind of its own, because `auto_resolve` must never touch
    #: it: an auto_approve run that could approve its own pause would walk
    #: straight through the cap that exists to stop it looping unattended.
    REWORK_PAUSE = "rework_pause"

    #: A pre-dispatch check refused to let a stage start — see
    #: `services.stages.stage_parking`. Not a sign-off on work: approving one re-runs
    #: the stage with the check waived, where approving a WORKFLOW_GATE marks
    #: the stage done. Separate kinds because the two resolutions are opposites,
    #: and because auto-approve must reach the gate and never the park.
    STAGE_PARK = "stage_park"
    #: A stage blocked on a choice only a person should make, asked as a
    #: question with options (749). `tool_input_json` carries the question the
    #: way a CLI_QUESTION does, so the inbox renders it the same; resolving it
    #: records the choice as a checkpoint and requeues the ticket itself.
    BLOCK_DECISION = "block_decision"
    #: A workflow agent's question it carried on past with a stated default
    #: (`services.operator_questions`). Holds nothing until the gate does.
    OPERATOR_QUESTION = "operator_question"


class BlockOrigin(str, Enum):
    """Who wrote the message a block carries.

    `record_human_action` decides whether a block is *also* a handover of human
    work by looking for phrases like "a human" in its message. That question
    only makes sense for text an agent wrote. The control plane writes block
    messages too — "Paused for a human — see the accumulated rework feedback" —
    and matching its own prose filed the pause as a handover with nothing to
    hand over, then told the reader to prepare an action that no agent had been
    asked for. Required at every call site rather than defaulted, so a new
    blocking path has to say which kind of message it carries.
    """

    #: An agent's own words, via `loregarden_block_ticket` or a stage's stderr.
    #: May describe work for a person, so the handover check applies.
    AGENT = "agent"
    #: Loregarden's own words about a run it stopped. Never a handover.
    CONTROL_PLANE = "control_plane"


class HumanActionTier(str, Enum):
    """How much of a human-gated step the agent managed to remove.

    A ladder, not a menu. An agent works down it and stops at the first rung it
    can honestly claim, so the tier records how hard it tried rather than what
    it preferred:

    1. `AGENT_ATTEMPTED` — it ran the thing itself and the result was not good
       enough (the probe needs a display, the timings need real hardware). The
       block says what ran and why the output does not answer the question.
    2. `ONE_CLICK` — it could not run it, but it committed a script that can,
       and a person only has to say go. The control plane runs that script.
    3. `MANUAL` — a person has to be present: plug in the device, open the
       editor, make the judgement. Everything around that is still prepared.

    The point of the ladder is that MANUAL has to be *earned*. A block that
    lands there without a script, on work a script could have done, is the
    failure this vocabulary exists to make visible.
    """

    AGENT_ATTEMPTED = "agent_attempted"
    ONE_CLICK = "one_click"
    MANUAL = "manual"


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    #: A person dismissed the card with a reason (stale, duplicate, a test).
    #: Anything still waiting on it is answered as a rejection would be.
    IGNORED = "ignored"


class StructureArchetype(StrEnum):
    """How an initiative's structure is drawn (design §9, Phase 2).

    Visual identity and geometric rules for the layout engine, never
    project-management meaning: an archetype decides where a child frame sits
    inside its parent and nothing about scheduling. Chosen by the deterministic
    classifier in `services.construction_archetype` over the initiative's
    dependency shape.

    THREE MEMBERS, and no fourth for "unchosen": the unchosen state is
    `tickets.archetype` being NULL, because a `''` sentinel in a column typed by
    a StrEnum makes every reader compare against a value absent from the enum.
    `BlockKind | None` is the same shape. The other five archetypes of design §9
    each need their own geometric rule and their own live-shape measurement.
    """

    #: Sequential work with prerequisite layering: depth reads as a vertical step.
    TOWER = "tower"
    #: Independent workstreams converging on an integration point: two banks.
    BRIDGE = "bridge"
    #: Relatively independent assemblies: today's free placement.
    VILLAGE = "village"


class EventType(str, Enum):
    TICKET_CREATED = "TicketCreated"
    TICKET_STATE_CHANGED = "TicketStateChanged"
    WORKFLOW_STARTED = "WorkflowStarted"
    STAGE_STARTED = "StageStarted"
    STAGE_COMPLETED = "StageCompleted"
    STAGE_SKIPPED = "StageSkipped"
    AGENT_RUN_STARTED = "AgentRunStarted"
    AGENT_RUN_COMPLETED = "AgentRunCompleted"
    ORCHESTRATION_RUN_STARTED = "OrchestrationRunStarted"
    ORCHESTRATION_RUN_COMPLETED = "OrchestrationRunCompleted"
    #: A finished ticket's branch was merged into its target, or could not be.
    #: The payload says which; a landing that fails is why a ticket that passed
    #: every stage is not `done` (lg-milestone-that-768).
    TICKET_LANDED = "TicketLanded"
    ARTIFACT_CREATED = "ArtifactCreated"
    APPROVAL_REQUESTED = "ApprovalRequested"
    APPROVAL_RESOLVED = "ApprovalResolved"
    GATE_EVALUATED = "GateEvaluated"
    #: A choice the orchestrator made that a person might want to question —
    #: refusing a dispatch, settling a run it did not start, overruling a
    #: workspace gate. Distinct from the outcome events above: those record
    #: what happened, this records why (lg-workflow-integrity-734).
    ORCHESTRATOR_DECISION = "OrchestratorDecision"
    #: A piece's conceptual flag cleared or re-set — the recorded "resolved"
    #: moment and its legitimate reverse (design 2.1 §2.1). One event per
    #: transition, append-only: the baseline and the validation reference
    #: recorded on a clear are what a later cycle comparison reads, so a
    #: history keeping only the latest state answers nothing.
    PIECE_CONCEPTUAL_CHANGED = "PieceConceptualChanged"
    #: An initiative's structure archetype re-chosen by an explicit action
    #: (`services.archetype_choice.set_archetype`). One event per choice, which
    #: is why a no-op is refused: the record carries who chose it and when, and
    #: re-writing the same value would overwrite that for no change.
    INITIATIVE_ARCHETYPE_CHANGED = "InitiativeArchetypeChanged"
    #: A chat turn declared that its work belongs to a ticket, so the commit it
    #: publishes carries that ticket's `Ticket:` trailer and the done ledger can
    #: settle it (`services.chat_turn_tickets`). Declared by the turn, never
    #: inferred from the diff: nothing else in a chat run's state knows.
    CHAT_TURN_TICKET_DECLARED = "ChatTurnTicketDeclared"


class WorktreeState(str, Enum):
    ACTIVE = "active"
    MERGED = "merged"
    FAILED = "failed"
    CLEANUP = "cleanup"


class RepairRoute(str, Enum):
    """Why a block is provisional — the mechanism that would make the next
    dispatch of this ticket different from the one that just blocked.

    A block with no route here is final on arrival: the lane settles it and
    moves on, exactly as it did before repair holds existed. Adding a member
    means claiming a re-dispatch would do something new, which is the whole
    justification for holding a machine's lane while nothing runs on it.
    """

    #: The run died to a reload or was left stranded — nothing about the work
    #: failed. `run_interruption.blocked_by_interruption` owns the test.
    INTERRUPTION = "interruption"
    #: A scope-denial handoff is pinned and unconsumed: the next dispatch runs
    #: the sibling implementer, not the agent that was refused.
    SCOPE_REROUTE = "scope_reroute"
    #: The stage's own run FAILED with dispatch budget still on it, so the
    #: breaker that bounds re-runs has not fired. Its own block is deliberately
    #: *not* a route — that one exists to stop exactly this retry — and neither
    #: is a stage whose agent declared a blocker and exited cleanly.
    STAGE_RETRY = "stage_retry"
    #: A `conflict` block whose branch may still get a merge turn: the attempt
    #: budget on its current tip is not spent, so the next dispatch's checkout
    #: runs one rather than refusing at once (`ticket_merge_turn`).
    MERGE_TURN = "merge_turn"


class CommittedWorkBasis(StrEnum):
    """What the uncommitted-work check was able to judge on.

    Recorded because the three answers are not interchangeable and the weakest
    one must not read like the strongest. `changed_paths_json` is empty for most
    runs — measured on this control plane: 23 of 72 succeeded `implement` runs
    record any paths at all — so a check that only ever intersected against the
    ticket's recorded paths would pass vacuously for two thirds of handoffs
    while looking exactly like a check that worked (429).
    """

    #: The ticket's own recorded paths were known and intersected with the
    #: dirty tree. Precise: unrelated dirt cannot fail the handoff.
    TICKET_PATHS = "ticket_paths"
    #: No recorded paths, but the handoff is being written from this ticket's
    #: own worktree, so everything uncommitted in it is this ticket's.
    WHOLE_WORKTREE = "whole_worktree"
    #: No recorded paths and a shared checkout. Whose the dirt is cannot be told
    #: from here, so the check says that rather than guessing either way.
    UNDETERMINED = "undetermined"


class ClassifyBasis(StrEnum):
    """What a classify stage's agent choice actually rested on.

    Recorded because the weakest answer used to be indistinguishable from the
    strongest. `blob-procedural-sdf-25` — a FastAPI ticket whose criteria say
    "backend" eight times — was routed to `implementation_frontend` on a score
    of 1: the single word "layout", from AC-02's "the route-first backend
    layout". One incidental synonym beat the route the template had declared
    `default`, the frontend agent correctly declined the work, committed
    nothing, exited `succeeded`, and the transition gate failed a stage that had
    never run. Five identical runs (`run_d186a8` … `run_cba3fc`) before a human
    read the checkpoints.
    """

    #: A route matched one of its own declared specialties or languages.
    CONTENT = "content"
    #: `next_agent` named exactly one route; the ticket's text was ambiguous.
    PIN = "pin"
    #: No route earned the choice, so the template's declared default answered.
    DEFAULT = "default"
    #: The ticket's text argues for a specialty no route in this stage owns. A
    #: template defect, not a routing outcome — nothing here can be dispatched.
    UNROUTEABLE = "unrouteable"


class RemovalOutcome(StrEnum):
    """What a branch-triage removal actually did, as a field rather than a silence.

    The three surfaces that reach a destructive act branch on this. Before it
    existed they inferred "deleted" from "the request did not throw", so a
    receipt-gated refusal — a 200 whose body said nothing — was counted as a
    deletion and reported to the operator as one (lg-external-harness-1026
    AC22). A refusal is not a transport error: the gate worked and nothing was
    lost, which is why it is a 200 carrying this value and not a 4xx.
    """

    #: The branch, or the checkout, is gone.
    DELETED = "deleted"
    #: A premise refused. Nothing was deleted and nothing moved.
    REFUSED = "refused"
    #: Every premise held, the removal failed, and the checkout is now under an
    #: unguessable name that only the reported path knows.
    PARKED = "parked"


# One producer decides a member — `services.workspace_paths
# .resolve_workspace_root_with_reason` — and every consumer that branches on
# one is exhaustive over the members, so a member added here fails
# type-checking at each site that must handle it rather than falling through a
# catch-all. The per-module `[[tool.mypy.overrides]]` block in `pyproject.toml`
# is what makes that bite; see its own comment for why.
class WorkspaceRootReason(StrEnum):
    """Which rung of the root resolution a workspace landed on.

    The two fallbacks are separate members because they are separate operator
    states with separate recoveries, and a single "the root is unusable" told
    an operator both of them nothing.
    """

    #: `repo_path` records a path and the resolved root is a directory. This is
    #: also loregarden's own recorded "." — a relative path that resolves
    #: against the primary checkout is still a path (sibling
    #: lg-carry-product-823 decides whether that rung deserves its own member).
    ORDINARY = "ordinary"
    #: `repo_path` is empty or whitespace, so resolving it reaches loregarden's
    #: own checkout: the workspace reads as ready on somebody else's repository.
    EMPTY_REPO_PATH = "empty_repo_path"
    #: A path is recorded and the resolved root is not a directory — missing, or
    #: a regular file. Nothing live hits this rung today (measured read-only on
    #: the control-plane database 2026-12-06: 0 of 8 active workspaces).
    ROOT_NOT_A_DIRECTORY = "root_not_a_directory"
