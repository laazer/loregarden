"""The `artifacts.kind` vocabularies: the platform's own, and each ledger's."""

from enum import StrEnum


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
    #: A `ui-design` pass whose component check examined nothing, because the
    #: shared block library could not be read, carrying the written reason it
    #: could not (`services.block_catalog_notice`). A notice and not a failure,
    #: on `HANDOFF_NOT_VALIDATED`'s precedent: the stage passed, and the row
    #: records an ABSENCE of a check rather than anything violated. Its own kind
    #: so the Outputs tab's Kind filter — built from the live rows' kinds —
    #: answers "was the component set actually checked?" with no new control.
    COMPONENT_SET_NOT_CHECKED = "component_set_not_checked"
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
    #: What `loregarden_launch_instance` answered a ticket's run: ok, or the
    #: manager's refusal and its kind (`services.instance_launch_record`). Lets the
    #: visual lane's non-capture be confirmed as the machine's fault.
    INSTANCE_LAUNCH = "instance_launch"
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


class WaitingTreeArtifactKind(StrEnum):
    """The `artifacts.kind` the waiting-tree check owns (`services.waiting_tree_check`):
    one row per verdict on a published tree's tip merged with the current base."""

    CHECK = "waiting_tree_check"


class StageBudgetArtifactKind(StrEnum):
    """The `artifacts.kind` values the stage retry breaker owns.

    Dedicated kinds so none of them ever collides with a diff/log/test/evidence
    artifact, and separate from each other so the audit rows never inflate or
    deflate the counter itself. See `services.stages.stage_retry_budget`.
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
    #: spend the runaway backstop. See `services.stages.stage_transient_retry`.
    TRANSIENT_RETRY = "stage_transient_retry"
    #: The ticket is parked until the provider is reachable again, and the
    #: reconcile pass resumes it then. See `services.network_wait`.
    NETWORK_WAIT = "stage_network_wait"
    #: The ticket is parked until a provider's usage limit resets, and the
    #: reconcile pass resumes it then. See `services.usage_limit_wait`.
    USAGE_LIMIT_WAIT = "stage_usage_limit_wait"
    #: One row per provider a stage moved off, keyed to the run that died, so a
    #: (ticket, stage) never tries the same provider twice for the same cause,
    #: and the orchestrator re-dispatches the stage it re-armed. See
    #: `services.provider_fallback`.
    PROVIDER_FALLBACK_TRIED = "stage_provider_fallback_tried"


class MonitorArtifactKind(StrEnum):
    """The `artifacts.kind` value the workflow monitor owns.

    Its own kind, upserted per (ticket, condition, stage), for the reason
    `ReworkArtifactKind` exists: `context` is already the largest kind at 1765
    rows because `record_gate_evaluation` never upserts, and a per-sweep finding
    stream appended there would be unqueryable within a week.
    """

    #: One row per (ticket, condition, stage), with an occurrence count.
    FINDING = "monitor_finding"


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
