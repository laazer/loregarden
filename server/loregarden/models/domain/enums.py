"""Enums and shared helpers for the domain models."""

from datetime import datetime, timezone
from enum import Enum, StrEnum

# Re-exported so `models.domain.enums` stays the one address for a domain
# vocabulary; they live next door only because this module hit its size cap.
from loregarden.models.domain.memory_enums import (
    MemoryBriefingAssembly as MemoryBriefingAssembly,
)
from loregarden.models.domain.memory_enums import (
    MemoryBriefingOutcome as MemoryBriefingOutcome,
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
    computed from the run tables by ``services.ticket_activity``.
    """

    RUNNING = "running"
    AWAITING = "awaiting"
    QUEUED = "queued"
    IDLE = "idle"


class ChatAttachmentKind(StrEnum):
    """How a file attached to a chat turn reaches the agent.

    ``TEXT`` is inlined into the prompt, so every adapter can read it. ``IMAGE``
    is handed over by path and needs an adapter that can open files outside the
    workspace — today that is only claude, via ``--add-dir``.
    """

    TEXT = "text"
    IMAGE = "image"


class EditorChangeStatus(StrEnum):
    """How a file differs from the merge-base, as the Editor's changed-files list shows it."""

    ADDED = "added"
    MODIFIED = "modified"
    DELETED = "deleted"
    UNTRACKED = "untracked"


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


class ControlPlaneTransport(str, Enum):
    """How a run actually reaches Loregarden — the channel its prompt must describe.

    Not a preference and not a pin: it is resolved from the wiring the control
    plane performed for that run. ``MCP`` means this process attached its MCP
    server to the agent's session, so native tools exist. ``CLI`` means it did
    not, and the agent's way in is ``scripts/loregarden-cli.sh mcp call``, which
    runs the same tools in-process against the database.

    A prompt rendered for the wrong one is not merely verbose — it instructs the
    agent in a protocol it does not have.
    """

    MCP = "mcp"
    CLI = "cli"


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


class RunStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    AWAITING_PERMISSION = "awaiting_permission"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


class DoctorStatus(str, Enum):
    """A doctor check's outcome. WARN exists because several of these matter only
    in a running dev loop, and failing a dispatch over one would be worse than
    the condition it reports."""

    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"


class DoctorCheck(str, Enum):
    """The environment traps this control plane hits repeatedly.

    Each one has cost a real run and each is currently prevented by an agent
    remembering it, which is the thing worth replacing. See `services.doctor`.
    """

    #: `core.bare` true in a working checkout — every work-tree git operation
    #: then fails with a misleading exit-128 checkout error.
    GIT_CORE_BARE = "git_core_bare"
    #: GIT_DIR / GIT_WORK_TREE in the ambient environment, where they beat `cwd`
    #: and point work at the wrong repository.
    GIT_ENV_LEAK = "git_env_leak"
    #: The database resolved relative to a worktree, which answers every ticket
    #: query with a silent zero instead of an error.
    DB_RESOLUTION = "db_resolution"
    #: A migration applied under an id the build no longer registers. Branches
    #: claim the next free number when they are WRITTEN and main moves before
    #: they MERGE, so renumbering on rebase is routine here — five collisions in
    #: one day, 2026-09-10. The renumbered migration then runs a SECOND time
    #: under its new id, which is survivable only while every migration happens
    #: to be idempotent, and nothing enforces that (lg-workflow-integrity-712).
    MIGRATION_LEDGER = "migration_ledger"
    #: Two `db/versions/` migrations that follow the same id. Two branches
    #: merged against one tip with no textual conflict, so the build orders them
    #: by id — which need not be the order the live database applied them in.
    MIGRATION_CHAIN = "migration_chain"

    #: Backend `.py` edits newer than the reload sentinel, so a running dev
    #: server is still serving the code the fix replaced.
    BACKEND_RELOAD_SENTINEL = "backend_reload_sentinel"
    #: No usable credential for the configured agent CLI, which reports "not
    #: logged in" in a way that reads as a code bug.
    CLI_CREDENTIALS = "cli_credentials"
    #: Where the branch stands against its remote.
    GIT_PORTABILITY = "git_portability"
    #: A repository with no commit at all, which several git helpers assume away.
    REPO_HAS_COMMIT = "repo_has_commit"
    #: The stage-report contract reaches the agent's prompt empty, so every
    #: stage in the workspace fails on a report it was never told how to write.
    STAGE_REPORT_CONTRACT = "stage_report_contract"
    #: A toolchain the execution tree declares it needs but has not installed —
    #: a `package.json` with no `node_modules`, and the like.
    TOOLCHAIN_INSTALLED = "toolchain_installed"
    #: The git directory the run must write to is not writable, so the agent
    #: produces work it can never stage.
    GIT_WRITABLE = "git_writable"
    #: A configured transition-gate command that does not resolve from the
    #: directory the agent will run it in.
    GATE_COMMANDS_RESOLVE = "gate_commands_resolve"
    #: A Studio draft that no longer matches the template it publishes to, so
    #: pressing publish would roll the live workflow back. Nobody opens Studio
    #: between a template-editing migration and the next publish, so this is the
    #: only thing that reports it.
    STUDIO_DRAFT_DRIFT = "studio_draft_drift"
    #: The docker capacity ledger cannot see the machine it is booking, or holds
    #: leases it is unable to reap because the probe itself failed. Both make the
    #: ceiling a claim rather than a measurement.
    DOCKER_CAPACITY = "docker_capacity"
    #: Containers running that no lease and no configured baseline explains. The
    #: ledger is advisory, so nothing else can tell a ledger everybody uses from
    #: one everybody ignores — both report capacity free and reap nothing.
    DOCKER_UNACCOUNTED = "docker_unaccounted"
    #: tmux absent, so detached agent runs fall back to the file transport.
    #: Survival is unaffected — that is the wrapper's job — but there is then no
    #: session for an operator to attach to, and reported here so the fallback
    #: is visible BEFORE a run rather than inferred from a column after one.
    AGENT_DETACH_TRANSPORT = "agent_detach_transport"
    #: Which `gh` account loregarden's PR, merge and issue calls act as. With
    #: several signed in and none configured, it is whichever is active — one
    #: here was read-only on every workspace repo while `git push` still worked.
    GH_ACCOUNT = "gh_account"
    #: A done ticket whose landing added files the base's history has never
    #: had: the landing was dropped before it was published, and the ticket
    #: still reads delivered (lg-milestone-that-1316's six files).
    LANDED_FILES_REACH_BASE = "landed_files_reach_base"
    #: The dev server's last reload was refused (the new build does not import,
    #: so the old one still serves) or failed (nothing may be serving).
    DEV_SERVER_RELOAD = "dev_server_reload"
    #: The dev server is not following main: its checkout is on another branch,
    #: has diverged, or refused the fast-forward (`services.follow_main`).
    SERVER_FOLLOWS_MAIN = "server_follows_main"
    #: The server's Python is translated (Rosetta): twice the cpu for the same work.
    NATIVE_PYTHON = "native_python"
    #: The git the server and hooks spawn runs translated (Rosetta), or the hooks'
    #: bash does, so the git a hook script runs itself starts translated.
    NATIVE_GIT = "native_git"
    #: A module kept for a ticket (`kept-for:`) whose ticket is over or unknown.
    KEPT_CODE_TICKETS = "kept_code_tickets"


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


class ArtifactKind(StrEnum):
    """The `artifacts.kind` values the platform itself writes.

    Closed, and only for platform writes. `loregarden_attach_artifact` lets an
    agent name what it is attaching, and ~27 kinds in the live database are that
    feature being used — `source_analysis`, `test_strategy`, `spike`. Closing the
    column would delete a real capability to tidy it, so the column stays `str`
    and this enum covers one tier of it.

    That split is the point. Before it, a reader could not tell a kind the
    platform guarantees from a coinage one agent used once, because both were
    bare strings in the same column. Now the platform tier is named and the rest
    is visibly an open channel rather than platform inconsistency.

    Enforcement is the py-organization gate, which fails a string literal
    standing in for a closed vocabulary. No column type change, so every existing
    reader matches exactly the rows it matched before.

    The three subsystem enums below (StageBudget, Rework, Monitor) stay separate:
    each owns a counter or ledger whose rows must never be confused with these,
    which is why they were created. See lg-workflow-integrity-613.
    """

    #: Run context handed to a stage, and the largest kind in the database.
    CONTEXT = "context"
    #: Captured stdout/stderr from a run.
    LOG = "log"
    #: A diff produced by a stage.
    DIFF = "diff"
    #: A failure worth keeping after the run that produced it is gone.
    ERROR = "error"
    #: Test output.
    TEST = "test"
    #: Proof a stage produced for the commit it ran against; see `evidence_kind`.
    EVIDENCE = "evidence"
    #: The plan a planning stage settled on.
    PLAN = "plan"
    #: A handoff between stages, validated against its item keys.
    HANDOFF = "handoff"
    #: A handoff no gate checked. A notice, not a failure: it was filed as
    #: `error` until 2026-10, where it read as a block on tickets that were fine.
    HANDOFF_NOT_VALIDATED = "handoff_not_validated"
    #: A pull request this run opened.
    PR = "pr"
    #: A gate evaluation recorded against a workflow transition.
    WORKFLOW_GATE = "workflow_gate"
    #: A record that a ticket's blocking issues were cleared.
    BLOCKING_CLEAR = "blocking_clear"
    #: An MCP call completing out of band.
    MCP_COMPLETE = "mcp_complete"
    #: A ticket's answers for the PR "User-facing surfaces" section: the question,
    #: action and real data, or why nobody can see the change (`services.ux_answers`).
    UX_ANSWERS = "ux_answers"
    #: One `visual_qa` lane's structured verdict: what it compared at what size,
    #: an explicit empty at each severity, its accepted differences and baseline,
    #: and its captures by id (`services.visual_qa_result`). Sits beside the
    #: stage's `real_surface` evidence rather than replacing it.
    VISUAL_QA_RESULT = "visual_qa_result"
    #: A bug ticket's answers for the PR "Fix coverage" section: how rows already
    #: in the bad state are repaired, which invariant catches re-entry, which test
    #: proves prevention, and the learning (`services.fix_coverage`).
    FIX_COVERAGE = "fix_coverage"
    #: One claim we believe without proof: the artifact it is owed, the fallback
    #: named and not built, and the reason it joined the class
    #: (`services.asserted_not_proven`). The column stays `str`, so this member
    #: needs no migration.
    ASSERTED_NOT_PROVEN = "asserted_not_proven"
    #: One landing's verification receipt: whether a suite ran against the tree
    #: this ticket landed, and what it said (`services.land_verification`). A
    #: kind of its own rather than a title convention, because the Outputs tab's
    #: Kind filter is built from the live rows' kinds — so the answer to "was
    #: this landing verified?" is selectable without a new control
    #: (lg-milestone-that-1419).
    LAND_VERIFICATION = "land_verification"


class StageBudgetArtifactKind(StrEnum):
    """The `artifacts.kind` values the stage retry breaker owns.

    Dedicated kinds so none of them ever collides with a diff/log/test/evidence
    artifact, and separate from each other so the audit rows never inflate or
    deflate the counter itself. See `services.stage_retry_budget`.
    """

    #: The counter. One row per dispatch pass.
    DISPATCH = "stage_dispatch"
    #: One row per dispatch forced past an exhausted budget, with attribution.
    DISPATCH_OVERRIDE = "stage_dispatch_override"
    #: One row per free dispatch the scope-denial reroute exemption granted.
    DISPATCH_REROUTE = "stage_dispatch_reroute"
    #: The structural mark that this breaker is why the ticket is blocked.
    RETRY_BLOCK = "stage_retry_block"
    #: One row per bounded automatic re-dispatch of a stage whose run died of
    #: infrastructure rather than of the work. Its own kind, not DISPATCH,
    #: because a transient retry is not an attempt at the work and must not
    #: spend the runaway backstop. See `services.stage_transient_retry`.
    TRANSIENT_RETRY = "stage_transient_retry"
    #: The ticket is parked until the provider is reachable again, and the
    #: reconcile pass resumes it then. See `services.network_wait`.
    NETWORK_WAIT = "stage_network_wait"
    #: The ticket is parked until a provider's usage limit resets, and the
    #: reconcile pass resumes it then. See `services.usage_limit_wait`.
    USAGE_LIMIT_WAIT = "stage_usage_limit_wait"


class GateFaultAttribution(StrEnum):
    """Whose problem a failing transition gate describes.

    The orchestrator's only vocabulary for a stage that did not advance was
    "the agent needs rework", which sent eight of nine faults on the blobert
    milestone 14 run to the participant least able to fix them. The clearest
    case: a worktree-scoped gate failed on a file belonging to a different
    ticket that had never been committed, and the implementer was rerouted
    three times to explain it could not act.

    UNKNOWN is not a failure of the classifier, it is the honest answer most of
    the time — 91% of succeeded runs record no changed paths, so the ticket's
    own side of the comparison is frequently empty. It routes exactly as today,
    which keeps a failure to classify costing nothing beyond the status quo.
    """

    #: The gate named at least one path this ticket's runs touched.
    TICKET = "ticket"
    #: The gate named paths, none of them this ticket's. Somebody else's code.
    FOREIGN = "foreign"
    #: Not enough information to say — no recorded paths for the ticket, or no
    #: paths extractable from the gate output.
    UNKNOWN = "unknown"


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
    #: The same finding, against the same tree, twice running.
    STUCK = "stuck"


class MonitorArtifactKind(StrEnum):
    """The `artifacts.kind` value the workflow monitor owns.

    Its own kind, upserted per (ticket, condition, stage), for the reason
    `ReworkArtifactKind` exists: `context` is already the largest kind at 1765
    rows because `record_gate_evaluation` never upserts, and a per-sweep finding
    stream appended there would be unqueryable within a week.
    """

    #: One row per (ticket, condition, stage), with an occurrence count.
    FINDING = "monitor_finding"


class MonitorCondition(StrEnum):
    """Closed set of shapes the workflow monitor knows how to notice."""

    #: (orchestration_run, stage) attempted far more than the 90-day baseline.
    STAGE_THRASH = "stage_thrash"
    #: Repeat attempts with no orchestration run behind them (no retry budget).
    UNBUDGETED_REPEAT = "unbudgeted_repeat"
    #: Stage failing far more often than the workspace; template/agent fix only.
    FAILURE_CLUSTER = "failure_cluster"
    #: A run still RUNNING long past what that stage has ever taken.
    STALLED_RUN = "stalled_run"
    #: A Studio draft that no longer matches the template it publishes to.
    DRAFT_DRIFT = "draft_drift"
    #: `skip_when` naming a condition no resolver knows — stage never pruned.
    SKIP_CONDITION_ROT = "skip_condition_rot"
    #: Cursor on a missing stage or disagreeing with stages_json. Auto-fixable.
    STALE_CURSOR = "stale_cursor"
    #: Every alternative-group member pruned → DONE with no work. Auto-fixable.
    EMPTIED_GROUP = "emptied_group"
    #: Stage blocked while its agent run succeeded — report-only, not autofixable.
    UNSETTLED_STAGE = "unsettled_stage"
    #: Timeout floor below measured p95 (or thin sample). Report-only.
    TIMEOUT_FLOOR_STALE = "timeout_floor_stale"
    #: Workspace failed-stage window is mostly harness interruptions. Report-only.
    HARNESS_FAILURE_CLUSTER = "harness_failure_cluster"
    #: A DEFECT invariant found violated by a row that entered the state after
    #: its guard landed (`services.invariants`). Report-only; escalates at one.
    INVARIANT_REENTERED = "invariant_reentered"
    #: A report-only invariant's violation from before its guard landed: nothing
    #: repairs it, so a person must (`Invariant.unrepaired_action`). Escalates at one.
    INVARIANT_UNREPAIRED = "invariant_unrepaired"


#: Auto-fix may only repair these (idempotent, zero agent runs). Lives here so
#: orchestration_profile can validate without importing workflow_monitor.
AUTO_FIXABLE_CONDITIONS = frozenset({MonitorCondition.STALE_CURSOR, MonitorCondition.EMPTIED_GROUP})


class MonitorMode(StrEnum):
    """How much the monitor is allowed to do about what it finds.

    `REPORT` is the default everywhere and the only safe default: repairing
    workflow state unattended is a decision, and the report costs nothing.
    """

    REPORT = "report"
    AUTOFIX = "autofix"


class ReworkArtifactKind(StrEnum):
    """The `artifacts.kind` values the rework-feedback ledger owns.

    Its own kind rather than `context`, which it shared until migration 0103.
    Sharing made the ledger unqueryable: the count of reroutes for a target
    stage *is* the loop metric `MAX_REWORK_REROUTES` caps, and asking for it
    returned either zero (`kind='rework_feedback'`) or sixteen hundred rows of
    unrelated run context. See `services.rework_feedback`.
    """

    #: One row per reroute, carrying that round's full fix direction.
    FEEDBACK = "rework_feedback"

    #: A deliberate decision to give a target stage its reroute budget back,
    #: written when a person resolves the pause the cap raised. A marker rather
    #: than a deletion: the FEEDBACK rows are what the re-run agent reads, so
    #: clearing the budget by removing them would throw away the findings the
    #: rework is supposed to act on. `rework_reroute_count` counts forward from
    #: the newest marker; `render_rework_feedback` still renders every round.
    BUDGET_RESET = "rework_budget_reset"


class UnresolvedArtifactKind(StrEnum):
    """The `artifacts.kind` values the unresolved-item ledger owns.

    Its own kind rather than an `ArtifactKind` member or a `tickets.unresolved_json`
    column: OPEN is the current named set, CLEAR and WAIVER are the only legal
    shrinks, and the existing artifacts table already stores them. See
    `services.unresolved_ledger`.
    """

    #: Current set after each write-path merge. Persist never shrinks this.
    OPEN = "unresolved_open"
    #: One row per waived name: name, reason, actor, run_id; `created_at` is when.
    WAIVER = "unresolved_waiver"
    #: One row per producer-clear: name, actor, run_id.
    CLEAR = "unresolved_clear"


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
    reaped before a recorder ran (lg-cycles-one-2849).
    """

    UNKNOWN = ""
    #: Figures were read from the adapter's output and are on the row.
    MEASURED = "measured"
    #: The run finished and its output carried no usage the parser could read.
    UNAVAILABLE = "unavailable"
    #: This adapter has no usage surface, so nothing was expected.
    UNSUPPORTED = "unsupported"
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
    #: `services.stage_parking`. Not a sign-off on work: approving one re-runs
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


class ApprovalStatus(str, Enum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    #: A person dismissed the card with a reason (stale, duplicate, a test).
    #: Anything still waiting on it is answered as a rejection would be.
    IGNORED = "ignored"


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


class QueueOperationType(str, Enum):
    """Types of queue operations that can be reviewed."""

    BULK_CANCEL = "bulk_cancel"
    BULK_PAUSE = "bulk_pause"
    BULK_REORDER = "bulk_reorder"
    RETRY = "retry"
    RETRY_ALL = "retry_all"
    SKIP_FAILED = "skip_failed"
    RESTORE = "restore"


class TicketStudioSessionStatus(str, Enum):
    DRAFT = "draft"
    COMMITTED = "committed"


class GateOutcome(str, Enum):
    """How a transition-gate evaluation ended.

    ``UNAVAILABLE`` is the one that earns its keep. A gate that timed out or
    whose command is not on PATH used to be reported as ``FAILED``, which is
    what the orchestrator hands to the stage's own agent to fix — so a hung
    `npx` in a worktree with no node_modules cost 300s, then an autofix pass,
    then a whole agent re-run of a stage that had already passed, and round
    again. No agent can install a toolchain it cannot see. "Could not run" is a
    fact about the machine and goes straight to a human.
    """

    PASSED = "passed"
    SKIPPED = "skipped"
    DISABLED = "disabled"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"
    #: Ran past its timeout. Like UNAVAILABLE it reached no verdict and goes to
    #: a person, not an agent; unlike it, the tool exists and may only be slow
    #: on a loaded host, so the runner retries it once and names the load.
    TIMEOUT = "timeout"

    @property
    def reached_no_verdict(self) -> bool:
        """The gate could not say pass or fail: it never ran, or never finished."""
        return self in (GateOutcome.UNAVAILABLE, GateOutcome.TIMEOUT)


class TransitionScriptVerdict(str, Enum):
    """What a workspace's transition-gate script said about one stage edge.

    `UNMODELED` is the one that matters: the script rejected the edge's *name*
    ("invalid choice", "unknown transition"), so none of its gates ran for that
    edge and the evaluation passes anyway. A stage renamed or added in the
    workflow builder turns every edge the script keys by name into this, which
    is how blob-sprite-studio-185's lint gate stopped running with nothing
    saying so (lg-milestone-that-2831). It is recorded on the gate evaluation
    rather than only logged, so the edge stays findable and the builder can warn.
    """

    #: The workspace has no transition script.
    NOT_CONFIGURED = "not_configured"
    #: The script accepted the edge and ran its gates (passed or failed).
    MODELED = "modeled"
    #: The script rejected the edge's name; none of its gates ran.
    UNMODELED = "unmodeled"


class GateFixTier(str, Enum):
    """What, if anything, had already tried to fix a gate before it was evaluated.

    Without this, a passing gate cannot say why it passed. The recovery path has
    two tiers — mechanical fixers, then a bounded agent retry — and an evaluation
    recorded no differently from a first-time pass makes both unmeasurable: you
    cannot tell whether `autofix_commands` earns its keep, and "failed once and
    got fixed" reads the same as "passed on the first try"
    (lg-workflow-integrity-683).

    ``NONE`` is the honest default for an evaluation that ran before any fixer,
    which is most of them. It does not mean "nothing could have fixed it".
    """

    #: The first evaluation of this transition — nothing has tried yet.
    NONE = "none"
    #: Re-evaluated after `profile.gates.autofix_commands` ran. No agent involved.
    MECHANICAL = "mechanical"
    #: Re-evaluated after the stage's own agent was handed the failure.
    AGENT = "agent"


class CIStatus(str, Enum):
    PENDING = "pending"
    PASSING = "passing"
    FAILING = "failing"
    PARTIAL = "partial"
    SKIPPED = "skipped"


class AutoFixStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    #: Not dispatched, and why is in `result_summary`. Not charged to the budget.
    REFUSED = "refused"


class WorktreeState(str, Enum):
    ACTIVE = "active"
    MERGED = "merged"
    FAILED = "failed"
    CLEANUP = "cleanup"


class BtwStatus(str, Enum):
    """Lifecycle of an aside asked while a run is working.

    Escalation is deliberately not a state here: a question can be put to the
    working agent before or after the observer answers it, so it is an
    independent fact (``escalated_at``) rather than a point on this line.
    """

    PENDING = "pending"
    ANSWERED = "answered"
    FAILED = "failed"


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


class ViewKind(str, Enum):
    """Which arrangement a view's layout carries.

    The tag is what selects the layout body — a flex grid has a recursive split
    tree, a canvas a flat positioned list — so it is a closed vocabulary, not a
    label.
    """

    FLEX_GRID = "flex_grid"
    CANVAS = "canvas"


class ContainerKind(str, Enum):
    """What a container hosts. The panel's *primitive* is a further vocabulary,
    owned by the frontend registry, and is not this enum."""

    TERMINAL = "terminal"
    PANEL = "panel"
    WEB_EMBED = "web_embed"


class SplitOrientation(str, Enum):
    HORIZONTAL = "horizontal"
    VERTICAL = "vertical"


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


class SidebarEntryKind(str, Enum):
    """The two things that share the sidebar's one ordered list."""

    VIEW = "view"
    PAGE = "page"


class ReferencePageKind(str, Enum):
    """What a cached reference document is, from the fetcher's point of view.

    Raw DevDocs JSON rows ride the same cache as rendered pages; the kind is
    how a later reader tells them apart without sniffing the body.
    """

    PAGE = "page"
    INDEX = "index"
    CATALOG = "catalog"


class ReferenceCacheOutcome(StrEnum):
    """Where a reference payload's body came from.

    Present on *every* payload the fetch-through cache returns, failures
    included: without it a served-stale copy — a body and an error together —
    cannot be told apart from a success, and ``STALE_ERROR`` is the single
    deliberate case where both are non-empty.
    """

    #: Fetched over the network this call, or fetched and failed with nothing
    #: cached to fall back on. ``error`` discriminates the two.
    MISS = "miss"
    #: Served from a row still inside the TTL; no request was made.
    HIT = "hit"
    #: A conditional GET answered 304; the stored body stands, its age is reset.
    REVALIDATED = "revalidated"
    #: The refresh failed and a stale row was served instead of nothing.
    STALE_ERROR = "stale_error"


class ReferenceFetchError(StrEnum):
    """Why a reference fetch produced no fresh body.

    A payload's ``error`` contains exactly one of these values plus whatever
    detail the reason carries, so a caller can classify a failure without
    parsing prose — and so a string naming every kind at once classifies
    nothing and fails its assertion.
    """

    #: The URL, or a redirect hop, failed the SSRF guard.
    BLOCKED = "blocked"
    UNSUPPORTED_CONTENT_TYPE = "unsupported_content_type"
    TOO_LARGE = "too_large"
    #: The body arrived but extraction produced nothing; never cached, because
    #: caching an empty page would serve emptiness for a whole TTL.
    EXTRACTION_FAILED = "extraction_failed"
    TOO_MANY_REDIRECTS = "too_many_redirects"
    #: Transport failure, timeout, or an HTTP error status.
    FETCH_ERROR = "fetch_error"
    #: An exception no path in the cache anticipated — a bug here, or an
    #: environment failure (the database refusing a commit) rather than the
    #: remote misbehaving. Kept distinct from ``FETCH_ERROR`` deliberately:
    #: flattening the two tells a caller to retry the URL when the thing that
    #: broke was us.
    INTERNAL_ERROR = "internal_error"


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


class HandoffGateSkip(StrEnum):
    """Why a handoff was not judged by the workspace's gate.

    The distinction is whether the absence is *structural* or *operational*.
    A workspace with no gate module has no catalog to violate, so a handoff
    there is legitimately unvalidated and stands. A gate that timed out,
    crashed, or printed something unreadable is a gate that was supposed to
    judge this handoff and did not — and storing it anyway makes "nobody
    checked" indistinguishable from "checked and fine", which is the shape
    every vacuous pass in this repo has.

    Collapsing the four into one permissive result is what 134 filed.
    """

    #: No gate module in this workspace. Structural: stays permissive.
    ABSENT = "absent"
    #: The gate ran past its timeout. Operational: fails closed.
    TIMED_OUT = "timed_out"
    #: The gate exited 0 but printed something that is not its result.
    UNPARSEABLE = "unparseable"
    #: The gate exited non-zero, or printed nothing at all.
    ERRORED = "errored"


class DevDocsError(StrEnum):
    """Why a DevDocs search produced no results.

    Separate from ``ReferenceFetchError`` because these are the search's own
    failures, not the cache's: a docset that does not resolve is not a fetch
    problem, and flattening the two would tell a caller to retry a URL when the
    thing that failed was their argument. A transport failure underneath is
    still reported here, as ``*_UNAVAILABLE``, with the cache's own reason
    carried in the message.
    """

    #: No docset given, and the query alone cannot pick one.
    DOCSET_REQUIRED = "docset_required"
    #: A docset was named and matched nothing.
    DOCSET_UNRESOLVED = "docset_unresolved"
    #: A name matched several docsets; the caller has to choose.
    DOCSET_AMBIGUOUS = "docset_ambiguous"
    #: The catalog or index could not be fetched — the cache said why.
    CATALOG_UNAVAILABLE = "catalog_unavailable"
    INDEX_UNAVAILABLE = "index_unavailable"
    #: The body arrived and was not the shape DevDocs documents. Never cached,
    #: for the same reason an empty page is not: a bad body kept for a TTL is a
    #: broken docset for a TTL.
    CATALOG_INVALID = "catalog_invalid"
    INDEX_INVALID = "index_invalid"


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


class CliTool(StrEnum):
    """A CLI agent's built-in tools, spelled exactly as the CLI reports them.

    Parallel to ``loregarden.mcp.tool_ids``, which owns the Loregarden MCP tool
    names. These are the ones named in a Claude ``--allowedTools`` list and in a
    permission prompt's ``tool_name``. Policy groupings over this vocabulary
    live in ``loregarden.agents.cli_tool_ids``; the names themselves live here
    because API schemas reference them and models must not import agents.
    """

    READ = "Read"
    WRITE = "Write"
    EDIT = "Edit"
    BASH = "Bash"
    GLOB = "Glob"
    GREP = "Grep"
    WEB_FETCH = "WebFetch"
    WEB_SEARCH = "WebSearch"
    TASK = "Task"
    TODO_WRITE = "TodoWrite"
    ASK_USER_QUESTION = "AskUserQuestion"
    NOTEBOOK_EDIT = "NotebookEdit"


class ToolPosture(StrEnum):
    """How an agent's tool access is decided.

    ``INHERIT`` is the default and means "whatever the runtime offers" — the
    behaviour every agent had before grants existed, so an un-configured agent
    is unaffected. ``ALLOWLIST`` narrows to a derived set; ``UNRESTRICTED`` is
    an explicit opt-out that reads differently from a default in the UI.
    """

    INHERIT = "inherit"
    ALLOWLIST = "allowlist"
    UNRESTRICTED = "unrestricted"


class ToolGrantWarningCode(StrEnum):
    """Why an agent's configured tool grants may not do what they look like.

    A grant that quietly has no effect is the failure this vocabulary exists to
    prevent: every code here names a case where the Studio control would
    otherwise accept a setting and change nothing.
    """

    AUTO_APPROVED_EXCLUDED = "auto_approved_excluded"
    ALL_MCP_EXCLUDED = "all_mcp_excluded"
    EMPTY_ALLOWLIST = "empty_allowlist"
    UNKNOWN_MCP_SERVER = "unknown_mcp_server"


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


class StudioPromptMode(StrEnum):
    """Which instructions close a Ticket Studio scoper prompt."""

    CHAT = "chat"
    CLARIFY = "clarify"
    SCOPE = "scope"
    SURVEY = "survey"
