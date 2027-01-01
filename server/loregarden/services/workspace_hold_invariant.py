"""Invariant: a ticket held by the workspace readiness check is held for a gap that still exists.

`readiness_gate` blocks a ticket, unspawned, on what its workspace is missing,
and the gap closes outside the database (a file is committed, or the check stops
owing it), so nothing re-asked and the ticket waited on a card whose fix was
already in. lg-work-model-2925, lg-reference-sources-358 and
lg-reference-sources-1912 were held on 2026-12-06 for a review.yaml the visual
lane never used (lg-intervention-guards-3027). This was report-only until
lmkr-muse-build-93 sat blocked for a file that had landed three minutes after its
hold (2026-12-23): the start a person made is what the hold interrupted, so the
repair carries that drive on, on its own terms, unless a person has stopped it.

A second invariant here reports the loop the hold exists to stop: a ticket's
stage dispatched again into a repo path that is not there (29 runs on
tin-slice-card-6, -7 and -51, lg-workflow-integrity-3261).

Kept apart from `readiness_gate` (the writer), which reaches the orchestrator
through `orchestration_callbacks`; the invariant machinery imports this module.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
from collections.abc import Sequence
from datetime import date, datetime, timezone
from pathlib import Path

from loregarden.models.domain import (
    AgentRun,
    Approval,
    ApprovalKind,
    ApprovalStatus,
    Artifact,
    ArtifactKind,
    InvariantReentry,
    RunStatus,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.models.domain.artifact_kind_enums import ReworkArtifactKind
from loregarden.models.domain.block_kinds import BlockKind
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES, SETTLED_TICKET_STATES
from loregarden.services.base_delivery import base_shas
from loregarden.services.dependency_release import stopped_by_a_person
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.git.remote_base import has_origin
from loregarden.services.invariants import Invariant, Violation, violation_tickets
from loregarden.services.orchestration_recovery import (
    InterruptionResume,
    admit_resumes,
    requeue_and_plan_resume,
    schedule_interrupted_resumes,
)
from loregarden.services.readiness_gate import workspace_hold_lead
from loregarden.services.rework_feedback import reset_rework_budget, rework_reroute_count
from loregarden.services.runs.run_failure import WORKSPACE_MISSING_PREFIX
from loregarden.services.stale_stage_cards import close_still_pending
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.visual_qa_result import VisualQaOutcome
from loregarden.services.workflow_service import resolve_ticket_stages, workflow_instance_for
from loregarden.services.workflow_state import parse_stage_map
from loregarden.services.workspace_capture_runner import (
    CAPTURE_RUNNER_TOKEN,
    CaptureReading,
    capture_declaration,
    capture_entry_named_by_package,
    capture_is_declared,
)
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.workspace_readiness import ticket_gaps
from pydantic import BaseModel, ConfigDict, ValidationError
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

RESUME_REASON = "What its workspace was missing is there now."


def _refresh_base(workspace: Workspace) -> None:
    """Fetch the base a missing file lands on, at most as often as `base_shas` allows.

    Without it a file merged on GitHub is seen only once something else fetches.
    """
    root = resolve_workspace_root(workspace)
    try:
        if has_origin(root):
            base_shas(root, base_branch(workspace))
    except (OSError, RuntimeError) as exc:
        # The gap check below still answers, from the last fetch.
        logger.warning("Could not refresh %s's base for its held tickets: %s", workspace.slug, exc)


def stale_workspace_holds(session: Session) -> list[Violation]:
    """Blocked tickets whose workspace readiness hold no longer finds a gap.

    A ticket whose last drive a person cancelled is left out: resuming it would
    undo the stop.

    `entered_at` is the ticket's `updated_at`: the gap closes outside the
    database (a commit to the workspace's repository), so no row dates it.
    """
    held = session.exec(
        select(Ticket)
        .where(Ticket.state == TicketState.BLOCKED)
        .where(Ticket.block_kind == BlockKind.HUMAN_ACTION)
        .where(col(Ticket.blocking_issues).startswith("Workspace "))
    ).all()
    found: list[Violation] = []
    for ticket in held:
        workspace = workspace_for_ticket(session, ticket)
        if workspace is None or not ticket.blocking_issues.startswith(
            workspace_hold_lead(workspace.slug)
        ):
            continue
        if stopped_by_a_person(session, ticket):
            continue
        _refresh_base(workspace)
        # The held stage is BLOCKED, which the dispatcher's next-stage choice
        # skips; the gaps are asked over the same map the hold read.
        instance = workflow_instance_for(session, ticket.id)
        _, stages = resolve_ticket_stages(session, ticket)
        if instance is None or not stages:
            continue
        gaps = ticket_gaps(
            session,
            workspace,
            resolve_workspace_root(workspace),
            ticket,
            stages,
            parse_stage_map(instance, stages),
        )
        if gaps:
            continue
        found.append(
            Violation(
                subject_id=ticket.id,
                ticket_id=ticket.id,
                entered_at=ticket.updated_at,
                detail=(
                    f"{ticket.external_id} is held at '{ticket.workflow_stage_key}' for what "
                    f"{workspace.slug} was missing, and the readiness check now finds nothing"
                ),
            )
        )
    return found


def _close_cards(session: Session, ticket: Ticket, stage_key: str) -> None:
    """Close the hold's own card. A requeue leaves it, not knowing the work is done; this does."""
    pending = session.exec(
        select(Approval.id)
        .where(Approval.ticket_id == ticket.id)
        .where(Approval.stage_key == stage_key)
        .where(Approval.kind == ApprovalKind.HUMAN_ACTION)
        .where(Approval.status == ApprovalStatus.PENDING)
    ).all()
    close_still_pending(session, pending, lambda _card: RESUME_REASON)


def _resume_holds(session: Session, violations: Sequence[Violation]) -> int:
    """Requeue each held stage and carry its drive on. Returns how many left the hold."""
    plans: list[tuple[Ticket, InterruptionResume]] = []
    resumed: list[str] = []
    for ticket in violation_tickets(session, violations):
        session.refresh(ticket)
        workspace = workspace_for_ticket(session, ticket)
        if (
            workspace is None
            or ticket.state is not TicketState.BLOCKED
            or not ticket.blocking_issues.startswith(workspace_hold_lead(workspace.slug))
        ):
            continue  # a person got there first
        stage_key = ticket.workflow_stage_key
        plan = requeue_and_plan_resume(session, ticket, stage_key, reason=RESUME_REASON)
        session.refresh(ticket)
        if ticket.state is TicketState.BLOCKED:
            continue
        _close_cards(session, ticket, stage_key)
        resumed.append(ticket.external_id)
        if plan is not None:
            plans.append((ticket, plan))
    requests, _ = admit_resumes(session, plans)
    schedule_interrupted_resumes(requests)
    if resumed:
        logger.warning("Workspace gap closed; resumed %s", ", ".join(resumed))
    return len(resumed)


WORKSPACE_HOLDS_NAME_A_LIVE_GAP = Invariant(
    name="workspace_holds_name_a_live_gap",
    ticket="lg-intervention-guards-3027",
    statement=(
        "a ticket blocked by the workspace readiness check is blocked for a gap the "
        "check still finds"
    ),
    detect=stale_workspace_holds,
    repair=_resume_holds,
    reentry=InvariantReentry.EXPECTED,
    expected_because=(
        "the gap closes by a person committing the missing file, outside the database, "
        "so every resume starts here"
    ),
    since=date(2026, 12, 7),
)


def _missing_repo_runs(session: Session, ticket: Ticket) -> list[AgentRun]:
    """The ticket's current stage's runs, newest first, while the newest failed on the repo."""
    runs = list(
        session.exec(
            select(AgentRun)
            .where(AgentRun.ticket_id == ticket.id)
            .where(AgentRun.stage_key == ticket.workflow_stage_key)
            .order_by(col(AgentRun.created_at).desc())
        ).all()
    )
    if not runs or not _failed_on_missing_repo(runs[0]):
        return []
    return [run for run in runs if _failed_on_missing_repo(run)]


def _failed_on_missing_repo(run: AgentRun) -> bool:
    return run.status is RunStatus.FAILED and (run.stderr or "").startswith(
        WORKSPACE_MISSING_PREFIX
    )


def redispatched_into_missing_repos(session: Session) -> list[Violation]:
    """Open tickets whose stage was dispatched again after its repo path was found missing.

    One such run is the race the hold cannot close (the path vanished between
    the hold's check and the spawn); a second on the same stage means a dispatch
    went past the hold. `entered_at` is the second run's start.
    """
    open_tickets = session.exec(
        select(Ticket)
        .where(col(Ticket.state).not_in(list(SETTLED_TICKET_STATES)))
        .where(Ticket.workflow_stage_key != "")
    ).all()
    found: list[Violation] = []
    for ticket in open_tickets:
        runs = _missing_repo_runs(session, ticket)
        if len(runs) < 2:
            continue
        found.append(
            Violation(
                subject_id=ticket.id,
                ticket_id=ticket.id,
                entered_at=runs[-2].created_at,
                detail=(
                    f"{ticket.external_id}'s '{ticket.workflow_stage_key}' was dispatched "
                    f"{len(runs)} times into a missing repo path: "
                    f"{runs[0].stderr.removeprefix(WORKSPACE_MISSING_PREFIX)[:200]}"
                ),
            )
        )
    return found


NO_STAGE_IS_REDISPATCHED_INTO_A_MISSING_REPO = Invariant(
    name="no_stage_is_redispatched_into_a_missing_repo",
    ticket="lg-workflow-integrity-3261",
    statement=(
        "no open ticket's stage is dispatched again after a run found its workspace "
        "repo path missing"
    ),
    detect=redispatched_into_missing_repos,
    # Only a person can point the workspace at its checkout.
    repair=None,
    unrepaired_action=(
        "Fix the workspace's repo path in workspace settings, then requeue the stage "
        "(loregarden_requeue_ticket); the readiness hold refuses it until the path exists."
    ),
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 12),
    prevented_by=(
        "server/tests/test_workspace_readiness.py"
        "::test_a_repo_path_that_vanishes_mid_ticket_holds_the_next_stage_once"
    ),
)


_REVIEW_STAGE = "review"
_REGULAR_FILE_MODES = frozenset({"100644", "100755"})
_CAPTURE_ENTRY_MARKERS = (".mjs", ".cjs", ".mts", "visual-qa.")


class _VisualOutcome(BaseModel):
    model_config = ConfigDict(extra="ignore")
    outcome: str = ""
    capture_declared_when_recorded: bool | None = None


class _ReworkTarget(BaseModel):
    model_config = ConfigDict(extra="ignore")
    target_stage: str = ""


def tickets_that_spent_review_reroutes_on_undeclared_capture(session: Session) -> list[Ticket]:
    """Tickets whose review reroutes were spent on a `not_captured` visual result.

    Keys on artifact kind, `content_json.target_stage`, and the outcome. Does
    not key on an artifact title. The capture reader is consulted for the
    ticket's tree so the same records still identify the ticket after the
    runner is declared.
    """
    not_captured = _ticket_ids_with_not_captured(session)
    review_rework = _ticket_ids_with_review_rework(session)
    found: list[Ticket] = []
    for ticket_id in not_captured & review_rework:
        ticket = session.get(Ticket, ticket_id)
        if ticket is None:
            continue
        workspace = workspace_for_ticket(session, ticket)
        if workspace is None:
            continue
        capture_declaration(session, workspace, ticket)
        found.append(ticket)
    return found


def _ticket_ids_with_not_captured(session: Session) -> set[str]:
    rows = session.exec(
        select(Artifact).where(Artifact.kind == ArtifactKind.VISUAL_QA_RESULT)
    ).all()
    found: set[str] = set()
    for row in rows:
        try:
            parsed = _VisualOutcome.model_validate(json.loads(row.content_json or "{}"))
        except (json.JSONDecodeError, ValidationError):
            logger.warning(
                "visual QA result %s is unreadable while identifying capture spend", row.id
            )
            continue
        if parsed.outcome == VisualQaOutcome.NOT_CAPTURED and row.ticket_id:
            found.add(row.ticket_id)
    return found


def _ticket_ids_with_review_rework(session: Session) -> set[str]:
    rows = session.exec(select(Artifact).where(Artifact.kind == ReworkArtifactKind.FEEDBACK)).all()
    found: set[str] = set()
    for row in rows:
        try:
            parsed = _ReworkTarget.model_validate(json.loads(row.content_json or "{}"))
        except (json.JSONDecodeError, ValidationError):
            logger.warning(
                "rework feedback %s is unreadable while identifying capture spend", row.id
            )
            continue
        if parsed.target_stage == _REVIEW_STAGE and row.ticket_id:
            found.add(row.ticket_id)
    return found


def spent_review_reroutes_on_a_missing_capture_runner(session: Session) -> list[Violation]:
    """Open tickets that spent review reroutes while capture was undeclared, and can capture now."""
    found: list[Violation] = []
    for ticket in tickets_that_spent_review_reroutes_on_undeclared_capture(session):
        if ticket.state in CLOSED_TICKET_STATES:
            continue
        if stopped_by_a_person(session, ticket):
            continue
        workspace = workspace_for_ticket(session, ticket)
        if workspace is None or not capture_is_declared(session, workspace, ticket):
            continue
        if rework_reroute_count(session, ticket, _REVIEW_STAGE) == 0 and (
            ticket.state is not TicketState.BLOCKED
        ):
            continue
        if not _runner_appeared_after_the_spend(session, workspace, ticket):
            continue
        found.append(
            Violation(
                subject_id=ticket.id,
                ticket_id=ticket.id,
                entered_at=ticket.updated_at,
                detail=(
                    f"{ticket.external_id} spent review reroutes while {workspace.slug} "
                    "could not photograph, and the capture runner is declared now"
                ),
            )
        )
    return found


def _runner_appeared_after_the_spend(
    session: Session, workspace: Workspace, ticket: Ticket
) -> bool:
    """Whether capture was undeclared at the first not_captured and is declared now.

    A stamped record answers that directly: a later package.json mtime is not
    the runner appearing. An unstamped historical row dates the declaration as
    a whole — the first git commit that completed it, or the files' birth
    times when the copy is not a git tree.
    """
    reading = capture_declaration(session, workspace, ticket)
    spend = _earliest_not_captured(session, ticket)
    if spend is None:
        return False
    spend_at, declared_then = spend
    if declared_then is True:
        return False
    if declared_then is False:
        return True
    if spend_at.tzinfo is None:
        spend_at = spend_at.replace(tzinfo=timezone.utc)
    appeared = _when_the_declaring_copy_appeared(reading, spend_at)
    if appeared is None:
        return False
    return appeared > spend_at


def _when_the_declaring_copy_appeared(
    reading: CaptureReading, spend_at: datetime
) -> datetime | None:
    """When the copy that declares capture grew that declaration, or None.

    The declaration is complete only when both the package script and the
    entry file are present. Git history dates that completion; commit times
    are whole seconds, so a same-second spend falls back to birth time. A
    copy with no git tree dates the files by birth time, which a later mtime
    does not move.
    """
    if not reading.is_declared or reading.package_rel is None or reading.entry_rel is None:
        return None
    git_at = _when_git_declaration_appeared(reading)
    disk_at = _when_disk_declaration_appeared(reading)
    if git_at is None:
        return disk_at
    if disk_at is not None and git_at.replace(microsecond=0) == spend_at.replace(microsecond=0):
        return disk_at
    return git_at


def _when_git_declaration_appeared(reading: CaptureReading) -> datetime | None:
    repo, ref = _git_dating_target(reading)
    if repo is None or not ref or reading.package_rel is None or reading.entry_rel is None:
        return None
    for sha, appeared in _commits_touching_declaration(repo, ref, reading):
        if _commit_declares_capture(repo, sha, reading.package_rel, reading.entry_rel):
            return appeared
    return None


def _git_dating_target(reading: CaptureReading) -> tuple[Path | None, str]:
    if reading.copy_root is not None and (reading.copy_root / ".git").exists():
        return reading.copy_root, reading.copy_ref or "HEAD"
    if reading.copy_root is None and reading.repo_root is not None and reading.copy_ref:
        return reading.repo_root, reading.copy_ref
    return None, ""


def _commits_touching_declaration(
    repo: Path, ref: str, reading: CaptureReading
) -> list[tuple[str, datetime]]:
    logged = run_git(
        [
            "log",
            "--reverse",
            "--format=%H%x09%cI",
            ref,
            "--",
            reading.package_rel.as_posix(),
            reading.entry_rel.as_posix(),
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if logged.returncode != 0:
        logger.warning(
            "could not date capture declaration on %s while repairing spend: %s",
            ref,
            logged.stderr.strip(),
        )
        return []
    found: list[tuple[str, datetime]] = []
    for line in logged.stdout.splitlines():
        parsed = _parse_commit_line(line, ref)
        if parsed is not None:
            found.append(parsed)
    return found


def _parse_commit_line(line: str, ref: str) -> tuple[str, datetime] | None:
    sha, separator, stamp = line.partition("\t")
    if not separator or not sha or not stamp:
        return None
    try:
        appeared = datetime.fromisoformat(stamp)
    except ValueError as exc:
        logger.warning("unreadable commit time for %s on %s: %s", sha, ref, exc)
        return None
    if appeared.tzinfo is None:
        appeared = appeared.replace(tzinfo=timezone.utc)
    return sha, appeared


def _commit_declares_capture(repo: Path, sha: str, package: Path, entry: Path) -> bool:
    if not _commit_has_regular_file(repo, sha, package):
        return False
    shown = run_git(
        ["show", f"{sha}:{package.as_posix()}"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if shown.returncode != 0:
        return False
    named = capture_entry_named_by_package(package, shown.stdout)
    if named != entry:
        return False
    return _commit_has_regular_file(repo, sha, named)


def _commit_has_regular_file(repo: Path, sha: str, path: Path) -> bool:
    listed = run_git(
        ["ls-tree", sha, "--", path.as_posix()],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    if listed.returncode != 0 or not listed.stdout.strip():
        return False
    return listed.stdout.split(None, 1)[0] in _REGULAR_FILE_MODES


def _when_disk_declaration_appeared(reading: CaptureReading) -> datetime | None:
    if reading.copy_root is None or reading.package_rel is None or reading.entry_rel is None:
        return None
    package_at = _when_disk_file_appeared(reading.copy_root, reading.package_rel)
    entry_at = _when_disk_file_appeared(reading.copy_root, reading.entry_rel)
    if package_at is None or entry_at is None:
        return None
    return max(package_at, entry_at)


def _when_disk_file_appeared(root: Path, relative: Path) -> datetime | None:
    path = _file_on_copy(root, relative)
    if path is None:
        return None
    birth = _birth_seconds(path)
    if birth is None:
        logger.warning("could not read birth time of %s while repairing capture spend", path)
        return None
    return datetime.fromtimestamp(birth, tz=timezone.utc)


def _file_on_copy(root: Path, relative: Path) -> Path | None:
    target = root / relative
    try:
        resolved = target.resolve()
        resolved.relative_to(root.resolve())
    except (OSError, ValueError) as exc:
        logger.warning("capture path %s is not on copy %s: %s", relative, root, exc)
        return None
    if not resolved.is_file():
        return None
    return resolved


def _birth_seconds(path: Path) -> float | None:
    try:
        stamped = path.stat()
    except OSError as exc:
        logger.warning("could not stat %s while repairing capture spend: %s", path, exc)
        return None
    try:
        birth = stamped.st_birthtime
    except AttributeError:
        birth = 0.0
    if birth:
        return float(birth)
    return _stat_birth_seconds(path)


def _stat_birth_seconds(path: Path) -> float | None:
    """Birth time from `stat`, with its fraction of a second.

    Linux is read through `%w`, not `%W`: bare `%W` is whole seconds, which dates
    a file born in the same second as the spend before it, and uutils' `stat`
    (Ubuntu 26.04) ignores the precision in `%.9W` without saying so.
    """
    on_linux = sys.platform.startswith("linux")
    flag, fmt = ("-c", "%w") if on_linux else ("-f", "%B")
    ran = subprocess.run(
        ["stat", flag, fmt, str(path)],
        capture_output=True,
        text=True,
        check=False,
    )
    printed = ran.stdout.strip()
    if ran.returncode != 0 or not printed:
        logger.warning(
            "stat birth time failed for %s while repairing capture spend: %s",
            path,
            ran.stderr.strip(),
        )
        return None
    try:
        birth = _seconds_from_linux_birth(printed) if on_linux else float(printed)
    except ValueError as exc:
        logger.warning("unreadable birth time for %s: %s", path, exc)
        return None
    return birth or None


def _seconds_from_linux_birth(printed: str) -> float:
    """`2027-01-01 02:27:09.121498011 +0000` as epoch seconds; `-`, no birth time, raises."""
    whole, _, rest = printed.partition(".")
    fraction, _, offset = rest.partition(" ")
    stamped = datetime.strptime(f"{whole}.{fraction[:6]} {offset}", "%Y-%m-%d %H:%M:%S.%f %z")
    return stamped.timestamp()


def _earliest_not_captured(session: Session, ticket: Ticket) -> tuple[datetime, bool | None] | None:
    rows = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id)
        .where(Artifact.kind == ArtifactKind.VISUAL_QA_RESULT)
        .order_by(col(Artifact.created_at))
    ).all()
    for row in rows:
        try:
            parsed = _VisualOutcome.model_validate(json.loads(row.content_json or "{}"))
        except (json.JSONDecodeError, ValidationError):
            logger.warning("visual QA result %s is unreadable while dating capture spend", row.id)
            continue
        if parsed.outcome == VisualQaOutcome.NOT_CAPTURED:
            return row.created_at, parsed.capture_declared_when_recorded
    return None


def _restore_spent_review_budget(session: Session, violations: Sequence[Violation]) -> int:
    plans: list[tuple[Ticket, InterruptionResume]] = []
    repaired = 0
    for ticket in violation_tickets(session, violations):
        session.refresh(ticket)
        if ticket.state in CLOSED_TICKET_STATES or stopped_by_a_person(session, ticket):
            continue
        resume = ticket.state is TicketState.BLOCKED and _blocked_on_the_capture_gap_or_review_cap(
            ticket
        )
        reset_rework_budget(
            session,
            ticket,
            target_stage=_REVIEW_STAGE,
            reason="the capture runner the review stage was missing is declared now",
        )
        repaired += 1
        if not resume:
            continue
        stage_key = ticket.workflow_stage_key
        plan = requeue_and_plan_resume(
            session,
            ticket,
            stage_key,
            reason="The capture runner the review stage was missing is declared now.",
        )
        session.refresh(ticket)
        if ticket.state is TicketState.BLOCKED:
            continue
        if plan is not None:
            plans.append((ticket, plan))
    requests, _ = admit_resumes(session, plans)
    schedule_interrupted_resumes(requests)
    return repaired


def _blocked_on_the_capture_gap_or_review_cap(ticket: Ticket) -> bool:
    """Whether this block is the missing runner or the review cap those rounds hit.

    The cap's pause writes ``Rework loop:`` (`parallel_stage`,
    `run_report_settlement`), not the words ``rework cap``. A HUMAN_ACTION
    hold resumes only when it is the production missing-runner copy.
    """
    issues = ticket.blocking_issues
    if issues.startswith("Rework loop") or "rework cap" in issues:
        return True
    return _blocked_on_the_missing_capture_runner(issues)


def _blocked_on_the_missing_capture_runner(issues: str) -> bool:
    if "visual QA lane recorded not_captured:" not in issues or "is missing" not in issues:
        return False
    if CAPTURE_RUNNER_TOKEN in issues or "scripts.visual-qa" in issues:
        return True
    return any(marker in issues for marker in _CAPTURE_ENTRY_MARKERS)


SPENT_REVIEW_REROUTES_ON_A_MISSING_CAPTURE_RUNNER = Invariant(
    name="spent_review_reroutes_on_a_missing_capture_runner",
    ticket="lg-carry-product-3491",
    statement=(
        "no open ticket sits on review reroutes spent while its workspace could not "
        "photograph, once that workspace declares a capture runner"
    ),
    detect=spent_review_reroutes_on_a_missing_capture_runner,
    repair=_restore_spent_review_budget,
    reentry=InvariantReentry.DEFECT,
    since=date(2026, 12, 31),
    prevented_by=(
        "server/tests/test_capture_runner_readiness.py"
        "::test_server_confirmed_missing_runner_not_captured_does_not_spend_review_reroute_budget"
    ),
)
