"""Whether a ticket's landed work is on the base, recorded once the base holds it.

`done` follows from the terminal stage and a landing (`landing.land_before_done`),
and a ticket in a tree lands on the tree's integration branch. The base gets
the work only when `publish_tree` pushes the tree and its PR merges, on a thread
of its own, after `done`. So `done` never meant "on main": 679's tests sat on
an unpublished `integration/lg-run-durability-314` for three weeks with every
ticket on it reading done, and no card said otherwise.

Gating `done` on the base would hold dependents, parents and the board on a PR
merge that takes hours and is a person's call in some workspaces. So `done`
keeps its meaning and this is reported beside it: `Delivery` on the ticket's
detail, from `on_base_sha`, which `record_base_holdings` writes the first time
the base is seen holding the work. It is a fact about history, written once per
landing (`landing_state`; `work_landed` says why a later revert does not undo it).

**How the base is seen holding it.** `work_landed.landing_commit`, which sees a
squash publish as well as ancestry, against the remote's base (fetched at most
every `FETCH_EVERY_SECONDS`) and the local one. Asked of a child's own
`landed_sha`, it misses most squash-published children: measured read-only on
the live database 2026-11-03, 84 of 280 landed tickets read "not held" that
way though their trees' tips were on main. Asked of the tree instead it does
not: a held tip holds every landing it contains. With that rule this module's
own code read 279 of 282 as held in 9.3s; the 3 left are the genuinely
unpublished 679 and 1923, and 804, whose tree branch no longer exists to ask.

"Contains" is asked of each landing, by ancestry. This module once took a held
tip to hold *every* ticket that ever landed on the branch, on the reasoning
that an integration branch only moves forward. It does not always:
`integration/lg-milestone-that-491` lost lg-milestone-that-1316's landing
between 10-20 and 10-30, and the tip that was later published was recorded as
delivering it, so six files that never reached main read "on main". A landing
the tip does not contain is asked on its own, and reads not held until the
base holds its work (`integration_branch_moves` guards every move with
`landing_survival`, and `landing_survival_checks` reports a loss).

So per integration branch, the tip, the root's last published tip, and each tip
the branch was moved away from (`settled_refs`) are asked once; a ticket with
no tree, or a child none of them covers, is asked on its own.

The cut's subject names the root alone and carries no `Ticket:` trailer, so the
root settles by subject while `holder` answers for none of its children: a
squash leaves no ancestry, and once the tree has moved on there is no content
match left to find either. So the publishes themselves are read. The merge
queue records, per entry, the integration tip it admitted (`head_sha`) and the
base commit it produced (`merge_commit`); a child whose landing that tip
contained reached the base at that commit. The root's own `on_base_sha` is not
read for its children: `landed_sha` tracks the branch tip, which every later
landing advances, so containment in it says nothing about which publish carried
the work, and read that way it settled five landings provably not on the base
(lg-carry-product-3337).
A "no" is cached until the base moves, so a pass with nothing new costs one
`for-each-ref`.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

from loregarden.models.domain import (
    Delivery,
    DeliveryView,
    MergeQueueEntry,
    MergeQueueState,
    Ticket,
    Workspace,
)
from loregarden.services.active_workspaces import active_workspaces
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_merge_noco import is_ancestor, rev
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.landing_holds import repair_note
from loregarden.services.landing_state import deliver
from loregarden.services.publish_cards import pending_publish_card
from loregarden.services.publish_ref import INTEGRATION_PREFIX
from loregarden.services.settled_refs import settled_tips
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tree_root import subtree_root
from loregarden.services.work_landed import landing_commit
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: How often a pass may fetch the base from origin. The reconcile tick is 30s,
#: and a PR merged on GitHub can wait five minutes to be noticed.
FETCH_EVERY_SECONDS = 300.0

_GUARD = threading.Lock()
#: repo root → when it last fetched (monotonic).
_FETCHED: dict[str, float] = {}
#: repo root → (the base shas asked against, the shas they did not hold).
_NOT_HELD: dict[str, tuple[tuple[str, ...], set[str]]] = {}


# -- reading the base -----------------------------------------------------------


def base_shas(repo_root: Path, base: str) -> tuple[str, ...]:
    """The remote's base tip and the local one, whichever exist, remote first.

    Fetches the remote's at most every `FETCH_EVERY_SECONDS`. A failed fetch
    is logged and the last-fetched tip is used: a stale base can only delay
    recording that the base holds something, never record it wrongly.
    """
    _fetch(repo_root, base)
    shas: list[str] = []
    for ref in (f"refs/remotes/origin/{base}", f"refs/heads/{base}"):
        sha = rev(repo_root, ref)
        if sha and sha not in shas:
            shas.append(sha)
    return tuple(shas)


def _fetch(repo_root: Path, base: str) -> None:
    key = str(repo_root)
    now = time.monotonic()
    with _GUARD:
        last = _FETCHED.get(key)
        if last is not None and now - last < FETCH_EVERY_SECONDS:
            return
        _FETCHED[key] = now
    fetched = run_git(
        ["fetch", "--quiet", "origin", f"+refs/heads/{base}:refs/remotes/origin/{base}"],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if fetched.returncode != 0:
        logger.warning(
            "Could not fetch %s from origin in %s; judging against the last fetch: %s",
            base,
            repo_root,
            (fetched.stderr or fetched.stdout or "").strip(),
        )


def holder(repo_root: Path, sha: str, bases: Sequence[str]) -> str:
    """The base commit holding ``sha``'s work, or "" when no base in ``bases`` does.

    Raises `RuntimeError` when git cannot tell. A "no" is remembered until
    ``bases`` changes, since the answer for a pair of commits never does.
    """
    key = str(repo_root)
    wanted = tuple(bases)
    with _GUARD:
        cached = _NOT_HELD.get(key)
        if cached is not None and cached[0] == wanted and sha in cached[1]:
            return ""
    for base_sha in wanted:
        found = landing_commit(repo_root, sha, base_sha)
        if found:
            return found
    with _GUARD:
        cached = _NOT_HELD.get(key)
        if cached is None or cached[0] != wanted:
            cached = (wanted, set())
            _NOT_HELD[key] = cached
        cached[1].add(sha)
    return ""


# -- recording it ---------------------------------------------------------------


def record_base_holdings(session: Session) -> int:
    """The reconcile step: record `on_base_sha` for each landed ticket the base now holds.

    Returns how many it recorded. A workspace that fails is logged and the rest
    still run; the step raises only if every one did, so the pass names it.
    """
    workspaces = active_workspaces(session)
    recorded = 0
    failures = 0
    for workspace in workspaces:
        try:
            recorded += record_workspace(session, workspace)
        except Exception:  # logged with traceback; one bad repo must not hide the others
            failures += 1
            session.rollback()
            logger.exception("Recording base holdings failed for workspace %s", workspace.slug)
    if workspaces and failures == len(workspaces):
        raise RuntimeError("recording base holdings failed for every workspace")
    return recorded


def _awaiting(session: Session, workspace: Workspace) -> list[Ticket]:
    return list(
        session.exec(
            select(Ticket).where(
                col(Ticket.workspace_id) == workspace.id,
                col(Ticket.landed_sha) != "",
                col(Ticket.on_base_sha) == "",
            )
        ).all()
    )


def record_workspace(session: Session, workspace: Workspace) -> int:
    """`record_base_holdings` for one workspace."""
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return 0
    awaiting = _awaiting(session, workspace)
    if not awaiting:
        return 0
    bases = base_shas(repo_root, base_branch(workspace))
    if not bases:
        logger.warning("No %s to judge landings against in %s", base_branch(workspace), repo_root)
        return 0
    held = _held_by_tree(session, repo_root, workspace, awaiting, bases)
    held.update(_held_on_their_own(repo_root, [t for t in awaiting if t.id not in held], bases))
    for ticket in awaiting:
        if ticket.id in held:
            deliver(session, ticket, held[ticket.id], commit=False)
    if held:
        session.commit()
        logger.info("Recorded %d landing(s) on the base in %s", len(held), workspace.slug)
    return len(held)


def _held_on_their_own(
    repo_root: Path, tickets: list[Ticket], bases: Sequence[str]
) -> dict[str, str]:
    """Ticket id → base commit, asking of each ticket's own landing."""
    held: dict[str, str] = {}
    for ticket in tickets:
        try:
            found = holder(repo_root, ticket.landed_sha, bases)
        except RuntimeError as exc:
            # asked again next pass; until then the ticket reads "not on main", which it shows
            logger.warning("Could not tell whether the base holds %s: %s", ticket.external_id, exc)
            continue
        if found:
            held[ticket.id] = found
    return held


def _held_by_tree(
    session: Session,
    repo_root: Path,
    workspace: Workspace,
    awaiting: list[Ticket],
    bases: Sequence[str],
) -> dict[str, str]:
    """Ticket id → base commit, for the tickets their tree's held tips cover."""
    by_branch: dict[str, list[Ticket]] = defaultdict(list)
    for ticket in awaiting:
        if ticket.landed_branch.startswith(INTEGRATION_PREFIX):
            by_branch[ticket.landed_branch].append(ticket)
    held: dict[str, str] = {}
    for branch, tickets in by_branch.items():
        try:
            held.update(_tree_holdings(session, repo_root, workspace, branch, tickets, bases))
        except RuntimeError as exc:
            # each ticket is still asked on its own below, and the next pass asks the tree again
            logger.warning("Could not tell whether the base holds %s: %s", branch, exc)
    return held


def _tree_holdings(
    session: Session,
    repo_root: Path,
    workspace: Workspace,
    branch: str,
    tickets: list[Ticket],
    bases: Sequence[str],
) -> dict[str, str]:
    held: dict[str, str] = {}
    tip = rev(repo_root, f"refs/heads/{branch}")
    if tip:
        found = holder(repo_root, tip, bases)
        if found:
            held = _contained(repo_root, tickets, tip, found)
    root = _root_of(session, workspace, branch)
    published = root.landed_sha if root and root.landed_branch == branch else ""
    # The root's `on_base_sha` is deliberately NOT read as an answer for its
    # children (lg-carry-product-3337). It records the publish that settled the
    # root, while `landed_sha` tracks the branch tip, which every later landing
    # advances — so "contained in the root's landing" says nothing about which
    # publish, if any, carried it. Read that way it settled five landings that
    # are provably not on the base: lmkr-dockerbox-runs-19/20/140 against the
    # 2026-12-12 publish 1808ecab, having landed on the 13th and 14th, and
    # lmkr-execution-leaves-15/81 against 5ed182a2, whose tree still differs
    # from the integration tip in 14 files.
    # What answers instead is the cut each publish actually made: the merge
    # queue records the tip it admitted (`head_sha`, fixed for the life of the
    # entry) beside the base commit it produced (`merge_commit`). A child whose
    # landing that tip contained reached the base at that commit; one that
    # landed after the cut did not, and is left for a later publish.
    held.update(
        _held_by_published_cuts(session, repo_root, workspace, branch, _rest(tickets, held), bases)
    )
    # The tips the branch was published from or reset away from: held ones hold
    # the landings they contain, though the branch has moved off them.
    for earlier in [published, *settled_tips(repo_root, branch)]:
        rest = _rest(tickets, held)
        if not rest:
            break
        if not earlier or earlier == tip:
            continue
        found = holder(repo_root, earlier, bases)
        if found:
            held.update(_contained(repo_root, rest, earlier, found))
    return held


def _rest(tickets: list[Ticket], held: dict[str, str]) -> list[Ticket]:
    """Those of ``tickets`` nothing has answered for yet."""
    return [ticket for ticket in tickets if ticket.id not in held]


def _held_by_published_cuts(
    session: Session,
    repo_root: Path,
    workspace: Workspace,
    branch: str,
    tickets: list[Ticket],
    bases: Sequence[str],
) -> dict[str, str]:
    """Ticket id → base commit, for the landings ``branch``'s published cuts carried."""
    held: dict[str, str] = {}
    for cut in _published_cuts(session, workspace, branch):
        rest = _rest(tickets, held)
        if not rest:
            break
        if not _known(repo_root, cut.head_sha) or not _known(repo_root, cut.merge_commit):
            continue
        if holder(repo_root, cut.merge_commit, bases):
            held.update(_contained(repo_root, rest, cut.head_sha, cut.merge_commit))
    return held


def _known(repo_root: Path, sha: str) -> bool:
    """Whether this clone has ``sha``. A cut's commits can be absent from a fresh clone."""
    if not sha:
        return False
    return (
        run_git(
            ["cat-file", "-e", f"{sha}^{{commit}}"],
            cwd=str(repo_root),
            check=False,
            capture_output=True,
            text=True,
        ).returncode
        == 0
    )


def _published_cuts(session: Session, workspace: Workspace, branch: str) -> list[MergeQueueEntry]:
    """The merged merge-queue entries that published ``branch``, newest first.

    Each one is a publish that reached the base: ``head_sha`` is the integration
    tip it cut, ``merge_commit`` the base commit it produced.
    """
    return list(
        session.exec(
            select(MergeQueueEntry)
            .where(
                col(MergeQueueEntry.workspace_id) == workspace.id,
                col(MergeQueueEntry.source_branch) == branch,
                col(MergeQueueEntry.state) == MergeQueueState.MERGED,
                col(MergeQueueEntry.merge_commit) != "",
            )
            .order_by(col(MergeQueueEntry.state_changed_at).desc())
        ).all()
    )


def _contained(repo_root: Path, tickets: list[Ticket], tip: str, found: str) -> dict[str, str]:
    """Ticket id → ``found``, for the tickets whose landing ``tip`` contains."""
    return {
        ticket.id: found
        for ticket in tickets
        if ticket.landed_sha == tip or is_ancestor(repo_root, ticket.landed_sha, tip)
    }


def held_landings(
    session: Session,
    repo_root: Path,
    workspace: Workspace,
    branch: str,
    tickets: list[Ticket],
    bases: Sequence[str],
) -> dict[str, str]:
    """Ticket id → base commit, for those of ``tickets`` (landed on ``branch``) the base holds.

    The tree's held tips first, then each remaining landing on its own: the
    same answer `record_workspace` records. Raises `RuntimeError` when git
    cannot tell.
    """
    held = _tree_holdings(session, repo_root, workspace, branch, tickets, bases)
    held.update(_held_on_their_own(repo_root, [t for t in tickets if t.id not in held], bases))
    return held


def _root_of(session: Session, workspace: Workspace, branch: str) -> Ticket | None:
    slug = branch.removeprefix(INTEGRATION_PREFIX)
    return session.exec(
        select(Ticket).where(
            col(Ticket.workspace_id) == workspace.id, col(Ticket.external_id) == slug
        )
    ).first()


# -- reading it -----------------------------------------------------------------


def is_on_base(ticket: Ticket) -> bool:
    """Whether the base is known to hold ``ticket``'s work — the publish bar.

    The one answer to "can a consumer in another repository rely on this
    ticket's output", and the only bar that means published. `landed_sha` is
    not it: it records that the work reached the *tree's* integration branch,
    which nobody outside the tree can see. 679's tests sat on an unpublished
    `integration/lg-run-durability-314` for three weeks with every ticket on
    it reading `done` and a `landed_sha` recorded, delivering nothing.

    Read it through here rather than off the column, so the bar has one
    definition to change (`doctor_landings`, `landing_survival`,
    `initiative_done_ledger` and `ticket_done_check` read it raw, and that is
    four readers already).
    """
    return bool(ticket.on_base_sha)


def delivery_of(session: Session, ticket: Ticket) -> DeliveryView:
    """Where ``ticket``'s work stands against the base, and the publish card holding it up.

    `on_base_sha` is read first: a ticket a plain PR put on the base has it with
    no `landed_sha` (`delivered_by_trailer`), and is on the base all the same.
    """
    if not ticket.on_base_sha and not ticket.landed_sha:
        return DeliveryView(state=Delivery.NOT_LANDED)
    workspace = workspace_for_ticket(session, ticket)
    base = base_branch(workspace) if workspace else ""
    if ticket.on_base_sha:
        return DeliveryView(
            state=Delivery.ON_BASE,
            base=base,
            branch=ticket.landed_branch,
            on_base_sha=ticket.on_base_sha,
        )
    root = subtree_root(session, ticket)
    card = pending_publish_card(session, root)
    return DeliveryView(
        state=Delivery.LANDED_NOT_ON_BASE,
        base=base,
        branch=ticket.landed_branch,
        root_id=root.id,
        root_ref=root.external_id or root.id[:8],
        publish_card_id=card.id if card else "",
        publish_failure=card.impact if card else "",
        landing_repair="" if card else repair_note(session, root),
    )
