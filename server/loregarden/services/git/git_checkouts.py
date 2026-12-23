"""Bringing a checked-out branch's working tree along, which a `refs/heads/*` move owes.

`git update-ref` moves a ref that a worktree has checked out without refusing
or warning: that worktree's index and files stay where they were, and the move
reads back out of it as the reverse of itself. On 2026-12-11 the merge turn
moved `loregarden/lg-code-knowledge-1335` while the ticket's own worktree held
it, and the checkout was left 930 paths behind — read by the done stage as 1030
files of uncommitted work, which refused the whole landing.

That job was written three times in CALLERS of the move
(`land_ticket._align_worktrees`, `branch_takes_target.bring_tree_along`,
`root_integration_sync._checkout_holding`) and missing from the writer the merge
turn reaches. It lives here instead, and every writer of a `refs/heads/*` branch
calls it: `refuse_before_moving` above the move, `align_after_moving` below it.

**A leaf on purpose.** `branch_takes_target`'s paths may hold no `MergeTurnSeat`,
so there is no database handle to pass down; a helper that needed one could not
be called at the writer that needs it most, and "every writer" would quietly
mean "every writer that had one". Nothing here reaches the database.

**Two trees, not one** (lg-milestone-that-920, lg-milestone-that-1419). The
alignment is `read-tree -m -u <before> <after>`. `read-tree -m -u HEAD` is the
ONE-tree form, and git's documented meaning for that is "reset the index to this
tree": a file staged in the checkout is in neither tree of the move, so it is
dropped from the index *and* the working tree at rc=0 — no refusal, nothing
returned, nothing blocked. A `--reset` fallback does the same. Either one is the
cheapest way to make a newly refusing case pass, and either one re-opens that
data loss while every landed test stays green.

**The refusal comes before the ref moves.** A ref move and a checkout update
cannot be one atomic step, so `read-tree -n -m -u <before> <after>` is run as a
dry run first: it answers git's own words and writes nothing. The residual
window — the ref moves, the alignment then fails anyway — is
`stale_ticket_checkouts`' invariant's job, and the writers say in their refusal
that the ref HAS moved so nobody goes looking for a move that never happened.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from pathlib import Path

from loregarden.services.git.git_subprocess import git_words, run_git
from loregarden.services.own_tree_files import excluding_own_files

#: How many of a checkout's own dirty paths a refusal names before it stops.
#: The sentence is read in a block message; 1335's tree held 930 of them.
_NAMED_AT_MOST = 10


class CheckoutLookupError(RuntimeError):
    """Which worktrees hold the branch could not be read, so the answer is unknown.

    "Unknown" must not read as "nobody" (`root_integration_sync`'s rule): a
    caller handed `()` from a failed listing moves the ref under a checkout it
    never looked at, which is 1335 exactly.
    """


def _git(cwd: Path, *args: str):
    # `git_in`'s shape, but through this module's own `run_git`: the listing,
    # status and read-tree tests answer git by patching `git_checkouts.run_git`.
    return run_git(list(args), cwd=str(cwd), check=False, capture_output=True, text=True)


#: git enumerating a worktree another `worktree add` is still filling in:
#: `worktree add` creates `worktrees/<name>/` and writes `commondir` afterwards,
#: and a listing in between dies on it. `git_subprocess.WORKTREE_ADMIN_SUBCOMMANDS`
#: serializes loregarden's own adds; the racer left over is a person's shell, or a
#: git that only enumerates worktrees, so the lock cannot be the whole answer.
#: Measured 2026-11-30 at 1 in 240 adds, eight at a time.
_COMMONDIR_RACE = re.compile(r"failed to read .*commondir")


def _listing(repo_root: Path):
    try:
        return _git(repo_root, "worktree", "list", "--porcelain", "-z")
    except OSError as exc:
        raise CheckoutLookupError(f"cannot list the worktrees of {repo_root}: {exc}") from exc


def checkouts_holding(repo_root: Path, branch: str) -> tuple[Path, ...]:
    """Every working tree in ``repo_root`` with ``branch`` checked out.

    git is asked, not the `Worktree` table, because git also sees the checkouts
    the table has lost track of. A worktree git reports as `prunable` is skipped:
    its directory is gone, so running git in it raises before git is reached, and
    pruning it is not this step's to do — without the skip a move would be
    refused forever by a checkout nobody has.

    A listing that lost the `worktree add` race (`_COMMONDIR_RACE`) is attempted
    once more, because this enumeration now gates EVERY `refs/heads/*` move at
    three writers and fails closed: without the retry a half-made entry in one
    ticket's worktree refuses an unrelated ticket's move. Once more, not a loop
    — a repository that is genuinely unreadable must still reach the refusal.

    Raises `CheckoutLookupError` when git will not say. The retry must never
    answer `()` on a failure: "unknown" reading as "nobody" moves the ref under
    a checkout nobody looked at, which is the 1335 defect itself.
    """
    listed = _listing(repo_root)
    if listed.returncode != 0 and _COMMONDIR_RACE.search(listed.stderr or ""):
        listed = _listing(repo_root)
    if listed.returncode != 0:
        raise CheckoutLookupError(git_words(listed, "git worktree list failed"))
    held = []
    for path, attributes in _records(listed.stdout):
        if f"branch refs/heads/{branch}" not in attributes:
            continue
        if any(attribute.split(" ", 1)[0] == "prunable" for attribute in attributes):
            continue
        held.append(Path(path))
    return tuple(held)


def _records(listed: str) -> Iterator[tuple[str, list[str]]]:
    """Each `worktree list --porcelain -z` record, as its path and attributes.

    `-z`, not newlines: `--porcelain` emits a worktree's path raw and escapes
    nothing, so a path containing a newline forges whatever attribute line it
    likes — including the `branch` line that decides which working tree gets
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


def dirt_in(checkout: Path) -> tuple[str, ...]:
    """``checkout``'s own tracked edits, as `git status --porcelain` records; () when clean.

    Both sides of the index count — index against HEAD and working tree against
    index — because both are work the move would have to answer for. 1335's tree
    held 930 paths on the staged side and none on the other.

    Untracked files do not count, on `landing_uncommitted`'s own reasoning: they
    are mostly generated output, and the only untracked entry in 1335's tree was
    a `node_modules` symlink, so refusing every move over one would stop more
    work than the defect does. Loregarden's own files in the tree
    (`own_tree_files`) are not the checkout's work and are discounted too.

    Raises `CheckoutLookupError` when git will not say: "could not tell" must
    not read as "nothing of its own".
    """
    try:
        status = _git(
            checkout,
            "status",
            "--porcelain",
            "-z",
            "--no-renames",
            *excluding_own_files(checkout),
        )
    except OSError as exc:
        raise CheckoutLookupError(f"cannot read the status of {checkout}: {exc}") from exc
    if status.returncode != 0:
        raise CheckoutLookupError(git_words(status, f"git status failed in {checkout}"))
    return tuple(
        record for record in status.stdout.split("\0") if record and not record.startswith("?")
    )


def would_refuse(checkout: Path, before: str, after: str) -> str:
    """Whether the alignment would be refused, without writing anything: git's words or "".

    `read-tree -n -m -u <before> <after>` returns 0 when nothing is in the way
    and 128 with `error: Entry '<path>' would be overwritten by merge. Cannot
    merge.` when something is (measured on git 2.50.1), writing neither the
    index nor a file either way. This is what lets a move be refused BEFORE the
    ref has moved.
    """
    return _read_tree(checkout, "-n", "-m", "-u", before, after)


def align(checkout: Path, before: str, after: str) -> str:
    """Bring ``checkout`` from the tree at ``before`` to the tree at ``after``: "" or git's words.

    The two-tree form, for the reason in this module's docstring. It keeps local
    work that is out of the move's way and REFUSES rather than writing over an
    edit or an untracked file at an incoming path, which is the only honest
    answer: there is none that both applies the move and keeps the edit.
    """
    return _read_tree(checkout, "-m", "-u", before, after)


def _read_tree(checkout: Path, *args: str) -> str:
    """Both answers are a `str`. A directory that is no longer there is one of them:
    a leaf that let the `OSError` out would turn a stale checkout into a crash in
    three writers at once."""
    try:
        done = _git(checkout, "read-tree", *args)
    except OSError as exc:
        return f"cannot read {checkout}: {exc}"
    return "" if done.returncode == 0 else git_words(done, "git read-tree refused")


def refuse_before_moving(checkouts: Iterable[Path], *, before: str, after: str) -> str:
    """Why the move must not happen, naming the worktree in the way; "" when it may.

    Called with what `checkouts_holding` answered, above the ref move and above
    anything else a writer settles — a refusal must leave no record of a move
    that never happened.

    A checkout with tracked work of its own is refused whether or not git would
    find it in the way (decision A2): both the stricter rule and `read-tree`'s
    own are then satisfied, and nothing is overwritten by construction. An empty
    ``after`` is a deletion, which no checkout survives: `update-ref -d` does not
    refuse as `git branch -d` would, so this guard is what stands between the
    delete and a working tree with no branch.

    Raises `CheckoutLookupError` from `dirt_in` when git will not say.
    """
    for checkout in checkouts:
        if not after:
            return (
                f"the worktree at {checkout} has it checked out, and deleting it would leave "
                "that working tree with no branch"
            )
        dirt = dirt_in(checkout)
        refused = would_refuse(checkout, before, after)
        if dirt:
            named = ", ".join(dirt[:_NAMED_AT_MOST])
            more = f" and {len(dirt) - _NAMED_AT_MOST} more" if len(dirt) > _NAMED_AT_MOST else ""
            return (
                f"the worktree at {checkout} has it checked out with work of its own "
                f"({named}{more}): {refused or 'commit it or discard it first'}"
            )
        if refused:
            return (
                f"the worktree at {checkout} has it checked out and the move cannot be "
                f"applied to it: {refused}"
            )
    return ""


def align_after_moving(checkouts: Iterable[Path], *, before: str, after: str) -> str:
    """Bring every checkout in ``checkouts`` to ``after``; "" or why one could not.

    Below the ref move, with the same list the precheck read. The answer is
    phrased to be put after a writer's own "the branch HAS moved to <tip>",
    because there is no rollback: a second compare-and-swap has its own race and
    a second ledger row, and the window belongs to
    `stale_ticket_checkouts`' invariant. An operator told only that a tree is
    stale would go and fix a move that never happened.
    """
    for checkout in checkouts:
        refused = align(checkout, before, after)
        if refused:
            return f"the worktree at {checkout} could not be brought along with it: {refused}"
    return ""
