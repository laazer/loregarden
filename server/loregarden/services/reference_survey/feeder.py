"""Dispatch survey passes from the queue the way other work is dispatched here.

A pass runs as a carrier ticket on the `reference-survey` workflow, queued into a
lane with `auto_approve`, exactly as initiative autopilot queues its picks. A
lane entry and the executor both need a ticket, and a carrier also gives the
pass a place in the board, a run history, and the usual stall detection.

Before a pass is dispatched, in this order:

1. The clone is refreshed (shallow, into the reference cache, never the project
   tree). Nothing in it is ever executed.
2. The licence is classified from the licence files alone, and a source whose
   licence excludes it is refused here. No other file of it has been opened.
3. The tree is mapped, with `lstat` and a walk, at the pinned commit.
4. The pass is given its slice of the map.

Exceptions reach the inbox; everything else runs without a person.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from loregarden.config import settings
from loregarden.core.periodic import run_every
from loregarden.db.session import engine
from loregarden.models.domain import (
    VALID_HIERARCHY,
    OrchestrationRun,
    Ticket,
)
from loregarden.models.domain.enums import utcnow
from loregarden.models.domain.status_groups import CLOSED_TICKET_STATES
from loregarden.models.domain.survey_enums import (
    LicenceBasis,
    LicenceUse,
    SurveyCardKind,
    SurveyPassMode,
    SurveyPassStatus,
    SurveySourceKind,
    SurveySourceStatus,
)
from loregarden.models.domain.survey_tables import SurveyPass, SurveySource
from loregarden.models.domain.work_item_types import WorkItemType
from loregarden.services.queue_lanes import QueueLaneService, least_busy_lane
from loregarden.services.reference_repo_service import (
    ReferenceRepoError,
    clone_or_refresh,
    parse_repo_url,
)
from loregarden.services.reference_survey.areas import SourceAreaContext, source_area_context
from loregarden.services.reference_survey.coverage import map_tree
from loregarden.services.reference_survey.inbox import (
    CLEARED_BY_DISPATCH,
    CLONE_FAILED_TITLE_PREFIX,
    LICENCE_REFUSED_TITLE_PREFIX,
    SurveyCardKey,
    close_cleared,
    report_exception,
)
from loregarden.services.reference_survey.initiatives import (
    InitiativeContext,
    initiative_context,
    open_question,
)
from loregarden.services.reference_survey.licence import LicenceVerdict, classify_tree
from loregarden.services.reference_survey.map_repair import unsplit_leaves
from loregarden.services.reference_survey.passes import (
    assign_slice,
    coverage_rows,
    map_leaves,
    store_map,
)
from loregarden.services.reference_survey.queue import (
    next_queued_pass,
    open_passes,
    pass_workspaces,
    promote_resolved_sources,
)
from loregarden.services.reference_survey.rereview import (
    Changes,
    fetch_changes,
    load_settings,
    queue_due,
    slice_for,
)
from loregarden.services.reference_survey.research_context import brief_lines, source_research
from loregarden.services.reference_survey.upstream import UpstreamUnavailable, refresh_stale
from loregarden.services.runs.run_concurrency import ACTIVE_ORCHESTRATION_STATUSES
from loregarden.services.tickets.ticket_growth_guard import MAX_DESCRIPTION_CHARS
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.services.tickets.ticket_tags import load_tags
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workflow_service import WorkflowService
from sqlmodel import Session, col, or_, select

logger = logging.getLogger(__name__)

#: The share of the carrier's description its slice listing may take. A scoped
#: pass's slice is the whole map (`_widen_slice`), which for a large repository
#: is thousands of paths: ComfyUI_frontend's took the description to 24,812
#: characters and every tick's dispatch failed on the description cap. The
#: description is a pointer; the full slice is in `loregarden_survey_pass action=brief`.
SLICE_LISTING_CHARS = 4_000

#: One dispatch at a time in this process: the loop's tick and a person's
#: "Review now" must not both pick the same queued pass while a clone runs.
_DISPATCH_LOCK = threading.Lock()


@dataclass
class _Clock:
    last_tick_at: datetime | None = None


_CLOCK = _Clock()

SURVEY_WORKFLOW_SLUG = "reference-survey"
#: The ticket carrier tickets are filed under, found by this tag; see `carrier_parent`.
CARRIER_PARENT_TAG = "reference-survey-carrier"


@dataclass
class FeedResult:
    promoted: int = 0
    abandoned: int = 0
    dispatched: str | None = None
    refused: str | None = None
    waiting: str = ""
    notes: list[str] = field(default_factory=list)


def carrier_parent(session: Session, workspace_id: str) -> Ticket | None:
    """The open ticket carriers file under: `workspace_id`'s own, else any workspace's.

    The control plane does the reading, so a source researched only for another
    project still runs, under loregarden's parent. Looking in the source's home
    alone would strand every source homed elsewhere with "no carrier parent",
    because only loregarden has one; four blobert sources were waiting on
    admission to meet exactly that.
    """
    candidates = session.exec(
        select(Ticket).where(
            col(Ticket.tags_json).contains(CARRIER_PARENT_TAG),
            col(Ticket.state).not_in(CLOSED_TICKET_STATES),
        )
    ).all()
    tagged = [t for t in candidates if CARRIER_PARENT_TAG in load_tags(t.tags_json)]
    own = [t for t in tagged if t.workspace_id == workspace_id]
    preferred = own or tagged
    return preferred[0] if preferred else None


def _settle_abandoned(session: Session) -> int:
    """A carrier that closed while its pass was still running: the pass never said
    where it stopped, so the remainder is unknown. Recorded and carded."""
    running = session.exec(
        select(SurveyPass, Ticket)
        .join(Ticket, col(Ticket.id) == SurveyPass.carrier_ticket_id)
        .where(
            SurveyPass.status == SurveyPassStatus.DISPATCHED,
            col(Ticket.state).in_(CLOSED_TICKET_STATES),
        )
    ).all()
    for survey_pass, carrier in running:
        survey_pass.status = SurveyPassStatus.ABANDONED
        survey_pass.stopped_at = f"Unknown: carrier {carrier.external_id} closed ({carrier.state.value}) before the pass finished."
        survey_pass.finished_at = utcnow()
        session.add(survey_pass)
        source = session.get(SurveySource, survey_pass.source_id)
        if source is not None:
            report_exception(
                session,
                workspace_id=source.workspace_id,
                key=SurveyCardKey(
                    kind=SurveyCardKind.PASS_ABANDONED,
                    source_id=source.id,
                    occurrence_id=survey_pass.id,
                ),
                title=f"Survey pass abandoned: {source.name} pass {survey_pass.ordinal}",
                detail=_card_detail(
                    failed=(
                        f"Carrier {carrier.external_id} closed ({carrier.state.value}) before pass "
                        f"{survey_pass.ordinal} finished, so nothing records where it stopped or "
                        "what it left unread."
                    ),
                    did=f"Marked the pass abandoned. {_what_runs_next(session, source, survey_pass)}",
                    next_step=(
                        "**Retry now** runs a new pass on this source. This card closes by "
                        "itself once a later pass is dispatched."
                    ),
                ),
            )
    session.commit()
    return len(running)


def _what_runs_next(session: Session, source: SurveySource, closed: SurveyPass) -> str:
    """Whether another pass will try this source again without a person."""
    waiting = sorted(
        (p for p in open_passes(session, source.id) if p.id != closed.id), key=lambda p: p.ordinal
    )
    if waiting:
        return f"Pass {waiting[0].ordinal} is {waiting[0].status.value} and will try again on its turn."
    return "No other pass is queued, so nothing tries again on its own."


def _card_detail(*, failed: str, did: str, next_step: str) -> str:
    """An exception card's body: what failed, what loregarden already did about
    it, and what the operator can do next."""
    return f"{failed}\n\n**What loregarden did:** {did}\n\n**What you can do:** {next_step}"


def _refuse(
    session: Session,
    survey_pass: SurveyPass,
    source: SurveySource,
    reason: str,
    *,
    refuse_source: bool,
) -> None:
    survey_pass.status = SurveyPassStatus.REFUSED
    survey_pass.refused_reason = reason
    survey_pass.finished_at = utcnow()
    session.add(survey_pass)
    if refuse_source:
        source.status = SurveySourceStatus.REFUSED
        source.refused_reason = reason
    elif not [p for p in open_passes(session, source.id) if p.id != survey_pass.id]:
        source.status = SurveySourceStatus.DONE
    source.updated_at = utcnow()
    session.add(source)
    session.commit()


def _apply_licence(source: SurveySource, verdict: LicenceVerdict, commit_sha: str) -> None:
    source.licence_kind = verdict.kind
    source.licence_basis = verdict.basis
    source.licence_use = verdict.use
    source.licence_name = verdict.name
    source.licence_constraint = verdict.constraint
    source.pinned_commit = commit_sha
    source.fetched_at = utcnow()


def _prepare_repo(session: Session, source: SurveySource) -> tuple[Path, LicenceVerdict]:
    """Clone, classify the licence, and (only if admitted) map. Licence first."""
    path, _branch, head = clone_or_refresh(parse_repo_url(source.url))
    verdict = classify_tree(path)
    if source.licence_basis is LicenceBasis.RECORDED_BY_HAND and (
        verdict.kind is not source.licence_kind or verdict.use is not source.licence_use
    ):
        # A hand call the file contradicts is reported, not silently overwritten
        # (lg-reference-sources-1376). The file at the pinned commit wins.
        report_exception(
            session,
            workspace_id=source.workspace_id,
            key=SurveyCardKey(kind=SurveyCardKind.LICENCE_DISAGREEMENT, source_id=source.id),
            title=f"Licence disagreement: {source.name}",
            detail=_card_detail(
                failed=(
                    f"Recorded by hand: {source.licence_name or 'none'} ({source.licence_use.value if source.licence_use else 'unset'}). "
                    f"Licence file at {head[:12]}: {verdict.name or 'none'} ({verdict.use.value})."
                ),
                did=f"Applied the licence file's reading in place of the hand call: {verdict.constraint}",
                next_step=(
                    "Open the source to check the licence file. Nothing needs retrying; "
                    "**Dismiss** once you agree with the file's reading."
                ),
            ),
        )
    _apply_licence(source, verdict, head)
    session.add(source)
    session.commit()
    close_cleared(
        session,
        source,
        {SurveyCardKind.CLONE_FAILED},
        reason=f"{source.name} cloned at {head[:12]}.",
    )
    if verdict.use is not LicenceUse.EXCLUDED:
        _refresh_map(session, source, path, head)
    return path, verdict


def _refresh_map(session: Session, source: SurveySource, path: Path, head: str) -> None:
    """Map the tree at `head`, splitting any directory too big for one pass, and
    re-take a map at the same commit that still has one (`map_repair`)."""
    budget = settings.reference_survey_pass_file_budget
    if source.mapped_commit == head and not unsplit_leaves(session, source, budget):
        return
    store_map(session, source, map_tree(path, split_over=budget), head)


def _brief(
    source: SurveySource,
    survey_pass: SurveyPass,
    slice_paths: list[str],
    clone: Path | None,
    workspaces: list[str],
    initiatives: list[InitiativeContext],
    areas: list[SourceAreaContext],
    research: list[str],
) -> str:
    where = (
        f"Clone (read-only, never run anything in it): `{clone}`"
        if clone
        else f"Read at: {source.url}"
    )
    text = "\n".join(
        [
            f"Reference-survey pass {survey_pass.ordinal} ({survey_pass.mode.value}) on {source.url}.",
            "",
            f"**Pass id:** `{survey_pass.id}` — read the full brief with "
            f"`loregarden_survey_pass action=brief pass_id={survey_pass.id}`.",
            f"**Question:** {survey_pass.question or open_question(workspaces, initiatives)}",
            f"**For workspaces:** {', '.join(workspaces)} — one reading serves all of them; "
            "their own questions are in the brief.",
            *(
                [
                    "**For initiatives:** "
                    + "; ".join(f"{i.external_id} ({i.title})" for i in initiatives)
                    + " — their goals are in the brief."
                ]
                if initiatives
                else []
            ),
            *(
                [
                    "**For project areas:** "
                    + "; ".join(f"{a.label} ({a.name})" for a in areas)
                    + " — read with these parts of the products in mind; what each is is in the brief."
                ]
                if areas
                else []
            ),
            *research,
            *([survey_pass.changes] if survey_pass.changes else []),
            f"**Licence:** {source.licence_constraint or 'unclassified'}",
            where + (f" @ `{source.pinned_commit[:12]}`" if source.pinned_commit else ""),
            f"**Slice ({len(slice_paths)} map paths, budget {survey_pass.file_budget} files):** "
            + (_slice_listing(slice_paths) or "chosen against the question from the map"),
            "",
            "Follow `agent_context/skills/reference-survey/SKILL.md`. Findings land through "
            "`loregarden_survey_write`; the pass ends with `loregarden_survey_pass action=finish`.",
        ]
    )
    return _fit_description(text, survey_pass.id)


def _slice_listing(paths: list[str]) -> str:
    """The slice's paths, as many as fit in `SLICE_LISTING_CHARS`, naming what it left out."""
    listed: list[str] = []
    used = 0
    for path in paths:
        item = f"`{path}`"
        if used + len(item) + 2 > SLICE_LISTING_CHARS:
            return ", ".join(listed) + (
                f" and {len(paths) - len(listed)} more (the full slice is in the brief)"
            )
        listed.append(item)
        used += len(item) + 2
    return ", ".join(listed)


def _fit_description(text: str, pass_id: str) -> str:
    """Cut a brief still over the description cap, saying where the rest is.

    Every other section is bounded or short, but the question and the research
    lines are not; a pass whose carrier cannot be created blocks the head of the
    queue on every tick, so the description must always fit. It is machine-built
    and nobody's only copy: `action=brief` serves all of it.
    """
    if len(text) <= MAX_DESCRIPTION_CHARS:
        return text
    notice = (
        f"\n\n… cut to fit the {MAX_DESCRIPTION_CHARS:,}-character description cap; read the "
        f"rest with `loregarden_survey_pass action=brief pass_id={pass_id}`."
    )
    return text[: MAX_DESCRIPTION_CHARS - len(notice)].rstrip() + notice


def carrier_type(parent: Ticket) -> WorkItemType:
    """The smallest executable type the carrier parent may hold: a task under a
    capability, a capability under a feature."""
    allowed = VALID_HIERARCHY.get(parent.work_item_type, [])
    for candidate in (WorkItemType.TASK, WorkItemType.CAPABILITY, WorkItemType.FEATURE):
        if candidate in allowed:
            return candidate
    raise ValueError(
        f"The carrier parent {parent.external_id} is a {parent.work_item_type.value}, which holds no "
        "executable work item; tag a feature or capability instead."
    )


def _create_carrier(
    session: Session, source: SurveySource, survey_pass: SurveyPass, parent: Ticket, brief: str
) -> Ticket:
    # The parent's workspace, which is not the source's when the source is homed
    # in a workspace with no carrier parent of its own (`carrier_parent`).
    workspace = workspace_for_ticket(session, parent)
    if workspace is None:
        raise ValueError(f"Carrier parent {parent.external_id} names a missing workspace")
    asked = survey_pass.question or "open read for what it serves"
    question = asked if len(asked) <= 70 else asked[:67] + "..."
    carrier = TicketService(session).create_ticket(
        workspace_slug=workspace.slug,
        title=f"Survey pass {survey_pass.ordinal}: {source.name} — {question}",
        work_item_type=carrier_type(parent),
        parent_ticket_id=parent.id,
        description=brief,
        acceptance_criteria=[
            "Every map path the pass opened, partly read or deliberately skipped is recorded with "
            "loregarden_survey_pass action=reads, with its file counts.",
            "Every finding that reached a ticket cites evidence, and no absence is claimed from a "
            "corpus not recorded as complete.",
            "The pass is finished with loregarden_survey_pass action=finish, stating its outcome, "
            "where it stopped, and the unread paths worth a later pass.",
        ],
        priority=3,
        created_by="reference-survey",
    )
    WorkflowService(session).set_ticket_workflow_template(carrier, SURVEY_WORKFLOW_SLUG)
    session.commit()
    return carrier


def _rereview_changes(
    session: Session, survey_pass: SurveyPass, source: SurveySource
) -> tuple[Changes | None, str]:
    """What a re-review pass reads, or why it cannot; (None, "") for any other pass."""
    if survey_pass.mode is not SurveyPassMode.REREVIEW:
        return None, ""
    try:
        cap = load_settings(session).max_commits_per_review
        return fetch_changes(source, survey_pass, cap), ""
    except UpstreamUnavailable as exc:
        logger.warning("Re-review of %s could not read its changes: %s", source.url, exc)
        return None, f"Could not read what changed upstream; tried again within a day: {exc}"


def _widen_slice(
    session: Session, survey_pass: SurveyPass, source: SurveySource, changes: Changes | None
) -> str:
    """Set the slice a scoped or re-review pass reads before `assign_slice`; returns
    why the pass has nothing to read, or "" when it does."""
    if changes is not None:
        # A re-review reads the map leaves its commits touched.
        survey_pass.changes = changes.render()
        paths = slice_for(session, source.id, changes)
        survey_pass.slice_json = json.dumps(paths)
        if not paths:
            return (
                f"The {len(changes.commits)} newest commits touched no file in the map "
                "(only deletions, or files outside it); nothing to re-read."
            )
    elif survey_pass.mode is SurveyPassMode.SCOPED and not json.loads(survey_pass.slice_json):
        # A scoped pass re-reads against a new question: the whole map is in scope
        # and the budget bounds how much of it the pass may open.
        survey_pass.slice_json = json.dumps(
            [r.path for r in map_leaves(coverage_rows(session, source.id))]
        )
    return ""


def queue_carrier(session: Session, carrier: Ticket) -> None:
    """Queue a survey's carrier ticket on the least busy lane, unattended.

    Raises `ValueError` when no lane takes it.
    """
    lanes = QueueLaneService(session)
    lanes.add_to_lane(
        ticket_id=carrier.id,
        slot_number=least_busy_lane(lanes),
        auto_approve=True,
        lane_chosen=False,
    )


def _dispatch(
    session: Session, survey_pass: SurveyPass, source: SurveySource, result: FeedResult
) -> None:
    parent = carrier_parent(session, source.workspace_id)
    if parent is None:
        result.waiting = "no carrier parent"
        report_exception(
            session,
            workspace_id=source.workspace_id,
            key=SurveyCardKey(kind=SurveyCardKind.NO_CARRIER_PARENT),
            title="Reference survey has no carrier parent",
            detail=_card_detail(
                failed=(
                    f"Passes are queued but none can run: no open ticket in this workspace is "
                    f"tagged `{CARRIER_PARENT_TAG}`."
                ),
                did="Left every pass queued; the feeder checks again on each tick.",
                next_step=(
                    f"Tag the feature survey passes should be filed under with "
                    f"`{CARRIER_PARENT_TAG}`. This card closes by itself once a pass is dispatched."
                ),
            ),
        )
        return
    # Before the clone: cloning moves `pinned_commit` to the new head, and a
    # range nobody read must not look reviewed.
    changes, refusal = _rereview_changes(session, survey_pass, source)
    if refusal:
        _refuse(session, survey_pass, source, refusal, refuse_source=False)
        result.refused = survey_pass.id
        return
    clone: Path | None = None
    if source.kind is SurveySourceKind.REPO:
        try:
            clone, verdict = _prepare_repo(session, source)
        except ReferenceRepoError as exc:
            _refuse(
                session,
                survey_pass,
                source,
                f"Could not clone {source.url}: {exc}",
                refuse_source=False,
            )
            report_exception(
                session,
                workspace_id=source.workspace_id,
                key=SurveyCardKey(kind=SurveyCardKind.CLONE_FAILED, source_id=source.id),
                title=f"{CLONE_FAILED_TITLE_PREFIX}{source.name}",
                detail=_card_detail(
                    failed=f"Cloning {source.url} failed:\n\n```\n{exc}\n```",
                    did=(
                        f"Refused pass {survey_pass.ordinal} before reading anything. "
                        f"{_what_runs_next(session, source, survey_pass)}"
                    ),
                    next_step=(
                        "**Retry now** clones again and, if it works, starts a pass. If the "
                        "URL is wrong or the repository is gone, open the source and drop it. "
                        "This card closes by itself once a clone succeeds."
                    ),
                ),
            )
            result.refused = survey_pass.id
            return
        if verdict.use is LicenceUse.EXCLUDED:
            reason = f"Licence gate: {verdict.constraint} Read only: {', '.join(verdict.files_read) or 'nothing'}."
            _refuse(session, survey_pass, source, reason, refuse_source=True)
            report_exception(
                session,
                workspace_id=source.workspace_id,
                key=SurveyCardKey(kind=SurveyCardKind.LICENCE_REFUSED, source_id=source.id),
                title=f"{LICENCE_REFUSED_TITLE_PREFIX}{source.name}",
                detail=_card_detail(
                    failed=reason,
                    did=(
                        "Refused the source: no file beyond its licence was opened, and no "
                        "pass will run on it."
                    ),
                    next_step=(
                        "If the licence does permit reading it, open the source and review it "
                        "again with your reason; the licence gate still runs first. Otherwise "
                        "**Dismiss**."
                    ),
                ),
            )
            result.refused = survey_pass.id
            return
    elif source.licence_use is None:
        source.licence_use = LicenceUse.PATTERNS_ONLY
        source.licence_constraint = f"A {source.kind.value}'s terms are not classified by this survey. Read for patterns; copy nothing."
        source.fetched_at = utcnow()
    refusal = _widen_slice(session, survey_pass, source, changes)
    if refusal:
        _refuse(session, survey_pass, source, refusal, refuse_source=False)
        result.refused = survey_pass.id
        return
    slice_paths = assign_slice(
        session, survey_pass, file_budget=settings.reference_survey_pass_file_budget
    )
    if source.kind is SurveySourceKind.REPO and not slice_paths:
        _refuse(
            session,
            survey_pass,
            source,
            "Nothing unread is left in the map for this question.",
            refuse_source=False,
        )
        result.notes.append(f"{source.name}: nothing unread; closed")
        return
    carrier = _create_carrier(
        session,
        source,
        survey_pass,
        parent,
        _brief(
            source,
            survey_pass,
            slice_paths,
            clone,
            pass_workspaces(session, survey_pass),
            initiative_context(session, source.id),
            source_area_context(session, source.id),
            brief_lines(source_research(session, source)),
        ),
    )
    survey_pass.carrier_ticket_id = carrier.id
    survey_pass.read_commit = source.pinned_commit
    survey_pass.status = SurveyPassStatus.DISPATCHED
    survey_pass.dispatched_at = utcnow()
    session.add(survey_pass)
    session.add(source)
    session.commit()
    try:
        queue_carrier(session, carrier)
    except ValueError as exc:
        report_exception(
            session,
            workspace_id=source.workspace_id,
            key=SurveyCardKey(
                kind=SurveyCardKind.PASS_NOT_QUEUED,
                source_id=source.id,
                occurrence_id=survey_pass.id,
            ),
            title=f"Survey pass could not be queued: {source.name} pass {survey_pass.ordinal}",
            detail=_card_detail(
                failed=f"Pass {survey_pass.ordinal} was dispatched but its carrier could not join a lane: {exc}.",
                did=f"Created the carrier {carrier.external_id}; nothing runs it until it is queued.",
                next_step=f"Queue {carrier.external_id} by hand from its ticket, or close it.",
            ),
        )
    close_cleared(
        session,
        source,
        CLEARED_BY_DISPATCH,
        reason=f"Pass {survey_pass.ordinal} on {source.name} cloned and dispatched as {carrier.external_id}.",
    )
    result.dispatched = survey_pass.id


def running_passes(session: Session) -> int:
    """Passes holding a lane: dispatched, or recorded while the carrier's
    orchestration is still finishing (gates, commit, land). A pass is FINISHED
    when the agent records it, which can be ten minutes before its lane frees."""
    still_driving = select(OrchestrationRun.ticket_id).where(
        col(OrchestrationRun.status).in_(ACTIVE_ORCHESTRATION_STATUSES)
    )
    return len(
        session.exec(
            select(SurveyPass.id).where(
                or_(
                    SurveyPass.status == SurveyPassStatus.DISPATCHED,
                    col(SurveyPass.carrier_ticket_id).in_(still_driving),
                )
            )
        ).all()
    )


def at_limit(running: int) -> str:
    """Why nothing more dispatches while `running` passes run, or "" when one can."""
    limit = settings.reference_survey_max_concurrent_passes
    return f"{running} pass(es) running, at the limit of {limit}" if running >= limit else ""


def feed_once(session: Session) -> FeedResult:
    """One tick: admit resolved sources, settle abandoned passes, dispatch the head."""
    result = FeedResult()
    result.promoted = len(promote_resolved_sources(session))
    result.abandoned = _settle_abandoned(session)
    with _DISPATCH_LOCK:
        result.waiting = at_limit(running_passes(session))
        if result.waiting:
            return result
        head = next_queued_pass(session)
        if head is None:
            result.waiting = "queue empty"
            return result
        if settings.sandbox:
            result.waiting = SANDBOX_WAITING
            return result
        _dispatch(session, head[0], head[1], result)
    return result


SANDBOX_WAITING = "sandbox server: no passes are dispatched here"


def dispatch_now(session: Session, survey_pass: SurveyPass, source: SurveySource) -> FeedResult:
    """Dispatch this queued pass now, out of turn, when nothing stops a dispatch.

    The same limit, sandbox rule, licence gate and carrier parent apply as on a
    tick; `waiting` says which one held it, and the pass stays queued.
    """
    result = FeedResult()
    with _DISPATCH_LOCK:
        session.refresh(survey_pass)
        if survey_pass.status is not SurveyPassStatus.QUEUED:
            result.waiting = f"pass {survey_pass.ordinal} is {survey_pass.status.value}, not queued"
            return result
        result.waiting = at_limit(running_passes(session))
        if not result.waiting and settings.sandbox:
            result.waiting = SANDBOX_WAITING
        if result.waiting:
            return result
        _dispatch(session, survey_pass, source, result)
    return result


def last_tick_at() -> datetime | None:
    """When this process last ran a tick; None before the first one."""
    return _CLOCK.last_tick_at


def _tick() -> None:
    _CLOCK.last_tick_at = utcnow()
    with Session(engine) as session:
        result = feed_once(session)
    # Its own session: a slow or failing GitHub read must not hold up dispatch,
    # and each check records its own answer or reason (`upstream`).
    with Session(engine) as session:
        refresh_stale(session)
    # After the check, so a source it just found moved can be queued this tick.
    with Session(engine) as session:
        queue_due(session)
    if result.dispatched or result.refused or result.abandoned:
        logger.info("Reference survey feed: %s", result)


def start_survey_loop(interval_seconds: float | None = None) -> asyncio.Task | None:
    """Start the loop, or None when the interval is non-positive (the off switch)."""
    if interval_seconds is None:
        interval_seconds = settings.reference_survey_interval_seconds
    if interval_seconds <= 0:
        return None
    return asyncio.create_task(
        run_every(interval_seconds, _tick, logger=logger, what="Reference survey loop iteration"),
        name="reference-survey-feeder",
    )
