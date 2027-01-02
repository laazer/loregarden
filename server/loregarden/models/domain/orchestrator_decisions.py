"""What the orchestrator decided, when it decided something on its own.

Its own module rather than a block in `enums.py`, which sits at the module
size cap: a closed vocabulary with one owner and four members is a cohesive
thing to hold apart, and `models.domain.__init__` star-exports it the same
way it exports every sibling.
"""

from __future__ import annotations

from enum import StrEnum


class OrchestratorDecision(StrEnum):
    """What the orchestrator decided, when it decided something on its own.

    Deliberately closed. Each is a shape that has actually cost a run here and
    was, until lg-workflow-integrity-734, visible only as a server log line the
    UI never read. A kind added here is a kind the readers must learn to render.
    """

    #: A stage was not dispatched because its parent orchestration was already
    #: terminal — the run 688 stopped happening 25 seconds after a reap.
    REFUSED_DISPATCH_TERMINAL_PARENT = "refused_dispatch_terminal_parent"
    #: A run left in flight under a terminal parent was settled, and the retry
    #: attempt it never spent was handed back (697).
    SETTLED_ORPHANED_RUN = "settled_orphaned_run"
    #: A stage stuck RUNNING with no live run behind it was settled to blocked.
    SETTLED_STRANDED_STAGE = "settled_stranded_stage"
    #: A handoff stamped a run RUNNING, failed to prepare the tree, and the
    #: stage went back to PENDING with no agent ever behind it (976). Recorded
    #: once per run the handoff stamped: it is the only record a reset stage
    #: leaves, since the other three effects of that settle — the run failing,
    #: the charge coming back, the stage moving — say nothing about why.
    SETTLED_FAILED_HANDOFF = "settled_failed_handoff"
    #: A handoff was stored despite the workspace gate not knowing the pair,
    #: because the ticket's own template confirmed it (730).
    OVERRULED_STALE_GATE = "overruled_stale_gate"
    #: The sign-off gate on a design/plan stage was approved by the run itself,
    #: as the run modal allowed (746). A person can still see it in the history.
    APPROVED_DESIGN_PLAN = "approved_design_plan"
    #: A legacy stage sign-off on a ticket the initiative autopilot started was
    #: approved by the autopilot while it was on (`autopilot_sign_off`).
    APPROVED_LEGACY_SIGN_OFF = "approved_legacy_sign_off"
    #: A block was given a kind — who can unblock it (749). The history line
    #: says which, and whether the agent said so or the message decided.
    CLASSIFIED_BLOCK = "classified_block"
    #: A person answered a decision block's question; the choice is on the
    #: ticket and the stage was requeued without anyone asking (749).
    REQUEUED_AFTER_DECISION = "requeued_after_decision"
    #: A person answered a repeated decision block by parking the ticket rather
    #: than buying another round on the same stage.
    PARKED_AFTER_DECISION = "parked_after_decision"
    #: A person answered a decision the control plane can carry out itself
    #: (a spec's operation criteria split or kept), so it did, and the stage
    #: moved on rather than running its agent again.
    ADVANCED_AFTER_DECISION = "advanced_after_decision"
    #: A person answered that a stage's missing diff is no defect (the work
    #: needed no change on the ticket's branch), so the ticket was closed as
    #: done instead of requeueing a stage that would refuse again.
    CLOSED_AFTER_DECISION = "closed_after_decision"
    #: A harness/work block got its one repair turn: the stage was re-armed
    #: under the repair agent instead of waiting for a person (750).
    DISPATCHED_REPAIR = "dispatched_repair"
    #: The repair turn passed; the block is gone and the workflow carried on.
    REPAIRED = "repaired"
    #: No repair, or no second one: the block goes to a person with its kind.
    REPAIR_ESCALATED = "repair_escalated"
    #: A lane read busy with nothing in it — `is_available=0`, both occupant
    #: ids null, past the reservation grace — and was given back to the pool
    #: (775). Slot 1 sat that way for hours while the reclaim was a log line.
    RECLAIMED_GHOST_LANE = "reclaimed_ghost_lane"
    #: A lane was taken back from an orchestration that still read RUNNING,
    #: because no thread of this process was inside `execute` for it
    #: (lg-carry-product-3536). Strictly more surprising than the ghost reclaim
    #: above — that lane held nothing, this one held a run a board reports as
    #: running — so a person must be able to see it happened.
    RECLAIMED_DRIVERLESS_LANE = "reclaimed_driverless_lane"
    #: A ticket sitting on its terminal stage with no orchestration left to
    #: finish it was handed back to `finalize_workflow` (801). A landing that
    #: blocked and was then fixed by hand leaves exactly that residue.
    FINISHED_PARKED_TERMINAL_STAGE = "finished_parked_terminal_stage"
    #: A ticket blocked on its terminal stage by its landing was handed back to
    #: the finish because git, read-only, predicts the landing now succeeds: the
    #: conflict was resolved, or the work was landed by hand (928). The finish
    #: can still fail; the row's `state` and reason say how it ended.
    FINISHED_CLEARED_LANDING = "finished_cleared_landing"
    #: A landing conflicted on a ticket whose every stage passed, so one
    #: resolution turn was armed on the terminal stage rather than blocking
    #: for a person (801).
    DISPATCHED_LANDING_RESOLVER = "dispatched_landing_resolver"
    #: CI failed on a done ticket's pull request, so the ticket was reopened at
    #: its terminal stage with a repair turn briefed on the failing checks.
    DISPATCHED_CI_FIX = "dispatched_ci_fix"
    #: A blocked stage was put back to PENDING with a fresh budget, by whoever
    #: the evidence's `actor` names. Not the orchestrator's own choice, but the
    #: requeue reason was an artifact nothing on the history rail read, so a
    #: block that cleared looked like it had cleared itself.
    REQUEUED = "requeued"
    #: A stage was not dispatched because the ticket waits on prerequisites
    #: that are not done and landed. Not a block: nothing on this ticket
    #: failed, and it is resumed when they land (lg-milestone-that-1315).
    HELD_ON_PREREQUISITES = "held_on_prerequisites"
    #: A person started a held ticket anyway. The prerequisites unmet at that
    #: moment stop holding it; one linked later holds it again.
    PREREQUISITES_OVERRIDDEN = "prerequisites_overridden"
    #: A ticket claimed files an in-flight sibling in its landing tree claims,
    #: before writing any, so it was linked to wait for that sibling rather
    #: than parked for a person (`sibling_overlap_order`).
    ORDERED_AFTER_OVERLAPPING_SIBLING = "ordered_after_overlapping_sibling"
    #: A ticket sent back to planning stopped waiting for the siblings only its
    #: last plan overlapped; the new plan orders it afresh (`replaced_plan`).
    DROPPED_REPLACED_PLAN_WAITS = "dropped_replaced_plan_waits"
    #: A ticket stopped waiting for siblings it shares no named file with, or
    #: that are blocked or parked (`overlap_holds`).
    DROPPED_OVERLAP_WAITS = "dropped_overlap_waits"
    #: Nothing a held or parked ticket waited on holds it any more, so it was
    #: resumed: its prerequisites landed, or the waits were dropped.
    RELEASED_ON_PREREQUISITES = "released_on_prerequisites"
    #: A parked ticket's dated wait came due, so it went back to the backlog.
    #: Nothing was started: whatever picks up ready work finds it (lg-living-map-3461).
    WOKE_ON_DATE = "woke_on_date"
    #: A parked ticket's awaited ticket is done, so it went back to the backlog.
    WOKE_ON_AWAITED_TICKET = "woke_on_awaited_ticket"
    #: A stage reported that its ticket waits on a pull request loregarden does
    #: not run, so it was parked on it rather than blocked (`awaited_pull_requests`).
    PARKED_ON_PULL_REQUEST = "parked_on_pull_request"
    #: That pull request merged, so the ticket was resumed where it stopped.
    RELEASED_ON_PULL_REQUEST = "released_on_pull_request"
    #: A person woke a parked ticket before its wait arrived (the Waiting page).
    WOKEN_BY_PERSON = "woken_by_person"
    #: A blocked ticket was deferred: it stays blocked, and its dependents
    #: proceed without it (`ticket_deferral`).
    TICKET_DEFERRED = "ticket_deferred"
    #: A deferral was taken back: the ticket holds its dependents again.
    TICKET_UNDEFERRED = "ticket_undeferred"
    #: A ticket over the size threshold was split into ordered children, which
    #: carry its work from here; it runs none of its own stages again.
    SPLIT_OVERSIZED_TICKET = "split_oversized_ticket"
    #: A ticket over the size threshold runs whole: its split failed, its type
    #: holds no children, or its branch already carries work a split would strand.
    #: Recorded once per content, so a ticket that grows again is tried again.
    RAN_OVERSIZED_UNSPLIT = "ran_oversized_unsplit"
    #: Criteria a ticket could not meet within its rework budget moved to a new
    #: sibling the parent waits for, and the ticket went on with the rest
    #: (`criterion_split`). Each criterion is split at most once.
    SPLIT_CRITERIA = "split_criteria"
    #: The check before the gate found criteria not answered for (unsettled,
    #: failing at HEAD, or delegated to a ticket that dropped them), and sent
    #: the ticket back to its verify stage with the list (`criterion_gate`).
    CRITERIA_SENT_TO_VERIFY = "criteria_sent_to_verify"
    #: Every criterion was answered for at the check before the gate. The
    #: evidence says which tests were rerun and which only checked to exist.
    CRITERIA_CHECKED = "criteria_checked"
    #: A scope round's spec decided none of the findings it was asked to, twice,
    #: so the remaining findings were deferred rather than blocking for a person.
    DEFERRED_UNDECIDED_FINDINGS = "deferred_undecided_findings"
    #: A classify stage ran the implementer that owns every file the ticket's
    #: branch has changed, not the one its text scored highest for
    #: (`stages.branch_owner`).
    ROUTED_BY_BRANCH_PATHS = "routed_by_branch_paths"
    #: Findings filed after the ticket's gate passed were deferred as their own
    #: tickets instead of reopening its spec (`scope_round.defer_after_gate`).
    #: Reviewable, but it does not hold a gate: the gate it follows was signed.
    DEFERRED_AFTER_GATE = "deferred_after_gate"
    #: The gate was signed on the criteria check, not by a person: every
    #: criterion answered for at the ticket's HEAD and nothing under it
    #: decided in a person's place (`criteria_sign_off`).
    SIGNED_OFF_ON_CRITERIA = "signed_off_on_criteria"
    #: The gate was closed without a person because the ticket's review kit
    #: says nothing in the change is a person's to judge, and says what proved
    #: it instead (`unjudged_gates`).
    SIGNED_OFF_NOTHING_TO_JUDGE = "signed_off_nothing_to_judge"
    #: A stage's declared inputs (`required_inputs`) were missing, so it was not
    #: started: the ticket blocked, or a start by hand was refused, naming them
    #: (`stage_readiness`). The evidence carries an estimate of the tokens spared.
    STAGE_INPUTS_MISSING = "stage_inputs_missing"
    #: A review lens that passed was not re-run, because nothing it could read
    #: changed since: the tree is the one it passed on, or the rework touched
    #: none of the files it read (`review_relens`). The evidence names the commit
    #: range and what its passing run spent.
    CARRIED_FORWARD_PASS = "carried_forward_pass"
    #: A review, verify or gate run passed, and its own tool calls show how much
    #: of the diff it read (`read_evidence`): every file, or only some.
    READ_EVIDENCE_CHECKED = "read_evidence_checked"
    #: A review, verify or gate run passed having read none of the diff's files,
    #: or with no tool calls at all, so the pass was refused (`read_evidence`).
    REFUSED_UNREAD_PASS = "refused_unread_pass"
    #: A review, verify or gate stage reported fail or needs_rework with no
    #: blocking finding that states its trigger, path and impact, so it was not
    #: treated as a reject: the stage proceeded as passed (`finding_bar`). The
    #: evidence carries every finding it reported.
    REJECT_NOT_ADMITTED = "reject_not_admitted"
    #: A review, verify or gate reject stood on the tests its blocking findings
    #: named, run at the rejected commit (`reject_tests`). The evidence names the
    #: criteria they answer, the tests, and which failed, were not run, or were
    #: refuted; the criteria check reruns them at HEAD before the gate.
    REJECT_TESTS_RECORDED = "reject_tests_recorded"
    #: A review, verify or gate stage reported findings that do not block, each
    #: with its disposition, and they are on record rather than dropped.
    FINDINGS_RECORDED = "findings_recorded"
    #: A review lane's recheck round answered its prior blocking findings,
    #: each resolved, unresolved or unanswered (`recheck_round`).
    RECHECK_RECORDED = "recheck_recorded"
    #: A stage dispatch repeated one whose run is still in flight, after a
    #: crash, restart or timeout, and got that run back instead of starting a
    #: second agent (`dispatch_key`). The evidence carries the key and surface.
    DISPATCH_REPLAYED = "dispatch_replayed"
    #: A run finished on a ticket whose description, acceptance criteria or
    #: documents changed after it was dispatched (`spec_snapshot`). The evidence
    #: names what changed; a pass on changed criteria is held and the stage re-run.
    SPEC_CHANGED_UNDER_RUN = "spec_changed_under_run"
