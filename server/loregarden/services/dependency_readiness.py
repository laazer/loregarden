"""May this ticket start? Its prerequisites' work must be *reachable*, not just done.

`TicketDependencyService.unmet_prerequisites` (676) answers by state: a
prerequisite in `done` or `wont_do` is satisfied. State is the wrong signal
once landing exists. A prerequisite can be `done` with its branch never merged
— landing blocked, or a person closed it by hand — and then it delivers
nothing to the dependent: the 181 → 182 silent-hole case in 493.

Readiness here is read from git, not from a column. A prerequisite's work is
reachable when the tip of its branch is an ancestor of the dependent's target
branch or of the base branch. That covers every history at once: a ticket
that landed on the same integration branch, one whose tree published to
main, and one closed by hand before landing existed whose commits are on
main anyway. `landed_sha` (768) is the record of *how* it got there; this is
the check of *whether* it is there.

Two kinds are still decided by state, since neither has a branch here to ask:
- a prerequisite that never had a branch (a planning-only ticket);
- `wont_do`, which cannot be waited for.

A prerequisite in **another workspace** is judged by whether its output is
published (826). It has no branch here, and asking its own repository would
answer the wrong question twice over: work on a foreign integration branch is
reachable there and is not consumable from another repository at all, and all
seven live done cross-workspace prerequisites have no branch left in their own
repository to ask. The bar is `base_delivery.is_on_base` — the foreign
workspace's base is known to hold the work — which is maintained on the
reconcile sweep, survives a squash publish and a deleted branch, and needs no
foreign checkout. Satisfied, with a landing recorded, and not yet published
reads `NOT_ON_BASE`; with nothing landed to publish it still falls back to
state, because no sweep or command could ever clear such a hold.

The operator escape from 676 is untouched: only the orchestrator's choice of
the next child consults this. A named start is never held.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum
from pathlib import Path

from loregarden.models.domain import Ticket, TicketState, Workspace
from loregarden.services.base_delivery import is_on_base
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.deferral_state import is_deferred
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_merge_noco import BranchTips, read_branch_tips
from loregarden.services.orchestration_profile import resolve_orchestration_profile
from loregarden.services.target_branch import target_branch_name
from loregarden.services.tickets.ticket_dependencies import TicketDependencyService
from loregarden.services.work_landed import landing_commit
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, select

logger = logging.getLogger(__name__)


class UnmetReason(str, Enum):
    #: The prerequisite has not reached a satisfied state.
    NOT_DONE = "not_done"
    #: Done, but its branch carries work the dependent's base cannot see.
    NOT_LANDED = "not_landed"
    #: In another workspace, landed there, and its own base has not published it.
    NOT_ON_BASE = "not_on_base"


@dataclass(frozen=True)
class UnmetPrerequisite:
    ticket: Ticket
    reason: UnmetReason
    #: The branch the dependent would need to see the work on — for the
    #: message: "done, not landed on integration/lg-ms-491".
    target: str = ""


def work_is_reachable(
    repo_root: Path, prerequisite: Ticket, *, target: str, base: str, tips: BranchTips
) -> bool | None:
    """Whether the prerequisite's work is on ``target`` or ``base``.

    Reachable by ancestry, or held by a commit there that already carries
    everything the branch adds: a squash merge shares no commit with the branch
    it merged. 951 landed on integration/lg-external-harness-463, which went to
    main as #620's squash; the integration branch was then moved onto main, and
    954 waited on 951 as "not landed" with its work on main (2026-10-16).

    None when the prerequisite has no branch in this repository — there is
    nothing to be reachable, and the caller falls back to state.

    ``tips`` holds the prerequisite's branch, ``target`` and ``base``, read
    together (`_branch_tips`).
    """
    branch_tip = tips.of(resolve_ticket_branch(prerequisite))
    if not branch_tip:
        return None
    return any(_holds(repo_root, branch_tip, tips.of(ref), ref=ref) for ref in (target, base))


def _branch_tips(
    repo_root: Path, prerequisites: list[Ticket], *, target: str, base: str
) -> BranchTips:
    """Every branch `work_is_reachable` reads for ``prerequisites``, in one git call.

    A branch git could not list reads as missing, which is what a failed
    per-branch lookup answered: the prerequisite falls back to its state. That
    is said here, not left for the reader to infer from a released dependent.
    """
    tips = read_branch_tips(
        repo_root, target, base, *(resolve_ticket_branch(p) for p in prerequisites)
    )
    if tips.error:
        logger.warning(
            "Could not read branch tips in %s, so prerequisites are judged by state: %s",
            repo_root,
            tips.error,
        )
    return tips


def _holds(repo_root: Path, branch_tip: str, ref_sha: str, *, ref: str) -> bool:
    """Whether ``ref`` already holds everything ``branch_tip`` adds."""
    try:
        return bool(landing_commit(repo_root, branch_tip, ref_sha))
    except RuntimeError as exc:
        # Not proved landed, so the dependent keeps waiting, and says why here.
        logger.warning("Could not tell whether %s holds %s: %s", ref, branch_tip[:12], exc)
        return False


def _publish_target(workspace: Workspace) -> str:
    """How this workspace's publish destination is named, asking no repository.

    The base is read from the orchestration profile and only when the profile
    sets it. `base_branch` would have been the obvious call and is the wrong
    one here: with `git.base_branch` unset it falls through to
    `default_branch(resolve_workspace_root(workspace))`, which runs `git
    for-each-ref` in that workspace's checkout — on a path
    `blocked_by_summaries` runs on every `loregarden_get_ticket` poll, which
    the spec says may add no git subprocess — and, for a workspace whose
    `repo_path` is blank, in *loregarden's own* checkout, via
    `resolve_workspace_root_with_reason`'s EMPTY_REPO_PATH rung. That reported
    loregarden's default branch as the foreign workspace's base: the
    wrong-repository answer the plan chose `is_on_base` over foreign git
    ancestry to avoid. A workspace whose profile declares no base is named by
    its slug alone, which says where the work must be published without
    claiming a branch nobody here can read.
    """
    git = resolve_orchestration_profile(workspace).git
    if "base_branch" in git.model_fields_set:
        return f"{workspace.slug}:{git.base_branch}"
    return workspace.slug


def _publish_targets(session: Session, foreign: list[Ticket]) -> dict[str, str]:
    """Where each foreign prerequisite's work has to be published to, by workspace.

    Slug-qualified, because two repositories both have a `main` and the branch
    name alone names neither. One batched select for the lot: this runs on
    every `loregarden_get_ticket` poll through `blocked_by_summaries`, so a
    per-row `Workspace` query would be a per-poll cost.
    """
    if not foreign:
        return {}
    workspace_ids = {prerequisite.workspace_id for prerequisite in foreign}
    rows = session.exec(select(Workspace).where(Workspace.id.in_(workspace_ids))).all()
    return {row.id: _publish_target(row) for row in rows}


def _classify(
    dependencies: TicketDependencyService, ticket: Ticket, rows: list[Ticket]
) -> tuple[list[tuple[Ticket, UnmetReason | None]], list[Ticket]]:
    """Sort ``rows`` into already-known reasons, cross-workspace foreign rows to
    publish-check, and prerequisites git still has to answer for (`None`).

    `None` holds a prerequisite's place until git has answered for it, so the
    result keeps the order of ``rows``.
    """
    judged: list[tuple[Ticket, UnmetReason | None]] = []
    foreign: list[Ticket] = []
    for prerequisite in rows:
        if is_deferred(prerequisite):
            # Deferred so this one proceeds without it (`ticket_deferral`).
            continue
        if prerequisite.state not in dependencies.SATISFIED_STATES:
            judged.append((prerequisite, UnmetReason.NOT_DONE))
            continue
        if prerequisite.state is TicketState.WONT_DO:
            continue
        if prerequisite.workspace_id != ticket.workspace_id:
            # Published, not merely done: its own base must hold the work.
            # A satisfied prerequisite with nothing landed has nothing anybody
            # could publish, so it keeps falling back to state rather than
            # wedging the dependent with a hold no remedy clears.
            # ceiling: the 0 cross-workspace prerequisites closed by hand with a real branch still carrying unlanded work and no landed_sha (measured read-only, 2026-12-12) read ready here — upgrade: read that branch's tips in the foreign repository, behind a guard against `resolve_workspace_root_with_reason`'s EMPTY_REPO_PATH rung answering about loregarden's own checkout
            if not is_on_base(prerequisite) and prerequisite.landed_sha:
                foreign.append(prerequisite)
                judged.append((prerequisite, UnmetReason.NOT_ON_BASE))
            continue
        judged.append((prerequisite, None))
    return judged, foreign


def _build_unmet(
    judged: list[tuple[Ticket, UnmetReason | None]],
    published_to: dict[str, str],
    *,
    repo_root: Path,
    target: str,
    base: str,
    tips: BranchTips | None,
) -> list[UnmetPrerequisite]:
    """Turn each already-judged or git-pending prerequisite into its `UnmetPrerequisite`, if any."""
    unmet: list[UnmetPrerequisite] = []
    for prerequisite, reason in judged:
        if reason is UnmetReason.NOT_ON_BASE:
            unmet.append(
                UnmetPrerequisite(
                    prerequisite, reason, published_to.get(prerequisite.workspace_id, "")
                )
            )
        elif reason is not None:
            unmet.append(UnmetPrerequisite(prerequisite, reason))
        elif tips is not None and (
            work_is_reachable(repo_root, prerequisite, target=target, base=base, tips=tips) is False
        ):
            unmet.append(UnmetPrerequisite(prerequisite, UnmetReason.NOT_LANDED, target))
    return unmet


def unmet_prerequisites_for_start(
    session: Session, ticket: Ticket, workspace: Workspace
) -> list[UnmetPrerequisite]:
    """The prerequisites holding ``ticket`` up, each with why."""
    dependencies = TicketDependencyService(session)
    prerequisite_ids = dependencies.prerequisites(ticket.id)
    if not prerequisite_ids:
        return []
    rows = session.exec(select(Ticket).where(Ticket.id.in_(prerequisite_ids))).all()

    judged, foreign = _classify(dependencies, ticket, rows)
    in_git = [prerequisite for prerequisite, reason in judged if reason is None]
    # Resolved only for the prerequisites git has to answer for. A dependent
    # whose prerequisites are all in other workspaces touches no repository and
    # asks no branch — and asking anyway would ask the wrong one, since
    # `resolve_workspace_root_with_reason`'s EMPTY_REPO_PATH rung silently
    # resolves a blank `repo_path` onto loregarden's own checkout.
    repo_root = resolve_workspace_root(workspace) if in_git else Path()
    base = base_branch(workspace) if in_git else ""
    target = target_branch_name(session, ticket, workspace) if in_git else ""
    tips = _branch_tips(repo_root, in_git, target=target, base=base) if in_git else None
    published_to = _publish_targets(session, foreign)
    return _build_unmet(
        judged, published_to, repo_root=repo_root, target=target, base=base, tips=tips
    )
