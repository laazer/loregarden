"""Publish a tree after every landing on it, without holding up the landing (958).

`publish_tree` used to run only when a tree's root completed, so an integration
branch lived as long as its milestone and drifted from the base the whole time.
A landing now schedules it. The publish pushes, which runs the pre-push suite
(measured at up to 37 minutes), so it runs on a thread of its own, inline under
``LOREGARDEN_SYNC_RUNS`` like every other background turn.

One publish per root at a time. A landing that arrives while one is running
asks for another, which runs once the first finishes, so the published tip is
never older than the last landing.

That is `_IN_FLIGHT`, and it answers *should another publish be queued behind
this one* — it feeds `_AGAIN`, and it is in-process only. The landing lock is a
different question, *may I publish this tree at all, from any path, in any
process*, and the `TreePublishClaim` row answers it in `publish_and_settle`.
Two landings of one ticket each cut their own publish commit on 2026-12-15
because nothing asked the second question (lg-milestone-that-3350). Both stay.

A failed publish is the machine's first (`landing_holds`): a suite that is red on
the cut, or a conflict, gets a repair turn, and a verification that never ran
gets another go. Only when the machine has no move left, or the failure is one
it never had a move on (a refused push, a refused PR), does it put a card in
front of a person, naming the step that failed and what finishes it. A publish of that root that succeeds closes it, from any
path (`publish_and_settle`), and so does the reconcile sweep once the base
holds the branch's work (`close_published_cards`): a PR merged by hand, in a
tree with nothing left to land, otherwise kept its card for good (463's #620,
2026-10-15). Nothing here blocks the ticket that landed: its own work is done,
and the next landing (or the root's completion) publishes again.

A person cannot close the card while the base still lacks the work
(`refuse_closing_unpublished`): every card closed by hand before that left its
work unpublished with nothing tracking it. A tree that ends up with no card and
no publish anyway is the `landed_work_reaches_the_base` invariant's
(`unpublished_trees`), which publishes it again.

A publish runs in this process, so a restart ends it. Its thread records itself
in `tree_publish_claims` while it runs: the reload watcher holds a reload for
it, and a reload that goes ahead anyway (the hold's bound, a person's reload)
leaves the row for the next boot, which publishes the tree again
(`resume_interrupted_publishes`). Before the row, such a publish ended with no
line logged, and a card from an earlier failure of the same tip kept the sweep
off it, so nothing took it up again (lg-carry-product-817, 2026-12-18 00:08Z).
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass

from loregarden.core.background import start_in_background
from loregarden.core.event_bus import event_bus
from loregarden.db.session import engine
from loregarden.models.domain import (
    Approval,
    ApprovalKind,
    ApprovalStatus,
    EventType,
    HumanActionTier,
    LandingHoldAction,
    LandingHoldSource,
    Ticket,
    Workspace,
)
from loregarden.services import approval_state
from loregarden.services.drain import is_draining, refuse_reason
from loregarden.services.git.git_automation_config import base_branch, resolve_git_automation
from loregarden.services.git.git_merge_noco import rev
from loregarden.services.landing_holds import LandingFailure, hold, release
from loregarden.services.prepared_action import PreparedAction
from loregarden.services.publish_cards import (
    PUBLISH_CARD_PREFIX,
    is_publish_card,
    note_card_tip,
    pending_publish_cards,
    publish_card_title,
)
from loregarden.services.publish_refusal import (
    clear_refusal,
    count_refusal,
    refusal_impact,
)
from loregarden.services.publish_tree import (
    PublishOutcome,
    publish_base,
    publish_tree,
    published_branch,
    tree_chain,
)
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.tree_publish_claims import (
    ClaimHeld,
    all_claims,
    drop_claim,
    write_claim,
)
from loregarden.services.tree_root import subtree_root
from loregarden.services.tree_ux_section import MISSING_UX_CARD_PREFIX
from loregarden.services.work_landed import landing_commit
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, col, or_, select

logger = logging.getLogger(__name__)

RESOLVED_BY_PUBLISH = "automation"

_GUARD = threading.Lock()
#: Root ids with a publish running in this process.
_IN_FLIGHT: set[str] = set()
#: Root ids that landed again while their publish ran.
_AGAIN: set[str] = set()


def schedule_tree_publish(root_id: str, workspace_id: str) -> None:
    """Publish the tree rooted at ``root_id``, now or right after the one running."""
    if is_draining():
        logger.warning("Not publishing tree %s: %s", root_id, refuse_reason())
        return
    with _GUARD:
        if root_id in _IN_FLIGHT:
            _AGAIN.add(root_id)
            return
        _IN_FLIGHT.add(root_id)
    try:
        start_in_background(
            run_tree_publish, (root_id, workspace_id), name=f"loregarden-tree-publish-{root_id[:8]}"
        )
    except RuntimeError:
        with _GUARD:
            _IN_FLIGHT.discard(root_id)
        raise


def refresh_published_tree(session: Session, ticket: Ticket) -> bool:
    """Republish ``ticket``'s tree if it has published, so its PR carries a section just recorded.

    UX answers, fix coverage and asserted-not-proven claims are read into the
    PR's description only when the tree publishes; one recorded after that
    reached nothing until the tip moved. A tree that has not published yet
    reads the record on its first publish. Answers whether a publish was asked for.
    """
    root = subtree_root(session, ticket)
    if not root.landed_sha:
        return False
    workspace = workspace_for_ticket(session, root)
    if workspace is None:
        logger.warning(
            "Not refreshing %s's PR: it has no workspace to publish from", root.external_id
        )
        return False
    schedule_tree_publish(root.id, workspace.id)
    return True


def publish_in_flight(root_id: str) -> bool:
    """Whether a publish of the tree rooted at ``root_id`` is running in this process."""
    with _GUARD:
        return root_id in _IN_FLIGHT


def run_tree_publish(root_id: str, workspace_id: str) -> None:
    """Publish until no landing is waiting on this root, then release it.

    The claim row is taken inside `publish_and_settle`, not here: it is the
    landing lock as well as the survivability record, and every publishing path
    has to take it, including the two synchronous ones that never come through
    this thread.
    """
    try:
        while True:
            _publish_once(root_id, workspace_id)
            with _GUARD:
                if root_id not in _AGAIN:
                    return
                _AGAIN.discard(root_id)
    finally:
        with _GUARD:
            _IN_FLIGHT.discard(root_id)
            _AGAIN.discard(root_id)


def resume_interrupted_publishes(session: Session) -> int:
    """Publish again every tree whose publish the last process was running when it ended.

    Boot only, before anything in this process can publish: every claim row is
    then one a dead process left. Each is logged at warning, removed, and
    rescheduled; the new publish writes its own row. Returns how many it resumed.
    """
    resumed = 0
    for claim in all_claims(session):
        root = session.get(Ticket, claim.root_id)
        workspace = session.get(Workspace, claim.workspace_id)
        what = root.external_id if root is not None else claim.root_id
        session.delete(claim)
        session.commit()
        if root is None or workspace is None:
            logger.warning(
                "Tree publish of %s was interrupted by a restart (started %s under pid %s), "
                "and its root or workspace no longer exists; not publishing it again",
                what,
                claim.started_at,
                claim.server_pid,
            )
            continue
        logger.warning(
            "Tree publish of %s was interrupted by a restart (started %s under pid %s); "
            "publishing it again",
            what,
            claim.started_at,
            claim.server_pid,
        )
        schedule_tree_publish(root.id, workspace.id)
        resumed += 1
    return resumed


def _publish_once(root_id: str, workspace_id: str) -> None:
    try:
        with Session(engine) as session:
            root = session.get(Ticket, root_id)
            workspace = session.get(Workspace, workspace_id)
            if root is None or workspace is None:
                logger.warning(
                    "Tree publish skipped: root %s or workspace %s no longer exists",
                    root_id,
                    workspace_id,
                )
                return
            publish_and_settle(session, root, workspace)
    except Exception as exc:  # noqa: BLE001 — a thread's crash must reach the card, not vanish
        logger.exception("Tree publish for %s crashed", root_id)
        _report_crash(root_id, workspace_id, exc)


def publish_and_settle(session: Session, root: Ticket, workspace: Workspace) -> PublishOutcome:
    """Publish ``root``'s tree under its landing lock, and settle its card.

    Every path that publishes comes through here, so a card closes on whichever
    publish succeeds, not only the scheduler's (491's and 463's cards outlived
    publishes from `loregarden_land_ticket`) — and so the lock on `root` can be
    taken in one place and cover all of them (lg-milestone-that-3350).

    A second landing of one ticket is refused rather than cutting a publish
    commit of its own: `ok=True, skipped=True`, naming the pid that holds the
    tree and when it took it. A refusal is not a failure, so it files no card
    and closes none — the landing that holds the lock settles both.
    """
    held = _take_the_tree(session, root, workspace)
    if held is not None:
        logger.warning("Not publishing %s: %s", root.external_id, held.detail)
        return PublishOutcome(ok=True, branch="", skipped=True, detail=held.detail)
    try:
        return _publish_and_settle(session, root, workspace)
    finally:
        _release_the_tree(session, root)


def _take_the_tree(session: Session, root: Ticket, workspace: Workspace) -> ClaimHeld | None:
    """Take ``root``'s publish lock, or say who holds it.

    A ledger that genuinely cannot be written is not a reason to refuse the
    publish — the publish is the work — but it is logged, because the row is also
    what makes a publish survive a restart. Losing the race is NOT that case:
    `write_claim` answers it as a refusal rather than raising, because reading it
    here as "the ledger could not be written" is this lock failing open on the
    one race it exists for. The session is rolled back before the unlocked
    publish goes on, or the first statement inside it raises
    `PendingRollbackError` into the landing that called us.
    """
    try:
        return write_claim(session, root.id, workspace.id)
    except SQLAlchemyError:
        logger.exception(
            "Tree publish %s runs unlocked and unrecorded: a second landing of this ticket can "
            "cut a publish commit of its own, and a restart before it ends loses it",
            root.id,
        )
        _usable(session)
        return None


def _release_the_tree(session: Session, root: Ticket) -> None:
    """Drop the lock, on a session the publish may have left needing a rollback.

    A failed flush anywhere inside the publish — SQLite's one writer refusing a
    busy database, or a constraint — deactivates the session's transaction, and
    then `drop_claim`'s own read raises `PendingRollbackError`. That IS a
    `SQLAlchemyError`, so the arm below would swallow it and the row would
    outlive the publish carrying a pid that is still alive. `write_claim` never
    steals a live pid, so every later landing of that ticket would be refused
    `ok=True, skipped=True` for the life of the process: no card, no publish, and
    nothing for the superseded detector to see, because the ref never moved.
    """
    try:
        _usable(session)
        drop_claim(session, root.id)
    except SQLAlchemyError:
        logger.exception(
            "Tree publish %s ended but its claim row stays; the next landing of this ticket is "
            "refused until the row's process is gone, and the next boot publishes the tree again",
            root.id,
        )


def _usable(session: Session) -> None:
    """Roll back a session a failed flush deactivated, and only then.

    `Session.is_active` is false exactly in that state. An unconditional
    rollback would discard whatever the caller has not committed yet, which is
    not this function's to throw away.
    """
    if not session.is_active:
        session.rollback()


def _publish_and_settle(session: Session, root: Ticket, workspace: Workspace) -> PublishOutcome:
    """`publish_and_settle` with the lock already held."""
    outcome = publish_tree(session, root, workspace)
    if outcome.ok:
        close_publish_card(session, root)
        release(session, root, source=LandingHoldSource.PUBLISH)
        if outcome.branch:
            clear_refusal(session, root, branch=outcome.branch)
        return outcome
    logger.warning(
        "Publishing %s for %s failed: %s", outcome.branch, root.external_id, outcome.detail
    )
    settle_publish_failure(session, root, workspace, outcome)
    return outcome


def settle_publish_failure(
    session: Session, root: Ticket, workspace: Workspace, outcome: PublishOutcome
) -> Approval | None:
    """Hold a failure the machine can still act on; file its card otherwise.

    None when it is held: `landing_repairs` owns it from here, and files the
    card itself if it runs out of moves.
    """
    failure = publish_failure(outcome)
    if failure is None:
        release(session, root, source=LandingHoldSource.PUBLISH)
        return report_publish_failure(session, root, outcome)
    needs_person = hold(session, workspace, root, failure)
    if not needs_person:
        return None
    return report_publish_failure(session, root, outcome, automatic=needs_person)


def publish_failure(outcome: PublishOutcome) -> LandingFailure | None:
    """``outcome`` as the machine would take it on, or None when it has no move on it.

    A refused push or PR is a permission or a setting, which no turn on the
    branch changes. A fix-coverage refusal is one: the turn can correct a stale
    ticket record over MCP as well as the code, and a refusal remembered from an
    earlier cut (`publish_refusal`) carries no verdict of its own. A red in doubt
    is a retry that carries its output, which `hold` turns into a repair if the
    second run is red too.
    """
    if outcome.failed_step:
        return None
    verdict = outcome.verdict
    if outcome.conflicted_files:
        action, failing = LandingHoldAction.REPAIR, ""
    elif verdict is None and outcome.refusal is not None:
        action, failing = LandingHoldAction.REPAIR, outcome.detail
    elif verdict is not None and not verdict.ok:
        doubt, fixable = verdict.in_doubt, verdict.agent_fixable
        action = LandingHoldAction.REPAIR if fixable and not doubt else LandingHoldAction.RETRY
        said = f"$ {verdict.command}\n{verdict.output or verdict.detail}"
        failing = said if fixable or doubt else ""
    elif outcome.crashed:
        action, failing = LandingHoldAction.RETRY, ""
    else:
        return None
    return LandingFailure(
        source=LandingHoldSource.PUBLISH,
        action=action,
        branch=outcome.branch,
        tip=outcome.tip,
        detail=outcome.detail,
        failing=failing,
        files=outcome.conflicted_files,
    )


def report_publish_failure(
    session: Session, root: Ticket, outcome: PublishOutcome, *, automatic: str = ""
) -> Approval:
    """File the card, or refresh the pending one with the latest reason and action.

    ``automatic`` is what the machine tried first and why it stopped.
    """
    note_card_tip(root.id, outcome.tip)
    where, command = _what_failed(root, outcome)
    impact = _impact(session, root, outcome, where=where)
    if automatic:
        impact = f"**Why this needs you:** {automatic}\n\n{impact}"
    action = PreparedAction(
        tier=HumanActionTier.MANUAL,
        attempted=f"Published {outcome.branch or 'the tree'} after a landing.",
        command=command,
    )
    existing = pending_publish_cards(session, root)
    if existing:
        card = existing[0]
        # The command follows the same outcome as the impact, so one check covers
        # both. A fix-coverage refusal always refreshes: its D4 count line changed
        # by construction, and the ten cards of 2026-12-24 prove rendered-text
        # equality never fires anyway — the cut sha and host reading vary.
        if outcome.refusal is not None or card.impact != impact:
            card.impact = impact
            card.tool_name = command
            card.tool_input_json = action.model_dump_json()
            session.add(card)
            session.commit()
        return card
    card = Approval(
        ticket_id=root.id,
        workspace_id=root.workspace_id,
        kind=ApprovalKind.HUMAN_ACTION,
        title=publish_card_title(root),
        level="high",
        impact=impact,
        tool_name=action.command,
        tool_input_json=action.model_dump_json(),
        status=ApprovalStatus.PENDING,
    )
    session.add(card)
    session.commit()
    session.refresh(card)
    event_bus.publish(
        session,
        EventType.APPROVAL_REQUESTED,
        workspace_id=root.workspace_id,
        ticket_id=root.id,
        payload={"approval_id": card.id, "branch": outcome.branch},
    )
    return card


def _impact(session: Session, root: Ticket, outcome: PublishOutcome, *, where: str) -> str:
    """The card's body.

    A fix-coverage refusal composes its own (`publish_refusal.refusal_impact`),
    opening with the ticket that owes the fix, the field and the unresolvable
    value — before the branch and the cut sha, which the operator already had.
    Everything else keeps the chain-step wording it had.
    """
    if outcome.refusal is not None:
        count, first_at = count_refusal(
            session, root, branch=outcome.branch, refusal=outcome.refusal
        )
        return refusal_impact(
            outcome.refusal,
            branch=outcome.branch,
            detail=outcome.detail,
            count=count,
            first_at=first_at,
        )
    return (
        f"{where}\n\n{outcome.detail}\n\n"
        "The next landing in this tree, or the root's completion, publishes again. This card "
        "closes when one succeeds, or once the base holds the branch's work."
    )


def _what_failed(root: Ticket, outcome: PublishOutcome) -> tuple[str, str]:
    """Where the work stands after ``outcome``, and the command that finishes it.

    Each step of the chain needs the one before it, so the step that failed
    says how far the work got. A card that said "not on its way to the base"
    and suggested a push, for a pushed branch whose PR was open and mergeable,
    sent a person to redo what had worked (463's #620, where only enabling
    auto-merge was refused).
    """
    branch = outcome.branch or "the tree's branch"
    republish = _republish_command(root)
    if outcome.pr_url:
        where = (
            f"`{branch}` is pushed and its PR is open: {outcome.pr_url}. The work reaches the "
            f"base when that PR merges; only `{outcome.failed_step or 'a later step'}` failed."
        )
        if outcome.failed_step == "auto_merge":
            # The merge step is the merge queue's admission (973); queue it again
            # rather than merging around the queue's tested-tree check.
            return where, (
                "./scripts/loregarden-cli.sh mcp call loregarden_enqueue_merge "
                f"ticket_id={root.external_id}"
            )
        return where, ""
    if outcome.failed_step == "open_pr":
        return (
            f"`{branch}` is pushed, but no PR was opened for it, so nothing will merge it into "
            "the base. Publishing again finds or opens the PR.",
            republish,
        )
    if outcome.failed_step == "push":
        return (
            f"`{branch}` was not pushed, so the work that landed on it is not on its way to the "
            "base. Publish again rather than pushing the branch by hand: the publish pushes one "
            "commit cut from the base, not the branch's history.",
            republish,
        )
    return (
        f"`{branch}` was not published: no commit could be cut to publish it, so the work that "
        "landed on it is not on its way to the base. Clear the cause below, then publish again.",
        republish,
    )


def _republish_command(root: Ticket) -> str:
    return (
        f"./scripts/loregarden-cli.sh mcp call loregarden_land_ticket ticket_id={root.external_id}"
    )


def close_publish_card(session: Session, root: Ticket, *, reason: str = "") -> int:
    """Close the pending publish card on ``root``, if any. Returns how many closed."""
    return _resolve(session, root, pending_publish_cards(session, root), reason=reason)


def _resolve(session: Session, root: Ticket, cards: list[Approval], *, reason: str) -> int:
    for card in cards:
        approval_state.transition(
            card, ApprovalStatus.APPROVED, caller="tree_publish_scheduler._resolve"
        )
        card.resolved_by = RESOLVED_BY_PUBLISH
        session.add(card)
    if not cards:
        return 0
    session.commit()
    note_card_tip(root.id, "")
    for card in cards:
        event_bus.publish(
            session,
            EventType.APPROVAL_RESOLVED,
            workspace_id=root.workspace_id,
            ticket_id=root.id,
            payload={"approval_id": card.id, "reason": reason or "published"},
        )
    return len(cards)


def close_published_cards(session: Session) -> int:
    """Close each pending publish or UX-answers card whose base already holds its tree's work.
    Returns how many closed. The reconciler reaches this as the
    `publish_cards_close_once_landed` invariant (`services.invariant_registry`)."""
    return close_held_cards(session, published_cards_held(session))


@dataclass(frozen=True)
class HeldCard:
    """A pending publish or UX-answers card, its root, and how the base already holds the work."""

    card: Approval
    root: Ticket
    held: str


def published_cards_held(session: Session) -> list[HeldCard]:
    """Pending cards about a tree's publish whose base already holds what it publishes.

    Read-only. The UX-answers card is one: it asks for answers for the next
    publish, and a tree the base holds has none, so nothing else would close it.
    """
    cards = session.exec(
        select(Approval).where(
            Approval.kind == ApprovalKind.HUMAN_ACTION,
            Approval.status == ApprovalStatus.PENDING,
            or_(
                col(Approval.title).startswith(PUBLISH_CARD_PREFIX),
                col(Approval.title).startswith(MISSING_UX_CARD_PREFIX),
            ),
        )
    ).all()
    held_cards: list[HeldCard] = []
    for card in cards:
        root = session.get(Ticket, card.ticket_id) if card.ticket_id else None
        workspace = workspace_for_ticket(session, root) if root else None
        if root is None or workspace is None:
            logger.warning("Publish card %s names no ticket or workspace; leaving it", card.id)
            continue
        held = _base_holds(root, workspace)
        if held:
            held_cards.append(HeldCard(card, root, held))
    return held_cards


def close_held_cards(session: Session, held_cards: list[HeldCard]) -> int:
    """Close each of ``held_cards``. Returns how many closed."""
    closed = 0
    for item in held_cards:
        logger.info("Closing %s's card %r: %s", item.root.external_id, item.card.title, item.held)
        closed += _resolve(session, item.root, [item.card], reason=item.held)
    return closed


def _base_holds(root: Ticket, workspace: Workspace) -> str:
    """How the base already holds what ``root`` publishes, or "" when it does not.

    The remote's base first: a PR merged on GitHub is there as soon as anyone
    fetches, before the local base is pulled. A squash merge shares no commit
    with the branch, so ancestry alone misses it; `landing_commit` does not.
    """
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return ""
    branch, tip = published_branch(repo_root, root)
    if not tip:
        return ""
    base = base_branch(workspace)
    for ref in (f"refs/remotes/origin/{base}", f"refs/heads/{base}"):
        base_sha = rev(repo_root, ref)
        if not base_sha:
            continue
        try:
            holder = landing_commit(repo_root, tip, base_sha)
        except RuntimeError as exc:
            # retried on the next reconcile pass; the card stays open meanwhile
            logger.warning("Could not tell whether %s holds %s: %s", ref, branch, exc)
            continue
        if holder == tip:
            return f"{ref} contains {branch}"
        if holder:
            return f"{ref} holds everything {branch} adds, in {holder[:12]}"
    return ""


def refuse_closing_unpublished(session: Session, approval: Approval) -> None:
    """Raise `ValueError` when ``approval`` is a publish card whose work the base still lacks.

    13 publish cards were closed between 2026-10-01 and 2026-11-03; the 5 a
    person closed (4 approved, 1 ignored) were all closed with the work still
    unpublished, and nothing else tracked it once the card was gone. So a person
    may close one only once the base holds the work (the sweep would close it
    anyway), or once there is nothing left to publish (the branch deleted, which
    is how work is abandoned on purpose). Anything else is refused with what
    finishes it. The base is fetched first: "I merged the PR" is the usual reason
    to close, and the merge is on the remote before anyone pulls it.

    Approve and reject only: dismissing (`ApprovalService.ignore`) is allowed,
    because `unpublished_trees` now finds a tree whose card is gone and
    publishes it again, filing a fresh card if that fails too.
    """
    if not is_publish_card(approval):
        return
    root = session.get(Ticket, approval.ticket_id) if approval.ticket_id else None
    workspace = workspace_for_ticket(session, root) if root else None
    if root is None or workspace is None:
        logger.warning("Publish card %s names no ticket or workspace; not checking it", approval.id)
        return
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return
    branch, tip = published_branch(repo_root, root)
    if not tip:
        return
    base = base_branch(workspace)
    _, failure = publish_base(repo_root, base, tree_chain(resolve_git_automation(workspace, root)))
    if failure:
        raise ValueError(
            f"Could not check whether {base} holds {branch} yet ({failure}), so this card stays "
            "open. Try again once the remote answers."
        )
    if _base_holds(root, workspace):
        return
    raise ValueError(
        f"{base} does not hold the work on `{branch}` yet, so closing this card would leave "
        f"{root.external_id}'s landed work unpublished. Publish again "
        f"(`{_republish_command(root)}`) or merge its PR, and the card closes by itself once "
        f"{base} holds the work; or dismiss it, and the next publish attempt files a new one."
    )


def _report_crash(root_id: str, workspace_id: str, exc: Exception) -> None:
    try:
        with Session(engine) as session:
            root = session.get(Ticket, root_id)
            workspace = session.get(Workspace, workspace_id)
            if root is not None and workspace is not None:
                branch, tip = published_branch(resolve_workspace_root(workspace), root)
                settle_publish_failure(
                    session,
                    root,
                    workspace,
                    PublishOutcome(
                        ok=False,
                        branch=branch,
                        tip=tip,
                        detail=f"the publish crashed: {exc}",
                        crashed=True,
                    ),
                )
    except Exception:  # noqa: BLE001 — logged with traceback; the crash above is already logged too
        logger.exception("Could not record the crashed publish for %s", root_id)
