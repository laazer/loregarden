"""Land a finished ticket: merge its branch into its target (lg-milestone-that-768).

The one step between "every stage passed" and "the next ticket can build on
this". It ran nowhere: `git_automation`'s publish chain had no caller on the
ticket path, so a ticket reached `done` with its branch local and unmerged,
and a dependent cut from the target found none of it.

The merge is made without a checkout — ``merge-tree`` for the result,
``commit-tree`` for the commit, ``update-ref`` to move the target — so it
works while the primary checkout and any number of worktrees hold other
branches, and the ref move is compare-and-swap so two landings racing on one
integration branch cannot overwrite each other.

Only integration branches are landed here. A ticket whose target is the base
branch is not merged locally: the base is what the primary checkout usually
has checked out, and moving it under a working tree leaves that tree showing
the landing in reverse. That leg is the publish chain's (771).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

from loregarden.models.domain import Ticket, Workspace
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.canary_guard import canary_refusal
from loregarden.services.git.git_automation_config import base_branch
from loregarden.services.git.git_merge_noco import (
    describe_signing,
    first_containing,
    is_ancestor,
    merge_preview,
    merge_without_checkout,
    read_branch_tips,
    rev,
)
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.integration_branch_moves import mover
from loregarden.services.land_verification import (
    LandVerifier,
    VerifyOutcome,
    land_verifier,
    receipt_on_file,
    record_land_verification,
)
from loregarden.services.landing_carried_work import empty_landing
from loregarden.services.landing_refused import Refusal, refusal_at_tips
from loregarden.services.landing_uncommitted import describe_uncommitted, uncommitted_at_landing
from loregarden.services.target_branch import (
    IntegrationConflictError,
    ensure_integration_branch,
    resolve_target_branch,
    target_branch_name,
)
from loregarden.services.tickets.ticket_worktree import resolve_ticket_root
from loregarden.services.work_landed import landing_commit
from loregarden.services.workspace_paths import resolve_workspace_root
from loregarden.services.worktree_receipt import landing_on_record
from sqlmodel import Session

logger = logging.getLogger(__name__)


class LandSkip(str, Enum):
    """Why an ok landing merged nothing.

    `NO_BRANCH` and `ALREADY_LANDED` are ok only when nothing the ticket's runs
    wrote is left out; otherwise the landing is refused (`landing_carried_work`).
    """

    #: The ticket never had a branch in the repository — nothing ran on it.
    NO_BRANCH = "no_branch"
    #: Every commit on the branch is already reachable from the target.
    ALREADY_LANDED = "already_landed"
    #: The target is the base branch; landing there is the publish chain's leg.
    BASE_TARGET = "base_target"
    #: The workspace has no git repository at its root — nothing ran in one.
    NO_REPOSITORY = "no_repository"


@dataclass(frozen=True)
class LandResult:
    ok: bool
    branch: str
    target: str
    landed_sha: str = ""
    detail: str = ""
    skipped: LandSkip | None = None
    conflicted_files: tuple[str, ...] = field(default_factory=tuple)
    #: The land verification's refusal when that is why nothing landed: this
    #: pass's verdict, or the standing one it met at unchanged tips. `landing`
    #: reads its `outcome` to decide between a repair turn (FAILED) and a person
    #: (UNAVAILABLE), so a refusal must never ride back as bare `detail` text.
    verification_refusal: VerifyOutcome | None = None

    @property
    def conflicted(self) -> bool:
        return bool(self.conflicted_files)


@dataclass
class _Landing:
    """What this call did, as the one receipt writer needs to see it.

    Filled in as `land_ticket` goes, read once on the way out. It exists because
    the receipt has to be written from a single place (lg-milestone-that-1419)
    and `land_ticket` has several exits that are landings and several that are
    not.
    """

    branch: str
    target: str
    #: The receipt's one writer, bound by `_recording_the_verification`.
    file_receipt: Callable[[str, VerifyOutcome | None], None]
    #: Set by `_record`: a landing was stamped on the ticket this pass. An
    #: idempotent re-land does not stamp one, and must not add a second row.
    recorded_sha: str = ""
    #: The verifier, once one exists. `None` on every exit that never reached
    #: `merge_without_checkout` — no repository, no branch, uncommitted work, a
    #: base target, a refresh failure.
    verifier: LandVerifier | None = None

    @property
    def verdict(self) -> tuple[str, VerifyOutcome] | None:
        return self.verifier.verdict if self.verifier is not None else None

    def verify(self, candidate: str) -> VerifyOutcome:
        """The verifier `merge_tips` calls, with its verdict filed as it is given.

        Filed HERE, between the suite and the `update-ref`, and not on the way
        out of `land_ticket` (lg-workflow-integrity-3253): the ref move, the
        move ledger, `landed_sha` and the receipt are four separate durable
        writes, and a process killed after the first lost a passing verdict for
        good. The re-land found the branch already contained, so no suite ran
        and no candidate existed; it could only write `disabled`, or nothing at
        all when `landed_sha` had already committed. A verdict durable before
        the ref moves survives any crash after it.

        A verdict whose ref then never moves (a refusal, a lost compare-and-swap)
        keeps its receipt, which is what the exit writer always did with it.
        """
        if self.verifier is None:
            raise RuntimeError("land_ticket asked for a verdict before it made a verifier")
        outcome = self.verifier(candidate)
        self.file_receipt(candidate, outcome)
        return outcome


@contextmanager
def _recording_the_verification(
    session: Session, ticket: Ticket, branch: str, target: str
) -> Iterator[_Landing]:
    """The receipt's ONE call site, around the whole of `land_ticket`.

    A context manager rather than a line per exit: `land_ticket` returns from
    seven places and only some of them are landings, and a writer per exit is
    how a path ends up recording a `landed_sha` with no receipt — which makes
    `invariant_registry.land_verification_ran` fire on a landing that was fine.
    The census in `test_land_verification_receipt.py` is what holds this to one
    writer; see the lg-milestone-that-1418 learning.

    Two moments use it. A verdict is filed the moment the suite gives it, before
    the ref moves (`_Landing.verify`). A landing recorded with no verdict (the
    target already held the branch) is filed on the way out, as `disabled` —
    unless a verdict about that very commit is already on file: that is a
    re-land after a crash past the ref move, and the passing receipt the first
    pass filed is the answer, not a second row saying nobody checked.

    Nothing is written on the way out when the body raises: an exception is not
    a landing, and a receipt claiming one would be worse than the traceback.
    """

    def file_receipt(candidate: str, outcome: VerifyOutcome | None) -> None:
        record_land_verification(
            session,
            ticket,
            branch=branch,
            target=target,
            candidate_sha=candidate,
            outcome=outcome,
        )

    landing = _Landing(branch=branch, target=target, file_receipt=file_receipt)
    yield landing
    if landing.verdict is not None or not landing.recorded_sha:
        return
    if receipt_on_file(session, ticket, landing.recorded_sha):
        return
    file_receipt(landing.recorded_sha, None)


def land_ticket(session: Session, ticket: Ticket, workspace: Workspace) -> LandResult:
    """Merge the ticket's branch into its target and record where it landed.

    Idempotent: a branch the target already contains merges nothing, and
    records the first commit on the target that contained it. A conflict is
    returned, never raised — the caller decides between the resolver and a
    block — and every other failure carries git's text so the ticket can be
    blocked with it.

    A land whose verification refuses is one of those failures: the merge
    commit is written and the target's ref never moves, so nothing here records
    anything and `landing` blocks the terminal stage with the verification's own
    words (lg-milestone-that-1238).
    """
    # Before the receipt's writer: a canary is refused before anything is
    # attempted, so there is no landing for a receipt to record.
    refused = canary_refusal(session, ticket, writer="land_ticket")
    if refused is not None:
        return LandResult(
            ok=False,
            branch=resolve_ticket_branch(ticket),
            target=target_branch_name(session, ticket, workspace),
            detail=refused,
        )
    return _land(session, ticket, workspace)


def _land(session: Session, ticket: Ticket, workspace: Workspace) -> LandResult:
    """`land_ticket` for a ticket that may land."""
    repo_root = resolve_workspace_root(workspace)
    branch = resolve_ticket_branch(ticket)
    base = base_branch(workspace)
    target = target_branch_name(session, ticket, workspace)
    # The receipt's one writer, around the whole function. Indented rather than
    # written per exit for the reason `_recording_the_verification` gives.
    with _recording_the_verification(session, ticket, branch, target) as landing:
        if not (repo_root / ".git").exists():
            # A run never starts in a workspace whose root is not a repository
            # (the executor refuses the dispatch), so a workflow finishing here
            # has no work in git to land. Skipped, and the event says so.
            return LandResult(ok=True, branch=branch, target=target, skipped=LandSkip.NO_REPOSITORY)
        if not rev(repo_root, f"refs/heads/{branch}"):
            return _refuse_empty(session, ticket, repo_root, landing, base) or LandResult(
                ok=True, branch=branch, target=target, skipped=LandSkip.NO_BRANCH
            )
        # Before either leg (local merge or the base's publish chain): both carry
        # commits only, so work left in the tree would be left behind (1237).
        left_behind = _uncommitted(session, ticket, workspace)
        if left_behind is not None:
            return LandResult(ok=False, branch=branch, target=target, detail=left_behind)
        if target == base:
            return LandResult(ok=True, branch=branch, target=target, skipped=LandSkip.BASE_TARGET)

        ensure_integration_branch(
            repo_root,
            target,
            base,
            move=mover(
                session,
                workspace,
                writer="land_ticket.create",
                why=f"create {target} from {base} for the tree's first landing",
                repo_root=repo_root,
            ),
        )

        held = _held_without_shared_history(session, ticket, repo_root, landing, base)
        if held is not None:
            return held

        not_ready = _ready_to_merge(session, ticket, workspace, repo_root, branch, target)
        if not_ready is not None:
            return not_ready

        subject = f"Land {ticket.external_id or ticket.id[:8]}: {ticket.title}".strip()
        # The whole of the guard's wiring. Every line of its logic is in
        # `land_verification`; `merge_tips` calls it between the `commit-tree` and
        # the `update-ref`, so a refusal means this function never reaches
        # `_record` and `landed_sha` has nothing to be stamped from.
        verification = land_verifier(session, ticket, workspace)
        # `landing.verify` files each verdict as it is given, before the ref
        # moves; the verdict also rides back on the verifier for the result.
        # No verifier, no verify: `test_land_verification`'s mutation control
        # removes the wiring by making this None, and must still measure it.
        landing.verifier = verification
        outcome = merge_without_checkout(
            repo_root,
            target=target,
            source=branch,
            subject=subject,
            verify=landing.verify if verification is not None else None,
            move=mover(
                session,
                workspace,
                writer="land_ticket.land",
                why=f"land {ticket.external_id or ticket.id[:8]} from {branch}",
                repo_root=repo_root,
            ),
        )
        if not outcome.ok:
            verdict = verification.verdict
            return LandResult(
                ok=False,
                branch=branch,
                target=target,
                detail=outcome.detail,
                conflicted_files=outcome.conflicted_files,
                verification_refusal=(
                    verdict[1] if verdict is not None and not verdict[1].ok else None
                ),
            )

        if outcome.already_contained:
            landed = _already_landed_at(repo_root, ticket, target, outcome.sha)
            if (ticket.landed_sha, ticket.landed_branch) != (landed, target):
                _record(session, ticket, landed, target, landing)
            return LandResult(
                ok=True,
                branch=branch,
                target=target,
                landed_sha=landed,
                skipped=LandSkip.ALREADY_LANDED,
            )
        _record(session, ticket, outcome.sha, target, landing)
        logger.info(
            "Landed %s (%s) on %s as %s (%s)",
            ticket.external_id,
            branch,
            target,
            outcome.sha[:12],
            describe_signing(outcome.signed),
        )
        return LandResult(
            ok=True,
            branch=branch,
            target=target,
            landed_sha=outcome.sha,
            # A workspace that configured no commands lands as it always did, and
            # the result says nobody checked it rather than letting that read as a
            # pass (AC20).
            detail=verification.note if verification else "",
        )


def _ready_to_merge(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    repo_root: Path,
    branch: str,
    target: str,
) -> LandResult | None:
    """Bring both refs current, then refuse a merge already refused at those tips.

    Run after every exit that refuses or merges nothing, so those move no ref.
    None means the merge may be verified and made.
    """
    _bring_target_up_to_base(session, ticket, workspace, repo_root)
    failed = _refresh_branch(repo_root, branch, target)
    if failed is not None:
        return failed
    return _refusal_standing(session, ticket, repo_root, branch, target)


def _refusal_standing(
    session: Session, ticket: Ticket, repo_root: Path, branch: str, target: str
) -> LandResult | None:
    """A failure, without running the suite, when it already refused these tips.

    The guard used to live only in `landing_would_succeed`, which the terminal
    sweep asks; every other caller (the orchestrator finishing the workflow, a
    repair turn coming back to the terminal stage, the MCP tool) ran the whole
    suite again on a merge it had just refused: lg-code-knowledge-1055 did so
    four times in an hour. Checked here, after both refreshes, on the exact tips
    the candidate merge would be made from. No receipt is owed: nothing ran.
    """
    target_sha, source_sha = _tips(repo_root, target, branch)
    if not target_sha or not source_sha:
        return None
    standing = refusal_at_tips(
        session, ticket, repo_root, target_sha=target_sha, source_sha=source_sha
    )
    if standing is None:
        return None
    return LandResult(
        ok=False,
        branch=branch,
        target=target,
        detail=(
            f"Land verification already refused {branch} at {source_sha[:12]} onto {target} at "
            f"{target_sha[:12]}, and neither has moved since. Its output is the latest Land "
            "verification receipt on the Outputs tab. Commit a fix to the branch (or let the "
            "target move) and land again; re-running the suite on the same tree cannot "
            "answer differently."
        ),
        verification_refusal=_standing_verdict(standing),
    )


def _standing_verdict(standing: Refusal) -> VerifyOutcome:
    """The standing refusal as the verdict it recorded, so `landing` routes a
    retry at unchanged tips exactly as it routed the first refusal."""
    return VerifyOutcome(
        ok=False,
        outcome=standing.outcome,
        command=standing.command,
        exit_code=standing.exit_code,
        output=standing.output,
    )


def _bring_target_up_to_base(
    session: Session, ticket: Ticket, workspace: Workspace, repo_root: Path
) -> None:
    """Refresh the integration branch from the base before merging onto it.

    Dispatch used to be the only refresher, so a tree with no new dispatch
    landed and verified every ticket against the base as it stood when its last
    ticket was cut: a fix that reached the base afterwards never reached the
    landing, and every retry re-ran the same failure (lg-milestone-that-1423).

    A branch that cannot take its base is not resolved here: that is an agent
    turn, and a landing does not wait on one. `resolve_target_branch` files the
    conflict card for a person, and the landing goes on against the branch as
    it is, which is what it did before this refresh existed.
    """
    try:
        resolve_target_branch(
            session, ticket, workspace, repo_root=repo_root, merge_conflicts=False
        )
    except IntegrationConflictError as exc:
        logger.warning(
            "Landing %s on %s without %s's newer commits: %s (conflict card filed)",
            ticket.external_id,
            exc.branch,
            exc.base,
            exc,
        )


def landing_would_succeed(session: Session, ticket: Ticket, workspace: Workspace) -> bool:
    """Whether landing this ticket on its integration branch would now succeed.

    Read-only: the same preview `merge_tips` makes, with no commit and no ref
    move. Only an integration-branch landing answers True; the skips (no
    repository, no branch, a base target) are not landings this can vouch for,
    and a missing target is a landing that has not been set up.
    """
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return False
    target = target_branch_name(session, ticket, workspace)
    if target == base_branch(workspace):
        return False
    branch = resolve_ticket_branch(ticket)
    source_sha, target_sha = _tips(repo_root, branch, target)
    if not source_sha or not target_sha:
        return False
    if _uncommitted(session, ticket, workspace) is not None:
        # `land_ticket` would refuse it, so a sweep retrying on this answer
        # would re-block the ticket on every pass.
        return False
    if empty_landing(
        session, ticket, repo_root, branch=branch, target=target, base=base_branch(workspace)
    ):
        # The same: a branch that carries none of the ticket's work previews
        # clean, and `land_ticket` would refuse it again.
        return False
    standing = refusal_at_tips(
        session, ticket, repo_root, target_sha=target_sha, source_sha=source_sha
    )
    if standing is not None:
        # The same again (2284): land verification already refused this exact
        # merge. It previews clean, and re-running the suite on unchanged tips
        # only holds a heavy lease to refuse it once more.
        return False
    return merge_preview(repo_root, target_sha, source_sha).ok


def _already_landed_at(repo_root: Path, ticket: Ticket, target: str, branch_sha: str) -> str:
    """Which commit an already-contained branch landed at (928).

    `landed_sha` is the *first* commit on `landed_branch` that contains the
    ticket's work, and that is a property of the git graph rather than of
    which code path observed it. So the answer is read from git, not from the
    tip `merge_tips` hands back for a branch it merged nothing for — that tip
    is the branch's own, and recording it is how 782 ended up naming two
    commits for one landing.

    A landing already on record is kept as it is (#578): re-reading it would
    be a second answer to a question already answered, and the guard is what
    stops a re-landing moving the sha. Otherwise git is asked, and its "could
    not say" falls back to the branch tip — the only thing left — having
    logged at warning inside `first_containing`, so a blind record never
    reads like a fast-forward landing.
    """
    if landing_on_record(repo_root, ticket, target, branch_sha):
        return ticket.landed_sha
    return first_containing(repo_root, branch_sha, f"refs/heads/{target}") or branch_sha


def _uncommitted(session: Session, ticket: Ticket, workspace: Workspace) -> str | None:
    """Why the ticket's tree holds work a landing would leave behind, or None."""
    try:
        paths = uncommitted_at_landing(session, ticket, workspace)
    except RuntimeError as exc:
        return f"Not landed: could not tell whether the ticket's tree holds uncommitted work: {exc}"
    if not paths:
        return None
    root = resolve_ticket_root(session, ticket, workspace)
    return describe_uncommitted(paths, str(root))


def _held_without_shared_history(
    session: Session, ticket: Ticket, repo_root: Path, landing: _Landing, base: str
) -> LandResult | None:
    """An already-landed result when the target holds the branch by a squash.

    The integration branch is moved onto the base after its tree publishes as
    one squash (#621), so a ticket landed again afterwards shares no commit
    with its target. Ancestry misses that: the refresh below merged the target
    into a branch that already held all of it, and could conflict on work that
    was already there. `None` lets the ancestry path (and its merge-commit
    record, 928) run as before.

    No verification runs here: `merge_without_checkout` is never reached, so
    there is no candidate merge for a suite to have been run against. A landing
    recorded on this path therefore gets a `disabled`/`already_contained`
    receipt from the one writer, which is the honest answer — nobody verified it
    (lg-milestone-that-1419).
    """
    branch, target = landing.branch, landing.target
    branch_sha, target_sha = _tips(repo_root, branch, target)
    try:
        holder = landing_commit(repo_root, branch_sha, target_sha)
    except RuntimeError as exc:
        return LandResult(
            ok=False,
            branch=branch,
            target=target,
            detail=f"could not tell whether {target} already holds {branch}: {exc}",
        )
    if holder:
        # Held either way — by ancestry or by a squash — so a branch carrying
        # none of the ticket's work is refused here, before the ancestry exit
        # below records it as landed.
        refused = _refuse_empty(session, ticket, repo_root, landing, base)
        if refused is not None:
            return refused
    if not holder or holder == branch_sha:
        return None
    if not (ticket.landed_branch == target and ticket.landed_sha == holder):
        _record(session, ticket, holder, target, landing)
    return LandResult(
        ok=True,
        branch=branch,
        target=target,
        landed_sha=holder,
        skipped=LandSkip.ALREADY_LANDED,
    )


def _refuse_empty(
    session: Session, ticket: Ticket, repo_root: Path, landing: _Landing, base: str
) -> LandResult | None:
    """A refusal for an exit that would merge nothing the ticket's runs wrote.

    Checked on every exit that reports ok without merging — no branch, a branch
    the target already holds by ancestry or by a squash — and before anything is
    recorded, so a refused landing stamps no `landed_sha` and owes no receipt.
    `landing_carried_work` holds the rule.
    """
    reason = empty_landing(
        session, ticket, repo_root, branch=landing.branch, target=landing.target, base=base
    )
    if reason is None:
        return None
    return LandResult(ok=False, branch=landing.branch, target=landing.target, detail=reason)


def _refresh_branch(repo_root: Path, branch: str, target: str) -> LandResult | None:
    """Bring `branch` up to `target` before it is merged back into it.

    Note the inversion against the land merge below: the target is merged
    *into* the ticket branch, with the same no-checkout plumbing, so a conflict
    with a target that moved after the gate passed is materialised on the
    branch the resolver is told to work on, and the tree that lands is the tree
    the ticket's own gate ran against (lg-milestone-that-801).

    `None` when the branch is ready to land; a failing `LandResult` otherwise —
    carrying the conflicted files when it was a conflict, so the caller's
    resolver leg takes it, and an empty tuple with git's words when it was
    anything else, so the caller blocks on it instead.
    """
    if is_ancestor(repo_root, branch, target):
        # Nothing to land is nothing to refresh. A branch the target already
        # contains must not take a merge commit here: that would leave it
        # un-landed again and the landing no longer idempotent.
        return None
    # Read BEFORE the merge, and passed down. A "before" recomputed after
    # `update-ref` has moved the ref IS the after, and `read-tree -m -u <after>
    # <after>` is a legal merge between identical trees: it refuses nothing,
    # writes nothing, and leaves every worktree exactly as stale as doing
    # nothing at all. The repair would then examine nothing and return ""
    # (lg-milestone-that-1419).
    before = rev(repo_root, f"refs/heads/{branch}")
    refresh = merge_without_checkout(
        repo_root,
        target=branch,
        source=target,
        subject=f"Refresh {branch} from {target} before landing",
    )
    if not refresh.ok:
        return LandResult(
            ok=False,
            branch=branch,
            target=target,
            detail=f"refreshing {branch} from {target} failed: {refresh.detail}",
            conflicted_files=refresh.conflicted_files,
        )
    if refresh.already_contained:
        return None
    stale = _align_worktrees(repo_root, branch, before=before, after=refresh.sha)
    if stale:
        return LandResult(ok=False, branch=branch, target=target, detail=stale)
    return None


def _align_worktrees(repo_root: Path, branch: str, *, before: str, after: str) -> str:
    """Bring every worktree holding `branch` into line with the ref just moved.

    `update-ref` moves a ref that is checked out in a worktree without refusing
    or warning, which leaves that worktree staged-dirty in reverse — the files
    the refresh brought in read as staged deletions, and the orchestrator
    commits the whole working tree when a stage finishes.

    **Two trees, not one** (lg-milestone-that-1419). `read-tree -m -u HEAD` is a
    ONE-tree read-tree, and git's documented meaning for that is "reset the
    index to this tree": a staged addition is in neither the index's tree nor
    the one named, so it was dropped from the index *and* the working tree at
    rc=0 — no refusal, nothing on the `LandResult`, nothing blocked. That is
    `lg-milestone-that-920`'s data loss, and it was still happening.

    `read-tree -m -u <before> <after>` is the two-tree form: it applies the move
    from the tree the worktree is actually at to the tree the ref now holds,
    keeps local work that is out of its way, and REFUSES rather than writing
    over a local edit or an untracked file at an incoming path. A refusal is
    returned as git's own words — `error: Entry '<path>' not uptodate. Cannot
    merge.` — and refuses the landing with it, which is the same answer the
    untracked-collision leg already gave. The alternative (skip the worktree and
    land anyway) leaves a stale tree for the orchestrator's sweep to commit,
    which is the same loss by another route.

    Returns git's own words when it could not be done, "" when it was. git is
    asked which worktrees hold the branch rather than the `Worktree` table,
    because git also sees the ones the table has lost track of.
    """
    listed = _git(repo_root, "worktree", "list", "--porcelain", "-z")
    if listed.returncode != 0:
        return f"refreshing {branch} could not list the worktrees holding it: {_words(listed)}"
    for path, attributes in _worktrees(listed.stdout):
        if f"branch refs/heads/{branch}" not in attributes:
            continue
        if any(attribute.split(" ", 1)[0] == "prunable" for attribute in attributes):
            # git keeps listing a worktree whose directory is gone, with its
            # branch. Running in it raises before git is reached, and pruning
            # it is not this step's to do, so it is left to `worktree prune`.
            continue
        try:
            done = _git(Path(path), "read-tree", "-m", "-u", before, after)
        except OSError as exc:
            return _stale(branch, path, str(exc))
        if done.returncode != 0:
            return _stale(branch, path, _words(done))
    return ""


def _worktrees(listed: str) -> Iterator[tuple[str, list[str]]]:
    """Each `worktree list --porcelain -z` record, as its path and attributes.

    `-z`, not newlines: `--porcelain` emits a worktree's path raw and escapes
    nothing, so a path containing a newline forges whatever attribute line it
    likes — including the `branch` line that decides which working tree is
    written to. Under `-z` every attribute is one NUL-terminated field and a
    record ends on an empty one, so such a newline stays inside the path.
    """
    path = ""
    attributes: list[str] = []
    for entry in listed.split("\0"):
        if not entry:
            if path:
                yield path, attributes
            path, attributes = "", []
        elif entry.startswith("worktree "):
            path = entry.removeprefix("worktree ")
        else:
            attributes.append(entry)
    if path:
        yield path, attributes


def _stale(branch: str, path: str, words: str) -> str:
    return (
        f"refreshing {branch} left the worktree at {path} stale "
        f"and it could not be brought into line: {words}"
    )


def _tips(repo_root: Path, *branches: str) -> list[str]:
    """Each branch's tip, "" for one that does not exist, read in one git call.

    A listing git refused reads every branch as missing, which is what a
    refused per-branch `rev` answered; the refusal is logged rather than left
    to look like absent branches.
    """
    tips = read_branch_tips(repo_root, *branches)
    if tips.error:
        logger.warning("Could not read branch tips in %s: %s", repo_root, tips.error)
    return [tips.of(branch) for branch in branches]


def _git(cwd: Path, *args: str):
    return run_git(list(args), cwd=str(cwd), check=False, capture_output=True, text=True)


def _words(done) -> str:
    return (done.stderr or done.stdout or "git failed with no output").strip()


def _record(session: Session, ticket: Ticket, sha: str, target: str, landing: _Landing) -> None:
    """Stamp the landing on the ticket, and tell the receipt's writer it happened.

    The only writer of `landed_sha` on this path, and so the gate the receipt
    hangs off: every caller of this function is a recorded landing the
    `land_verification_ran` detector will read, and one that reached no receipt
    would make that detector fire on a landing that was fine. The census in
    `test_land_verification_receipt.py` enumerates these callers.
    """
    ticket.landed_sha = sha
    ticket.landed_branch = target
    landing.recorded_sha = sha
    session.add(ticket)
    session.commit()
