"""What happens after a transition gate fails.

Lifted out of `BuiltinOrchestrator`, which sat at exactly its 1000-line cap and
had blocked three consecutive changes on that — the third being
lg-workflow-integrity-683, which needed three lines to record what fixed a gate.
The seam is real rather than convenient: every method here answers one question,
"the gate said no, now what", and none of them needs the orchestrator's executor
or its stage loop. Only the session, the callbacks and the orchestration service.

The recovery has two tiers, in order. Mechanical fixers (ruff --fix, formatters)
run with no agent, and if they clear it the fix is committed and the stage
advances. Otherwise the residual failure goes back to the stage's own agent for a
bounded number of tries, counted durably so a fresh orchestration run cannot
refresh the budget. Only when both are exhausted does a human get pulled in.
"""

from __future__ import annotations

import logging
from enum import Enum
from pathlib import Path

from loregarden.agents.registry import DEBUGGER_AGENT_ID
from loregarden.models.domain import (
    ArtifactKind,
    BlockKind,
    BlockOrigin,
    GateFaultAttribution,
    GateFixTier,
    GateOutcome,
    OrchestrationRun,
    ReworkStopReason,
    Ticket,
    WorkflowInstance,
    WorkflowStageDef,
)
from loregarden.services.artifact_service import inline_block_reason, looks_like_test_output
from loregarden.services.autofix_commit import (
    AutofixCommit,
    FixerFootprint,
    commit_fixer_changes,
    take_fixer_footprint,
)
from loregarden.services.block_repair import repair_pinned
from loregarden.services.block_settlement import RepairPolicy
from loregarden.services.evidence import has_evidence, resolve_head_sha
from loregarden.services.gates.gate_attribution import (
    GatePartition,
    gate_could_not_examine,
    partition_gate_output,
)
from loregarden.services.gates.gate_evidence import excuse_failed_gates
from loregarden.services.gates.gate_observability import (
    clean_gate_detail,
    record_gate_evaluation,
    run_and_record_gates,
)
from loregarden.services.gates.gate_runner import run_gate_autofix, run_transition_gates
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_callbacks import OrchestrationCallbackService
from loregarden.services.orchestration_profile import OrchestrationProfile
from loregarden.services.recorded_paths import all_recorded_paths
from loregarden.services.repair_brief import record_gate_fix_brief
from loregarden.services.rework_feedback import (
    MAX_TICKET_REROUTES,
    record_reroute_exhausts_budget,
    rework_reroute_count,
)
from loregarden.services.stages.stage_retry_budget import (
    count_gate_fix_attempts,
    foreign_gate_failure_artifact_title,
    gate_failure_artifact_title,
)
from loregarden.services.studio_routing import is_parallel_stage, took_light_route
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from loregarden.services.unrun_gate_park import (
    unrun_gate_artifact_title,
    unrun_gate_budget,
    unrun_gate_summary,
)
from loregarden.services.workflow_routing import apply_stage_route
from sqlmodel import Session

logger = logging.getLogger(__name__)


#: What every agent sent to clear a gate failure is allowed to do. A gate asks
#: for structural changes a stage's role does not usually cover (a test designer
#: told to split a file over its size limit), and an agent that reads its role as
#: forbidding the fix re-checks its own work and reports `pass` against a gate
#: that will fail again (lg-reference-sources-1912, three rounds).
GATE_FIX_AUTHORITY = (
    "Making the change the gate asks for is part of this stage's work, whatever your role "
    "usually covers: in any file the gate names you may split a file that is over its size "
    "limit, extract or move code, and rename, as long as behaviour is unchanged and the tests "
    "still pass. Do not waive, skip or weaken the gate itself."
)

#: Why a gate that never ran gets no repair turn: there was nothing to repair.
GATE_DID_NOT_RUN_REASON = (
    "the gate never ran, so it found nothing in the work; its cause is the machine "
    "(capacity, a missing tool), which no agent turn can fix"
)


class GateDecision(Enum):
    """Outcome of the transition-gate check for a completed stage."""

    PASS = "pass"  # gate is clean (or was auto-fixed clean) — advance normally
    REROUTED = "rerouted"  # rerouted back to the stage for an inline auto-fix retry
    BLOCKED = "blocked"  # automatic fixes exhausted — rerouted and paused for a human


class GateRecovery:
    """The gate-failure half of the builtin orchestrator.

    Constructed with the same session, callbacks and orchestration service the
    orchestrator itself holds, so the moved methods keep working unchanged —
    every one of them reached for exactly those three.
    """

    def __init__(
        self,
        session: Session,
        callbacks: OrchestrationCallbackService,
        orch: OrchestrationService,
    ) -> None:
        self.session = session
        self.callbacks = callbacks
        self.orch = orch

    def _missing_evidence_detail(
        self,
        ticket: Ticket,
        stage_def: WorkflowStageDef,
        stages: list[WorkflowStageDef] | None = None,
    ) -> str:
        """Why this stage cannot pass yet for want of proof, or "" when satisfied.

        Scoped to the current HEAD: evidence carried over from an earlier commit
        proves nothing about the code being gated. Note the agent's own work is
        still uncommitted at gate time, so this catches proof left over from a
        previous stage or commit rather than proof captured a few edits ago.
        """
        required = [kind for kind in (stage_def.required_evidence or []) if kind]
        if not required:
            return ""

        # Light work is exempt, on the same reasoning that exempts it from
        # verification: triage already judged the ticket trivial enough to branch
        # past planning, and demanding a captured real-surface run for a typo
        # costs more than the proof is worth. Heavy work still has to show it.
        if stages and took_light_route(ticket, stages):
            return ""

        commit_sha = resolve_head_sha(self.session, ticket)
        missing = [
            kind
            for kind in required
            if not has_evidence(self.session, ticket, commit_sha=commit_sha, evidence_kind=kind)
        ]
        if not missing:
            return ""
        return (
            f"Stage '{stage_def.key}' requires evidence for the current commit that is "
            f"missing: {', '.join(missing)}. Attach it with loregarden_attach_evidence "
            "— green tests alone do not show the change works."
        )

    def run_gates_with_autofix(
        self,
        ticket: Ticket,
        profile: OrchestrationProfile,
        stage_def: WorkflowStageDef,
        instance: WorkflowInstance,
        stages: list[WorkflowStageDef],
        orch_run: OrchestrationRun,
        *,
        from_stage: str,
        to_stage: str,
        group_head: str = "",
    ) -> GateDecision:
        """Run the transition gate for a just-completed stage and, if it fails,
        try to fix it automatically before pulling in a human.

        Order: mechanical fixers (ruff --fix, formatters, ...) → re-run gate; if
        clean, commit the fix and advance. Otherwise hand the residual failure
        back to the stage's own agent for a bounded number of inline retries.
        Only once those are exhausted do we fall back to today's behaviour —
        reroute for rework and pause for a human.

        `group_head` names the first step of an agent group whose combined
        end-of-group gate this is (`agent_group_dispatch.settle_group`):
        `stage_def` is then the union of the group's gates, missing union
        evidence fails the gate too, and a failure sends the whole group back
        from its head as one rework round (`_reroute_group`).
        """
        workspace = workspace_for_ticket(self.session, ticket)
        if not workspace:
            # Can't run gates without a workspace; don't wedge the pipeline over it.
            return GateDecision.PASS
        group_evidence = (
            self._missing_evidence_detail(ticket, stage_def, stages) if group_head else ""
        )

        # Missing required evidence is a collect_signals input (stage_verdict),
        # settled by the write-path derive before DONE. It is not an independent
        # GateDecision failure here. Command gates still run.
        result = run_transition_gates(
            self.session,
            profile,
            workspace,
            ticket,
            from_stage=from_stage,
            to_stage=to_stage,
            stage_def=stage_def,
            # How the run's parent capacity lease reaches the gate: one trip to
            # the line per run, a child of it per transition.
            orch_run=orch_run,
        )
        # A stage that has already been rerouted for a gate fix is being
        # re-evaluated after an agent had a go at it. `count_gate_fix_attempts`
        # is the durable record of that, so the attribution costs no new
        # state (lg-workflow-integrity-683).
        record_gate_evaluation(
            self.session,
            self.callbacks,
            ticket,
            orch_run,
            result,
            from_stage=from_stage,
            to_stage=to_stage,
            fix_tier=(
                GateFixTier.AGENT
                if count_gate_fix_attempts(self.session, ticket.id, from_stage)
                else GateFixTier.NONE
            ),
        )
        if not result.ok:
            if result.outcome is not None and result.outcome.reached_no_verdict:
                # The gate could not run — a hung command, a binary not on
                # PATH, a capacity line that stopped moving. That is a fact
                # about the machine, and handing it to the stage's own agent
                # buys a full CLI run that cannot possibly fix it, then re-runs
                # a stage that already passed. Parked as a harness block that
                # says so (the default pointer read "gate failed", which
                # classified as WORK: lg-machine-resource-2112), and the gate
                # alone re-run once the machine is clear (lg-tickets-reach-2977).
                self._park_on_unrun_gate(
                    ticket, orch_run, from_stage, clean_gate_detail(result), result.outcome
                )
                return GateDecision.BLOCKED
            detail = clean_gate_detail(result)
        else:
            detail = ""
        detail = _joined_detail(detail, group_evidence)
        if not detail:
            return GateDecision.PASS

        # Gate failed. First, let mechanical fixers have a go — these clear the
        # "basic problems" (imports, formatting, trivial lint) with no agent run.
        if profile.gates.autofix_commands:
            # Measured before the fixers run, so what they changed can be told
            # apart from what was already dirty (lg-workflow-integrity-850).
            repo_root = resolve_ticket_root(self.session, ticket, workspace)
            footprint = take_fixer_footprint(repo_root)
            autofix = run_gate_autofix(
                self.session,
                profile,
                workspace,
                ticket,
                from_stage=from_stage,
                to_stage=to_stage,
                stage_def=stage_def,
            )
            if autofix.ran:
                # Recorded, not just re-checked: a fixer clearing a gate used to
                # produce no event at all, so the log read "failed" and stopped
                # (lg-workflow-integrity-683).
                residual = run_and_record_gates(
                    self.session,
                    self.callbacks,
                    ticket,
                    orch_run,
                    profile,
                    workspace,
                    stage_def,
                    from_stage=from_stage,
                    to_stage=to_stage,
                    fix_tier=GateFixTier.MECHANICAL,
                )
                if not residual and not group_evidence:
                    self._commit_autofix(
                        ticket, from_stage, autofix.output, repo_root=repo_root, before=footprint
                    )
                    return GateDecision.PASS
                detail = _joined_detail(residual, group_evidence)

        return self._decide_unfixed_gate_failure(
            ticket, instance, stages, orch_run, profile, from_stage, detail, group_head=group_head
        )

    def _decide_unfixed_gate_failure(
        self,
        ticket: Ticket,
        instance: WorkflowInstance,
        stages: list[WorkflowStageDef],
        orch_run: OrchestrationRun,
        profile: OrchestrationProfile,
        from_stage: str,
        detail: str,
        *,
        group_head: str = "",
    ) -> GateDecision:
        """Who should look at a gate failure the fixers could not clear.

        Four answers, in order of how much they cost: nobody on this ticket
        (the failure is not its work), a retry of the gate alone (it could not
        run), the stage's own agent (bounded retries), or a human at the end.
        """
        # A gate that graded nothing has not found a defect, so there is nothing
        # for an agent to fix. Rerouting one spends a bounded retry handing the
        # stage's agent a message that says "fix these issues" and then names
        # none, and no turn can converge on the causes — they are environmental
        # (a worktree left `core.bare`, an unborn HEAD, a base ref that no
        # longer resolves). Parked for a retry of the gate alone, before the
        # attribution split below, which reads paths this output does not carry.
        if gate_could_not_examine(detail):
            self._park_on_unrun_gate(ticket, orch_run, from_stage, detail, GateOutcome.FAILED)
            return GateDecision.BLOCKED

        # A worktree-scoped gate reads the whole tree, so it can fail on a file
        # another ticket left uncommitted beside this one — and rerouting for
        # that asks an agent to fix code it never wrote. Only a confident
        # disagreement diverts: the gate named paths, this ticket recorded
        # paths, they do not overlap, and they are in different parts of the
        # tree. Anything less is UNKNOWN and takes the path below unchanged,
        # because the ticket's own side is empty far more often than not
        # (lg-workflow-integrity-406).
        partition = partition_gate_output(
            gate_output=detail,
            ticket_paths=set(self._ticket_changed_paths(ticket)),
        )
        if partition.attribution is GateFaultAttribution.FOREIGN:
            # Record it loudly and let the ticket through. Blocking here was the
            # first answer (lg-workflow-integrity-452) and it was too narrow a
            # reading: FOREIGN means the violation is somewhere this ticket is
            # not working at all, so it is not one ticket that stalls but every
            # ticket crossing this gate until somebody cleans up. Charging a
            # blameless ticket for another's uncommitted file is the same defect
            # as the reroute this replaced, only quieter (-404).
            self._record_foreign_gate_failure(ticket, from_stage, detail, partition)
            offending = ", ".join(sorted(partition.foreign_paths))
            excuse_failed_gates(self.session, ticket, why=f"not this ticket's files: {offending}")
            return GateDecision.PASS

        if partition.is_mixed:
            # Some of this failure is the ticket's and some is not. Remediate on
            # its own share only — an agent handed a foreign violation alongside
            # its own spends the turn explaining it cannot act on one of them.
            self._record_foreign_gate_failure(
                ticket, from_stage, partition.foreign_detail, partition
            )
            detail = partition.in_scope_detail or detail

        if group_head:
            # A combined end-of-group gate: the group goes back as one unit,
            # charged once to the rework cap and never to a member's gate-fix budget.
            return self._reroute_group(
                ticket,
                instance,
                stages,
                orch_run,
                head=group_head,
                from_stage=from_stage,
                detail=detail,
            )

        # Route back to the stage's own agent with the gate errors in context,
        # up to a bounded number of tries — counted durably (see
        # count_gate_fix_attempts) so the budget can't be refreshed just by
        # starting a new orchestration run.
        attempts = count_gate_fix_attempts(self.session, ticket.id, from_stage)
        if (
            profile.gates.autofix_agent_fallback
            and attempts < profile.gates.autofix_max_agent_attempts
        ):
            self._reroute_for_agent_fix(ticket, instance, stages, orch_run, from_stage, detail)
            return GateDecision.REROUTED

        # The retries are spent: the repair agent gets its one turn on the gate
        # failure, and a person after that.
        self._block_after_gate_failure(
            ticket,
            orch_run,
            from_stage,
            detail,
            agent_passes=profile.gates.autofix_agent_fallback,
        )
        return GateDecision.REROUTED if repair_pinned(ticket, from_stage) else GateDecision.BLOCKED

    def _reroute_group(
        self,
        ticket: Ticket,
        instance: WorkflowInstance,
        stages: list[WorkflowStageDef],
        orch_run: OrchestrationRun,
        *,
        head: str,
        from_stage: str,
        detail: str,
    ) -> GateDecision:
        """Send an agent group back from its head after its combined gate failed.

        One rework feedback row, addressed to the head, counted once against
        `MAX_REWORK_REROUTES`; at the cap (or when the finding repeats) the
        ticket blocks and a REWORK_PAUSE is filed. No per-step gate-failure
        artifact is written, so no member's gate-fix budget is charged; the
        evaluation itself is already on the Timeline (`record_gate_evaluation`).
        """
        stop = record_reroute_exhausts_budget(
            self.session,
            ticket,
            target_stage=head,
            from_stage=from_stage,
            context=(
                f"The combined end-of-group gate after '{from_stage}' failed; the group from "
                f"'{head}' is sent back as one unit.\n\n{detail}"
            ),
        )
        if stop is not ReworkStopReason.NONE:
            reason = _group_pause_reason(
                stop, head, rework_reroute_count(self.session, ticket, head)
            )
            self.callbacks.pause_for_rework_decision(
                orch_run, ticket, stage_key=from_stage, target_stage=head, message=reason
            )
            return GateDecision.BLOCKED
        apply_stage_route(
            ticket,
            instance,
            stages,
            self.orch._resolve_transitions(ticket),
            from_key=from_stage,
            outcome="reject",
            next_stage_key=head,
            blocking_issues=(
                f"The combined gate for the group from '{head}' failed. Fix these issues across "
                f"the group's steps and report `pass`:\n\n{detail}"
            ),
            orch_run=orch_run,
        )
        self.session.add(ticket)
        self.session.add(instance)
        self.session.commit()
        return GateDecision.REROUTED

    def _ticket_changed_paths(self, ticket: Ticket) -> list[str]:
        """Every path this ticket's runs have touched.

        Union across runs because a gate fires after several stages have each
        left work in the tree, and the fix belongs with the work that provoked
        it. Paths no run recorded are someone else's and stay uncommitted.
        """
        return sorted(all_recorded_paths(self.session, ticket))

    def _commit_autofix(
        self,
        ticket: Ticket,
        from_stage: str,
        output: str,
        *,
        repo_root: Path,
        before: FixerFootprint,
    ) -> None:
        """Commit the mechanical fixer diff onto the ticket branch, and report it.

        A first-class commit rather than an uncommitted working-tree change, and
        every way it can fall short is said out loud: a commit git refused, and
        fixer edits that could not be attributed to the ticket. Only "the fixers
        changed nothing that needed committing" stays quiet.
        """
        outcome = commit_fixer_changes(
            repo_root,
            before,
            recorded=self._ticket_changed_paths(ticket),
            message=f"chore({from_stage}): auto-fix static-analysis gate [{ticket.external_id}]",
        )
        if outcome.error:
            self._report_uncommitted_autofix(ticket, from_stage, output, repo_root, outcome)
            return
        if outcome.left_uncommitted or outcome.attribution_unknown:
            logger.warning(
                "auto-fix for %s (%s) left fixer edits uncommitted in %s: %s%s",
                ticket.external_id,
                from_stage,
                repo_root,
                ", ".join(outcome.left_uncommitted) or "-",
                " (the tree could not be read before the fixers ran)"
                if outcome.attribution_unknown
                else "",
            )
        if outcome.committed or outcome.left_uncommitted or outcome.attribution_unknown:
            self._attach_autofix_artifact(ticket, from_stage, output, outcome)

    def _attach_autofix_artifact(
        self, ticket: Ticket, from_stage: str, output: str, outcome: AutofixCommit
    ) -> None:
        title = (
            f"Auto-fixed static-analysis gate — {from_stage}"
            if outcome.committed
            else f"Auto-fix not committed — {from_stage}"
        )
        rows = [
            {"k": "Stage", "v": from_stage},
            {"k": "Message", "v": output or "Mechanical fixers cleared the transition gate."},
        ]
        if outcome.left_uncommitted:
            rows.append(
                {
                    "k": "Left uncommitted",
                    "v": "Fixer edits to files that were already changed and belong to no "
                    "run of this ticket: " + ", ".join(outcome.left_uncommitted),
                }
            )
        if outcome.attribution_unknown:
            rows.append(
                {
                    "k": "Attribution",
                    "v": "The tree could not be read before the fixers ran; only paths this "
                    "ticket's runs recorded were committed.",
                }
            )
        self.callbacks.attach_artifact(
            ticket, kind=ArtifactKind.CONTEXT, title=title, content={"title": title, "rows": rows}
        )

    def _report_uncommitted_autofix(
        self,
        ticket: Ticket,
        from_stage: str,
        output: str,
        repo_root: Path,
        outcome: AutofixCommit,
    ) -> None:
        """git refused the commit: the gate passed on a tree whose fix is not on the branch."""
        logger.warning(
            "auto-fix for %s (%s) cleared the gate but was not committed in %s: %s",
            ticket.external_id,
            from_stage,
            repo_root,
            outcome.error,
        )
        paths = ", ".join(outcome.left_uncommitted) or "none recorded"
        self.callbacks.attach_artifact(
            ticket,
            kind=ArtifactKind.ERROR,
            title=f"Auto-fix not committed — {from_stage}",
            content={
                "message": (
                    "Mechanical fixers cleared the transition gate, but committing their "
                    f"changes failed, so the fix is not on the ticket's branch.\n\n"
                    f"git said: {outcome.error}\n\nUncommitted fixer edits: {paths}\n\n"
                    f"Fixer output:\n{output or '(none)'}"
                ),
                "run_code": "",
                "agent_id": "",
                "stage_key": from_stage,
                "command": "git commit",
            },
        )

    def _gate_failure_agent(self, detail: str, *, parallel: bool = False) -> str:
        """Who should take a failing gate: "" for the stage's own agent.

        A lint or format failure is the stage's own mess and it can clear it. A
        failing test is a different job — the agent that just declared success is
        the one whose model of the code is wrong, and asking it again tends to
        produce the nearest change that makes the red go away. A parallel stage
        keeps its members: its driver fans out unless the repair agent is pinned.
        """
        return DEBUGGER_AGENT_ID if looks_like_test_output(detail) and not parallel else ""

    def _reroute_for_agent_fix(
        self,
        ticket: Ticket,
        instance: WorkflowInstance,
        stages: list[WorkflowStageDef],
        orch_run: OrchestrationRun,
        from_stage: str,
        detail: str,
    ) -> None:
        """Mechanical fixers couldn't clear the gate. Route back to this stage so
        its agent gets another pass — this time with the gate failure in its
        context — and let the run loop re-run it inline instead of stalling for a
        human. The full gate output still goes to the Timeline tab; blocking_issues
        carries a trimmed, fix-directed copy (capped by apply_stage_route) so the
        re-run agent can actually act on it.
        """
        self.callbacks.attach_artifact(
            ticket,
            kind=ArtifactKind.ERROR,
            title=gate_failure_artifact_title(from_stage),
            content={
                "message": detail,
                "run_code": "",
                "agent_id": "",
                "stage_key": from_stage,
                "command": "",
            },
        )
        stage = next((s for s in stages if s.key == from_stage), None)
        handoff_agent = self._gate_failure_agent(
            detail, parallel=stage is not None and is_parallel_stage(stage)
        )
        if handoff_agent:
            blocking = (
                f"The '{from_stage}' stage reported success, then its tests failed. Find the "
                f"root cause from observed runtime state and fix that — do not delete, skip, "
                f"or loosen a test to get a pass. {GATE_FIX_AUTHORITY} Report `pass` once it is "
                f"green:\n\n{detail}"
            )
        else:
            blocking = (
                f"The '{from_stage}' stage passed its agent but failed the static-analysis gate "
                f"on the way to the next stage, and automatic fixers couldn't resolve it. "
                f"{GATE_FIX_AUTHORITY} Fix these issues and report `pass`:\n\n{detail}"
            )
        apply_stage_route(
            ticket,
            instance,
            stages,
            self.orch._resolve_transitions(ticket),
            from_key=from_stage,
            outcome="reject",
            next_stage_key=from_stage,
            next_agent=handoff_agent,
            blocking_issues=blocking,
            orch_run=orch_run,
        )
        # `blocking_issues` is blanked when the retry is dispatched, before its
        # prompt is rendered; this copy is the one the retry reads.
        record_gate_fix_brief(self.session, ticket, stage_key=from_stage, brief=blocking)
        self.session.add(ticket)
        self.session.add(instance)
        self.session.commit()

    def _record_foreign_gate_failure(
        self,
        ticket: Ticket,
        from_stage: str,
        detail: str,
        partition: GatePartition,
    ) -> None:
        """Write down a gate failure this ticket did not cause, and move on.

        Nothing this ticket's agent can do changes a file it does not own, so
        rerouting cannot converge — that was the finding behind
        lg-workflow-integrity-452, and it still holds. What changed is the
        conclusion drawn from it. Blocking for a human made the debt somebody's
        problem immediately, but it made it *every* passing ticket's problem:
        one uncommitted file in a shared tree stops the queue.

        So the debt is recorded as an error artifact naming the offending files
        and the exact command that found them, and the ticket advances. The
        finding stays visible without a blameless ticket paying for it.
        """
        offending = ", ".join(sorted(partition.foreign_paths)) or "(none reported)"
        share = (
            "Some of the paths this gate named belong to other work"
            if partition.is_mixed
            else f"None of the paths this gate named belong to {ticket.external_id}"
        )
        self.callbacks.attach_artifact(
            ticket,
            kind=ArtifactKind.ERROR,
            title=foreign_gate_failure_artifact_title(from_stage),
            content={
                "message": (
                    f"{detail}\n\n"
                    f"Attribution: {share}. Offending paths: {offending}. This is a fault in "
                    "the surroundings — most often another ticket's uncommitted work in a "
                    "shared tree — so it was not routed to this ticket's agent, which cannot "
                    "fix a file it does not own, and it did not block this ticket. It remains "
                    "real: re-run the command below against a clean tree to clear it."
                ),
                "run_code": "",
                "agent_id": "",
                "stage_key": from_stage,
                "command": partition.command,
            },
        )

    def _park_on_unrun_gate(
        self,
        ticket: Ticket,
        orch_run: OrchestrationRun,
        from_stage: str,
        detail: str,
        outcome: GateOutcome,
    ) -> None:
        """The gate never ran: park the stage for a retry of the gate alone.

        Blocked as HARNESS with no repair turn (there was nothing to repair),
        under words that say it retries by itself and when it stops. The gate's
        output is filed under its own title, which neither spends the gate-fix
        budget nor settles the owed gate the retry runs (`unrun_gate_park`).
        `unrun_gate_resume` re-runs it once the machine is clear.
        """
        budget = unrun_gate_budget(self.session, ticket, from_stage)
        self.callbacks.attach_artifact(
            ticket,
            kind=ArtifactKind.ERROR,
            title=unrun_gate_artifact_title(from_stage),
            content={
                "message": detail,
                "run_code": "",
                "agent_id": "",
                "stage_key": from_stage,
                "command": "",
            },
        )
        logger.warning(
            "%s: the gate at '%s' could not run (%s); parked for a retry of the gate alone "
            "(%d of %d retries spent): %s",
            ticket.external_id,
            from_stage,
            outcome.value,
            budget.spent,
            budget.limit,
            detail[:300],
        )
        self.callbacks.block_ticket(
            orch_run,
            ticket,
            origin=BlockOrigin.CONTROL_PLANE,
            repair=RepairPolicy.withheld(GATE_DID_NOT_RUN_REASON),
            stage_key=from_stage,
            message=unrun_gate_summary(from_stage, outcome, budget),
            declared=BlockKind.HARNESS,
        )

    def _block_after_gate_failure(
        self,
        ticket: Ticket,
        orch_run: OrchestrationRun,
        from_stage: str,
        detail: str,
        *,
        agent_passes: bool = False,
    ) -> None:
        """Automatic fixes are exhausted: block the ticket, offering its repair turn.

        A gate that ran and found a defect gives the repair agent its one turn,
        briefed with the gate's output, when the profile allows agent passes on a
        failing gate (`agent_passes`); the caller sees `repair_pinned` and re-runs
        the stage. A gate that could not run never reaches here: it is parked
        (`_park_on_unrun_gate`).

        The raw gate output goes to the Timeline tab; blocking_issues, rendered
        directly in the workflow pane, keeps its opening words and points at the
        rest rather than holding a wall of text.

        This used to reroute the stage back to itself and end the orchestration
        SUCCEEDED, which suits a failure another automatic pass will clear
        (`_reroute_for_agent_fix` is that path). Here no pass remains, so the
        reroute left a ticket in progress that nothing would run, behind a run
        reporting success: lg-milestone-that-1216 sat at triage like that after
        eight failed gate runs (2026-10-23). Blocking says what happened, and a
        requeue starts the stage again.
        """
        self.callbacks.attach_artifact(
            ticket,
            kind=ArtifactKind.ERROR,
            title=gate_failure_artifact_title(from_stage),
            content={
                "message": detail,
                "run_code": "",
                "agent_id": "",
                "stage_key": from_stage,
                "command": "",
            },
        )
        self.callbacks.block_ticket(
            orch_run,
            ticket,
            origin=BlockOrigin.CONTROL_PLANE,
            repair=_gate_repair_policy(from_stage, detail, agent_passes=agent_passes),
            stage_key=from_stage,
            # The gate's own words lead: "the gate failed" alone sent the
            # operator to the Timeline tab for every block (lg-tickets-reach-2976).
            message=inline_block_reason(
                f"Transition gate failed at '{from_stage}': {detail}", from_stage
            ),
            # The gate ran and found a defect in the work.
            declared=BlockKind.WORK,
        )


def _gate_repair_policy(from_stage: str, detail: str, *, agent_passes: bool) -> RepairPolicy:
    """Whether a gate failure that blocked gets the repair agent's turn, briefed."""
    if not agent_passes:
        return RepairPolicy.withheld(
            "agent passes on a failing gate are turned off for this workspace "
            "(gates.autofix_agent_fallback), so the block goes to a person"
        )
    return RepairPolicy.offer(
        brief=(
            f"The transition gate out of '{from_stage}' still fails after its automatic "
            f"fixes and agent retries. {GATE_FIX_AUTHORITY}\n\n{detail}"
        )
    )


def _joined_detail(*parts: str) -> str:
    """The non-empty failure details, one paragraph each."""
    return "\n\n".join(part for part in parts if part)


def _group_pause_reason(stop: ReworkStopReason, head: str, count: int) -> str:
    """Why a group's rework loop stopped for a person."""
    if stop is ReworkStopReason.STUCK:
        return (
            f"Rework loop: agent group from '{head}' is not converging: the same combined-gate "
            "finding against the same commit twice running. Paused for a human — see the "
            "accumulated rework feedback."
        )
    if stop is ReworkStopReason.TICKET_BUDGET:
        return (
            f"Rework loop: this ticket has been sent back more than {MAX_TICKET_REROUTES} times "
            f"across its stages, most recently to the agent group from '{head}'. Paused for a "
            "human — see the accumulated rework feedback."
        )
    return (
        f"Rework loop: agent group from '{head}' has been rerouted {count}× without passing "
        "its combined gate. Paused for a human — see the accumulated rework feedback."
    )
