"""Run workspace transition gate commands between workflow stages."""

from __future__ import annotations

import logging
import os
import shlex
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from loregarden.config import settings
from loregarden.core.terminal_text import strip_ansi
from loregarden.models.domain import (
    DockerFootprint,
    GateOutcome,
    OrchestrationRun,
    Ticket,
    TransitionScriptVerdict,
    WorkflowStageDef,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services import orchestration_capacity, verbatim_files
from loregarden.services.capacity.lane_yield import LaneReclaimFailed
from loregarden.services.document_anchors import freshness
from loregarden.services.gates.gate_capacity import GateCapacityUnavailable, acquire_gate_capacity
from loregarden.services.gates.gate_dry_run_checkout import throwaway_checkout
from loregarden.services.gates.gate_evidence import gate_config_digest
from loregarden.services.gates.gate_producer import operation_in_progress_at
from loregarden.services.gates.gate_tree_guard import (
    UNGUARDED_MESSAGE,
    attributable,
    contended_message,
    fingerprint,
    rewrite_message,
    rewritten,
)
from loregarden.services.gates.workflow_gates import workflow_gate_commands_for
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_subprocess import scrubbed_git_env
from loregarden.services.handoff_store import HANDOFF_SCRATCH_SUBDIR, export_for_gate
from loregarden.services.orchestration_profile import (
    DEFAULT_GATE_TIMEOUT_SECONDS,
    GatesConfig,
    OrchestrationProfile,
)
from loregarden.services.runs.run_concurrency import gated_run, runs_writing_tree
from loregarden.services.target_branch import TargetBranchError, target_branch_name
from loregarden.services.tickets.ticket_documents import document_index
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from loregarden.services.verbatim_files import VerbatimUnreadable
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session

logger = logging.getLogger(__name__)

DEFAULT_TRANSITION_SCRIPT = "ci/scripts/run_workflow_transition_gates.py"

#: "which agent runs wrote this tree between these two moments" — the
#: attribution a gate needs to know whether a change in its window is its own.
#: `run_transition_gates` binds it to `run_concurrency.runs_writing_tree`;
#: a caller with no session passes None and gets the plain before/after guard.
Writers = Callable[[datetime, datetime], Sequence[object]]

#: How much of a timed-out command's output is kept on its result: the end,
#: where a hung command's last words are.
TIMEOUT_OUTPUT_TAIL = 2048

#: `sysexits.h` EX_UNAVAILABLE, as raised by `.lefthook/scripts/
#: gate_python_guard.py` when the interpreter is too old to run the gate at all.
#: A gate that could not examine anything must not be reported as a gate that
#: found something — see `_run_command`. Kept in sync by
#: `tests/test_gate_python_guard.py`, which asserts the two constants agree.
GATE_EX_UNAVAILABLE = 69


@dataclass(frozen=True)
class GateRunResult:
    ok: bool
    # Explicit terminal outcome so a gate that ran-and-passed is distinguishable
    # from one that never ran. Callers must not infer this from `ok`/`message`
    # alone — an empty message with ok=True used to collapse "passed" and
    # "skipped"/"disabled" into the same indistinguishable result (ticket 88).
    #   passed   — at least one real gate command ran and exited clean
    #   skipped  — gates on, but nothing was configured that actually runs
    #   disabled — gates turned off for this workspace entirely
    #   failed   — a gate ran and failed, or the evaluation could not proceed
    outcome: GateOutcome | None = None
    message: str = ""
    command: str = ""
    stdout: str = ""
    stderr: str = ""
    #: Commands that timed out once and were run again (the retry is recorded
    #: whether it then passed or not).
    timeout_retries: tuple[str, ...] = ()
    #: What the workspace transition script said about this edge. UNMODELED is
    #: a pass in which none of the script's gates ran, so it rides on the
    #: result to the gate evaluation record instead of stopping at a log line.
    transition_script: TransitionScriptVerdict = TransitionScriptVerdict.NOT_CONFIGURED
    #: The configured commands this evaluation ran or tried to run, and a digest
    #: of the configuration they came from (`gate_evidence.gate_config_digest`).
    #: Empty when it stopped before reaching them (disabled, nothing configured,
    #: no checkout), which `record_gate_evidence` reads as "nothing to record".
    commands: tuple[str, ...] = ()
    config_digest: str = ""


@dataclass(frozen=True)
class GateAutofixResult:
    ran: bool
    commands: list[str]
    output: str = ""


def transition_name(from_stage: str, to_stage: str) -> str:
    return f"{from_stage}_to_{to_stage}"


def build_gate_context(
    *,
    workspace: Workspace,
    ticket: Ticket,
    from_stage: str,
    to_stage: str,
    repo_root: Path | None = None,
    session: Session | None = None,
) -> dict[str, str]:
    # Defaults to the shared checkout for callers with no ticket tree in hand;
    # the orchestration paths pass the ticket's worktree, which is where the
    # edits a gate is meant to judge actually are.
    return _gate_context(
        workspace=workspace,
        ticket_id=ticket.id,
        external_id=ticket.external_id,
        from_stage=from_stage,
        to_stage=to_stage,
        repo_root=repo_root or resolve_workspace_root(workspace),
        base_branch_name=_ticket_base_branch(session, ticket, workspace),
    )


def _ticket_base_branch(session: Session | None, ticket: Ticket, workspace: Workspace) -> str:
    """The branch `ticket` lands on, or the workspace base when it cannot be read.

    Without a session there is no tree to walk, and `subtree_root` refuses an
    initiative; either way the workspace's own base is the honest answer for a
    `{base_branch}` placeholder, and a gate scoped to it grades at least as much
    as it did before this existed. The fallback is logged rather than taken in
    silence: it widens every gate's scope back to the whole branch.
    """
    if session is None:
        return base_branch(workspace)
    try:
        return target_branch_name(session, ticket, workspace)
    except TargetBranchError:
        logger.warning(
            "gate context: cannot name the branch %s lands on; scoping gates to %s",
            ticket.external_id,
            base_branch(workspace),
            exc_info=True,
        )
        return base_branch(workspace)


#: Stand-in ticket identity for a gate evaluated outside any run — the Studio
#: preview and its "Test checks" button. A command keyed on the ticket sees
#: an id that matches nothing, which is the honest answer for a dry run.
SAMPLE_TICKET_ID = "sample-ticket-id"
SAMPLE_EXTERNAL_ID = "SAMPLE-1"


def sample_gate_context(
    workspace: Workspace,
    *,
    from_stage: str = "implement",
    to_stage: str = "verify",
    repo_root: Path | None = None,
) -> dict[str, str]:
    """Every placeholder a gate command may reference, filled for no ticket.

    `repo_root` is the tree the commands will run in; the shared checkout when
    omitted, which is right for showing placeholders and wrong for running them.
    """
    return _gate_context(
        workspace=workspace,
        ticket_id=SAMPLE_TICKET_ID,
        external_id=SAMPLE_EXTERNAL_ID,
        from_stage=from_stage,
        to_stage=to_stage,
        repo_root=repo_root or resolve_workspace_root(workspace),
        base_branch_name=base_branch(workspace),
    )


def _gate_context(
    *,
    workspace: Workspace,
    ticket_id: str,
    external_id: str,
    from_stage: str,
    to_stage: str,
    repo_root: Path,
    base_branch_name: str,
) -> dict[str, str]:
    transition = transition_name(from_stage, to_stage)
    return {
        "ticket_id": ticket_id,
        "external_id": external_id,
        "transition": transition,
        "from_stage": from_stage,
        "to_stage": to_stage,
        "workspace_root": str(repo_root),
        "workspace_slug": workspace.slug,
        # What this ticket's branch was cut from, so a gate grades the stage's
        # own changes. A ticket inside an orchestrated tree lands on its tree's
        # integration branch, which carries every sibling's landed work: graded
        # against `main` instead, a client-only ticket was refused for four
        # sibling tickets' server tests (lg-hive-office-2872 at 166004c48d,
        # lg-findings-triage-3517).
        "base_branch": base_branch_name,
        # Loregarden's own checkout, so a profile can invoke a check that ships
        # here and runs against any workspace — one copy of the rules rather
        # than a copy per repo that drifts.
        "loregarden_root": str(settings.repo_root),
    }


def format_gate_command(template: str, context: dict[str, str]) -> str:
    try:
        return template.format(**context)
    except KeyError as exc:
        logger.warning(
            "gate command template references unknown placeholder %s; running it verbatim: %r",
            exc,
            template,
        )
        return template


def _resolve_transition_script(gates: GatesConfig, repo_root: Path) -> Path | None:
    candidates: list[Path] = []
    if gates.transition_script.strip():
        candidates.append(repo_root / gates.transition_script.strip())
    candidates.append(repo_root / DEFAULT_TRANSITION_SCRIPT)
    for path in candidates:
        if path.is_file():
            return path
    return None


def resolved_transition_script(profile: OrchestrationProfile, workspace: Workspace) -> str:
    """The transition script a gate evaluation would run, relative to the
    workspace root, or "" when neither the configured nor the default path exists."""
    repo_root = resolve_workspace_root(workspace)
    script = _resolve_transition_script(profile.gates, repo_root)
    return str(script.relative_to(repo_root)) if script is not None else ""


def _host_load() -> str:
    """The host's 1-minute load average against its CPU count, in words."""
    try:
        one_minute = os.getloadavg()[0]
    except OSError:  # silent-ok: no load average on this platform; the message says so
        return "host load unknown"
    return f"load average {one_minute:.1f} on {os.cpu_count() or '?'} CPUs"


def _tail(output: bytes | str | None) -> str:
    """The last TIMEOUT_OUTPUT_TAIL characters of a killed command's partial output.

    `subprocess` hands partial output back as bytes on a timeout even in text
    mode, and a command killed mid-write can end inside a UTF-8 sequence.
    """
    if not output:
        return ""
    text = output if type(output) is str else output.decode("utf-8", errors="replace")
    return text.strip()[-TIMEOUT_OUTPUT_TAIL:]


def _run_command(
    command: str,
    cwd: Path,
    *,
    extra_env: dict[str, str] | None = None,
    timeout: int = DEFAULT_GATE_TIMEOUT_SECONDS,
) -> GateRunResult:
    # A single malformed or unrunnable command entry (a typo'd Studio gate, a
    # checked-in script missing its execute bit) must degrade to a normal
    # "failed" result — never take down the whole evaluation with an unhandled
    # exception. shlex.split raises ValueError on unterminated quotes and yields
    # [] for a blank string (which subprocess.run would turn into an
    # IndexError); PermissionError and friends are OSError subclasses.
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        return GateRunResult(
            ok=False,
            outcome=GateOutcome.UNAVAILABLE,
            message=f"malformed gate command: {exc}",
            command=command,
        )
    if not argv:
        return GateRunResult(
            ok=False,
            outcome=GateOutcome.UNAVAILABLE,
            message="empty gate command",
            command=command,
        )
    try:
        completed = subprocess.run(
            argv,
            cwd=cwd,
            # GIT_DIR and friends override `cwd`, and every transition gate
            # resolves its own scope through git against the workspace it was
            # handed. An inherited binding aims them at another repository,
            # where they examine nothing and exit 0 — a pass over unread work.
            env={**scrubbed_git_env(), **(extra_env or {})},
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except OSError as exc:
        # FileNotFoundError (command not on PATH), PermissionError (file exists
        # but not executable), and other OS-level exec failures all land here.
        return GateRunResult(
            ok=False, outcome=GateOutcome.UNAVAILABLE, message=str(exc), command=command
        )
    except subprocess.TimeoutExpired as exc:
        # Not UNAVAILABLE: the tool exists and was working. Under load a probe
        # that answers in 4ms idle blew a 5s budget, and "could not run" sent
        # the operator looking for a broken install (lg-milestone-that-2487).
        return GateRunResult(
            ok=False,
            outcome=GateOutcome.TIMEOUT,
            message=f"Gate command timed out after {timeout}s ({_host_load()})",
            command=command,
            stdout=_tail(exc.stdout),
            stderr=_tail(exc.stderr),
        )

    stdout = (completed.stdout or "").strip()
    stderr = (completed.stderr or "").strip()
    if completed.returncode == GATE_EX_UNAVAILABLE:
        # The command ran and told us it could not do its job — an interpreter
        # too old to import the gate, so nothing was examined. Reporting that
        # as FAILED sends the autofix loop after a violation that was never
        # found; only UNAVAILABLE is true, and it is the outcome `_blocking`
        # deliberately preserves.
        return GateRunResult(
            ok=False,
            outcome=GateOutcome.UNAVAILABLE,
            message=stderr or stdout or "gate unavailable",
            command=command,
            stdout=stdout,
            stderr=stderr,
        )
    if completed.returncode != 0:
        detail = stderr or stdout or f"exit code {completed.returncode}"
        return GateRunResult(
            ok=False,
            outcome=GateOutcome.FAILED,
            message=detail,
            command=command,
            stdout=stdout,
            stderr=stderr,
        )
    return GateRunResult(
        ok=True, outcome=GateOutcome.PASSED, command=command, stdout=stdout, stderr=stderr
    )


def _is_undefined_transition(result: GateRunResult) -> bool:
    """True when the workspace transition-gate script rejected the transition
    *name* — i.e. it doesn't model this edge — rather than running a gate and
    failing it.

    The orchestrator emits one transition per stage edge as ``{from}_to_{to}``.
    A workspace whose gate script defines only a subset of those edges (or names
    its stages differently) must not wedge the whole workflow: an unmodeled edge
    means "no gate here", which is a pass, not a rejection. argparse's
    ``choices=`` rejection exits non-zero with "invalid choice" on stderr; a
    hand-rolled check typically prints "unknown transition". A genuine gate
    failure carries neither phrase, so it still blocks.
    """
    haystack = f"{result.stderr}\n{result.stdout}".lower()
    return "invalid choice" in haystack or "unknown transition" in haystack


def collect_gate_commands(
    profile: OrchestrationProfile,
    *,
    from_stage: str,
    to_stage: str,
    stage_def: WorkflowStageDef | None = None,
    workflow_commands: Sequence[str] = (),
) -> list[str]:
    """The commands one transition runs, in order: the workspace profile's
    (every handoff in every workflow), the workflow's (every handoff of this
    workflow), then the stage's (leaving this stage).

    Each command runs once, at its first level: listing a workspace-wide command
    on a stage as well does not run it twice. Nothing runs while the workspace's
    gates are switched off, whichever level lists it.
    """
    if not profile.gates.enabled:
        return []

    levels = (
        profile.gates.commands,
        workflow_commands,
        stage_def.gate_commands if stage_def else (),
    )
    return list(dict.fromkeys(command for level in levels for command in level))


def gates_can_run(profile: OrchestrationProfile, workspace: Workspace) -> bool:
    """True when this profile would actually execute *something* that gates a
    transition — i.e. `gates.enabled` AND either a real (non-blank) gate command
    is configured or the workspace's transition script resolves.

    `gates.enabled=True` with nothing runnable gates nothing; reporting that as
    "enabled" (as the raw flag did) shows green in the Gates editor for a config
    that in fact lets every transition through. This is the honest predicate.
    """
    if not profile.gates.enabled:
        return False
    if any(command.strip() for command in profile.gates.commands):
        return True
    repo_root = resolve_workspace_root(workspace)
    return _resolve_transition_script(profile.gates, repo_root) is not None


def _blocking(result: GateRunResult) -> GateRunResult:
    """Stamp a failed command with the outcome that decides who handles it.

    A command that could not run keeps UNAVAILABLE, and one that ran out of
    time keeps TIMEOUT; anything else that failed is a real gate failure.
    Collapsing them — which `replace(result, outcome="failed")` did
    unconditionally — is what sent a hung `npx` to an agent to "fix".
    """
    if result.outcome is not None and result.outcome.reached_no_verdict:
        return result
    return replace(result, outcome=GateOutcome.FAILED)


def _outer_parent_lease_id(session: Session, ticket: Ticket) -> str | None:
    outer = orchestration_capacity.enclosing_parent_lease(session, ticket)
    return outer.id if outer is not None else None


@dataclass(frozen=True)
class _ParentCapacity:
    """The run's standing claim for this transition, or the refusal instead."""

    lease_id: str | None = None
    refusal: GateRunResult | None = None


def _parent_lease_for_gates(
    session: Session,
    profile: OrchestrationProfile,
    workspace: Workspace,
    ticket: Ticket,
    *,
    orch_run: OrchestrationRun | None,
) -> _ParentCapacity:
    """Find or take this run's parent host lease before the gate claims a child.

    A refusal is returned as UNAVAILABLE rather than raised or skipped: a gate
    that cannot find out whether it has capacity must not report PASSED, and
    `gate_recovery` routes UNAVAILABLE to a person because no agent can fix a
    busy machine.

    `parent_capacity_footprint: none` means this run takes no parent and its
    gates claim top-level leases, as they did before 1923 — still metered, just
    paying the line once per transition. It is NOT a way to run gate commands
    holding nothing.
    """
    footprint = profile.gates.parent_capacity_footprint
    if (
        orch_run is None
        or footprint is DockerFootprint.NONE
        or profile.gates.capacity_footprint is DockerFootprint.NONE
        or not settings.docker_capacity_enabled
    ):
        return _ParentCapacity()
    try:
        reservation = orchestration_capacity.acquire_or_find_parent(
            session,
            orch_run=orch_run,
            ticket=ticket,
            workspace=workspace,
            footprint=footprint,
            outer_parent_lease_id=_outer_parent_lease_id(session, ticket),
        )
    except LaneReclaimFailed as refused:
        # C1 of lg-carry-product-3560, and the one site whose refusal is a
        # *returned* non-granted reservation rather than a raised error — so the
        # lane-reclaim failure arrives as an exception and the arm below would
        # report it as a ledger that could not be read, which is not what
        # happened and sends the person reading it to the wrong place. The
        # machine gave us the capacity; the pool would not give the lane back,
        # and `wait_without_a_lane` has already handed that lease straight back.
        # UNAVAILABLE either way: `gate_recovery` routes it to a person, which is
        # right, because no agent can free a lane.
        logger.warning(
            "Run %s was granted its parent host lease and could not get an execution lane "
            "back, so the transition is UNAVAILABLE: %s",
            orch_run.run_code,
            refused,
        )
        return _ParentCapacity(
            refusal=GateRunResult(
                ok=False,
                outcome=GateOutcome.UNAVAILABLE,
                message=(
                    "Gates did not run: this run gave its execution lane back to wait for "
                    f"host capacity and no lane was free again — {refused}"
                ),
            )
        )
    except Exception as exc:  # noqa: BLE001 - reported as UNAVAILABLE; see docstring
        logger.exception("Could not read the capacity ledger for run %s", orch_run.run_code)
        return _ParentCapacity(
            refusal=GateRunResult(
                ok=False,
                outcome=GateOutcome.UNAVAILABLE,
                message=(
                    "Gates did not run: the capacity ledger could not be read, so whether "
                    f"this run holds host capacity is unknown — {exc}"
                ),
            )
        )
    if not reservation.granted:
        return _ParentCapacity(
            refusal=GateRunResult(
                ok=False,
                outcome=GateOutcome.UNAVAILABLE,
                message=f"Gates did not run: {reservation.message}",
            )
        )
    # A child left behind by a killed transition would refuse every later gate
    # on this run for the life of the run: `reserve_child` refuses rather than
    # queues, and the reaper extends an expired child while its parent is held.
    orchestration_capacity.release_leaked_gate_children(session, reservation.lease_id)
    # Excess booking is the intended mode, not a mis-sizing: a 0.5-cpu parent
    # lends what it can to a 1.0-cpu SERVICE child and books the rest ahead of
    # the queue. A parent that fully covered its children is unaffordable on this
    # machine, so the trade is deliberate and bounded — at most 0.5 standing plus
    # 0.5 excess per in-flight ticket (lg-machine-resource-1923 R7/R8).
    return _ParentCapacity(lease_id=reservation.lease_id)


#: The freshness states a transition gate refuses for: the three that say a
#: source CHANGED. UNANCHORED is absent on purpose — see `_stale_documents`.
GATE_REFUSING_FRESHNESS = frozenset(
    {
        freshness.DocumentFreshness.DRIFTED.value,
        freshness.DocumentFreshness.SOURCE_GONE.value,
        freshness.DocumentFreshness.DETECTOR_UNAVAILABLE.value,
    }
)


def _stale_documents(session: Session, ticket: Ticket, repo_root: Path) -> GateRunResult | None:
    """A refusal naming every derived document on this chain that is not FRESH, or None.

    ONE CALL, INSIDE THIS MODULE — not a new gate module and not a second gate
    registry (lg-code-knowledge-1189 AC7, and the ticket's own out-of-scope
    list). The orchestrator already evaluates `run_transition_gates` on every
    edge, so "called at every stage transition" needs no per-stage
    configuration; following that seam beats making two conventions.

    A document whose sources moved is a brief that no longer describes the code
    the next stage is about to read, so the transition waits for a person to
    re-anchor it rather than handing an agent a stale one.

    THE REFUSAL SET IS NARROWER THAN "not FRESH", and deliberately narrower
    than the read path's (spec artifact 7/8 REVISED). Only the three states
    that say something CHANGED refuse; UNANCHORED never does. The party a
    transition gate refuses is an orchestrator, which can re-anchor nothing,
    and UNANCHORED is the state all 1,930 latest documents hold on the morning
    this lands — 478 of which cite no path at all and so can never be anchored
    (AC4 refuses an empty anchor set). Refusing on it stops the first
    transition of effectively every ticket in the workspace, permanently rather
    than until a queue is worked.

    The read path stays wide: it withholds a non-FRESH body for EVERY state,
    UNANCHORED included, while the listing still shows the row and its state.
    The halves are asymmetric because they cost different things — a withheld
    body costs the next stage a brief it can work without, a refused transition
    costs it the ability to run at all.
    """
    # The predicate is `services/document_anchors/freshness.state_for`, reached
    # through the listing so it runs ONCE for the whole chain against the tree
    # the stage just wrote in — and called from inside this function, which is
    # the whole of the gate. There is no anchor gate module and no second gate
    # registry; following the seam that already runs on every edge beats making
    # a second convention.
    documents = [
        item
        for item in document_index(session, ticket, limit=None, repo_root=repo_root)
        if str(item.get("freshness") or "") in GATE_REFUSING_FRESHNESS
    ]
    if not documents:
        return None
    named = "; ".join(
        f"{item.get('title')} ({item.get('freshness')}, {item.get('external_id')}, "
        f"artifact_id {item.get('artifact_id')})"
        for item in documents
    )
    return GateRunResult(
        ok=False,
        outcome=GateOutcome.FAILED,
        message=(
            f"{len(documents)} document(s) on this ticket or its ancestors no longer stand "
            f"against the sources they derive from, so the brief the next stage would be "
            f"given may be wrong: {named}. Re-anchor each one with "
            "loregarden_reanchor_document, which takes one artifact at a time and records "
            "who said why."
        ),
    )


def _stale_generated_threshold_docs(repo_root: Path) -> GateRunResult | None:
    """Refuse a transition before commands can run against stale generated blocks."""
    generator = repo_root / "scripts" / "generate_threshold_docs.py"
    if not generator.is_file():
        return None
    result = subprocess.run(
        [sys.executable, str(generator), "--check", "--root", str(repo_root)],
        cwd=str(repo_root),
        env=scrubbed_git_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    output = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
    if result.returncode == 0:
        logger.info("generated threshold documents: %s", output or "current")
        return None
    return GateRunResult(
        ok=False,
        outcome=GateOutcome.FAILED,
        message=output
        or "generated threshold document check failed; recover with "
        "scripts/generate_threshold_docs.py",
    )


def run_transition_gates(
    session: Session,
    profile: OrchestrationProfile,
    workspace: Workspace,
    ticket: Ticket,
    *,
    from_stage: str,
    to_stage: str,
    stage_def: WorkflowStageDef | None = None,
    orch_run: OrchestrationRun | None = None,
) -> GateRunResult:
    """Run configured gate commands after *from_stage* completes and before *to_stage*.

    `orch_run` is how the run-scoped parent capacity lease arrives
    (lg-machine-resource-1923). The parent is acquired *here*, lazily on the
    first transition gate of the run, so a failure to acquire has a
    `GateRunResult` to report through rather than being a silent skip; the
    gate's own claim is then a child of it and never queues. With no run — a
    land verification, a standalone transition — gates take a top-level claim
    and wait in line exactly as they did before.
    """
    if not profile.gates.enabled:
        return GateRunResult(ok=True, outcome=GateOutcome.DISABLED, message="gates disabled")

    # The tree the stage just wrote in. Running gates in the shared checkout
    # would lint a copy of the repo that has none of the ticket's changes —
    # every gate would pass on work it never saw.
    repo_root = resolve_ticket_root(session, ticket, workspace)
    if not repo_root.is_dir():
        return GateRunResult(
            ok=False,
            outcome=GateOutcome.FAILED,
            message=f"Workspace repo path does not exist: {repo_root}",
        )

    # Before the configured commands, and before the capacity lease any of them
    # would need: the freshness check costs one `git ls-files` and refuses on
    # the control plane's own rows, so paying for the machine first would be
    # queueing for a gate that may never run (lg-code-knowledge-1189 AC7).
    stale = _stale_generated_threshold_docs(repo_root) or _stale_documents(
        session, ticket, repo_root
    )
    if stale is not None:
        return stale

    context = build_gate_context(
        workspace=workspace,
        ticket=ticket,
        from_stage=from_stage,
        to_stage=to_stage,
        repo_root=repo_root,
        session=session,
    )

    script = _resolve_transition_script(profile.gates, repo_root)
    # A blank/whitespace-only entry (a Studio user or hand-edited YAML saving
    # ["", "  "]) gates nothing — dropped here so it neither crashes the run nor
    # inflates the "ran" count that lets an operator tell real gates apart.
    templates = [
        template
        for template in collect_gate_commands(
            profile,
            from_stage=from_stage,
            to_stage=to_stage,
            stage_def=stage_def,
            workflow_commands=workflow_gate_commands_for(session, ticket),
        )
        if template.strip()
    ]
    if script is None and not templates:
        return GateRunResult(
            ok=True, outcome=GateOutcome.SKIPPED, message="no gate commands configured"
        )

    commands = tuple(templates)
    digest = gate_config_digest(profile.gates)
    parent = _parent_lease_for_gates(session, profile, workspace, ticket, orch_run=orch_run)
    if parent.refusal is not None:
        return replace(parent.refusal, commands=commands, config_digest=digest)
    try:
        lease = acquire_gate_capacity(
            session,
            profile.gates.capacity_footprint,
            ticket=ticket,
            workspace=workspace,
            transition=context["transition"],
            # Every command is bounded by its timeout and retried at most once,
            # so this covers the whole run without a heartbeat.
            ttl_seconds=_lease_ttl(profile.gates, templates),
            parent_lease_id=parent.lease_id,
            orchestration_run_id=orch_run.id if orch_run is not None else None,
        )
    except GateCapacityUnavailable as exc:
        return GateRunResult(
            ok=False,
            outcome=GateOutcome.UNAVAILABLE,
            message=str(exc),
            commands=commands,
            config_digest=digest,
        )
    try:
        result = _run_gate_commands(
            session,
            ticket,
            repo_root,
            context,
            script,
            templates,
            env=lease.env,
            gates=profile.gates,
            writers=_writers_of(
                session, workspace, ticket, repo_root, orch_run=orch_run, stage_key=from_stage
            ),
        )
    finally:
        lease.release(session)
    return replace(result, commands=commands, config_digest=digest)


def _writers_of(
    session: Session,
    workspace: Workspace,
    ticket: Ticket,
    repo_root: Path,
    *,
    orch_run: OrchestrationRun | None = None,
    stage_key: str = "",
) -> Writers:
    """Which agent runs wrote `repo_root` in a window, less the one being gated.

    The stage's own run is still in flight while its transition gates run — the
    orchestrator evaluates the edge before closing it — so counting it would
    discard every result twice and report UNAVAILABLE forever. Resolved once,
    here, rather than per command: a run that appears mid-evaluation is a
    writer the next command's window will see anyway.

    WHICH in-flight run is excluded is the whole of it, and it is identified
    rather than sampled: `run_concurrency.gated_run` is handed the
    orchestration run and the stage being left, the two things
    `run_transition_gates` already holds, because a ticket with a second run in
    flight is ordinary. Excluding the wrong one is the same wedge as excluding
    none, and it fails silently — the gate just reports UNAVAILABLE forever.
    """
    own = gated_run(
        session,
        ticket.id,
        orchestration_run_id=orch_run.id if orch_run is not None else None,
        stage_key=stage_key,
    )
    own_id = own.id if own is not None else None

    def writers(since: datetime, until: datetime) -> Sequence[object]:
        return [
            run.run_code
            for run in runs_writing_tree(
                session,
                workspace_id=workspace.id,
                repo_root=repo_root,
                since=since,
                until=until,
                excluding_run_id=own_id,
            )
        ]

    return writers


#: Guarded attempts one gate command gets: the first, and one re-run if the
#: first was discarded because an agent wrote the tree under it
#: (`_run_judging_an_unchanged_tree`). The retry policy and `_lease_ttl`'s
#: budget BOTH read this, because sizing the lease for fewer attempts than the
#: gate takes hands the machine to another holder while this gate is still
#: using it, and nothing errors when it does (`gate_capacity.py:79`).
ATTEMPTS_PER_COMMAND = 2


def _lease_ttl(gates: GatesConfig, templates: list[str]) -> int:
    """Seconds the gate lease must outlive the worst case one gate run can reach.

    Each command gets `ATTEMPTS_PER_COMMAND` guarded attempts, and every
    attempt carries its own timeout retry (`_run_once_more_on_timeout`), so one
    attempt can spend a command's whole timeout budget two times over. The
    transition script is one more command on the same terms, and the trailing
    budget is the gate's own setup and teardown.
    """
    budget = sum(gates.timeout_for(template) for template in templates)
    # 2: the one timeout retry each attempt carries.
    executions = ATTEMPTS_PER_COMMAND * 2
    return executions * (budget + DEFAULT_GATE_TIMEOUT_SECONDS) + DEFAULT_GATE_TIMEOUT_SECONDS


def _run_once_more_on_timeout(
    command: str, cwd: Path, *, env: dict[str, str], timeout: int
) -> GateRunResult:
    """Run a gate command, and once more if it timed out.

    A timeout on a loaded host is often only slowness; a second attempt costs
    one more budget and spares a person a block that clears by itself. A
    command that could not run (UNAVAILABLE) or that failed is not retried:
    neither will change on its own.
    """
    first = _run_command(command, cwd, extra_env=env, timeout=timeout)
    if first.outcome is not GateOutcome.TIMEOUT:
        return first
    logger.warning("gate command timed out, retrying once: %s — %s", command, first.message)
    second = _run_command(command, cwd, extra_env=env, timeout=timeout)
    if second.outcome is GateOutcome.TIMEOUT:
        second = replace(second, message=f"{second.message}, on its retry too")
    return replace(second, timeout_retries=(command,))


def _naming_a_half_finished_operation(result: GateRunResult, repo_root: Path) -> GateRunResult:
    """A failed gate's result, saying first that it ran inside a merge or rebase.

    `lg-carry-product-831` blocked twice on the same gate output, and both times
    the tree was the difference: once mid-merge, once missing a workflow step the
    test reads. The block recorded the pytest output and nothing about the tree,
    so the only available move was to re-run the gate by hand — the re-roll
    CLAUDE.md forbids. A gate judging a half-merged tree is not judging the
    stage's work, and the block must say so without anyone re-running anything.
    """
    operation = operation_in_progress_at(repo_root)
    if not operation:
        return result
    logger.warning(
        "gate %r failed in %s while a %s was in progress", result.command, repo_root, operation
    )
    note = (
        f"the worktree was mid-{operation} when this gate ran, so it judged a tree that is "
        f"part {operation} and not the stage's work alone. Finish or abort the {operation} "
        "and re-run before reading the failure below as the stage's. "
    )
    return replace(result, message=f"{note}{result.message}")


@dataclass(frozen=True)
class _Attempt:
    """One run of a gate command: the verdict to keep, or why there is none."""

    #: The verdict, or None when the tree moved under the command.
    kept: GateRunResult | None
    #: The agent runs that wrote the tree in the command's window.
    contenders: tuple[str, ...] = ()
    #: What changed in that window, for the operator — not for the verdict.
    paths: tuple[str, ...] = ()
    #: Commands this attempt re-ran after a timeout. Carried even when `kept` is
    #: None: the retry was really spent, and the count a person reads is of what
    #: the gate did, not of what it decided. The VERDICT of a discarded attempt
    #: still goes nowhere — that is AC4, and the two travel separately.
    retries: tuple[str, ...] = ()


def _one_guarded_attempt(
    command: str, repo_root: Path, *, env: dict[str, str], timeout: int, writers: Writers | None
) -> _Attempt:
    """Run the command once and decide whether its verdict is about this tree."""
    since = utcnow()
    before = fingerprint(repo_root)
    result = _run_once_more_on_timeout(command, repo_root, env=env, timeout=timeout)
    # The after-fingerprint FIRST, and only then who wrote: who-wrote must be
    # asked over the whole interval what-changed is measured over. Fingerprinting
    # is a git status plus a content hash of every tracked file, so a run that
    # starts during it writes files the diff sees; asked over the shorter
    # interval, attribution misses them and the gate is reported FAILED with the
    # rewrite message — a race routed to the stage's own agent, which is the
    # collapse D3 exists to stop.
    after = fingerprint(repo_root) if before is not None else None
    contenders = tuple(str(run) for run in writers(since, utcnow())) if writers else ()
    guarded = before is not None and after is not None
    # `attributable` is the one place WHO wrote is weighed against WHAT changed:
    # None means no verdict over this tree may be kept, [] means nothing changed.
    changed = (
        attributable(before, after, agent_worked=bool(contenders))
        if guarded
        else (None if contenders else [])
    )
    if changed is None:
        moved = tuple(rewritten(before, after)) if guarded else ()
        logger.warning(
            "gate %r judged a tree %s wrote; discarding its result", command, ", ".join(contenders)
        )
        return _Attempt(None, contenders=contenders, paths=moved, retries=result.timeout_retries)
    if not result.ok:
        return _Attempt(_naming_a_half_finished_operation(result, repo_root))
    if not guarded:
        return _Attempt(replace(result, message=f"{UNGUARDED_MESSAGE} {result.message}".strip()))
    if not changed:
        return _Attempt(result)
    logger.warning("gate %r passed but rewrote %s", result.command, ", ".join(changed))
    return _Attempt(
        replace(result, ok=False, outcome=GateOutcome.FAILED, message=rewrite_message(changed))
    )


def _run_judging_an_unchanged_tree(
    command: str,
    repo_root: Path,
    *,
    env: dict[str, str],
    timeout: int,
    writers: Writers | None = None,
) -> GateRunResult:
    """The command's verdict, unless it rewrote an existing file, or an agent did.

    A gate that passed while rewriting what it judged FAILS (`gate_tree_guard`).
    A gate whose tree an agent run wrote during its window has no verdict at
    all: the result is discarded and the command run again, once. `writers`
    answers "which agent runs wrote this tree between these two moments"; with
    no session to ask — `_dry_run_one`'s throwaway checkout of HEAD, with no
    agent anywhere near it — it is None and the plain before/after guard
    stands, which is the correct reading there.

    One discard is silent: it costs a re-run and nothing a person must read. A
    second consecutive one is UNAVAILABLE (never FAILED, which would route a
    race to the stage's own agent) and says so.

    A discarded attempt's timeout retry is carried into whatever verdict is
    finally returned, because the retry was spent whether or not its verdict
    survived; `retried` counts COMMANDS, so a command retried in more than one
    attempt is still one entry.
    """
    attempts: list[_Attempt] = []
    for _ in range(ATTEMPTS_PER_COMMAND):
        attempt = _one_guarded_attempt(
            command, repo_root, env=env, timeout=timeout, writers=writers
        )
        attempts.append(attempt)
        if attempt.kept is not None:
            return replace(
                attempt.kept,
                timeout_retries=_commands_retried(attempts, attempt.kept.timeout_retries),
            )
    runs = sorted({run for attempt in attempts for run in attempt.contenders})
    paths = sorted({path for attempt in attempts for path in attempt.paths})
    return GateRunResult(
        ok=False,
        outcome=GateOutcome.UNAVAILABLE,
        message=contended_message(runs, paths, command),
        command=command,
        timeout_retries=_commands_retried(attempts, ()),
    )


def _commands_retried(attempts: list[_Attempt], kept: tuple[str, ...]) -> tuple[str, ...]:
    """Every command any attempt re-ran after a timeout, each named once.

    `_run_gate_commands` reports `len(retried)` as "N passed only on a retry
    after timing out", so the unit is the command. Order follows first use, so
    the count a person reads does not depend on set iteration.
    """
    ordered = dict.fromkeys([name for attempt in attempts for name in attempt.retries] + list(kept))
    return tuple(ordered)


def _run_gate_commands(
    session: Session,
    ticket: Ticket,
    repo_root: Path,
    context: dict[str, str],
    script: Path | None,
    templates: list[str],
    *,
    env: dict[str, str],
    gates: GatesConfig,
    writers: Writers | None = None,
) -> GateRunResult:
    """Run the transition script, then each configured command, stopping at the first failure."""
    ran = 0
    retried: list[str] = []
    script_verdict = TransitionScriptVerdict.NOT_CONFIGURED

    # The workspace transition-gate script runs first, and tolerates transitions
    # it doesn't model: the orchestrator emits one edge per stage advance, but a
    # workspace may gate only some of them. An unmodeled edge is "no gate here"
    # (skip), not a rejection — see _is_undefined_transition. A real gate failure
    # still blocks.
    if script is not None:
        # The handoff lives in the database, so point the workspace's gates at an
        # exported tree rather than the repo's tracked checkpoints. The export mirrors
        # the ticket's checkpoint dir first, because the todo gate reads the same
        # `--checkpoints-dir` and its artifact is still a committed file.
        export_for_gate(session, ticket, repo_root=repo_root)
        script_command = format_gate_command(
            f"{sys.executable} {script.relative_to(repo_root)} "
            f"--ticket-id {context['external_id']} "
            f"--transition {context['transition']} "
            f"--checkpoints-dir {HANDOFF_SCRATCH_SUBDIR}",
            context,
        )
        result = _run_judging_an_unchanged_tree(
            script_command,
            repo_root,
            env=env,
            timeout=DEFAULT_GATE_TIMEOUT_SECONDS,
            writers=writers,
        )
        retried += result.timeout_retries
        if result.ok:
            ran += 1
            script_verdict = TransitionScriptVerdict.MODELED
        elif _is_undefined_transition(result):
            # Still a pass: a script may gate only some edges. But never a quiet
            # one. A stage renamed in the builder makes every edge the script
            # keys by name land here, and an `info` line is reported nowhere.
            script_verdict = TransitionScriptVerdict.UNMODELED
            logger.warning(
                "workspace transition script does not model transition %r; none of "
                "its gates ran for this edge",
                context["transition"],
            )
        else:
            blocked = _blocking(result)
            # A script that could not run said nothing about the edge either way.
            heard = blocked.outcome is None or not blocked.outcome.reached_no_verdict
            return replace(
                blocked,
                transition_script=(TransitionScriptVerdict.MODELED if heard else script_verdict),
            )

    # Profile- and stage-configured gate commands (lint, static analysis, etc.)
    # are objective checks with no such notion of an "unmodeled" transition, so
    # any failure blocks.
    for template in templates:
        command = format_gate_command(template, context)
        result = _run_judging_an_unchanged_tree(
            command, repo_root, env=env, timeout=gates.timeout_for(template), writers=writers
        )
        retried += result.timeout_retries
        if not result.ok:
            return replace(
                _blocking(result),
                timeout_retries=tuple(retried),
                transition_script=script_verdict,
            )
        ran += 1

    unmodeled = (
        f"the workspace transition script does not model {context['transition']}, so none "
        "of its gates ran for this edge"
        if script_verdict is TransitionScriptVerdict.UNMODELED
        else ""
    )
    if ran == 0:
        return GateRunResult(
            ok=True,
            outcome=GateOutcome.SKIPPED,
            message=unmodeled or "no gate commands configured",
            timeout_retries=tuple(retried),
            transition_script=script_verdict,
        )

    message = f"passed {ran} gate command(s)"
    if retried:
        message += f"; {len(retried)} passed only on a retry after timing out"
    if unmodeled:
        message += f"; {unmodeled}"
    return GateRunResult(
        ok=True,
        outcome=GateOutcome.PASSED,
        message=message,
        timeout_retries=tuple(retried),
        transition_script=script_verdict,
    )


def run_gate_autofix(
    session: Session,
    profile: OrchestrationProfile,
    workspace: Workspace,
    ticket: Ticket,
    *,
    from_stage: str,
    to_stage: str,
    stage_def: WorkflowStageDef | None = None,
) -> GateAutofixResult:
    """Run the profile's mechanical fixer commands (ruff --fix, formatters, etc.)
    best-effort in the workspace root, after a transition gate failed. Fixers
    legitimately exit non-zero when unfixable issues remain, so their exit codes
    are ignored here — the caller re-runs the gate to decide whether the fix
    actually cleared it. Returns the (ANSI-stripped) combined output for logging.
    """
    if not profile.gates.enabled or not profile.gates.autofix_commands:
        return GateAutofixResult(ran=False, commands=[])

    # Same tree the gate ran in, or the fixer edits files nobody is checking.
    repo_root = resolve_ticket_root(session, ticket, workspace)
    if not repo_root.is_dir():
        return GateAutofixResult(
            ran=False, commands=[], output=f"Workspace repo path does not exist: {repo_root}"
        )

    context = build_gate_context(
        workspace=workspace,
        ticket=ticket,
        from_stage=from_stage,
        to_stage=to_stage,
        repo_root=repo_root,
        session=session,
    )

    # Byte-exact files (`.gitattributes` -text) are put back after the fixers.
    # Without knowing which they are, a fixer may not run at all.
    try:
        verbatim = verbatim_files.snapshot(repo_root)
    except VerbatimUnreadable as exc:
        return GateAutofixResult(
            ran=False,
            commands=[],
            output=f"Fixers not run: cannot tell which files are byte-exact ({exc})",
        )

    commands: list[str] = []
    chunks: list[str] = []
    for template in profile.gates.autofix_commands:
        command = format_gate_command(template, context)
        commands.append(command)
        result = _run_command(command, repo_root)
        body = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
        if not body and not result.ok:
            body = result.message
        if body:
            chunks.append(f"$ {command}\n{strip_ansi(body)}")

    restored = verbatim_files.restore(verbatim)
    if restored:
        logger.warning("Gate fixers rewrote byte-exact files in %s: %s", repo_root, restored)
        chunks.append(
            "Restored byte-exact files (.gitattributes -text) a fixer rewrote: "
            + ", ".join(restored)
        )
    return GateAutofixResult(ran=bool(commands), commands=commands, output="\n\n".join(chunks))


def run_check_in_turn(command: str, repo_root: Path, *, timeout: int) -> GateRunResult:
    """One check on an agent's live tree, run by the hook that guards the end of its turn.

    No lease and no unchanged-tree guard: the agent runs the same command from its own
    shell, inside the turn its agent-run lease covers, and it is the tree's only writer.
    The repo root is pinned to the tree: the hook carries the server's, which would aim a
    test at the server's own checkout.
    """
    pinned = {"LOREGARDEN_REPO_ROOT": str(repo_root)}
    return _run_command(command, repo_root, timeout=timeout, extra_env=pinned)


@dataclass(frozen=True)
class GateDryRun:
    template: str
    command: str
    result: GateRunResult
    duration_ms: int


@dataclass(frozen=True)
class GateDryRunReport:
    runs: list[GateDryRun]
    #: The commit the clean copy held, or "" when no copy could be made.
    head: str = ""


def dry_run_gate_commands(
    workspace: Workspace,
    templates: list[str],
    *,
    from_stage: str,
    to_stage: str,
) -> GateDryRunReport:
    """Run draft gate commands on a clean copy of the workspace's HEAD, every
    one of them, so an operator sees each command's verdict before a ticket does.

    Unlike `run_transition_gates` this does not stop at the first failure (the
    point is to see them all), and it runs no transition script, which needs a
    real ticket's exported handoff to judge anything. Blank entries are dropped,
    as the real run drops them. Never in the shared checkout
    (`gate_dry_run_checkout`), and a command that exits 0 after rewriting a file
    fails here as it would at a transition (`gate_tree_guard`).
    """
    drafts = [template for template in templates if template.strip()]
    with throwaway_checkout(resolve_workspace_root(workspace), workspace) as checkout:
        if checkout.path is None:
            context = sample_gate_context(workspace, from_stage=from_stage, to_stage=to_stage)
            refused = [
                GateDryRun(
                    template=template,
                    command=format_gate_command(template, context),
                    result=GateRunResult(
                        ok=False, outcome=GateOutcome.UNAVAILABLE, message=checkout.refusal
                    ),
                    duration_ms=0,
                )
                for template in drafts
            ]
            return GateDryRunReport(runs=refused)
        context = sample_gate_context(
            workspace, from_stage=from_stage, to_stage=to_stage, repo_root=checkout.path
        )
        runs = [_dry_run_one(template, context, checkout.path) for template in drafts]
        return GateDryRunReport(runs=runs, head=checkout.head)


def _dry_run_one(template: str, context: dict[str, str], tree: Path) -> GateDryRun:
    command = format_gate_command(template, context)
    started = time.monotonic()
    before = fingerprint(tree)
    result = _run_command(command, tree)
    after = fingerprint(tree) if before is not None else None
    changed = rewritten(before, after) if before is not None and after is not None else []
    if result.ok and changed:
        result = replace(
            result, ok=False, outcome=GateOutcome.FAILED, message=rewrite_message(changed)
        )
    elapsed = int((time.monotonic() - started) * 1000)
    return GateDryRun(template=template, command=command, result=result, duration_ms=elapsed)
