import json
import logging
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from loregarden.agents.ancestor_documents_context import HEADING as ANCESTOR_DOCUMENTS_HEADING
from loregarden.agents.ancestor_documents_context import (
    build_ancestor_documents_context,
    build_every_turn_documents_context,
)
from loregarden.agents.cli_adapters import (
    resolve_cli_invocation,
    resolve_terminal_handoff_invocation,
)
from loregarden.agents.cli_invocation import CliInvocation
from loregarden.agents.control_plane_docs import point_at_staged_docs, stage_control_plane_docs
from loregarden.agents.evidence_context import full_suite_producer_note, ticket_evidence_ledger
from loregarden.agents.executors.agent_spawn import AgentSpawnError
from loregarden.agents.executors.dirty_checkout import park_on_dirty_checkout
from loregarden.agents.executors.dispatch_warnings import (
    warn_before_run,
)
from loregarden.agents.executors.pre_dispatch_checks import park_unless_fit_to_run
from loregarden.agents.executors.prompt_briefing import inherited_context
from loregarden.agents.executors.prompt_reports import (
    report_prompt_truncations,
    report_unconsumed_context,
    report_unresolved_thresholds,
)
from loregarden.agents.executors.prompt_size import record_prompt_size
from loregarden.agents.executors.raised_run import settled_on_raise
from loregarden.agents.executors.rework_round import prepare_round, run_round
from loregarden.agents.executors.run_evidence import (
    record_finished_run_evidence,
    record_run_evidence,
    run_context_artifacts,
    run_paths_before,
)
from loregarden.agents.executors.stage_turn import spawn_stage_turn
from loregarden.agents.finish_checks_context import HEADING as FINISH_CHECKS_HEADING
from loregarden.agents.finish_checks_context import build_finish_checks_context
from loregarden.agents.group_context import build_group_steps_block
from loregarden.agents.mcp_context import (
    CONTROL_PLANE_MODULE_CAP,
    MEMORY_PROTOCOL_MODULE_CAP,
    UI_PRIMITIVES_MODULE_CAP,
    build_mcp_run_context,
    load_loregarden_mcp_doc,
    load_memory_protocol_doc,
    load_stage_report_contract_doc,
    load_ui_primitives_doc,
    resolve_control_plane_transport,
)
from loregarden.agents.plan_context import (
    SYNTHESIS_SKILL,
    build_plan_context,
    build_plan_synthesis_context,
)
from loregarden.agents.prompt_blocks import (
    AGENT_ROLE_HEADING,
    ROLE_BODY_CAP,
    ProducedValue,
    PromptTruncation,
    no_diff_body,
    raw_block,
    titled_block,
    unconsumed_producer_values,
)
from loregarden.agents.registry import get_agent
from loregarden.agents.review_directive_context import HEADING as REVIEW_DIRECTIVE_HEADING
from loregarden.agents.review_directive_context import build_review_directive_context
from loregarden.agents.self_check import HEADING as SELF_CHECK_HEADING
from loregarden.agents.self_check import build_self_check_context
from loregarden.agents.sibling_claims_context import HEADING as SIBLING_CLAIMS_HEADING
from loregarden.agents.sibling_claims_context import build_sibling_claims_context
from loregarden.agents.stage_context import build_orchestration_context, turn_context_lines
from loregarden.agents.stage_digest import stage_digest_for
from loregarden.agents.verified_locations_context import HEADING as VERIFIED_LOCATIONS_HEADING
from loregarden.agents.verified_locations_context import build_verified_locations_context
from loregarden.agents.verify_context import build_verify_context
from loregarden.config import settings
from loregarden.models.domain import (
    AgentRun,
    ContractAudience,
    MemoryBriefingAssembly,
    RunStatus,
    Ticket,
    WorkflowStageDef,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.acceptance_criteria import load_criteria
from loregarden.services.agent_group_runs import group_run_env
from loregarden.services.agent_rules.checks import command_check_env, given_checks
from loregarden.services.branch_takes_target import MergeTurnSeat
from loregarden.services.cli_settings import get_ticket_orchestration_runtime
from loregarden.services.code_map import code_map_reference
from loregarden.services.compatibility_posture import resolve_compatibility_posture
from loregarden.services.dispatch_key import executed_once
from loregarden.services.exit_action_dispatch import assign_dispatch_exit_actions
from loregarden.services.finding_bar import is_judging
from loregarden.services.git.git_boundary import read_boundary, stamp_run_boundary
from loregarden.services.git.git_branch import ensure_ticket_branch
from loregarden.services.handoff_tree_status import (
    HandoffTreePreparationError,
    PreparedTree,
)
from loregarden.services.orchestration import OrchestrationService
from loregarden.services.orchestration_profile import ProfileUnreadableError
from loregarden.services.plan_recheck import build_plan_recheck
from loregarden.services.preflight_ledger import PreflightLedger
from loregarden.services.primary_checkout import DirtyPrimaryCheckoutError
from loregarden.services.provider_fallback import (
    RuntimeChoice,
    choice_for_run,
    stamp_provider_switch,
)
from loregarden.services.recorded_paths import ticket_recorded_paths
from loregarden.services.rework_resume import plan_rework_resume
from loregarden.services.runs.run_errors import (
    RunTimeout,
    agent_timeout_message,
)
from loregarden.services.runs.run_failure import (
    CHECKOUT_FAILED_PREFIX,
    RUN_SETUP_FAILED_PREFIX,
    SPAWN_FAILED_PREFIX,
    UNKNOWN_AGENT_PREFIX,
    UNKNOWN_WORKSPACE_PREFIX,
    WORKSPACE_MISSING_PREFIX,
)
from loregarden.services.runs.run_log_stream import RunLogStreamer, streams_partial_output
from loregarden.services.spec_snapshot import stamp_run_spec
from loregarden.services.studio_agent_prompt import build_studio_prompt_sections
from loregarden.services.studio_routing import VERIFY_STAGE_TYPE
from loregarden.services.symbol_map import refresh_at_run_entry
from loregarden.services.target_branch import TargetBranchError, resolve_target_branch
from loregarden.services.thresholds.interpolate import (
    UnresolvedThreshold,
    resolve_placeholders,
)
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tickets.ticket_worktree import resolve_execution_root, resolve_ticket_root
from loregarden.services.workspace_paths import (
    resolve_agent_context_dir,
    resolve_workspace_root,
)
from loregarden.services.worktree_snapshot import TreeSnapshot, read_tree
from loregarden.skills.registry import (
    SkillNotFoundError,
    get_skill,
    skill_prompt_block,
    skill_search_dirs,
)
from sqlmodel import Session

logger = logging.getLogger(__name__)

# A run's configured timeout is treated as an *idle* budget — the longest the
# agent may go producing no output before it is presumed hung and killed (the
# same moment the old fixed wall-clock deadline would have fired). As long as it
# keeps streaming, it may run until an absolute ceiling of this multiple of that
# budget, so a long-but-progressing test run is no longer killed mid-progress
# while a chatty runaway is still bounded.


def _stage_phrase(run: AgentRun) -> str:
    """How a refusal names the stage whose slot is wrong.

    ``agent_runs.stage_key`` is free text with a ``""`` column default, and a
    run opened outside the workflow cursor can carry an unusable one. ``stage
    ""`` names nothing and reads as a bug in the message rather than a fact
    about the stage, so the name is dropped rather than a new field plumbed in
    to replace it.
    """
    return f'stage "{run.stage_key}"' if run.stage_key.strip() else "this stage"


def _unknown_agent_message(run: AgentRun, ticket: Ticket) -> str:
    """Why this stage cannot be handed over, and what to fix, in one sentence.

    Composed here rather than at the two raise sites that need it
    (``render_stage_prompt`` and ``prepare_terminal_handoff``) because the
    operator cannot tell which entry point answered them — the external harness
    reaches the first, the terminal route the second, and both land in the same
    toast and the same ``agent_runs.stderr``. Two copies of the f-string drift;
    these two had already drifted. Module-level and not a method because
    ``CliAgentExecutor`` is near the organization gate's ``MAX_CLASS_LINES``.

    The blank arm is the case this installation has actually produced: of 3063
    ``agent_runs`` exactly one carried a non-tree handoff message, and its whole
    text was ``Unknown agent: `` with nothing after the colon. ``.strip()``
    rather than a truthiness test, because ``names agent "   "`` is that
    dangling colon with quotes round it.
    """
    stage = _stage_phrase(run)
    if not run.agent_id.strip():
        return (
            f"{ticket.external_id}: {stage} records no agent, so there is nothing "
            "to run — pick its agent in Workflow Studio."
        )
    return (
        f'{ticket.external_id}: {stage} names agent "{run.agent_id}", not in the '
        "agent registry — pick its agent in Workflow Studio."
    )


def _missing_workspace_message(ticket: Ticket) -> str:
    """The ticket points at a workspace row that is not there.

    ``workspace_id`` is the actionable identifier and it goes last: a
    36-character UUID does not fit inside the 160-prose-character budget beside
    the other facts in any order, so it takes the place the clamp eats — and it
    is the one fact recoverable from the ticket row itself.
    """
    return (
        f"{ticket.external_id}: this ticket's workspace row is missing, so no repo can "
        f"be resolved — re-point the ticket at a workspace "
        f"(workspace_id {ticket.workspace_id})."
    )


def _missing_repo_path_message(ticket: Ticket, workspace: Workspace, workspace_root: Path) -> str:
    """The workspace's repo path is not there, or is there but is not a directory.

    Both arms exist because `not workspace_root.is_dir()` is also true for a
    regular file, a symlink to one, or a socket at that path — and "does not
    exist" is false in its only diagnostic clause for every one of those, so an
    operator who checks the path finds it there and looks for the wrong fix.
    The path goes last for the same reason the tree sentence puts it last: it is
    70-130 characters on its own, so the four facts do not fit in four lines in
    any order, and the fact the clamp eats must be the recoverable one — which
    is this, from the workspace settings the sentence sends the operator to.
    """
    if workspace_root.exists():
        return (
            f"{ticket.external_id}: workspace {workspace.slug}'s repo path is not a "
            f"directory — fix it in workspace settings: {workspace_root}."
        )
    return (
        f"{ticket.external_id}: workspace {workspace.slug}'s repo path does not exist — "
        f"fix it in workspace settings: {workspace_root}."
    )


class CliAgentExecutor:
    """Spawn local CLI agents via subprocess."""

    def __init__(
        self, session: Session, *, preflight_ledger: PreflightLedger | None = None
    ) -> None:
        self.session = session
        self.orchestration = OrchestrationService(session)
        # One per orchestration run: the executor serving a run, and the
        # parallel workers it lends this to, check the repository's shape once.
        self.preflight_ledger = preflight_ledger or PreflightLedger()

    @executed_once
    @settled_on_raise
    def execute(
        self,
        run: AgentRun,
        ticket: Ticket,
        *,
        advance_workflow: bool = True,
        skip_git_branch: bool = False,
    ) -> AgentRun:
        agent = get_agent(run.agent_id)
        if not agent:
            return self.orchestration.complete_run(
                run,
                status=RunStatus.FAILED,
                stderr=f"{UNKNOWN_AGENT_PREFIX}{run.agent_id}",
                advance_workflow=advance_workflow,
            )

        workspace = workspace_for_ticket(self.session, ticket)
        if not workspace:
            return self.orchestration.complete_run(
                run,
                status=RunStatus.FAILED,
                stderr=f"{UNKNOWN_WORKSPACE_PREFIX}{ticket.id}",
                advance_workflow=advance_workflow,
            )

        agent_context_dir = resolve_agent_context_dir(workspace)
        workspace_root = resolve_workspace_root(workspace)
        if not workspace_root.is_dir():
            return self.orchestration.complete_run(
                run,
                status=RunStatus.FAILED,
                stderr=f"{WORKSPACE_MISSING_PREFIX}{workspace_root}",
                advance_workflow=advance_workflow,
            )

        repo_root, stopped = self._prepare_tree(
            run,
            ticket,
            workspace,
            workspace_root=workspace_root,
            skip_git_branch=skip_git_branch,
            advance_workflow=advance_workflow,
        )
        if stopped is not None:
            return stopped

        stage_def = self._resolve_stage_def(ticket, run)
        ticket_runtime = get_ticket_orchestration_runtime(ticket)

        # One read serves the run's git boundary and the evidence ledger:
        # nothing between here and the agent's start touches the tree. What the
        # run inherited is read back off its own row afterwards
        # (`run_paths_before`), so the reattaching path and this one give one
        # answer rather than two.
        before = read_tree(repo_root)

        parked = self._record_and_check_boundary(
            run, ticket, workspace, repo_root=repo_root, before=before
        )
        if parked is not None:
            return parked

        # Where the run's tree is actually known. `start_orchestration_run`
        # runs BEFORE the worktree is cut, so a refresh there would map the
        # primary checkout while every stage of this run reads a worktree with
        # no row at all. No try/except: `refresh_at_run_entry` never raises,
        # and a guard here would read as a promise that relaxes its contract.
        refresh_report = refresh_at_run_entry(self.session, workspace.id, repo_root, tree=before)

        choice = choice_for_run(self.session, run, workspace, ticket_runtime.cli_adapter)
        stamp_provider_switch(self.session, run, choice)
        try:
            prompt = self._build_prompt(
                ticket,
                run,
                agent,
                agent_context_dir,
                workspace,
                stage_def,
                assembly_source=MemoryBriefingAssembly.DISPATCH,
                tree=before,
                choice=choice,
            )
            record_prompt_size(self.session, run, prompt)
            stamp_run_spec(self.session, run, ticket)
        except SkillNotFoundError as exc:
            return self.orchestration.complete_run(
                run,
                status=RunStatus.FAILED,
                stderr=f"{RUN_SETUP_FAILED_PREFIX}{exc}",
                advance_workflow=advance_workflow,
            )
        with tempfile.TemporaryDirectory(prefix="loregarden-run-") as tmp:
            prompt_file = Path(tmp) / "prompt.md"
            prompt_file.write_text(prompt, encoding="utf-8")

            try:
                invocation = resolve_cli_invocation(
                    agent_id=run.agent_id,
                    prompt=prompt,
                    prompt_file=prompt_file,
                    skill_name=run.skill_name,
                    workspace_root=repo_root,
                    workspace=workspace,
                    ticket_adapter=ticket_runtime.cli_adapter,
                    ticket_claude_model=ticket_runtime.claude_model,
                    ticket_cursor_model=ticket_runtime.cursor_model,
                    ticket_codex_model=ticket_runtime.codex_model,
                    ticket_lmstudio_model=ticket_runtime.lmstudio_model,
                    ticket_opencode_model=ticket_runtime.opencode_model,
                    ticket_claude_effort=ticket_runtime.claude_effort,
                    ticket_cursor_effort=ticket_runtime.cursor_effort,
                    ticket_lmstudio_effort=ticket_runtime.lmstudio_effort,
                    ticket_opencode_effort=ticket_runtime.opencode_effort,
                    stage_model=stage_def.model if stage_def else "",
                    agent_model=agent.get("default_model", ""),
                    run_id=run.id,
                    workspace_slug=workspace.slug,
                    granted_tools=agent.get("mcp_tools") or [],
                    db_session=self.session,
                    selected_adapter=choice.adapter,
                    fallback_model=choice.model,
                    fallback_effort=choice.effort,
                )
            except ValueError as exc:
                return self.orchestration.complete_run(
                    run,
                    status=RunStatus.FAILED,
                    stderr=f"{RUN_SETUP_FAILED_PREFIX}{exc}",
                    advance_workflow=advance_workflow,
                )

            # The stop hook reads it: a group turn ends only once its last step is reported.
            # `rule_command_guard` reads the other: the commands this run's own checks refuse.
            invocation.env.update(
                group_run_env(run)
                | command_check_env(given_checks(self.session, run), str(repo_root))
            )
            plan, first = prepare_round(
                self.session,
                run,
                plan_rework_resume(
                    self.session,
                    ticket,
                    run,
                    adapter=invocation.adapter,
                    repo_root=repo_root,
                    # Only here, not in turn_context_lines: those also feed the
                    # fresh prompt, which already carries every document once.
                    turn_context=lambda: "\n\n".join(
                        part
                        for part in (
                            "\n".join(turn_context_lines(self.session, ticket, run, stage_def)),
                            build_every_turn_documents_context(self.session, ticket),
                        )
                        if part
                    ),
                ),
                invocation,
            )
            run.command = " ".join(first.argv)
            self.session.add(run)
            self.session.commit()

            streamer = RunLogStreamer(
                run_id=run.id,
                ticket_id=ticket.id,
                run_code=run.run_code,
                agent_id=run.agent_id,
                skill_name=run.skill_name,
                partial_output=streams_partial_output(invocation.argv),
            )
            streamer.start(run.command)
            warn_before_run(
                streamer=streamer,
                run=run,
                agent=agent,
                workspace=workspace,
                ticket_runtime=ticket_runtime,
                stage_def=stage_def,
                invocation=invocation,
                refresh_report=refresh_report,
            )

            timeout = (
                run.timeout_override_seconds
                if run.timeout_override_seconds is not None
                else agent.get("timeout", 120)
            )
            try:

                def spawn(turn: CliInvocation, text: str, stem: str) -> tuple[str, str, RunStatus]:
                    return spawn_stage_turn(
                        self.session,
                        run,
                        ticket,
                        turn,
                        prompt=text,
                        stem=stem,
                        repo_root=repo_root,
                        timeout=timeout,
                        streamer=streamer,
                    )

                turn = run_round(
                    self.session,
                    run,
                    plan=plan,
                    invocation=invocation,
                    first=first,
                    prompt=prompt,
                    spawn=spawn,
                    streamer=streamer,
                )
                stdout, stderr, status = turn.stdout, turn.stderr, turn.status

                streamer.finalize(status=status, stderr=stderr)
                record_finished_run_evidence(
                    self.session,
                    run,
                    repo_root=repo_root,
                    paths_before=run_paths_before(run),
                    stdout=stdout,
                    invocation=turn.invocation,
                )
                artifacts = run_context_artifacts(ticket, run, status)
                completed = self.orchestration.complete_run(
                    run,
                    status=status,
                    stdout=stdout,
                    stderr=stderr,
                    artifacts=artifacts,
                    advance_workflow=advance_workflow,
                )
                self._touch_ticket_agent(ticket, agent.get("name", run.agent_id), status)
                return completed
            except subprocess.TimeoutExpired as exc:
                return self._complete_timed_out_run(
                    run,
                    exc,
                    invocation=invocation,
                    fallback_timeout=timeout,
                    repo_root=repo_root,
                    paths_before=run_paths_before(run),
                    streamer=streamer,
                    advance_workflow=advance_workflow,
                )
            except (OSError, AgentSpawnError) as exc:  # no agent ran: the OS or tmux refused it
                streamer.finalize(status=RunStatus.FAILED, stderr=str(exc))
                return self.orchestration.complete_run(
                    run,
                    status=RunStatus.FAILED,
                    stderr=f"{SPAWN_FAILED_PREFIX}{exc}",
                    advance_workflow=advance_workflow,
                )

    def _complete_timed_out_run(
        self,
        run: AgentRun,
        exc: subprocess.TimeoutExpired,
        *,
        invocation: CliInvocation,
        fallback_timeout: int,
        repo_root: Path,
        paths_before: set[str],
        streamer: RunLogStreamer,
        advance_workflow: bool,
    ) -> AgentRun:
        """Complete a run the agent was killed for exceeding its budget.

        Preserves the work done before the kill: the changed files are recorded
        (so they are scoped to this run's commit rather than lost or swept into
        an unrelated ticket) and the partial stdout is kept for the run log. A
        FAILED run can never advance the stage, so preserving output cannot
        mis-mark the stage done.
        """
        # The print-mode path raises RunTimeout and names its budget; the
        # permission bridge runs one deadline and raises stdlib TimeoutExpired,
        # which carries no kind to read. Foreign exception, not a type switch
        # over our own models.
        # isinstance: narrows RunTimeout | stdlib TimeoutExpired
        kind = exc.kind if isinstance(exc, RunTimeout) else None  # py-org: allow-isinstance
        msg = agent_timeout_message(exc.timeout or fallback_timeout, kind)
        streamer.finalize(status=RunStatus.FAILED, stderr=msg)
        # TimeoutExpired.output is bytes | str | None — a foreign union, not a schema.
        output = exc.output
        # isinstance: stdlib TimeoutExpired.output is bytes|str|None
        partial_stdout = output if isinstance(output, str) else ""  # py-org: allow-isinstance
        # A killed run still touched and read things, and a partial transcript is
        # a partial record rather than no record.
        record_run_evidence(
            self.session,
            run,
            repo_root=repo_root,
            paths_before=paths_before,
            stdout=partial_stdout,
            invocation=invocation,
        )
        return self.orchestration.complete_run(
            run,
            status=RunStatus.FAILED,
            stdout=partial_stdout,
            stderr=msg,
            advance_workflow=advance_workflow,
        )

    def render_stage_prompt(self, run: AgentRun, ticket: Ticket) -> tuple[str, PreparedTree]:
        """The exact prompt a supervised run of this stage would receive, plus its tree.

        Shared by every path that hands a stage to something this process does not
        spawn — a human's terminal, or an external harness driving the ticket over
        MCP. They get the prompt the built-in executor would have used, so their
        results are comparable against a supervised run rather than a different
        experiment.
        """
        agent = get_agent(run.agent_id)
        if not agent:
            raise ValueError(_unknown_agent_message(run, ticket))

        workspace = workspace_for_ticket(self.session, ticket)
        if not workspace:
            raise ValueError(_missing_workspace_message(ticket))

        workspace_root = resolve_workspace_root(workspace)
        agent_context_dir = resolve_agent_context_dir(workspace)
        if not workspace_root.is_dir():
            raise ValueError(_missing_repo_path_message(ticket, workspace, workspace_root))

        # The handed-off tree is the same one the supervised run would use: the
        # ticket's worktree, on its branch, brought up to its target. Checking
        # the branch out in the shared tree instead is what left it half-applied
        # when the handoff was abandoned, and skipping the refresh for a
        # worktree is what handed the operator a base that could not see a
        # prerequisite landed since the tree was cut.
        #
        # `resolve_execution_root` needs the target branch too, to cut a
        # worktree from it, so it is handed the same memo and raises before any
        # `ensure_ticket_branch` call, inside the same handler. The target is
        # resolved against the shared
        # checkout on purpose: resolution writes refs, and refs are shared by
        # every worktree of a repository (lg-milestone-that-779 S3).
        #
        # A git tree is an input this requires, not one it prefers: there is no
        # branch to be on and no target to be brought up to without one, so a
        # non-git execution root surfaces as `ensure_ticket_branch`'s own
        # `ValueError` and reaches the operator as the 400 any other unpreparable
        # tree does.
        #
        # One resolution, through the memo this class already owns: the worktree
        # cut and the refresh's `start_point` are the same question, and the
        # boundary reads the answer a third time for free. The memo is lazy, so
        # a handoff refused before the refresh — an unknown agent above, or a
        # dirty primary checkout inside `resolve_execution_root` — writes no
        # shared ref on its way out (lg-milestone-that-974 AC4).
        once = self._target_branch_once(ticket, workspace, workspace_root=workspace_root)
        try:
            repo_root = resolve_execution_root(
                self.session, run, ticket, workspace, resolve_target=once
            )
            ensure_ticket_branch(
                repo_root,
                ticket,
                session=self.session,
                start_point=once(),
                ignoring=ticket_recorded_paths(self.session, ticket),
                seat=MergeTurnSeat(self.session, workspace, ticket),
            )
        # Three arms, and the order is load-bearing in a way nothing in Python
        # enforces: `DirtyPrimaryCheckoutError` and `HandoffTreePreparationError`
        # are both `ValueError` subclasses, so a bare `except ValueError` above
        # either one swallows it silently.
        #
        # Everything raised from inside this `try` is a tree-preparation failure
        # and earns the tree lead sentence, which is the whole of the
        # classification: the three refusals above it stay plain `ValueError`s,
        # so the default for a failure nobody classified is its own text
        # (lg-milestone-that-975).
        except DirtyPrimaryCheckoutError:
            # The one thing raised in here that is not about the tree. It passes
            # through unwrapped so the park path keeps `.dirty_paths` and its own
            # "Commit, stash or discard" sentence leads.
            raise
        except (TargetBranchError, ProfileUnreadableError, subprocess.CalledProcessError) as exc:
            # This path has no run to fail and no stage to block, so it raises.
            # Both handoff edges render the result: the route maps it to a 400,
            # the MCP dispatcher to an `isError`.
            raise HandoffTreePreparationError(
                f"Could not prepare the tree for {ticket.external_id}: {exc}"
            ) from exc
        except ValueError as exc:
            # `_refresh_onto`'s conflict and the checkout failures. Marked rather
            # than re-worded — the text is carried byte-identical, so git's own
            # merge output still trails the lead sentence the boundary composes.
            raise HandoffTreePreparationError(str(exc)) from exc

        stage_def = self._resolve_stage_def(ticket, run)
        prompt = self._build_prompt(
            ticket,
            run,
            agent,
            agent_context_dir,
            workspace,
            stage_def,
            assembly_source=MemoryBriefingAssembly.RENDER,
        )
        stamp_run_spec(self.session, run, ticket)
        return prompt, PreparedTree(repo_root=repo_root, target_branch=once())

    def prepare_terminal_handoff(
        self, run: AgentRun, ticket: Ticket
    ) -> tuple[CliInvocation, Path | None, PreparedTree]:
        """Build a self-contained CLI invocation for this stage without spawning it.

        Used to hand a stage off to a human's own terminal instead of the app's subprocess
        supervision, which dies if the app server restarts mid-run. The system prompt is
        written to a real file on disk (not inlined into the returned command) since a full
        stage prompt can run tens of KB — pasting that much text directly into a terminal can
        overwhelm some terminals' paste handling. Returns the prompt file's containing
        directory as a cleanup path when one was written (else None), and the tree the
        command will run in — the ticket's worktree, on its branch, brought up to its
        target. The caller cannot re-derive that tree without answering a question that
        has one correct answer twice, and it is what it reports on to the operator.
        """
        agent = get_agent(run.agent_id)
        if not agent:
            raise ValueError(_unknown_agent_message(run, ticket))

        workspace = workspace_for_ticket(self.session, ticket)
        if not workspace:
            raise ValueError(_missing_workspace_message(ticket))

        prompt, tree = self.render_stage_prompt(run, ticket)

        # A handed-off run is still a run against a tree, and the terminal it is
        # pasted into is the surface most likely to be on a stale branch.
        stamp_run_boundary(self.session, run, read_boundary(tree.repo_root))

        prompt_dir = Path(tempfile.mkdtemp(prefix="loregarden-handoff-"))
        prompt_file = prompt_dir / "prompt.md"
        invocation = resolve_terminal_handoff_invocation(
            agent_id=run.agent_id,
            prompt=prompt,
            prompt_file=prompt_file,
            skill_name=run.skill_name,
            workspace_root=tree.repo_root,
            workspace=workspace,
        )
        cleanup_path: Path | None = None
        if invocation.use_prompt_file:
            # `stdin_prompt` when the adapter reads this file as the turn's whole
            # message (cursor), which carries its own user-prompt preamble; the
            # rendered stage prompt when the file is a system prompt beside a
            # positional message (claude, opencode).
            prompt_file.write_text(invocation.stdin_prompt or prompt, encoding="utf-8")
            cleanup_path = prompt_dir
        else:
            prompt_dir.rmdir()

        run.command = f"[terminal-handoff] {' '.join(invocation.argv)}"
        self.session.add(run)
        self.session.commit()
        return invocation, cleanup_path, tree

    def _touch_ticket_agent(self, ticket: Ticket, agent_name: str, status: RunStatus) -> None:
        ticket.last_updated_by = agent_name
        ticket.revision += 1
        if status == RunStatus.SUCCEEDED:
            ticket.next_status = "Proceed"
        else:
            ticket.next_status = "Blocked"
        ticket.updated_at = utcnow()
        self.session.add(ticket)
        self.session.commit()

    def _resolve_template_stages(self, ticket: Ticket) -> list[WorkflowStageDef]:
        template = self.orchestration.get_template_for_ticket(ticket)
        if not template:
            return []
        from loregarden.core.workflow_loader import get_template_stages

        return list(get_template_stages(template))

    def _target_branch_once(
        self, ticket: Ticket, workspace: Workspace, *, workspace_root: Path
    ) -> Callable[[], str]:
        """A resolver for this ticket's target branch that resolves it at most once.

        Both consumers of the answer inside one dispatch — the worktree cut in
        `resolve_execution_root` and the `start_point` the refresh is brought up
        to — share this one call. Before, each resolved for itself: two readings
        and two merge attempts against the same refs for the same ticket on the
        most-travelled path in the app (lg-milestone-that-918).

        It is lazy on purpose, not hoisted. `resolve_target_branch` is a *write*
        (`ensure_integration_branch`, `refresh_from_tips`, and behind them a
        blocking merge turn that files an inbox card), and three dispatch paths
        need the answer zero times — among them the dirty-park path, where the
        run never starts. Nothing resolves until a consumer asks.

        ``workspace_root`` is what the target branch is resolved against, never
        the execution root: resolution writes refs, refs are shared across every
        worktree of a repository, and the integration-branch bookkeeping belongs
        in the shared checkout (lg-milestone-that-779 S3).

        The memo's lifetime is one dispatch, which is why it is built here and
        not held on `self`: the cached *name* would not go stale, but the write
        behind it is what carries the base branch onto the target, so a memo
        that outlived its dispatch would leave the tree on a base it cannot see.

        A failure is not cached. It propagates and a later call retries, because
        a cached failure is a stale answer with no way to clear it.
        """
        resolved: list[str] = []

        def once() -> str:
            if not resolved:
                # The module-global name, looked up at call time: the tests that
                # pin where resolution happens patch this module's binding.
                resolved.append(
                    resolve_target_branch(self.session, ticket, workspace, repo_root=workspace_root)
                )
            return resolved[0]

        return once

    def _ensure_branch_or_fail(
        self,
        run: AgentRun,
        ticket: Ticket,
        workspace: Workspace,
        *,
        repo_root: Path,
        start_point: str,
        advance_workflow: bool,
    ) -> AgentRun | None:
        """Put the execution tree on the ticket's branch. Returns the failed run
        when the checkout could not be made, or None to carry on.

        Runs for the ticket's worktree too. Creating one cuts it from the target
        branch, but a tree cut three stages ago has seen nothing that landed
        since, so the refresh has to happen on every dispatch and not only on
        creation (lg-milestone-that-779). The branch is cut from — and an
        existing one brought up to — the ticket's target branch, so a sibling's
        landed work reaches it (lg-milestone-that-769).

        One tree and one job: `start_point` is the already-resolved target
        (`_target_branch_once` in `_prepare_tree` owns that question, and the
        decision to skip the refresh at all is the caller's), so this knows
        about exactly one root.
        """
        try:
            ensure_ticket_branch(
                repo_root,
                ticket,
                session=self.session,
                start_point=start_point,
                ignoring=ticket_recorded_paths(self.session, ticket),
                seat=MergeTurnSeat(self.session, workspace, ticket),
            )
        except DirtyPrimaryCheckoutError:
            raise  # parked by `_prepare_tree`, not failed as a checkout error
        except (ValueError, subprocess.CalledProcessError, TargetBranchError) as exc:
            return self.orchestration.complete_run(
                run,
                status=RunStatus.FAILED,
                stderr=f"{CHECKOUT_FAILED_PREFIX}{exc}",
                advance_workflow=advance_workflow,
            )
        return None

    def _prepare_tree(
        self,
        run: AgentRun,
        ticket: Ticket,
        workspace: Workspace,
        *,
        workspace_root: Path,
        skip_git_branch: bool,
        advance_workflow: bool,
    ) -> tuple[Path, AgentRun | None]:
        """The tree this run executes in, on its branch — or the run, stopped.

        The ticket's own worktree, cut on its first stage and reused by every
        later one. Without this every run, parallel or not, executed in the one
        shared checkout and fought over its working tree — and a crash mid-run
        left that shared tree on a half-applied ticket branch. A worktree that
        cannot be cut falls back to the shared checkout, unless that holds
        someone else's uncommitted work: then the run is parked, not started
        (864).

        Reused or freshly cut, the tree is put on the ticket's branch and
        refreshed onto its target on every dispatch — the only skip left is
        ``skip_git_branch``, which the parallel driver passes its members
        because `services.parallel_stage` already did it once for the stage
        (lg-milestone-that-779).
        """
        once = self._target_branch_once(ticket, workspace, workspace_root=workspace_root)
        try:
            repo_root = resolve_execution_root(
                self.session, run, ticket, workspace, resolve_target=once
            )
            failed = (
                None
                if skip_git_branch
                else self._ensure_branch_or_fail(
                    run,
                    ticket,
                    workspace,
                    repo_root=repo_root,
                    start_point=once(),
                    advance_workflow=advance_workflow,
                )
            )
        except DirtyPrimaryCheckoutError as exc:
            return workspace_root, park_on_dirty_checkout(
                self.session, self.orchestration, run=run, ticket=ticket, error=exc
            )
        except TargetBranchError as exc:
            # `resolve_execution_root` cuts the worktree from the ticket's
            # target branch, so an integration branch that cannot take its base
            # raises here rather than from `_ensure_branch_or_fail`. Now that
            # every dispatch resolves a target branch (779), this is the common
            # path, and letting it escape the executor loses the run.
            return workspace_root, self.orchestration.complete_run(
                run,
                status=RunStatus.FAILED,
                stderr=f"{CHECKOUT_FAILED_PREFIX}{exc}",
                advance_workflow=advance_workflow,
            )
        return repo_root, failed

    def _record_and_check_boundary(
        self,
        run: AgentRun,
        ticket: Ticket,
        workspace: Workspace,
        *,
        repo_root: Path,
        before: TreeSnapshot,
    ) -> AgentRun | None:
        """The pre-dispatch checks (`pre_dispatch_checks`): the parked run, or None to carry on."""
        return park_unless_fit_to_run(
            self.session,
            self.orchestration,
            run,
            ticket,
            workspace,
            repo_root=repo_root,
            before=before,
            ledger=self.preflight_ledger,
        )

    def _resolve_stage_def(self, ticket: Ticket, run: AgentRun) -> WorkflowStageDef | None:
        return next(
            (
                stage
                for stage in self._resolve_template_stages(ticket)
                if stage.key == run.stage_key
            ),
            None,
        )

    def _build_prompt(
        self,
        ticket: Ticket,
        run: AgentRun,
        agent: dict,
        agent_context_dir: Path,
        workspace: Workspace,
        stage_def: WorkflowStageDef | None,
        *,
        assembly_source: MemoryBriefingAssembly,
        tree: TreeSnapshot | None = None,
        choice: RuntimeChoice | None = None,
    ) -> str:
        # The tree this run will work in — the ticket's worktree once it has
        # one. A prompt built from the shared checkout would describe a repo
        # without any of the ticket's own work in it.
        repo_root = resolve_ticket_root(self.session, ticket, workspace)
        # A dispatch hands in the read it bracketed the run with; anything
        # else — a render, or a tree that is not this one — reads its own.
        if tree is None or tree.repo_root != repo_root:
            tree = read_tree(repo_root)
        # Role body comes from the agent config (DB-backed studio agent, or the
        # registry fallback which loads it in get_agent). The executor no longer
        # reads role_file from the workspace filesystem — the DB is authoritative.
        # Its doc paths resolve in the run's tree, so that tree gets this control
        # plane's copies and the paths are pointed at them (`control_plane_docs`).
        # Whole, not sliced: `ROLE_BODY_CAP` is applied by `titled_block` below,
        # which resolves threshold placeholders before it measures. A slice here
        # hid two roles' endings, and cut a `{{lg:threshold:...}}` in half in
        # exactly the long bodies the cap exists for, reporting no truncation.
        role_body = point_at_staged_docs(
            agent.get("role_body") or "", stage_control_plane_docs(repo_root)
        )

        stage_skill = (run.skill_name or "").strip()
        default_skill = (agent.get("default_skill") or "").strip()
        skill_name = stage_skill or default_skill
        skill_body = get_skill(skill_name, agent_context_dir=agent_context_dir) or ""
        if skill_name and not skill_body:
            # Declared skills used to log a warning and run with an empty Skill
            # block — the stage proceeded as if the procedure had been attached.
            raise SkillNotFoundError(
                skill_name,
                skill_search_dirs(agent_context_dir),
                agent_id="" if stage_skill else run.agent_id,
            )
        ac = json.loads(ticket.acceptance_criteria_json or "[]")

        pinned = get_ticket_orchestration_runtime(ticket).cli_adapter
        adapter = (choice or choice_for_run(self.session, run, workspace, pinned)).adapter
        assigned_exit_actions = assign_dispatch_exit_actions(
            self.session,
            run=run,
            workspace=workspace,
            stage_def=stage_def,
            adapter=adapter,
        )
        template_stages = self._resolve_template_stages(ticket)
        # Every capped block reports into these lists, the group's roles included.
        truncations: list[PromptTruncation] = []
        unresolved: list[UnresolvedThreshold] = []
        # The third loss, and the only one that leaves no mark in the text: a
        # value a producer computed for this prompt that the joined string never
        # carried. Declared here, checked against the final prompt below.
        produced: list[ProducedValue] = []
        # A group run's steps replace the one stage's skill and role
        # (`group_context`), and resolve their thresholds on the same lists.
        group_steps = build_group_steps_block(
            self.session,
            ticket,
            run,
            template_stages,
            agent_context_dir,
            truncations,
            unresolved,
        )
        orchestration_context = build_orchestration_context(
            ticket=ticket,
            run=run,
            stage_def=stage_def,
            stages=template_stages,
            posture=resolve_compatibility_posture(self.session, ticket, workspace),
            session=self.session,
            assigned_exit_actions=assigned_exit_actions,
        )
        # Resolved from the wiring this run will actually get, not from the kind
        # of run it is: the prompt has to describe the channel the agent has.
        transport = resolve_control_plane_transport(
            run=run,
            adapter=adapter,
            project_root=repo_root,
        )
        mcp_context = build_mcp_run_context(
            ticket=ticket,
            run=run,
            workspace=workspace,
            stage_def=stage_def,
            transport=transport,
            adapter=adapter,
            offer_stage_ask=not is_judging(run.agent_id, stage_def),
        )
        mcp_doc = load_loregarden_mcp_doc(transport=transport)
        memory_doc = load_memory_protocol_doc()
        ui_primitives_doc = load_ui_primitives_doc(agent_context_dir)
        stage_report_doc = load_stage_report_contract_doc(
            agent_context_dir,
            audience=ContractAudience.JUDGING
            if is_judging(run.agent_id, stage_def)
            else ContractAudience.OTHER,
        )
        is_verify = stage_def is not None and stage_def.stage_type == VERIFY_STAGE_TYPE
        is_synthesis = skill_name == SYNTHESIS_SKILL
        full_suite_note = full_suite_producer_note(skill_name)
        evidence_ledger = ticket_evidence_ledger(self.session, ticket, tree, is_verify=is_verify)

        # Ordered prompt blocks. Add a section by inserting a block here rather
        # than threading another conditional through the assembly; each block
        # carries its own leading blank line and drops out when empty.
        blocks: list[list[str]] = [
            [
                f"# Run: {run.run_code}",
                orchestration_context,
                "",
                mcp_context,
                "",
                f"Ticket: {ticket.external_id} — {ticket.title}",
                f"Stage: {run.stage_key}",
                f"Skill: {run.skill_name or '—'}",
                "",
                "## Description",
                ticket.description,
                "",
                "## Acceptance Criteria",
                *[f"- {item}" for item in ac],
            ],
            # Ruled out by the spec, with reasons. A finding on one of these is
            # not new scope unless its reason is wrong (scope_round).
            titled_block(
                "## Out of scope",
                "\n".join(f"- {item}" for item in load_criteria(ticket.out_of_scope_json)),
            ),
            # The branch is empty on purpose (control-plane state, or another
            # repository), so this is what a stage reading the diff reads.
            titled_block("## No diff by design", no_diff_body(ticket.no_diff_reason)),
            # High in the prompt: these govern whether the agent runs or re-runs
            # work, so they must land before the role text that tells it to.
            titled_block("## Full test suite", full_suite_note),
            titled_block("## Already-established evidence (reuse, don't redo)", evidence_ledger),
            # A verifier is deliberately starved of inherited context. Handing it
            # the prior stage's settled decisions ("do not re-derive") would make
            # it a reader of that reasoning rather than an independent check, and
            # a verifier that agrees because it was told to proves nothing.
            titled_block(
                "## Inherited context (already decided — do not re-derive)",
                inherited_context(
                    self.session,
                    ticket,
                    run,
                    workspace,
                    is_verify=is_verify,
                    assembly_source=assembly_source,
                    repo_root=repo_root,
                ),
            ),
            titled_block(
                "## Claim under review",
                build_verify_context(self.session, ticket, workspace) if is_verify else "",
            ),
            # Alongside inherited context, and withheld from a verifier for the
            # same reason: the plan is the reasoning a verifier must not inherit.
            titled_block(
                "## Plan (settled by the plan stage)",
                "" if is_verify else build_plan_context(self.session, ticket, run.stage_key),
            ),
            # A planner run again checks its own plan instead of redoing it.
            titled_block(
                "## Your earlier plan for this ticket",
                build_plan_recheck(self.session, ticket, run),
            ),
            # The synthesizer gets the lanes instead of the settled plan — there
            # is no settled plan yet, producing it is the job.
            titled_block(
                "## Plans to reconcile",
                build_plan_synthesis_context(self.session, ticket) if is_synthesis else "",
            ),
            # Where earlier stages found the code, so this one need not explore
            # for it again. Withheld from a verifier like the plan; a judging
            # stage gets the files but not the producers' notes (`stage_digest`).
            titled_block(
                "## What earlier stages on this ticket found",
                stage_digest_for(self.session, ticket, run, stage_def, is_verify=is_verify),
            ),
            # The brief this ticket sits inside: the documents on it and on every
            # ticket above it, as an index of titles and summaries naming the
            # tool that reads one in full. Gated on nothing — a verifier gets it
            # too, because an ancestor document index is not a prior stage's
            # reasoning (which `is_verify` withholds above), it is the brief,
            # written outside any run. Before the role body, like the rest of
            # the ticket-tree context.
            titled_block(
                ANCESTOR_DOCUMENTS_HEADING,
                build_ancestor_documents_context(self.session, ticket, produced),
                cap=settings.ancestor_documents_block_chars,
                truncations=truncations,
            ),
            # Siblings landing on the same integration branch that claim this
            # ticket's files: the conflict each would otherwise meet at landing.
            titled_block(
                SIBLING_CLAIMS_HEADING, build_sibling_claims_context(self.session, ticket)
            ),
            # Where the symbols this ticket names are actually defined, computed
            # from the symbol map and one live `git grep` rather than asserted.
            # Implementer agents only (`IMPLEMENTER_AGENTS`), and the body is
            # whatever the adapter returns — all the logic lives in new files, so
            # this one entry is the whole footprint in a file two siblings also
            # plan to change.
            titled_block(
                VERIFIED_LOCATIONS_HEADING,
                build_verified_locations_context(self.session, ticket, workspace, repo_root, run),
                cap=settings.verified_locations_block_chars,
                truncations=truncations,
            ),
            # Agents that write code only (`CODE_WRITING_AGENTS`): the hook and
            # the gate run after they report, when a failure costs a whole run.
            titled_block(
                FINISH_CHECKS_HEADING,
                build_finish_checks_context(
                    self.session, ticket, workspace, repo_root, run, template_stages
                ),
            ),
            # Implementers only: what reviewers send their work back for, asked first.
            titled_block(SELF_CHECK_HEADING, build_self_check_context(ticket, run)),
            # What a deterministic gate already asserts, what it does not, and
            # which risk classes this diff carries. Review lanes only
            # (`REVIEW_LANES`); the body is whatever the adapter returns, so this
            # one entry is the whole footprint in a file three siblings also plan
            # to change.
            titled_block(
                REVIEW_DIRECTIVE_HEADING,
                build_review_directive_context(self.session, ticket, workspace, repo_root, run),
                cap=settings.review_directive_block_chars,
                truncations=truncations,
                unresolved=unresolved,
            ),
            # Before the role, so an agent knows where the shape of the repo is
            # written down before it is told its job. A pointer rather than the
            # map itself: the file is in the tree this run is standing in, and
            # inlining it re-sent the same few thousand characters to every
            # stage of every ticket. Named explicitly because the implementers
            # run on cursor, which does not pick up CLAUDE.md the way Claude
            # Code does.
            titled_block("## Repository map", code_map_reference(repo_root)),
            *(
                [group_steps]
                if group_steps
                else [
                    skill_prompt_block(skill_name, skill_body, unresolved=unresolved),
                    titled_block(
                        AGENT_ROLE_HEADING,
                        role_body,
                        cap=ROLE_BODY_CAP,
                        truncations=truncations,
                        unresolved=unresolved,
                    ),
                ]
            ),
            raw_block(
                build_studio_prompt_sections(agent, transport=transport, stage_run=True),
                unresolved=unresolved,
            ),
            titled_block(
                "## Loregarden control-plane module",
                mcp_doc,
                cap=CONTROL_PLANE_MODULE_CAP,
                truncations=truncations,
                unresolved=unresolved,
            ),
            titled_block(
                "## Memory protocol module",
                memory_doc,
                cap=MEMORY_PROTOCOL_MODULE_CAP,
                truncations=truncations,
                unresolved=unresolved,
            ),
            titled_block(
                "## Chat UI primitives",
                ui_primitives_doc,
                cap=UI_PRIMITIVES_MODULE_CAP,
                truncations=truncations,
                unresolved=unresolved,
            ),
            [
                "",
                "## Permission policy",
                "Request human approval via Loregarden before destructive or high-risk tool use.",
                "Do not bypass workspace permission checks.",
            ],
            # Last, because it governs the last thing the agent emits.
            titled_block("## Stage report contract", stage_report_doc, unresolved=unresolved),
        ]
        prompt = "\n".join(line for block in blocks for line in block)
        # The blocks above are the render choke points, and they resolve before
        # their caps. This last pass catches a placeholder that reached the
        # prompt through a field no block owns — a ticket description, an
        # acceptance criterion — so no render path can emit a raw `{{lg:`.
        prompt, late = resolve_placeholders(prompt)
        unresolved.extend(late)
        # Computed before either reporter runs, because each of the two names
        # the other's row only when that row is going to exist.
        unconsumed = unconsumed_producer_values(prompt, produced)
        report_prompt_truncations(self.session, ticket, run, truncations, unconsumed=unconsumed)
        report_unresolved_thresholds(self.session, ticket, run, unresolved)
        # Checked here and nowhere earlier: this is the only point at which the
        # prompt is the string the agent receives.
        report_unconsumed_context(self.session, ticket, run, unconsumed, truncations=truncations)
        return prompt
