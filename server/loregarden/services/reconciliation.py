"""The reconciliation pass, and the two cadences it runs on.

Every sweep this control plane owns used to run in exactly one place: the
startup lifespan. That made repair a crash-recovery ritual rather than an
invariant — a lane wedged at 09:05 stayed wedged until someone restarted the
server.

One sweep escaped that and made it worse. `reconcile_lanes` had a second caller
on the queue status read path, and the dashboard polls it every few seconds, so
lane repair fired continuously *while someone was watching* and never otherwise.
Repair correlating with observation is the least useful cadence available: the
failure only survives when nobody is looking at it.

So the pass is named, and it runs on a timer. Boot runs the few of its steps
marked `at_startup` before serving. Two sets:

- **Periodic** — safe to run at any moment, against a live system. Each of these
  either consults a liveness predicate (`reconcile_lanes` via the orchestration
  lease) or selects only rows that nothing live can account for
  (`settle_stranded_stages` excludes any ticket with an in-flight run).

- **Startup only** — everything whose correctness depends on nothing being in
  flight. The `fail_interrupted_*` reapers assume every in-flight row is an
  orphan of the process that just died, which is true exactly once. Running them
  on a timer would kill live work, so ticket 437 requires that the timer skip
  them until 435 gives `agent_runs` a heartbeat that can disprove RUNNING.

`reconcile_worktrees` is startup-only for a different reason: it is the one step
that *deletes* something. It already refuses to touch a live tree for an
unfinished ticket, but its test is the ticket's state, and a ticket's state is a
derived value that has been wrong before. A status sweep that guesses wrong
writes a row somebody can fix; a worktree sweep that guesses wrong deletes work.
Boot is the only moment we know nothing is in flight, so that is where it stays.

Every step is best-effort and isolated: one raising is logged and the rest still
run, matching the shape `reconcile_slots` already had. A sweep that aborts
halfway leaves the system less consistent than one that never ran.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from loregarden.services.base_delivery import record_base_holdings
from loregarden.services.boot_timing import BootTimer
from loregarden.services.capacity.agent_overuse import sample_agent_overuse
from loregarden.services.capacity.docker_reaper import reap_docker_leases
from loregarden.services.capacity_wait_invariants import CAPACITY_WAITERS_HOLD_NO_LANE
from loregarden.services.chat_feature_loop import advance_feature_loops
from loregarden.services.chat_turn_liveness_invariant import PENDING_CHAT_TURNS_NAME_A_LIVE_AGENT
from loregarden.services.chat_wait_invariant import OUTSTANDING_CHAT_WAITS_NAME_A_LIVE_CHILD
from loregarden.services.chat_wait_watch import poll_chat_waits, start_queued_chat_turns
from loregarden.services.closed_ticket_orchestrations import (
    ORCHESTRATIONS_OUTLIVE_NO_CLOSED_TICKET,
)
from loregarden.services.dependency_release import mark_parked_waits
from loregarden.services.document_anchors.anchor_counts import (
    ANCHOR_COUNTS_MATCH_THEIR_ANCHOR_ROWS,
)
from loregarden.services.done_ticket_ship import (
    probe_all_workspaces,
    retract_resolved_ships,
)
from loregarden.services.ghost_waiter_invariant import (
    WAITING_LEASES_NAME_A_LIVE_LAUNCHER,
)
from loregarden.services.in_server_lease_invariant import IN_SERVER_HOLDS_RENEW_OR_END
from loregarden.services.integration_branch_health import check_integration_branches
from loregarden.services.intervention_review import run_weekly_reviews
from loregarden.services.invariant_registry import (
    ABANDONED_LAND_VERIFY_CHECKOUTS_ARE_RECLAIMED,
    ACTIVE_WORKTREE_ROWS_HAVE_THEIR_CHECKOUT,
    ANSWERS_OUTRANK_THE_ASKING_RUN,
    AWAITING_STAGES_ARE_ASKED,
    BLOCK_REASONS_CARRY_NO_TERMINAL_CODES,
    BLOCK_REASONS_NAME_A_CAUSE,
    BLOCKS_TAKE_THEIR_FAILED_RUNS_KIND,
    BRIEFINGS_COUNT_WHAT_THEY_DELIVERED,
    CAPACITY_BLOCKS_RESUME,
    CAPACITY_WAITS_ARE_NOT_WORK,
    CHAT_CHECKOUTS_KEEP_UP_WITH_THEIR_BASE,
    CHAT_TURNS_CANCELLED_WHILE_QUEUED_STAY_UNSTARTED,
    CHECKOUTS_FOLLOW_THEIR_BRANCH,
    CHECKOUTS_KEEP_THEIR_BRANCH,
    CLEANED_WORKTREE_ROWS_LEAVE_NO_CHECKOUT,
    CLEANED_WORKTREE_ROWS_LEAVE_NO_REGISTRATION,
    CLEARED_PIECES_NAME_ADMITTED_EVIDENCE,
    CLOSED_TICKETS_HAVE_CLOSED_WORKFLOWS,
    CLOSED_TICKETS_HOLD_NO_PENDING_CARDS,
    CLOSED_TICKETS_HOLD_NO_PENDING_HANDOVERS,
    CLOSED_TICKETS_TAKE_NO_ANSWERS,
    CONCLUDED_RUNS_GRADE_THEIR_LEARNINGS,
    DEAD_ORCHESTRATION_OCCUPANTS_DO_NOT_HOLD_LANES,
    DELIVERIES_OUTSIDE_THE_PIPELINE_ARE_RECORDED,
    DIFFS_SHOW_NO_DELETED_FILE_HEADER,
    DONE_TICKET_SHIP_IS_OBSERVABLE,
    DONE_TICKETS_CARRY_NO_BLOCK,
    DONE_TICKETS_HAVE_SETTLED_CRITERIA,
    ENDED_RUNS_HAVE_A_DIGEST,
    ESCALATED_BLOCKS_HOLD_NO_LANE,
    EVERY_BLOCK_IS_SETTLED,
    EVERY_BUSY_LANE_HAS_AN_OCCUPANT,
    EVERY_PUSHED_BRANCH_REACHES_A_PULL_REQUEST,
    EXHAUSTED_GATES_BLOCK,
    EXTERNAL_RUNS_RECORD_THEIR_START,
    FAILED_RUNS_HAVE_A_FAILURE_KIND,
    FANOUT_ATTEMPTS_END_WITH_THEIR_RUN,
    FINAL_RUNS_RECORD_THEIR_COMPLETION,
    FINDINGS_OUTLIVE_THEIR_SOURCE,
    FINISHED_PASSES_CLOSE_THEIR_CARRIER,
    FINISHED_RUNS_LEAVE_NO_WAITING_APPROVAL,
    FINISHED_TICKETS_HOLD_NO_UNLANDED_WORK,
    FINISHED_TICKETS_LEAVE_NO_LANDED_BRANCH,
    FINISHED_TICKETS_RELEASE_LANDED_TREES,
    FIX_COVERAGE_POINTERS_RESOLVE,
    FIXABLE_LAND_FAILURES_GET_A_REPAIR_TURN,
    FOLLOW_UPS_LEAVE_THEIR_SOURCE,
    FRICTION_LOOPS_KEEP_THEIR_EVIDENCE,
    HAND_WRITTEN_INTEGRATION_TIPS_ARE_PUBLISHED,
    HANDOFFS_DEFER_NO_REQUIRED_ITEM,
    HANDOFFS_LEAVE_NO_REQUIRED_ITEM_UNFINISHED,
    HELD_REPAIRS_READ_IN_PROGRESS,
    HELD_TICKETS_RESUME,
    IDLE_SYMBOL_MAP_PARTITIONS_RETIRE,
    IDLE_TICKETS_ARE_HELD,
    INTEGRATION_MERGE_RUNS_RECORD_THEIR_USAGE,
    LAND_VERIFICATION_RAN,
    LAND_VERIFICATION_RECEIPT_IS_SERVICE_WRITTEN,
    LANDED_WORK_IS_COMMITTED,
    LANDED_WORK_REACHES_THE_BASE,
    LANDING_BLOCKS_CLEAR,
    LANDING_RESOLVERS_HAVE_A_LOOP,
    LANDINGS_CARRY_THE_WORK,
    LANDINGS_SURVIVE_THEIR_BRANCH,
    LATEST_UX_ANSWERS_IS_READABLE,
    LIVE_WORKSPACES_HAVE_REAL_REPOS,
    MERGE_QUEUE_SQUASH_NAMES_ITS_TICKET,
    NEWEST_DESIGN_OUTPUT_IS_READ,
    NO_BLOCK_OUTLIVES_A_PASSING_REPAIR,
    NO_COMMIT_IS_REFUSED_FOR_A_PATH_GIT_CANNOT_MATCH,
    NO_DIFF_TICKETS_WAIT_ON_NO_PLANNED_OVERLAP,
    NO_LIVE_ENTRY_STAGES_AN_EMPTY_DIFF,
    NO_PIN_NAMES_AN_UNAVAILABLE_CODEX_MODEL,
    NO_STAGE_IS_REDISPATCHED_INTO_A_MISSING_REPO,
    NO_STAGE_RUNS_PAST_AN_UNRUN_GATE,
    NO_SYMBOL_MAP_PARTITION_IS_PINNED_BUILDING,
    NO_TICKET_DEPENDS_ON_AN_ANCESTOR,
    NO_TICKET_IS_BLOCKED_BY_A_LIVE_RUN,
    NO_TICKET_IS_BLOCKED_BY_A_REFUSED_LAUNCH,
    NO_TICKET_IS_HELD_BY_A_REPLACED_PLAN,
    NO_TICKET_IS_STRANDED_BY_A_REFUSED_OVERLAP_WAIT,
    NO_TWO_PUSHES_OF_ONE_REF_RUN_TWO_SUITES,
    NO_WAIT_LOOP_THROUGH_A_PARENT,
    NO_WORKSPACE_RUNS_ON_AN_UNPINNED_STUB,
    ONE_WAITING_ENTRY_PER_TICKET,
    ORCHESTRATIONS_NAME_THEIR_STAGE,
    ORPHANED_SYMBOL_MAP_PARTITION,
    OVERLAP_WAITS_STAND_ON_A_SHARED_FILE,
    PARENTS_CLOSE_WITH_THEIR_OWN_WORK,
    PARENTS_RUN_THEIR_OWED_GATE,
    PARKED_GATES_ARE_SIGNED_WHEN_THE_RULE_ALLOWS,
    PARKED_STARTS_KEEP_THEIR_KEY,
    PARKED_TICKETS_HAVE_AN_OPEN_WAIT,
    PRE_SPAWN_FAILURES_ARE_NOT_WORK,
    PROVEN_EVIDENCE_IS_NOT_HELD_OPEN,
    PROVIDER_REFUSALS_ARE_MARKED,
    PUBLISH_CARDS_CLOSE,
    QUESTIONS_AND_DECISIONS_ARE_ONE_ITEM,
    QUEUED_ENTRIES_NAME_THE_CURRENT_HEAD,
    QUEUED_OVERRIDES_APPLY,
    REFUSED_LANDINGS_WAIT_FOR_A_CHANGE,
    REJECTED_GATES_WAIT_ON_A_PERSON,
    RELEASES_LEAVE_NO_PARKED_CHECKOUT,
    RELOAD_SENTINEL_STAYS_IN_LOREGARDEN,
    REQUEUED_BLOCKS_LEAVE_NO_DECISION_CARD,
    REQUEUES_SUPERSEDE_EARLIER_REPORTS,
    REWORK_PAUSES_STAND_ON_CHARGED_ROUNDS,
    RUN_FILINGS_ARE_FINDINGS,
    RUN_PARENTS_END_WITH_THEIR_RUN,
    RUNNING_STAGES_HAVE_A_LIVE_RUN,
    RUNS_COMPLETE_ONCE,
    RUNS_END_THROUGH_THEIR_COMPLETION,
    SETTLED_ATTEMPTS_LEAVE_NO_SPARE_TREE,
    SETTLED_HOLDS_READ_BLOCKED,
    SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES,
    SOURCES_HOLD_NO_FIRST_IN_LINE_PRIORITY,
    SPENT_REPORTS_RAISE_NO_OPEN_DECISION,
    SPENT_REVIEW_REROUTES_ON_A_MISSING_CAPTURE_RUNNER,
    STALE_STAGE_CARDS_ARE_CLOSED,
    STOPPED_CARDS_CLOSE_WHEN_QUEUED_AGAIN,
    STOPPED_ENTRIES_OUTLIVE_NO_CLOSED_PR,
    STOPPED_RUNS_DO_NOT_STAY_IN_FLIGHT,
    STOPPED_TRIAGE_TURNS_KEEP_THE_STOP,
    STORED_TRANSCRIPTS_ARE_BOUNDED,
    SURVEY_CARDS_CLOSE,
    SURVEY_MAPS_SPLIT_WHAT_NO_PASS_CAN_HOLD,
    TERMINAL_RUNS_HAVE_A_USAGE_STATUS,
    TICKET_BRANCHES_HOLD_HISTORY,
    TICKETS_ARE_CREATED_UNDER_THE_SIZE_CAPS,
    UNAVAILABLE_GATES_ARE_NOT_WORK,
    UNDECIDED_FINDINGS_DO_NOT_RUN,
    UNJUDGED_GATES_CLOSE,
    UNREFERENCED_SYMBOL_CONTENTS_ARE_REMOVED,
    UNRESOLVED_OPEN_SHRINK_IS_AUDITED,
    UNRUN_GATES_RETRY,
    UNSTARTED_RUNS_HOLD_NO_START_KEY,
    USAGE_LIMIT_BLOCKS_ARE_PARKED,
    WAITING_ENTRIES_HAVE_NO_LIVE_WORK,
    WAIVED_TICKETS_READ_WONT_DO,
    WONT_DO_TICKETS_CARRY_NO_BLOCK,
    WORKSPACE_HOLDS_NAME_A_LIVE_GAP,
    WORKSPACE_SLUGS_ARE_BARE_PATH_SEGMENTS,
    WORKTREE_PARKED_AT_NAMES_A_LIVE_PATH,
)
from loregarden.services.invariants import Invariant, run_invariant
from loregarden.services.landing_backup import LANDINGS_REACH_A_REMOTE
from loregarden.services.landing_claim_reentry import QUEUED_LANDINGS_HOLD_THEIR_CLAIM
from loregarden.services.landing_repairs import settle_landing_holds
from loregarden.services.merge_queue_author_grace import report_unanswered_author_stops
from loregarden.services.network_wait_resume import resume_network_waits
from loregarden.services.nightly_canary import settle_canaries, start_due_canaries
from loregarden.services.orphaned_orchestrations import ORCHESTRATIONS_OUTLIVE_NO_DRIVER
from loregarden.services.orphaned_run_processes import reap_orphaned_run_processes
from loregarden.services.orphaned_temp_processes import reap_orphaned_temp_processes
from loregarden.services.parked_stage_resume import (
    resume_stranded_stages,
    resume_usage_limit_waits,
)
from loregarden.services.provider_limit_release import release_recovered_limits
from loregarden.services.queue_lanes import QueueLaneService
from loregarden.services.runs.run_service import (
    settle_expired_agent_runs,
    settle_expired_orchestration_leases,
    settle_orphaned_agent_runs,
    settle_stranded_stages,
)
from loregarden.services.scratch_space_invariant import SCRATCH_VOLUMES_HOLD_A_SUITE
from loregarden.services.stranded_drives import FAILED_DRIVES_CONTINUE_PAST_FINISHED_STAGES
from loregarden.services.superseded_publish_invariant import (
    NO_LANDING_VERIFIES_A_TREE_THE_PUBLISH_REF_MOVED_PAST,
)
from loregarden.services.temp_holders import sweep_orphaned_holders
from loregarden.services.terminal_stage_sweep import finish_parked_terminal_tickets
from loregarden.services.tickets.ticket_rollup import reconcile_all_parents
from loregarden.services.tree_merge_sweep import TREES_WAITING_FOR_A_MERGE_ARE_CARDED
from loregarden.services.unpublished_work_sweep import UNPUBLISHED_WORK_IS_CARDED
from loregarden.services.wait_wake import wake_due_waits
from loregarden.services.waiting_tree_check import check_waiting_trees
from loregarden.services.workflow_monitor import sweep as monitor_sweep
from sqlmodel import Session

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SweepStep:
    """One named unit of repair, so a failure can say which one failed."""

    name: str
    run: Callable[[Session], object]
    #: True for a step boot must finish before it serves. Opt-in, because every
    #: step here is a wait on the whole control plane at each reload: while it was
    #: opt-out the list grew to 132 steps and most of a minute. A step belongs at
    #: boot when `resume_interrupted_orchestrations` reads what it settles, or when
    #: it clears what the restart itself left behind (a dead process's leases,
    #: lanes, checkouts). Anything else runs on the timer's first tick.
    at_startup: bool = False
    #: The invariant this step runs, if any, so a test can hold every scheduled
    #: invariant to the registry's contract: one left out of `INVARIANTS` ran on
    #: the timer with no check of its ticket, its prevention test or its repair.
    invariant: Invariant | None = None


def _invariant(invariant: Invariant, *, at_startup: bool = False) -> SweepStep:
    """A registered invariant as a step, under the invariant's own name."""

    def run(session: Session) -> object:
        return run_invariant(session, invariant)

    return SweepStep(invariant.name, run, at_startup=at_startup, invariant=invariant)


def _probe_and_report_ships(session: Session) -> object:
    """This invariant's own step: ask GitHub, record the probe, then report.

    Not `_invariant()`, because the detector alone cannot carry it. The ask is
    a network read whose three outcomes differ (asked and these violate, asked
    and none do, could not ask), so the probe is written first and
    `run_invariant` reads *that*. Retraction only follows a COMPLETE ask: an
    outage must not clear a finding GitHub never said was resolved. Nothing
    here repairs anything — only a person can fix a red pull request.
    """
    probe_all_workspaces(session)
    check = run_invariant(session, DONE_TICKET_SHIP_IS_OBSERVABLE)
    retract_resolved_ships(session)
    return check


def _settle_leases(session: Session) -> object:
    return settle_expired_orchestration_leases(session)


def _reconcile_lanes(session: Session) -> object:
    return QueueLaneService(session).reconcile_lanes()


#: Ordered, and the order is the same one the startup sequence established.
#: Agent runs first: a live agent run outranks the orchestration lease outright,
#: so an orchestration cannot be judged until the runs beneath it have been.
#: Then orchestration leases, because settling a run is what makes its lane
#: reclaimable; lanes next, so a freed lane can start what was waiting behind it;
#: parents last, so every child has reached its final state before it is
#: summarised.
#:
#: `settle_expired_agent_runs` is here and `fail_interrupted_runs` is not. They
#: look alike and are not: the first tests each run against a lease it has to
#: renew, the second assumes every in-flight row is an orphan of a process that
#: just died. Only the first can be told the truth by a run that is still working.
PERIODIC_STEPS: tuple[SweepStep, ...] = (
    # First, so a canary that reached done since the last pass is purged before
    # the done-ticket invariants below read it as a ticket that never landed
    # (lg-tickets-reach-2987); they also skip canaries, for one finishing mid-pass.
    # Settling before starting means a canary still running is never stacked
    # under the next night's.
    SweepStep("settle_nightly_canaries", settle_canaries),
    # After the canary settle, whose purge is the one deleter of friction evidence.
    _invariant(FRICTION_LOOPS_KEEP_THEIR_EVIDENCE),
    SweepStep("settle_expired_agent_runs", settle_expired_agent_runs, at_startup=True),
    SweepStep("settle_orphaned_agent_runs", settle_orphaned_agent_runs, at_startup=True),
    # After the run sweeps, so an attempt whose run they just ended is settled
    # this pass and its fan-out can be promoted or declined.
    _invariant(FANOUT_ATTEMPTS_END_WITH_THEIR_RUN, at_startup=True),
    # A settle the receipt gate refused for a passing reason is retried here.
    _invariant(SETTLED_ATTEMPTS_LEAVE_NO_SPARE_TREE),
    # Before the lease sweep, which would fail an orphan and leave its ticket
    # for a person: a driver that died in a restart is replaced here, its
    # ticket queued to carry on from the stage its surviving agent finished.
    _invariant(ORCHESTRATIONS_OUTLIVE_NO_DRIVER, at_startup=True),
    # Before the lease sweep below, which would otherwise fail a run whose ticket
    # closed under it — a failure against work that succeeded (lg-carry-product-3347).
    _invariant(ORCHESTRATIONS_OUTLIVE_NO_CLOSED_TICKET, at_startup=True),
    SweepStep("settle_expired_orchestration_leases", _settle_leases, at_startup=True),
    # Before the sweep that settles the same state, so a re-entry is detected
    # rather than repaired quietly (lg-tickets-reach-2975).
    _invariant(RUNNING_STAGES_HAVE_A_LIVE_RUN, at_startup=True),
    SweepStep("settle_stranded_stages", settle_stranded_stages, at_startup=True),
    # After the lease sweep and the stranded-stage settle: a drive either just
    # failed between two stages is queued to carry on this same pass, and a stage
    # still reading running is theirs, not this one's (lg-workflow-integrity-3220).
    _invariant(FAILED_DRIVES_CONTINUE_PAST_FINISHED_STAGES, at_startup=True),
    # Before `reconcile_lanes`, and that order is the whole point. The lane
    # sweep *repairs* a ghost lane already — quietly, as backlog — so running
    # this after it would mean the detector never saw one and a DEFECT re-entry
    # was never reported. Detection has to get there first (775).
    _invariant(EVERY_BUSY_LANE_HAS_AN_OCCUPANT, at_startup=True),
    # Before `reconcile_lanes`, so the detector sees a dead occupant the lane
    # sweep would otherwise reclaim quietly (lg-carry-product-3515).
    _invariant(DEAD_ORCHESTRATION_OCCUPANTS_DO_NOT_HOLD_LANES, at_startup=True),
    # Beside the dead-lane detector and for the same reason: before
    # `reconcile_lanes`. A lane held through a capacity wait is NOT a dead lane
    # — its run is alive and still in line — so the sweep would leave it
    # forever; this step is the only thing that gives that lane back
    # (lg-carry-product-3560).
    _invariant(CAPACITY_WAITERS_HOLD_NO_LANE, at_startup=True),
    # Before the lanes are driven: a hold whose ticket still reads blocked is
    # re-armed here, so the same pass's re-dispatch runs the stage (1656). It is
    # independent of the ghost-lane detector above: that one reads `agent_slots`
    # rows naming no occupant, this one reads a held entry against its ticket's
    # state, so either order gives the same answer.
    # Before the re-arm below and the drive: a hold an older build granted to a
    # block its settlement had escalated is settled, not re-dispatched (3043).
    _invariant(ESCALATED_BLOCKS_HOLD_NO_LANE, at_startup=True),
    _invariant(HELD_REPAIRS_READ_IN_PROGRESS, at_startup=True),
    # Before the lanes are driven: a waiting entry whose own run is live would be
    # started a second time by that pass.
    _invariant(WAITING_ENTRIES_HAVE_NO_LIVE_WORK, at_startup=True),
    # Also before the lanes are driven: a ticket carrying several waiting entries
    # would have each of them run its stage in turn (3297).
    _invariant(ONE_WAITING_ENTRY_PER_TICKET, at_startup=True),
    SweepStep("reconcile_lanes", _reconcile_lanes, at_startup=True),
    # After the lanes are driven, which is where a hold settles: a settled hold
    # whose stage is still re-armed is blocked again here (1420).
    _invariant(SETTLED_HOLDS_READ_BLOCKED, at_startup=True),
    # Periodic by the same rule: it consults liveness predicates (a pid, the
    # run behind the lease, and docker itself) rather than assuming everything
    # in flight is an orphan. It also never frees a lease it could not verify,
    # so a sweep during a docker restart is a no-op rather than a mass reclaim.
    # Before the landings below: a landing waits for host capacity, and one
    # queued behind a lease this step would free waits its whole budget.
    SweepStep("reap_docker_leases", reap_docker_leases, at_startup=True),
    # After the reaper, so only leases still held are measured: what held agent
    # runs use past their bookings, counted as held by the next claim.
    SweepStep("sample_agent_overuse", sample_agent_overuse),
    # Temp checkouts whose maker died before its `finally` (a server restart
    # mid land verification). Only a holder whose owner file names a process
    # that is gone; before the process sweep, which then stops whatever its
    # tests left running from it.
    SweepStep("sweep_orphaned_holders", sweep_orphaned_holders, at_startup=True),
    # Processes an agent's tests left running from a temp checkout loregarden
    # has since deleted (a killed pytest never ran its teardown). Acts only on a
    # holder directory that is gone, so work still under way is never touched.
    SweepStep("reap_orphaned_temp_processes", reap_orphaned_temp_processes, at_startup=True),
    # Processes an agent's shell put in the background and left behind when its
    # command ended: Claude Code runs each command in a session of its own, so
    # the run's `killpg` never reaches them. Acts only on an adopted process
    # whose session has ended, in a worktree no run holds.
    SweepStep("reap_orphaned_run_processes", reap_orphaned_run_processes, at_startup=True),
    # Periodic by the same rule: it selects only tickets with no agent run and
    # no orchestration behind them. It sits after the settlers so a stage they
    # just settled is read at its new status, and before `reconcile_all_parents`
    # so a ticket this finishes is summarised by its parent in the same pass.
    # Not at startup, nor the step after it: each landing runs the tree's full
    # suite, and boot runs on the event loop before the server answers. Three
    # parked tickets kept a restarted server dark for over half an hour; the
    # timer lands them a tick later, on a worker thread.
    SweepStep("finish_parked_terminal_tickets", finish_parked_terminal_tickets),
    # After the sweep, which gets the first go at a resolver pin no orchestration
    # holds (it re-lands, and blocks if the conflict is still there): what it
    # skipped (a parent) or what armed since is blocked here.
    _invariant(LANDING_RESOLVERS_HAVE_A_LOOP),
    # Report-only: a fixable land failure left blocked while it still has repair
    # turns means the routing in landing._repair_offer was bypassed (2831).
    _invariant(FIXABLE_LAND_FAILURES_GET_A_REPAIR_TURN),
    # Report-only: a workspace whose stages would run on the local stub with no
    # pin choosing it passes every stage without a model (2843).
    _invariant(NO_WORKSPACE_RUNS_ON_AN_UNPINNED_STUB),
    # Report-only: loregarden's reload sentinel at the tip of another workspace's
    # shipping branch means a commit sweep took it (2860). Not at startup: it
    # reads every workspace's refs.
    _invariant(RELOAD_SENTINEL_STAYS_IN_LOREGARDEN),
    # Same selection rule (nothing live behind the ticket), for the BLOCKED
    # terminal stage the step above leaves alone. It acts only when a read-only
    # merge preview says the landing would now succeed, so a conflict that is
    # still there is never retried (928).
    _invariant(LANDING_BLOCKS_CLEAR),
    # Right after it: a landing that step retried on tips land verification had
    # already refused is the state its guard exists to prevent (2284).
    _invariant(REFUSED_LANDINGS_WAIT_FOR_A_CHANGE),
    SweepStep("reconcile_all_parents", reconcile_all_parents, at_startup=True),
    # After the parents settle, so a parent whose last child resolved this pass is
    # held in progress, and its owed gate started, in the same pass (2980).
    _invariant(PARENTS_RUN_THEIR_OWED_GATE, at_startup=True),
    # After the parents settle, so a feature ticket finished this pass is read
    # as done: its chat loop marks the round met and starts the queued one.
    SweepStep("advance_feature_loops", advance_feature_loops, at_startup=True),
    # Same liveness rule as docker reaping: identify() is a predicate, UNKNOWN
    # is never GONE, and a sweep during a pid-lookup failure is a skip rather
    # than a drop. resume_chat_waits stays boot-only.
    # Before the waits: a turn a restart cut off holds its thread's waits until it
    # ends. Not at startup: its agent calls this server's tools from the start,
    # and boot runs before the server answers.
    SweepStep("start_queued_chat_turns", start_queued_chat_turns),
    SweepStep("poll_chat_waits", poll_chat_waits),
    # Report-only: this one observes and writes findings, it repairs nothing.
    # It rides the existing timer rather than adding a loop, and the wrapper
    # above means a bad scan cannot take the repair sweeps down with it.
    SweepStep("scan_workflow_monitor", monitor_sweep),
    # Report-only like the monitor scan, and weekly: due at most once a week per
    # workspace (sooner only after a failed filing), so most ticks it reads one
    # row per workspace and returns (lg-tickets-reach-2988).
    SweepStep("review_interventions_weekly", run_weekly_reviews),
    # Blocks, and settles, the tickets an exhausted gate parked before its
    # writer blocked them (lg-milestone-that-1432).
    _invariant(EXHAUSTED_GATES_BLOCK),
    # After the settlers, because they are what writes most of the harness
    # blocks this classifies: a lease expiry settled two steps up gets its
    # kind here, in the same pass, without the settler having to know (749).
    _invariant(EVERY_BLOCK_IS_SETTLED),
    # After the classifier, which is what could file a gate that never ran as
    # work: re-filed as harness in the same pass (lg-machine-resource-2112).
    _invariant(UNAVAILABLE_GATES_ARE_NOT_WORK),
    _invariant(CAPACITY_WAITS_ARE_NOT_WORK),
    # After the re-filing above, so a capacity block it just re-filed as harness
    # is resumed in the same pass once the line is clear (lg-machine-resource-2621).
    _invariant(CAPACITY_BLOCKS_RESUME),
    _invariant(UNRUN_GATES_RETRY),
    # Periodic by the same rule: it acts only on tickets still blocked on the
    # stage a network wait parked, with no orchestration behind them, and only
    # once the provider answers. It probes nothing when nothing is waiting.
    SweepStep("resume_network_waits", resume_network_waits),
    # Same selection rule, for the two other causes that clear by themselves: a
    # usage limit whose reset time has passed, and a stranded stage nothing ever
    # judged. After the settlers, so a stage stranded in this very pass is
    # resumed in it; the stranded one is charged to the transient-retry budget.
    # Before the resume: a usage-limit block with a known reset and no wait
    # marker (one from before #618, or a writer that skipped it) is parked
    # here, so the resume below can take it in the same pass.
    _invariant(USAGE_LIMIT_BLOCKS_ARE_PARKED),
    # Marks a provider whose quota refusal nothing recorded, so the next dispatch
    # onto it is held (`provider_dispatch_hold`) rather than spawned into it.
    _invariant(PROVIDER_REFUSALS_ARE_MARKED),
    # A parked ticket a build older than the wait guard parked, or a raw write,
    # gets a not-recorded wait, so the Waiting page lists it (lg-living-map-3460).
    _invariant(PARKED_TICKETS_HAVE_AN_OPEN_WAIT),
    # A gate rejected under a drive that then ended: its rework waits on a person.
    _invariant(REJECTED_GATES_WAIT_ON_A_PERSON),
    # A parked ticket whose wake date passed, or whose awaited ticket is done,
    # goes back to the backlog; it starts nothing (lg-living-map-3461).
    SweepStep("wake_due_waits", wake_due_waits),
    # Before the resume below, so a stage parked on a provider that answers again
    # starts on the same pass.
    SweepStep("release_recovered_limits", release_recovered_limits),
    SweepStep("resume_usage_limit_waits", resume_usage_limit_waits),
    SweepStep("resume_stranded_stages", resume_stranded_stages),
    # Report-only, like the monitor scan: it previews each live tree's refresh
    # from the base and files (or closes) an inbox card. Nothing else watches
    # the base move, so without it a conflict surfaced only when a stage or a
    # chat turn next tripped on it.
    SweepStep("check_integration_branches", check_integration_branches),
    # A published tree re-tested on the base as it is now, one at a time, so a
    # clean merge whose tests fail is found on the tree, not in the merge queue
    # (lg-intervention-guards-3083). Red goes to the same merge turn as above.
    SweepStep("check_waiting_trees", check_waiting_trees),
    # A landing that failed and that the machine still owes a retry or a repair
    # turn. The turn runs on a thread of its own, like the two above.
    # Not at startup: it fetches the base of a workspace with one held.
    SweepStep("settle_landing_holds", settle_landing_holds),
    # A stopped PR its author has not queued again within the hour: until then
    # the comment on the PR is the only notice.
    SweepStep("report_unanswered_author_stops", report_unanswered_author_stops),
    # A publish card closed only when a later publish succeeded, so one whose PR
    # a person merged by hand stayed open in a tree with nothing left to land.
    _invariant(PUBLISH_CARDS_CLOSE),
    # Landed work the base lacks, with no publish running, none of its tip and
    # no card: 679's tests sat that way on integration/lg-run-durability-314 for
    # three weeks (lg-milestone-that-1995). After the card sweep above, so a
    # card it just closed (the base holds the work) is not read as missing.
    # Not at startup: it fetches the base, and boot runs before the server answers.
    _invariant(LANDED_WORK_REACHES_THE_BASE),
    # The same publish for a tip from outside loregarden (a person's commit or
    # update-ref on the branch): expected, so a finding and a publish, no bug.
    # Its base fetch is the step above's, rate-limited in `base_delivery`.
    _invariant(HAND_WRITTEN_INTEGRATION_TIPS_ARE_PUBLISHED),
    _invariant(TREES_WAITING_FOR_A_MERGE_ARE_CARDED),
    _invariant(UNPUBLISHED_WORK_IS_CARDED),
    # Records when the base holds a landing, for the ticket's "not on main" row.
    # Not at startup: its first pass asks git about every landing once.
    SweepStep("record_base_holdings", record_base_holdings),
    # The same record for a ticket `record_base_holdings` never asks about,
    # because no `land_ticket` wrote its landing: a plain PR merged on GitHub.
    # After it, so a ticket it just recorded is no longer awaiting one.
    # Not at startup: it reads the base's whole history per workspace.
    _invariant(DELIVERIES_OUTSIDE_THE_PIPELINE_ARE_RECORDED),
    # A survey card closed only by a click, so "clone failed" stayed pending for
    # days after the next pass cloned without trouble. The feeder now closes
    # them as it succeeds; this catches any it did not.
    _invariant(SURVEY_CARDS_CLOSE),
    # Lands work (finalize_workflow), so periodic only, like the terminal sweep
    # it hands each carrier to (lg-reference-sources-2018).
    _invariant(FINISHED_PASSES_CLOSE_THEIR_CARRIER),
    # A map with a directory no slice can take starves it through every pass
    # (beluga's 895-file `packages/mac`). Detection is a DB read; a repair walks
    # one local clone per map that needs it (47 on the first pass, 2026-11-06),
    # so periodic only, off the boot path.
    _invariant(SURVEY_MAPS_SPLIT_WHAT_NO_PASS_CAN_HOLD),
    # A source below priority 1 sends every pass on it ahead of its workspace's
    # others (lg-reference-sources-3218). An unindexed scan of a few hundred
    # sources; a repair is a column write.
    _invariant(SOURCES_HOLD_NO_FIRST_IN_LINE_PRIORITY),
    # Report-only: work left in a finished ticket's tree is a person's call to
    # commit or discard. Reads `git status` of the trees `worktree_lifecycle`
    # kept, which is a handful, not one per ticket.
    _invariant(LANDED_WORK_IS_COMMITTED),
    # Report-only, like the one above: a done ticket whose runs wrote files and
    # whose landing merged none of them. `land_ticket` refuses that now; this
    # reports one that reached done some other way. Only tickets resolved since
    # the guard, so a handful of `rev-list`s a pass.
    _invariant(LANDINGS_CARRY_THE_WORK),
    # Report-only, like the two above: a parent the rollup or the aggregator
    # finalise closed with its own branch's work landed nowhere
    # (lg-milestone-that-2604). Not at startup: an unlanded branch costs a
    # superseding-commit scan per ref, memoized until a tip moves.
    _invariant(PARENTS_CLOSE_WITH_THEIR_OWN_WORK),
    # Not at startup: it walks each ticket branch's history in git.
    # A branch that merged a squash of its integration branch conflicts on every
    # later checkout merge (lg-external-harness-1318). The next checkout repairs
    # it too; this catches the idle ones and reports one entering after #654.
    _invariant(TICKET_BRANCHES_HOLD_HISTORY),
    # A probe once wrote three workspaces on temp-directory repos into the live
    # database (lg-milestone-that-1319); every sweep over workspaces met them.
    _invariant(LIVE_WORKSPACES_HAVE_REAL_REPOS),
    # Report-only: a slug is a directory name, and only a person can move the
    # memory graph directory a bad one points at.
    _invariant(WORKSPACE_SLUGS_ARE_BARE_PATH_SEGMENTS),
    # Closing a ticket never touched its stages, so 361 of 466 closed tickets
    # still showed pending or blocked ones (lg-workflow-integrity-1328). The
    # flush guard closes them now; this repairs the backlog and reports a writer
    # that gets past it.
    _invariant(CLOSED_TICKETS_HAVE_CLOSED_WORKFLOWS, at_startup=True),
    # After the stages are closed, so the note this one keys on is written: a
    # ticket closed wont_do had its stage map derive back to done, and an
    # initiative holding such a leaf could never read FINISHED
    # (lg-carry-product-3275).
    _invariant(WAIVED_TICKETS_READ_WONT_DO),
    # A done ticket closed by hand over its block kept the block's words on
    # its card (lg-carry-product-2918). The same flush guard clears them now.
    _invariant(DONE_TICKETS_CARRY_NO_BLOCK),
    # A wont_do ticket keeps its supersession reason, but not a block_kind or a
    # pointer to an error left from before it closed.
    _invariant(WONT_DO_TICKETS_CARRY_NO_BLOCK),
    # A block reason copied from a CLI's output kept its colour codes, and a
    # parent's rollup repeated them (lg-tickets-reach-2982). The attribute
    # guard strips them now; this repairs the rows from before it.
    _invariant(BLOCK_REASONS_CARRY_NO_TERMINAL_CODES),
    # After the escapes go: a reason that is only a pointer to the Timeline tab
    # gets its failure's own words back from its error artifact (lg-tickets-reach-2976).
    _invariant(BLOCK_REASONS_NAME_A_CAUSE),
    _invariant(NO_COMMIT_IS_REFUSED_FOR_A_PATH_GIT_CANNOT_MATCH),
    # Its stage cards close with it: an answer to one would re-run a stage a
    # closed ticket refuses (lg-carry-product-887's verify decision).
    _invariant(CLOSED_TICKETS_HOLD_NO_PENDING_CARDS),
    # So do its stage-bound handovers: the stage they hand work to will not run
    # again (lg-durable-remote-3003's review.yaml handover).
    _invariant(CLOSED_TICKETS_HOLD_NO_PENDING_HANDOVERS),
    # One choice is one inbox item: a question and a decision offering the same
    # options on one stage are folded by their writers (lg-tickets-reach-2972).
    _invariant(QUESTIONS_AND_DECISIONS_ARE_ONE_ITEM),
    # After closed tickets close: a stage awaiting a person with no approval
    # waits on nobody (lg-workflow-integrity-1625). It is re-run so its own gate
    # asks, and blocked only when it cannot be (lg-tickets-reach-2975).
    _invariant(AWAITING_STAGES_ARE_ASKED),
    # A ticket held on prerequisites, or parked on them by a person, waits for
    # them to land, and nothing else reads a landing (lg-milestone-that-1315).
    # The mark comes first, so a park seen waiting in this pass is releasable in
    # a later one; last overall, so every settler and landing above has run.
    SweepStep("mark_parked_waits", mark_parked_waits),
    # Before the resume: a ticket held only by the plan it is replacing.
    _invariant(NO_TICKET_IS_HELD_BY_A_REPLACED_PLAN),
    # And one held over a folder, or by a sibling that has since stopped.
    _invariant(OVERLAP_WAITS_STAND_ON_A_SHARED_FILE),
    _invariant(HELD_TICKETS_RESUME),
    _invariant(UNDECIDED_FINDINGS_DO_NOT_RUN),
    _invariant(CLOSED_TICKETS_TAKE_NO_ANSWERS),
    # A resolved piece whose stored ticket evidence sits outside the
    # admitted set — usually an edge unlinked after the clear. Report-only.
    _invariant(CLEARED_PIECES_NAME_ADMITTED_EVIDENCE),
    # An override queued behind a run that ended outside completion.
    _invariant(QUEUED_OVERRIDES_APPLY),
    # A finding whose source finished without a scope round: the decision it
    # waits for can never be asked for, so it is deferred here or never.
    _invariant(FINDINGS_OUTLIVE_THEIR_SOURCE),
    # A ticket that finished past the criteria check without answering for its
    # criteria. Report-only; reopening it is a person's call.
    _invariant(DONE_TICKETS_HAVE_SETTLED_CRITERIA),
    # A race lost to a run already doing the work is never the ticket's block
    # (lg-milestone-that-1216). Report-only: it says which run finished the work.
    _invariant(NO_TICKET_IS_BLOCKED_BY_A_LIVE_RUN),
    _invariant(NO_TICKET_IS_STRANDED_BY_A_REFUSED_OVERLAP_WAIT),
    # After holds resume: dropping a parent-edge must not unpark a ticket whose
    # only remaining wait was the illegal one (release requires an edge).
    _invariant(NO_TICKET_DEPENDS_ON_AN_ANCESTOR),
    _invariant(NO_WAIT_LOOP_THROUGH_A_PARENT),
    # Report-only, and not at startup: a pair is live only while both suites
    # run, so a boot-time reading says nothing about a race that has ended.
    _invariant(NO_TWO_PUSHES_OF_ONE_REF_RUN_TWO_SUITES),
    # Beside the duplicate-push detector: the same question asked of the landing
    # above the publish, where the heavy slot and the 30-minute suite are spent
    # (lg-carry-product-3534).
    _invariant(QUEUED_LANDINGS_HOLD_THEIR_CLAIM),
    # Beside it, and the same shape one layer up: a landing whose publish ref
    # moved past the sha it leased is verifying a tree that can never be the PR
    # head (lg-milestone-that-3350). Not at startup — every claim row a boot
    # finds is a dead process's, and `resume_interrupted_publishes` has already
    # taken them by the time this would run.
    _invariant(NO_LANDING_VERIFIES_A_TREE_THE_PUBLISH_REF_MOVED_PAST),
    # Report-only, and not at startup: a branch pushed with no pull request has
    # not changed since the last tick, and each reading costs a git process per
    # workspace (3387).
    _invariant(EVERY_PUSHED_BRANCH_REACHES_A_PULL_REQUEST),
    _invariant(FOLLOW_UPS_LEAVE_THEIR_SOURCE),
    _invariant(RUN_FILINGS_ARE_FINDINGS),
    _invariant(LANDINGS_SURVIVE_THEIR_BRANCH),
    # Two hand repairs failed to prevent the next instance of "a ticket is done,
    # its tests landed, its implementation is missing" (lg-milestone-that-1419).
    # Report-only and bounded by its own `since`: it reads R3's land-verification
    # receipt, never a suite — the tick is 30s and the suite is 901s.
    _invariant(LAND_VERIFICATION_RAN),
    # The other half of that answer: a receipt the subject of the detector wrote
    # itself (lg-milestone-that-1423). Report-only, and a BACKSTOP only — the
    # guard at the artifact doors is the prevention, and a forgery that copies
    # every key and stamps no run is invisible here by construction.
    _invariant(LAND_VERIFICATION_RECEIPT_IS_SERVICE_WRITTEN),
    # A land verification's scratch checkout whose process died before its
    # `finally` removed it (lg-workflow-integrity-3252). Its owner lock is free,
    # so it is reclaimed, at boot and on the timer; a live one keeps its lock.
    _invariant(ABANDONED_LAND_VERIFY_CHECKOUTS_ARE_RECLAIMED, at_startup=True),
    # An active row whose recorded checkout is gone: the control plane goes on
    # believing a checkout is there, and `resolve_execution_root` reuses the
    # row (lg-external-harness-1452). The self-repair that destroyed the
    # directory and left the row is closed; an operator removing a checkout by
    # hand is the way in that stays, so this settles it on the timer.
    _invariant(ACTIVE_WORKTREE_ROWS_HAVE_THEIR_CHECKOUT, at_startup=True),
    # A row whose parked_at names a path that is gone while the checkout is
    # present: directory_release._restore asked a person to move it back by
    # hand, they did, and the locator still points at the vanished park copy
    # (lg-external-harness-1416). The checkout is still owned; clear the
    # false locator, do not settle the row.
    _invariant(WORKTREE_PARKED_AT_NAMES_A_LIVE_PATH, at_startup=True),
    # A checkout a release parked and never deleted, which no row names: the
    # process died between the claim and the delete (lg-workflow-integrity-3255).
    # Boot finishes the server's own; this finishes a CLI process's.
    _invariant(RELEASES_LEAVE_NO_PARKED_CHECKOUT),
    # A cleanup row whose checkout is still there: a removal that failed read as
    # one that worked (lg-external-harness-954). Report-only; whether the
    # directory holds work is a person's call.
    _invariant(CLEANED_WORKTREE_ROWS_LEAVE_NO_CHECKOUT),
    # A settled row whose vanished checkout git still registers, which keeps
    # its branch checked out (lg-workflow-integrity-3254). After the parked
    # finish above, which prunes what it deletes.
    _invariant(CLEANED_WORKTREE_ROWS_LEAVE_NO_REGISTRATION),
    # A checkout still on disk whose branch is gone: a discard deleted the only
    # ref to its commits after the removal failed (lg-external-harness-1166).
    # Report-only; the commits may still be wanted.
    _invariant(CHECKOUTS_KEEP_THEIR_BRANCH),
    # A live checkout whose index sits at an ancestor of the branch it holds: a
    # ref moved out from under it and the alignment that follows the move did
    # not land (lg-milestone-that-3250). Repaired with the same two-tree
    # `read-tree` the guard uses, which refuses rather than overwriting.
    _invariant(CHECKOUTS_FOLLOW_THEIR_BRANCH, at_startup=True),
    # A chat thread's tree the base moved past, holding nothing of its own: the
    # guard only reaches a thread that acts again, and a tree nobody returns to
    # drifts until its build is older than the live database
    # (lg-carry-product-3368). Not at startup: it is a per-tree git read of a
    # world a reboot did not change, and the timer runs it a minute later.
    _invariant(CHAT_CHECKOUTS_KEEP_UP_WITH_THEIR_BASE),
    # A finished ticket's tree whose work is on base, kept until the next boot
    # because the startup sweep is the only pass that retires one
    # (lg-worktrees-branches-3058). Not at startup: `reconcile_worktrees` already
    # decides every such tree there, on the same premises.
    _invariant(FINISHED_TICKETS_RELEASE_LANDED_TREES),
    # A finished ticket's tree holding committed work its base does not.
    # Report-only; landing it or discarding it is a person's call.
    _invariant(FINISHED_TICKETS_HOLD_NO_UNLANDED_WORK),
    # A finished ticket's local branch whose work is on base, after its tree
    # went: releasing a tree keeps the branch (lg-ticket-branches-3075).
    # After the tree invariants, so a tree released this pass frees its branch.
    _invariant(FINISHED_TICKETS_LEAVE_NO_LANDED_BRANCH),
    # A recorded unresolved name that left OPEN without CLEAR/WAIVER is an
    # unaudited delete. Restore the previous OPEN; do not invent an audit row.
    _invariant(UNRESOLVED_OPEN_SHRINK_IS_AUDITED),
    # A missing-evidence name whose proof is at HEAD holds every pass as rework.
    _invariant(PROVEN_EVIDENCE_IS_NOT_HELD_OPEN),
    # A rework pause raised on hand-offs rather than rejections (report-only).
    _invariant(REWORK_PAUSES_STAND_ON_CHARGED_ROUNDS),
    # A run-scoped host lease whose orchestration has ended: 0.5 cpu nobody is
    # using, with a live `holder_pid` the reaper will therefore never judge
    # (lg-machine-resource-1923). EXPECTED — a SIGKILL of the server skips
    # execute()'s `finally`.
    _invariant(RUN_PARENTS_END_WITH_THEIR_RUN, at_startup=True),
    # A run completed after it already had a final status: the later completion
    # rewrote the verdict and wiped its stderr (lg-run-durability-2093). The repair
    # writes the lost history back onto the row; the status is left as acted on.
    _invariant(RUNS_COMPLETE_ONCE),
    # A run ended outside complete_run before it, so its completion was refused
    # and no tail ran; report-only (lg-workflow-integrity-3266).
    _invariant(RUNS_END_THROUGH_THEIR_COMPLETION),
    # A run whose completion tail died with an earlier process: its event and its
    # log's terminal line are written back (lg-workflow-integrity-3273). After the
    # two above, which own a run completed twice or refused late.
    _invariant(FINAL_RUNS_RECORD_THEIR_COMPLETION),
    # After RUNS_COMPLETE_ONCE, which may settle a run; at boot too, since the
    # repair is also the backfill of runs failed before the guard.
    _invariant(FAILED_RUNS_HAVE_A_FAILURE_KIND, at_startup=True),
    # After the backfill above, which classifies with the same function: a run
    # refused before its agent started that still reads as work, then the block
    # settled from such a run (lg-workflow-integrity-3044).
    _invariant(PRE_SPAWN_FAILURES_ARE_NOT_WORK),
    _invariant(NO_TICKET_IS_BLOCKED_BY_A_REFUSED_LAUNCH),
    _invariant(BLOCKS_TAKE_THEIR_FAILED_RUNS_KIND),
    # A builtin orchestration that still names a stage its runs have moved
    # past (lg-workflow-integrity-3072).
    _invariant(ORCHESTRATIONS_NAME_THEIR_STAGE),
    # After the failure-kind guard: a terminal run whose usage_status is still
    # UNKNOWN means a writer skipped record_usage / mark_usage_absent
    # (lg-cycles-one-2849). Report-only; historical UNKNOWN rows are left.
    _invariant(TERMINAL_RUNS_HAVE_A_USAGE_STATUS),
    # A run still in flight ten minutes after its stop: nothing honoured it
    # (lg-workflow-integrity-2751). Settled CANCELLED, which leaves the stage
    # PENDING with no block, as the stop would have.
    _invariant(STOPPED_RUNS_DO_NOT_STAY_IN_FLIGHT),
    # A stopped triage turn whose late settle rewrote the stop's stderr and
    # time; both are put back (lg-workflow-integrity-3264).
    _invariant(STOPPED_TRIAGE_TURNS_KEEP_THE_STOP),
    # A chat turn its starter revived after a cancel while queued; report-only
    # (lg-workflow-integrity-3265).
    _invariant(CHAT_TURNS_CANCELLED_WHILE_QUEUED_STAY_UNSTARTED),
    # A chat thread still waiting on a child that has exited: the watcher's own
    # pass continues it (lg-carry-product-3302).
    _invariant(OUTSTANDING_CHAT_WAITS_NAME_A_LIVE_CHILD),
    # A chat turn spared at boot because its agent was still alive, or unknown:
    # settled once that pid is provably gone (lg-carry-product-3340). Not at
    # startup — the boot reaper has just run, and a turn spared there is spared
    # on purpose; this pass is what settles it later.
    _invariant(PENDING_CHAT_TURNS_NAME_A_LIVE_AGENT),
    # The scratch volume every test suite writes its basetemp to, against the
    # largest suite the hooks have measured on it (lg-carry-product-3354). Not at
    # startup: it shells out to the reaper, and boot is not where that belongs.
    _invariant(SCRATCH_VOLUMES_HOLD_A_SUITE),
    # Waiters holding a place in line for a command that is gone — a pre-push
    # hook orphaned by a killed `git push` (lg-carry-product-3338). At startup
    # too: a restart is exactly when the board carries ghosts from the session
    # that ended, and the check is two reads and a `kill(pid, 0)`.
    _invariant(WAITING_LEASES_NAME_A_LIVE_LAUNCHER, at_startup=True),
    # Capacity held by work inside this process that stopped renewing, or that
    # promised no renew at all (lg-carry-product-3343). At startup too: a
    # restart leaves exactly those behind, and the check is one read.
    _invariant(IN_SERVER_HOLDS_RENEW_OR_END, at_startup=True),
    # Landed work that reaches no remote ref (lg-carry-product-3294). Not at
    # startup: the repair pushes, and boot is not where a network call belongs.
    _invariant(LANDINGS_REACH_A_REMOTE),
    # A finished run's CLI card can never be answered; close it (3115).
    _invariant(FINISHED_RUNS_LEAVE_NO_WAITING_APPROVAL),
    _invariant(IDLE_TICKETS_ARE_HELD),
    # Not at startup: the first passes after this landed compact a backlog of
    # multi-megabyte transcripts, 50 rows a pass (lg-workflow-integrity-3066).
    _invariant(STORED_TRANSCRIPTS_ARE_BOUNDED),
    # After it, so a digest is made from the transcript as it stays. Not at startup:
    # it reads 500 transcripts a pass until every ended run has one.
    _invariant(ENDED_RUNS_HAVE_A_DIGEST),
    # A ticket the workspace readiness check holds for a gap it no longer finds:
    # nothing re-asks once the file lands, so it is resumed here
    # (lg-intervention-guards-3027). Not at startup: it may fetch the base.
    _invariant(WORKSPACE_HOLDS_NAME_A_LIVE_GAP),
    # Review reroutes spent while the workspace could not photograph: once the
    # runner is declared, the budget comes back and a blocked ticket resumes
    # (lg-carry-product-3491).
    _invariant(SPENT_REVIEW_REROUTES_ON_A_MISSING_CAPTURE_RUNNER),
    # A stage dispatched again into a missing repo path: the hold above it should
    # have refused it (lg-workflow-integrity-3261). Report-only.
    _invariant(NO_STAGE_IS_REDISPATCHED_INTO_A_MISSING_REPO),
    _invariant(HANDOFFS_DEFER_NO_REQUIRED_ITEM),
    _invariant(HANDOFFS_LEAVE_NO_REQUIRED_ITEM_UNFINISHED),
    # A start's idempotency key on a claim that never ran, or missing from the run
    # a lane started for it: a retry would replay nothing, or start a second run
    # (lg-workflow-integrity-2797).
    _invariant(UNSTARTED_RUNS_HOLD_NO_START_KEY),
    _invariant(PARKED_STARTS_KEEP_THEIR_KEY),
    # A stage card whose stage left the status it stands on without it being
    # answered (a requeue, a pass, a hand move): a park off AWAITING
    # (lg-workflow-integrity-2759), a rework pause off BLOCKED, a handover whose
    # stage already ran. Every answer on one would move a stage it no longer
    # describes. Closed as superseded.
    _invariant(STALE_STAGE_CARDS_ARE_CLOSED),
    # A gate a parked ticket waits on for a person, though the sign-off rule now
    # lets automation answer it: raised before the rule changed, or before its
    # criteria check landed (lg-workflow-integrity-3200). Signed with the rule and
    # the history record a run's end uses. After the close above, so a gate whose
    # stage moved on is closed rather than signed.
    _invariant(PARKED_GATES_ARE_SIGNED_WHEN_THE_RULE_ALLOWS),
    # An ordering edge a no-diff ticket got from prose its plan wrote
    # ("server/loregarden/ — UNTOUCHED"), holding it behind siblings it shares
    # no file with (lg-intervention-guards-3014). Removed.
    _invariant(NO_DIFF_TICKETS_WAIT_ON_NO_PLANNED_OVERLAP),
    # A ticket re-blocked on a report its stage's requeue superseded: the
    # orchestrator's pass read the old run's `report:blocked` (blob-sprite-studio-227).
    # Report-only: running the stage again is the operator's call.
    _invariant(REQUEUES_SUPERSEDE_EARLIER_REPORTS),
    # A decision card raised by the report of a run a requeue had already
    # replaced (lg-workflow-integrity-3217): it restates an answered question.
    # Before the next step, which skips a ticket with any open decision.
    _invariant(SPENT_REPORTS_RAISE_NO_OPEN_DECISION),
    # The mirror image: a decision card the requeue of its own stage answered by
    # clearing the block it asks about (lg-carry-product-3304). Beside the one
    # above, and before the step that skips a ticket with any open decision.
    _invariant(REQUEUED_BLOCKS_LEAVE_NO_DECISION_CARD),
    # A block that outlived the repair turn that passed on its own stage
    # (lg-carry-product-3308). Report-only: a repair would have to write
    # `blocking_issues`, and it would race the fresh re-block the detector's
    # `classified_block` discriminator exists to tell apart.
    _invariant(NO_BLOCK_OUTLIVES_A_PASSING_REPAIR),
    # A done bug's fix-coverage reference broken by a route other than a landing
    # (lg-carry-product-3506). Report-only: re-pointing a record means deciding
    # which test now proves the fix, which no sweep can do — the owning ticket
    # corrects it through the repair turn its next refusal arms.
    _invariant(FIX_COVERAGE_POINTERS_RESOLVE),
    # A ticket re-blocked by the report of the run that asked a question the
    # operator answered while it still ran (blob-sprite-studio-194). Repaired as
    # the answer would have been: the stage is requeued and its drive resumed.
    _invariant(ANSWERS_OUTRANK_THE_ASKING_RUN),
    _invariant(NEWEST_DESIGN_OUTPUT_IS_READ),
    _invariant(LATEST_UX_ANSWERS_IS_READABLE),
    # A stage sign-off waiting on a person whose ticket's review kit says nothing
    # is theirs to judge: opened outside a run, or the kit came later
    # (lg-gate-studio-2810). Approved, with the kit's proof on the history.
    _invariant(UNJUDGED_GATES_CLOSE),
    # A stage dispatched past one whose gate never ran: the builtin driver runs an
    # owed gate before it picks a stage, so one dated after that is a path around
    # it (lg-workflow-integrity-2777). Report-only; the next gate clears it.
    _invariant(NO_STAGE_RUNS_PAST_AN_UNRUN_GATE),
    # A ticket created over a write-time size cap: the write guards make that
    # unreachable, so a violation dated after they landed is a writer that
    # walked around one (lg-milestone-that-2250). Report-only — only a person
    # decides what a too-large ticket splits into.
    _invariant(TICKETS_ARE_CREATED_UNDER_THE_SIZE_CAPS),
    # An integration merge run that recorded neither the model it ran on nor why
    # it could not be priced: nothing tried (lg-milestone-that-1428). Report-only
    # — a finished run's figures are gone, and only a code fix stops the next one.
    _invariant(INTEGRATION_MERGE_RUNS_RECORD_THEIR_USAGE),
    # The nightly canary starts here, after the settle at the head of the pass;
    # see that step. Not at startup: the timer's first tick is a minute away.
    SweepStep("start_nightly_canaries", start_due_canaries),
    # Last of the invariants: the two that reach the network, so a slow or
    # unreachable GitHub delays nothing else in the pass.
    SweepStep(
        DONE_TICKET_SHIP_IS_OBSERVABLE.name,
        _probe_and_report_ships,
        invariant=DONE_TICKET_SHIP_IS_OBSERVABLE,
    ),
    # Also asks GitHub, once per stopped queue entry: a PR closed outside the
    # queue after its entry stopped leaves nothing for anyone to do
    # (lg-milestone-that-2641).
    _invariant(STOPPED_ENTRIES_OUTLIVE_NO_CLOSED_PR),
    # A stopped card whose PR was queued again (lg-milestone-that-2821). DB only.
    _invariant(STOPPED_CARDS_CLOSE_WHEN_QUEUED_AGAIN),
    # A queued entry still naming a head that left the line (lg-milestone-that-2808).
    # DB only; at startup too, so labels a dead process left behind are right at boot.
    _invariant(QUEUED_ENTRIES_NAME_THE_CURRENT_HEAD, at_startup=True),
    # A merged entry whose commit on the base names no `Ticket:` line for the
    # ticket it landed, so the done ledger cannot settle it (lg-carry-product-3303).
    # Local git only, two cheap reads per merged entry; report-only, because the
    # base's history cannot be rewritten. Not at startup: nothing boots wrong.
    _invariant(MERGE_QUEUE_SQUASH_NAMES_ITS_TICKET),
    # A live entry staging the tree its base tip already has (lg-carry-product-3358).
    # Local git only, one `rev-parse` per live entry, so at startup too: such an entry
    # holds the head slot through a full CI run over a diff of nothing.
    _invariant(NO_LIVE_ENTRY_STAGES_AN_EMPTY_DIFF, at_startup=True),
    # A map partition whose checkout is gone. Inert when it ships: nothing
    # builds the map in production yet (lg-code-knowledge-281), so the table
    # is empty and the detector reports nothing to judge rather than nothing
    # found. Not at startup: it is a filesystem walk that repairs nothing a
    # minute later would not.
    _invariant(ORPHANED_SYMBOL_MAP_PARTITION),
    # A partition whose BUILDING stamp outlived the refresh that set it
    # (lg-code-knowledge-1149). After the orphan sweep, so a stamped partition
    # whose checkout is gone is retired rather than having its stamp cleared
    # moments before it is deleted. Not at startup: it repairs nothing a
    # minute later would not, and clearing a stamp during boot would race the
    # run-entry refreshes boot is about to dispatch.
    _invariant(NO_SYMBOL_MAP_PARTITION_IS_PINNED_BUILDING),
    # After the orphan sweep, which settles partitions whose checkout is gone
    # first; this one retires the ones still on disk but idle (3070).
    _invariant(IDLE_SYMBOL_MAP_PARTITIONS_RETIRE),
    # After both partition sweeps, so a content their deletes should have
    # released is checked on the same pass.
    _invariant(UNREFERENCED_SYMBOL_CONTENTS_ARE_REMOVED),
    # Not at startup: a reattaching run is settled during startup, and its
    # files belong to `run_resupervise` until then (3070).
    _invariant(SETTLED_RUNS_LEAVE_NO_OUTPUT_FILES),
    # After everything that settles a run or finishes a ticket this pass, so a run
    # that concluded a step ago is graded now. Not at startup: the first passes
    # grade a backlog, and boot should not wait on it (lg-improved-memory-2772).
    _invariant(CONCLUDED_RUNS_GRADE_THEIR_LEARNINGS),
    _invariant(BRIEFINGS_COUNT_WHAT_THEY_DELIVERED),
    # Stored diffs a parser fixed since rendered wrongly. Not at startup: it
    # reads every diff artifact naming the bad row, and nothing waits on it.
    _invariant(DIFFS_SHOW_NO_DELETED_FILE_HEADER),
    # External runs that finished with no start commit; report-only, since the
    # commit cannot be recovered (lg-verdict-outcome-2756).
    _invariant(EXTERNAL_RUNS_RECORD_THEIR_START),
    # Codex pins its account no longer runs; report-only, the operator picks the
    # model. Not at startup: the catalogue probe answers on a later pass anyway
    # (lg-free-model-2915).
    _invariant(NO_PIN_NAMES_AN_UNAVAILABLE_CODEX_MODEL),
    # The denormalised anchor count, rewritten from the rows it counts. It
    # touches the COUNT and never the state: a sweep that tidied a row to
    # `fresh` would be the bulk re-anchor lg-code-knowledge-1189 forbids,
    # arriving with a reconciler's innocence.
    _invariant(ANCHOR_COUNTS_MATCH_THEIR_ANCHOR_ROWS),
)


def reconcile_once(
    session: Session, *, at_startup: bool = False, timer: BootTimer | None = None
) -> list[str]:
    """Run every periodic sweep. Returns the names of the ones that raised.

    Never raises. A sweep is repair, and repair that can take the caller down
    with it is worse than no repair — on the timer it would end the loop, and at
    startup it would stop the server booting over a row nobody has looked at in
    a month.

    ``at_startup`` runs only the steps boot must finish before it serves; see
    `SweepStep.at_startup`. ``timer`` records each step under its own name, so a
    slow boot's report says which sweep it was rather than "the reconcile pass".
    """
    timer = timer or BootTimer()
    failed: list[str] = []
    steps = [s for s in PERIODIC_STEPS if s.at_startup] if at_startup else PERIODIC_STEPS
    for step in steps:
        try:
            with timer.step(step.name):
                step.run(session)
        except Exception:  # noqa: BLE001 — best-effort by design; see module docstring
            logger.exception("Reconciliation step %s failed; continuing", step.name)
            session.rollback()
            failed.append(step.name)
    return failed
