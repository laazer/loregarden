"""Whether a workspace can run a ticket, asked before any stage spends a turn.

Several blocks were environment problems found deep in a run: a workspace
whose repo path did not exist (tin-slice-card-6), instance templates nobody
had declared, found at visual review after four lanes had run
(blob-sprite-studio-226), gate commands that could not start. Each one is
knowable at zero tokens before the first stage. This module asks, and both
`readiness_gate` (which holds the ticket) and the doctor (which reports per
workspace) read the same answers, so the two cannot disagree.

Three checks:

- **The repo.** The workspace's repo path is a directory and a git repository.
  The other two read the tree, so when this fails they are not asked.
- **Gate commands.** Every command the orchestration profile configures can
  start (`doctor_gate_commands`, the same resolver the doctor's
  `gate_commands_resolve` uses).
- **Visual declarations.** A launchable instance template and the capture
  runner, which the visual QA lane needs to drive and photograph anything
  (`visual_qa_result.workspace_declarations`; `.loregarden/review.yaml` is
  the Review page's launcher and is not owed).
  Owed only when the ticket is owed a capture, and that is decided by the
  design stage's own record (`visual_qa_result._no_user_facing_surface`), not
  before. Asking at intake would hold every backend ticket in every workspace
  that declares no instance (four of five live ones on 2026-12-05), so this
  check waits until the design output names a surface and a visual lane is
  still ahead. It then holds before the next stage runs instead of after the
  review lanes have spent their turns.

The repo is asked before every stage: the path can vanish under a ticket
mid-run (a checkout moved or deleted), and the executor's own check fails a
run it has already created, which the autopilot then re-dispatched as "a stage
run failed with retry budget left".
Gate commands are asked before the first stage only (no stage done yet):
nothing a stage does changes them, and the per-stage dispatch preflight
(`doctor.DISPATCH_PREFLIGHT_CHECKS`) already covers the checkout's shape.

The doctor also warns when git ignores a declaration file
(`.loregarden/review.yaml`, `.loregarden/instances.yaml`): a workspace that
ignores `.loregarden/` whole (blobert's `.git/info/exclude`, until 2026-12-16)
can never commit a new one, and nothing else says why it never arrives.

Read-only: nothing is executed but `git rev-parse` and `git check-ignore`.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import assert_never

from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.models.domain import (
    DoctorCheck,
    DoctorFinding,
    DoctorStatus,
    StageStatus,
    Ticket,
    WorkflowStageDef,
    Workspace,
    WorkspaceRootReason,
)
from loregarden.services.doctor_gate_commands import (
    configured_gate_commands,
    unresolved_gate_commands,
)
from loregarden.services.git.git_ignore_rules import ignoring_rule
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.orchestration_profile import resolve_orchestration_profile
from loregarden.services.review_config import CONFIG_FILE
from loregarden.services.tickets.ticket_template_file import TEMPLATE_FILE
from loregarden.services.ux_answers import latest_ux_answers
from loregarden.services.visual_qa_result import latest_visual_qa_result, workspace_declarations
from loregarden.services.workflow_service import resolve_workspace_stages
from loregarden.services.workspace_paths import resolve_workspace_root_with_reason
from sqlmodel import Session

#: Stage statuses after which a stage needs nothing more from the workspace.
_SETTLED = frozenset({StageStatus.DONE, StageStatus.WONT_DO})


class ReadinessCheck(StrEnum):
    REPO = "repo"
    GATE_COMMANDS = "gate_commands"
    VISUAL_DECLARATIONS = "visual_declarations"
    IGNORED_DECLARATIONS = "ignored_declarations"

    @property
    def label(self) -> str:
        """The check in a few words, for a one-line summary."""
        return _LABELS[self]


_LABELS = {
    ReadinessCheck.REPO: "repo path",
    ReadinessCheck.GATE_COMMANDS: "gate commands",
    ReadinessCheck.VISUAL_DECLARATIONS: "visual review files",
    ReadinessCheck.IGNORED_DECLARATIONS: "ignored declaration files",
}


@dataclass(frozen=True)
class ReadinessGap:
    """One missing piece: what is missing, and what a person does about it."""

    check: ReadinessCheck
    missing: str
    fix: str

    def line(self) -> str:
        return f"{self.missing} Fix: {self.fix}"


def _repo_gap(workspace: Workspace, root: Path) -> ReadinessGap | None:
    """What is wrong with this workspace's repository, or None when nothing is.

    Exhaustive over `WorkspaceRootReason`, and the three rungs keep three
    distinct sets of words: an operator told "the root is unusable" cannot tell
    an unrecorded path from a path that is simply not there, and the two have
    different recoveries. The empty-string gap must never print the path it
    resolved to — that path is loregarden's own checkout, and printing it is how
    the finding tells the operator their workspace is fine.
    """
    _, reason = resolve_workspace_root_with_reason(workspace)
    match reason:
        case WorkspaceRootReason.EMPTY_REPO_PATH:
            return ReadinessGap(
                ReadinessCheck.REPO,
                f"Workspace {workspace.slug} records an empty repo_path, so it has no "
                "repository: the empty string is not a path, and resolving it would reach "
                "loregarden's own checkout.",
                "Set repo_path in workspace settings to this project's checkout, then "
                "bootstrap it with loregarden_bootstrap_workspace.",
            )
        case WorkspaceRootReason.ROOT_NOT_A_DIRECTORY:
            return ReadinessGap(
                ReadinessCheck.REPO,
                f"Workspace {workspace.slug}'s repo path does not exist: {root}.",
                "Set the repo path in workspace settings to the repository's checkout.",
            )
        case WorkspaceRootReason.ORDINARY:
            return _not_a_repository_gap(workspace, root)
        case _ as unreachable:
            assert_never(unreachable)


def _not_a_repository_gap(workspace: Workspace, root: Path) -> ReadinessGap | None:
    """The one gap that needs the tree read rather than the path resolved."""
    proc = run_git(["rev-parse", "--git-dir"], cwd=root, capture_output=True, text=True)
    if proc.returncode != 0:
        return ReadinessGap(
            ReadinessCheck.REPO,
            f"Workspace {workspace.slug}'s repo path is not a git repository: {root} "
            f"({(proc.stderr or '').strip() or f'git exited {proc.returncode}'}).",
            "Point the workspace at the repository's checkout, or run `git init` there.",
        )
    return None


def _gate_command_gaps(workspace: Workspace, root: Path) -> list[ReadinessGap]:
    configured = configured_gate_commands(resolve_orchestration_profile(workspace))
    return [
        ReadinessGap(
            ReadinessCheck.GATE_COMMANDS,
            f"Gate command cannot start from {root}: {command.describe()}.",
            f"Point the profile's {command.source} at a path that exists in the "
            "repository, or install the executable.",
        )
        for command in unresolved_gate_commands(configured, root)
    ]


def workspace_gaps(workspace: Workspace, root: Path) -> list[ReadinessGap]:
    """The repo and gate-command gaps, in that order; [] when the workspace is ready."""
    repo = _repo_gap(workspace, root)
    if repo is not None:
        return [repo]
    return _gate_command_gaps(workspace, root)


def _has_visual_lane(stage: WorkflowStageDef) -> bool:
    agents = {stage.agent_id}
    agents.update(spec.agent_id for spec in stage.parallel_agents)
    agents.update(route.agent_id for route in stage.classify_routes)
    return VISUAL_QA_AGENT_ID in agents


def _declaration_gap(
    session: Session, workspace: Workspace, ticket: Ticket | None
) -> ReadinessGap | None:
    _, missing = workspace_declarations(session, workspace, ticket)
    if not missing:
        return None
    files = ", ".join(missing)
    return ReadinessGap(
        ReadinessCheck.VISUAL_DECLARATIONS,
        f"Workspace {workspace.slug} is missing {files}, so the visual QA lane has "
        f"{_nothing_to(missing)}.",
        _declaration_fix(workspace.slug, missing),
    )


def _nothing_to(missing: list[str]) -> str:
    template_missing = str(TEMPLATE_FILE) in missing
    runner_missing = any(item != str(TEMPLATE_FILE) for item in missing)
    if template_missing and runner_missing:
        return "nothing to launch or photograph"
    if runner_missing:
        return "nothing to photograph"
    return "nothing to launch"


def _declaration_fix(slug: str, missing: list[str]) -> str:
    runner_missing = any(item != str(TEMPLATE_FILE) for item in missing)
    template_missing = str(TEMPLATE_FILE) in missing
    if runner_missing and not template_missing:
        return (
            "Commit a visual-qa npm script in client/package.json or package.json, "
            f"and the entry file that script runs, to {slug}'s repository."
        )
    if runner_missing:
        return (
            f"Commit {TEMPLATE_FILE} and a visual-qa npm script in client/package.json "
            f"or package.json, and the entry file that script runs, to {slug}'s repository."
        )
    return f"Commit {', '.join(missing)} to {slug}'s repository."


#: Files loregarden reads from a workspace's repository, so a branch must be able to commit them.
DECLARATION_FILES = (CONFIG_FILE, TEMPLATE_FILE)


def _ignored_declaration_gap(workspace: Workspace, root: Path) -> ReadinessGap | None:
    """The declaration files git would ignore in ``root``, by the rule that ignores each."""
    try:
        rules = {path: ignoring_rule(root, str(path)) for path in DECLARATION_FILES}
    except ValueError as exc:
        return ReadinessGap(
            ReadinessCheck.IGNORED_DECLARATIONS,
            f"Whether {workspace.slug} ignores its declaration files could not be asked: {exc}",
            "Check that git runs in the workspace's repository.",
        )
    ignored = {path: rule for path, rule in rules.items() if rule is not None}
    if not ignored:
        return None
    named = "; ".join(f"{path} by {rule}" for path, rule in ignored.items())
    return ReadinessGap(
        ReadinessCheck.IGNORED_DECLARATIONS,
        f"Workspace {workspace.slug} ignores files loregarden reads from its repository "
        f"({named}), so a new or changed one never reaches a commit.",
        "Re-include them after that rule (`!.loregarden/review.yaml`, "
        "`!.loregarden/instances.yaml`), or narrow it; a rule on `.loregarden/` itself "
        "cannot be re-included, so make it `.loregarden/*`.",
    )


def _capture_owed(session: Session, ticket: Ticket) -> bool:
    """Whether the design stage recorded a user-facing surface and nothing captured it yet.

    An unreadable record answers False here: the visual lane itself holds on it
    and names the record (`missing_visual_qa_result`), and that is the hold
    that can say what is wrong with it.
    """
    try:
        if latest_visual_qa_result(session, ticket) is not None:
            return False
        answers = latest_ux_answers(session, ticket)
    # silent-ok: missing_visual_qa_result holds the lane on this same error and names the record
    except ValueError:
        return False
    return answers is not None and not answers.no_change_reason


def ticket_gaps(
    session: Session,
    workspace: Workspace,
    root: Path,
    ticket: Ticket,
    stages: list[WorkflowStageDef],
    statuses: dict[str, StageStatus],
) -> list[ReadinessGap]:
    """What stops ``ticket``'s next stage from being worth dispatching, or []."""
    # The repo before every stage: a checkout moved or deleted mid-ticket fails
    # each later dispatch before its agent starts, and asked only before the
    # first stage, it let the drivers re-dispatch into that failure (29 runs on
    # three tin-slice-card tickets, 2026-12-02..03). One stat and one rev-parse.
    repo = _repo_gap(workspace, root)
    if repo is not None:
        return [repo]
    gaps: list[ReadinessGap] = []
    if not any(status in _SETTLED for status in statuses.values()):
        gaps = _gate_command_gaps(workspace, root)
    lane_ahead = any(
        _has_visual_lane(stage) and statuses.get(stage.key) not in _SETTLED for stage in stages
    )
    if lane_ahead and _capture_owed(session, ticket):
        declaration = _declaration_gap(session, workspace, ticket)
        if declaration is not None:
            gaps.append(declaration)
    return gaps


def _warnings(session: Session, workspace: Workspace, repo_root: Path) -> list[ReadinessGap]:
    """What holds some tickets, not every one: declarations missing or ignored."""
    _, stages = resolve_workspace_stages(session, workspace)
    found = [
        _declaration_gap(session, workspace, None)
        if any(_has_visual_lane(stage) for stage in stages)
        else None,
        _ignored_declaration_gap(workspace, repo_root),
    ]
    return [gap for gap in found if gap is not None]


def check_workspace_readiness(
    session: Session, workspace: Workspace, repo_root: Path
) -> DoctorFinding:
    """The doctor's half: the same checks a ticket's first stage is held on.

    Repo and gate-command gaps FAIL, as they hold every ticket. Missing visual
    declarations WARN when the workspace's workflow has a visual lane: they
    hold only a ticket whose design output names a surface. Ignored
    declaration files WARN: they stop only a ticket that adds or changes one.
    """
    gaps = workspace_gaps(workspace, repo_root)
    status = DoctorStatus.FAIL if gaps else DoctorStatus.PASS
    if not gaps:
        gaps = _warnings(session, workspace, repo_root)
        status = DoctorStatus.WARN if gaps else DoctorStatus.PASS
    if not gaps:
        return DoctorFinding(
            check=DoctorCheck.WORKSPACE_READINESS,
            finding=f"{workspace.slug} is ready: its repo and gate commands resolve.",
        )
    return DoctorFinding(
        check=DoctorCheck.WORKSPACE_READINESS,
        status=status,
        finding=" ".join(gap.missing for gap in gaps),
        remediation=" ".join(gap.fix for gap in gaps),
    )
