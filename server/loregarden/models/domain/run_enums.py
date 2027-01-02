"""Run, orchestration and queue vocabularies: which CLI ran a turn, how a run
and its orchestration stand, how a dispatch was asked for, and the queue."""

from enum import Enum, StrEnum


class CliAdapter(str, Enum):
    """Which CLI (or in-process runner) executes an agent turn.

    ``DEFAULT`` is not an executor — it is the "inherit the next tier down"
    sentinel that workspace and ticket pins store, and ``resolve_effective_adapter``
    never returns it.
    """

    DEFAULT = "default"
    LOCAL = "local"
    CLAUDE = "claude"
    CURSOR = "cursor"
    CODEX = "codex"
    LMSTUDIO = "lmstudio"
    OPENCODE = "opencode"


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_PERMISSION = "awaiting_permission"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class ReworkStopReason(StrEnum):
    """Why a rework loop stopped, when it did.

    A bool said only "stop", so the human got the count's explanation whatever
    the actual reason. The two are different situations and want different
    next actions: a loop that ran out of budget may still have been converging,
    while one that repeated itself was never going to.
    """

    #: Keep going — the loop has budget left and is still changing.
    NONE = "none"
    #: `MAX_REWORK_REROUTES` reroutes to this stage already happened.
    BUDGET = "budget"
    #: `MAX_TICKET_REROUTES` reroutes already happened across the ticket's stages.
    TICKET_BUDGET = "ticket_budget"
    #: The same finding, against the same tree, twice running.
    STUCK = "stuck"


class DispatchSurface(StrEnum):
    """Where a stage dispatch was asked for.

    Recorded on the audit row a forced dispatch writes (`stage_retry_budget`),
    so a human click past an exhausted retry budget and an agent's own
    `loregarden_start_stage` are not byte-identical after the fact.
    """

    #: A REST caller — the Dashboard's "Run stage" button, or an operator's curl.
    HTTP = "http"
    #: MCP `loregarden_start_stage`.
    MCP = "mcp"
    #: A queue lane promoting a parked stage entry.
    QUEUE = "queue"
    #: `POST /stage-fanout` — one deliberate decision, N attempts.
    FANOUT = "fanout"


class StageFanoutGroupStatus(str, Enum):
    OPEN = "open"
    SETTLING = "settling"
    SETTLED = "settled"
    CANCELLED = "cancelled"
    FAILED = "failed"


class StageFanoutOutcome(str, Enum):
    PENDING = "pending"
    PROMOTED = "promoted"
    DECLINED = "declined"
    CANCELLED = "cancelled"
    FAILED = "failed"


class StageFanoutAttemptStatus(str, Enum):
    PLANNED = "planned"
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_PERMISSION = "awaiting_permission"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    DECLINED = "declined"
    PROMOTED = "promoted"


class RunUsageStatus(str, Enum):
    """Why a run's token figures are, or are not, on the row.

    NULL token columns already say "not measured", which is what stops an
    unknown run being summed in as a free one. What they could not say is *why*,
    and two different facts shared that value: an adapter with no usage surface
    at all, and an adapter that should have reported and did not. The first is a
    known limitation, the second is a defect, and only one of them is worth
    chasing (lg-workflow-integrity-496).

    UNKNOWN is the empty string, so every row written before this column existed
    reads back as "nobody recorded a reason" rather than as a measurement.
    NOT_RUN and INTERRUPTED close the same gap for settles that never had a
    figure to parse: the CLI was never spawned, or it was live and the run was
    reaped before a recorder ran (lg-cycles-one-2849). NO_TURN is the third of
    that family and not a synonym for NOT_RUN: NOT_RUN is a settle that was
    going to spend a turn and did not, which is a thing to look at, while
    NO_TURN is a lane whose own work never needed one (lg-milestone-that-1428).
    The `complete_run` backstop only rewrites UNKNOWN, so a lane that stamped
    NO_TURN keeps it.
    """

    UNKNOWN = ""
    #: Figures were read from the adapter's output and are on the row.
    MEASURED = "measured"
    #: The run finished and its output carried no usage the parser could read.
    UNAVAILABLE = "unavailable"
    #: This adapter has no usage surface, so nothing was expected.
    UNSUPPORTED = "unsupported"
    #: No CLI turn was ever run on this row, so there was nothing to price.
    #: A lane can settle a run without spending a turn — the integration merge
    #: lane commits a conflict-free `git merge` itself, and a stubbed profile
    #: answers from the environment — and both leave a row whose figures are not
    #: missing but inapplicable. Without this value they read as UNKNOWN, which
    #: is "nobody recorded a reason", and a detector built to catch an un-wired
    #: usage recorder cannot tell the two apart (lg-milestone-that-1428).
    NO_TURN = "no_turn"
    #: The run settled without a CLI turn ever being spawned.
    NOT_RUN = "not_run"
    #: A CLI turn was live and the run was reaped before usage was recorded.
    INTERRUPTED = "interrupted"


class StageVerdictChannel(str, Enum):
    """How a stage run's verdict reached the control plane.

    Two channels carry the same fact. `loregarden_complete_stage` is a typed tool
    call; the `<<<LOREGARDEN_STAGE_REPORT>>>` sentinel is text parsed back out of
    stdout. Which one an agent used was not recorded anywhere, so "adherence" was
    answerable only by grepping stdout — and doing that badly is how this
    milestone's own ticket came to cite 7.1% when the real figure was 56.5%
    (lg-workflow-integrity-95).

    UNKNOWN is the empty string, so rows written before this column read as
    "nobody recorded it" rather than as a run that reported nothing.
    """

    UNKNOWN = ""
    TOOL = "tool"
    SENTINEL = "sentinel"


class OrchestrationDriver(str, Enum):
    BUILTIN_AUTOPILOT = "builtin_autopilot"
    EXTERNAL_MCP = "external_mcp"
    MANUAL_STAGE = "manual_stage"


class ExternalHarness(str, Enum):
    """A coding harness outside this control plane that drove a run.

    Stamped on the orchestration run and on every agent run it opens, so a
    ticket executed by a pasted prompt in someone's own Claude Code or Codex
    session is comparable against the same ticket run by loregarden's agents
    rather than indistinguishable from one.
    """

    CLAUDE_CODE = "claude_code"
    CODEX = "codex"
    CURSOR = "cursor"
    OTHER = "other"


class OrchestrationRunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


class QueuePosition(str, Enum):
    QUEUED = "queued"
    SCHEDULED = "scheduled"
    PROMOTED = "promoted"
    STARTED = "started"
    ACTIVE = "active"
    PAUSED = "paused"
    CANCELLED = "cancelled"
    FAILED = "failed"
    SKIPPED = "skipped"
    #: The entry's work blocked, but the block may still resolve itself, so the
    #: lane is held rather than handed on. Not a waiting status and not a
    #: finished one: the entry still owns its slot. See `services.queue_repair`.
    REPAIRING = "repairing"


#: Entry statuses that mean an agent is running for this entry RIGHT NOW.
#:
#: `STARTED` is deliberately absent, and it is the whole reason this lives here.
#: In `QueuePosition`, `ACTIVE` is the running state and `STARTED` is the
#: terminal "lane released" state — written by `on_orchestration_complete`, by
#: the blocked release, and by `_settle_finished_entries` as the settled value.
#: Its name reads like the opposite of what it means, and a reader that counts
#: it as running reports every lane the queue has ever released as live
#: (lg-workflow-integrity-699: a snapshot claimed 128 active against zero
#: running agents).
#:
#: Defined beside the enum rather than in a service so every reader shares one
#: answer. `services.queue_history.LIVE_STATUSES` answers a different question —
#: "still on the board", which includes entries merely waiting — and the two
#: must not be confused for each other either.
RUNNING_QUEUE_STATUSES: tuple["QueuePosition", ...] = (
    QueuePosition.PROMOTED,
    QueuePosition.ACTIVE,
)


class QueueEntryKind(str, Enum):
    """What a queued entry asks for when its lane reaches it.

    "Run this one stage" and "run everything left" are different requests, and
    promoting one to the other silently would be a surprise measured in
    agent-hours — so the entry says which. A closed set the control plane owns,
    hence an enum rather than the bare strings it replaced
    (lg-workflow-integrity-568).
    """

    ORCHESTRATION = "orchestration"
    STAGE = "stage"
