"""Would removing this checkout lose anything? One answer for every caller.

Branch Triage removes worktrees permanently (`git worktree remove`); Machine →
Disk moves them to the Trash. Both ask this module first, so the two cannot
hold different bars for the same directory. A removal is refused when:

- the path is the repository's main working tree, or git cannot say which
  tree is main (fails closed, `git_trees.is_main_working_tree`);
- `worktree_lifecycle.checkout_loss` finds uncommitted or untracked changes,
  or a commit only HEAD reaches;
- git ignores a file there that nothing regenerates: an `.env`, a database,
  a key, a nested repository. Ignored files are invisible to `git status`,
  so the first two checks never see them, and they are exactly the files a
  person keeps in a worktree and has nowhere else.

The answer is a sentence for the person, or None when nothing would be lost.

Two entry points, because the callers differ in what they have already asked.
`checkout_removal_refusal` is all three questions, for a caller with no premise
gate behind it: Machine -> Disk Trashes a directory on this answer alone, and
Branch Triage reads it as a pre-flight over every checkout of a branch.
`unregenerable_loss` is the main-checkout and ignored-file halves only — the questions no
premise about the tree can see — for a caller whose own gate asks
`checkout_loss` and reports the member that fired with its own key.

Each question is spelled ONCE. `_main_checkout_loss` holds the main-checkout
sentence and the only `main_working_tree` call; `_ignored_loss` holds the only
`git status --ignored` and the only `find_precious` walk. Both entry points end
at the same two helpers, so neither can hold a different bar for one directory
and neither asks git the same question twice about one path.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from loregarden.models.domain import REGENERABLE_KINDS
from loregarden.services.disk_usage.scanner import kind_for_name
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.git.git_trees import is_main_working_tree, main_working_tree
from loregarden.services.worktree_lifecycle import KeepReason, checkout_loss

logger = logging.getLogger(__name__)

#: Ignored files no package manager or build puts back.
PRECIOUS_SUFFIXES = (".db", ".sqlite", ".sqlite3", ".pem", ".key", ".p12", ".pfx", ".kdbx")
PRECIOUS_NAMES = frozenset(
    {
        "id_rsa",
        "id_ed25519",
        "credentials",
        "credentials.json",
        "secrets.json",
        ".netrc",
        ".npmrc",
        ".pypirc",
    }
)
_ENV_TEMPLATES = frozenset({".env.example", ".env.sample", ".env.template"})
#: A search past this many entries refuses rather than guesses.
PRECIOUS_WALK_CAP = 200_000
_MAX_NAMED = 5


def named(paths: list[str]) -> str:
    """The first few paths, and how many more."""
    shown = ", ".join(paths[:_MAX_NAMED])
    more = len(paths) - _MAX_NAMED
    return f"{shown} and {more} more" if more > 0 else shown


def is_precious(name: str) -> bool:
    if name in _ENV_TEMPLATES:
        return False
    return (
        name == ".env"
        or name.startswith(".env.")
        or name in PRECIOUS_NAMES
        or name.endswith(PRECIOUS_SUFFIXES)
    )


def _visit(entry: os.DirEntry[str], stack: list[Path], hits: list[str]) -> None:
    """One entry of `find_precious`'s walk: descend, record a hit, or skip it."""
    if entry.is_symlink():
        return
    if not entry.is_dir(follow_symlinks=False):
        if is_precious(entry.name):
            hits.append(entry.path)
        return
    if entry.name == ".git":
        hits.append(entry.path)
    elif kind_for_name(entry.name) not in REGENERABLE_KINDS:
        stack.append(Path(entry.path))


def find_precious(root: Path) -> tuple[list[str], bool]:
    """Irreplaceable-looking files under `root`, and whether the search finished.

    Skips regenerable folders by name (a package's test certificate in
    `node_modules` is not the person's key). Never follows a symlink. Names a
    nested `.git` too: a repository inside is work nothing here can vouch for.
    An unreadable folder is named as a hit: what cannot be read cannot be cleared.
    """
    hits: list[str] = []
    if root.is_symlink() or kind_for_name(root.name) in REGENERABLE_KINDS:
        return hits, True
    if root.is_file():
        return ([str(root)] if is_precious(root.name) else []), True
    seen = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                listed = list(entries)
        except OSError as exc:
            hits.append(f"{current} (unreadable: {exc.strerror or exc})")
            continue
        for entry in listed:
            seen += 1
            if seen > PRECIOUS_WALK_CAP:
                return hits, False
            _visit(entry, stack, hits)
    return hits, True


def _ignored_entries(path: Path) -> list[str] | None:
    """What git ignores in the checkout at `path`, one entry per ignored file or folder."""
    proc = run_git(
        ["status", "--porcelain", "--ignored=matching", "--untracked-files=all", "-z"],
        cwd=str(path),
        check=False,
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        logger.warning("git status --ignored failed in %s: %s", path, (proc.stderr or "").strip())
        return None
    return [entry[3:].rstrip("/") for entry in proc.stdout.split("\0") if entry.startswith("!! ")]


def _under_regenerable(entry: str) -> bool:
    """True when a folder on `entry`'s path is one a package manager, build or tool rebuilds.

    `find_precious` skips such a folder by its own name, which is enough when git
    names the folder. Git names what is inside instead when the folder ignores
    its own contents: mypy writes `.mypy_cache/.gitignore` holding `*`, so git
    lists `server/.mypy_cache/3.10/`, and the walk started at `3.10` and refused
    the tree over mypy's `cache.db` (lmkr-pub-10, 2026-12-19). The same rule as
    `disk_usage.safety.regenerable_kind`: by its own name or an ancestor's.
    """
    return any(kind_for_name(part) in REGENERABLE_KINDS for part in Path(entry).parts)


def _main_checkout_loss(path: Path) -> str | None:
    """The repository's own main checkout, asked in the ONE place that asks it.

    Private, and the only caller of `main_working_tree` in this module: the
    sentence and the subprocess behind it used to be written twice, once per
    entry point, so a wording change could reach one reader and not the other
    and git was asked for the topology twice about one path (C5).

    Fails closed — `is_main_working_tree` answers True when git cannot say
    which tree is main, and a tree that cannot be identified is not one to
    remove.
    """
    if is_main_working_tree(path, main_tree=main_working_tree(path)):
        return "It is the repository's main checkout, or git could not say which checkout is main."
    return None


def _ignored_loss(path: Path) -> str | None:
    """What git was told to ignore here that nothing would put back, or None.

    The ignored-file half on its own, and the only place this module runs
    `git status --ignored` or walks a directory. Both entry points fall through
    to it — `unregenerable_loss` after the main check, `checkout_removal_refusal`
    after the main check and `checkout_loss` — so one directory gets one
    sentence however it was asked about.

    Knows nothing about the main checkout: that question is
    `_main_checkout_loss`'s, asked before this and never again.

    Fails closed on every uncertainty: git unable to list what it ignores, a
    folder that cannot be read, a walk too large to finish. What cannot be read
    cannot be cleared.
    """
    ignored = _ignored_entries(path)
    if ignored is None:
        return "git could not list what this worktree ignores."
    precious: list[str] = []
    for entry in ignored:
        if _under_regenerable(entry):
            continue
        hits, finished = find_precious(path / entry)
        if not finished:
            return f"Too many ignored files under {entry} to check them all."
        precious.extend(hits)
    if precious:
        return f"It holds ignored files nothing regenerates: {named(precious)}. Move or delete them first."
    return None


def unregenerable_loss(path: Path) -> str | None:
    """What removing `path` would lose that NO premise about the tree can see.

    The half of this module's question that `checkout_loss` cannot answer: the
    repository's own main checkout, and the files git was told to ignore. Named
    on its own because a premise gate asks `checkout_loss` itself and reports
    the member that fired with its own key, while this half has no premise
    behind it at all — nothing but a walk of the directory says the `.env` is
    there. A caller that has already asked its own premises asks THIS, so one
    tree's answer is not reported twice under two different keys.

    One caller outside this module: `loregarden_release_ticket_checkout`, which
    asks it to DECIDE whether a refusal is owed and then shapes the payload from
    the sentence it returns, so the directory is walked once.

    Both halves are the shared helpers, not copies of them, so this and the
    whole-guard entry point cannot answer one directory two different ways.

    A directory that is already gone loses nothing; git only needs to forget it.
    """
    if not path.exists():
        return None
    return _main_checkout_loss(path) or _ignored_loss(path)


def checkout_removal_refusal(path: Path) -> str | None:
    """Why removing the checkout at `path` would lose something, or None if nothing would.

    All three questions, for a caller that asks no premises of its own. Two
    callers: Machine -> Disk moves a directory to the Trash without a gate
    behind it, so the tree's own shape has to be judged here too; and
    branch triage's removal reads it as a PRE-FLIGHT — `delete_branch` checks every
    checkout of a branch before it removes any of them, and a narrower question
    there lets a dirty second tree pass the pre-check and the first tree be
    removed before the refusal lands.

    The main-checkout question is asked first and `checkout_loss` second, so a
    dirty main checkout is reported as the main checkout it is, and a dirty tree
    is answered before anything is walked. The ignored-file half is the
    fallthrough — `_ignored_loss` itself, not `unregenerable_loss`, whose main
    check this has already made.
    """
    if not path.exists():
        return None
    main = _main_checkout_loss(path)
    if main is not None:
        return main
    loss = checkout_loss(path)
    if loss is KeepReason.UNCOMMITTED:
        return "It has uncommitted or untracked changes that exist nowhere else."
    if loss is not None:
        return f"HEAD holds {loss.value}. Put a branch or tag on it before removing the checkout."
    return _ignored_loss(path)
