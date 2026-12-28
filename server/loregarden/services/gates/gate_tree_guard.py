"""A transition gate that rewrites the tree it judges did not pass it.

A gate command that fixes as it checks (`ruff check --fix`, a formatter, a
generator) exits 0 once its fixes are written, and the stage's commit then holds
the tree as it was before the fix, or holds a fix nobody reviewed. blobert's
`py-review` hook ran `ruff check --fix`: its lint gate passed blob-sprite-studio-185
on every transition while rewriting four files, the rewrite sat uncommitted, and
the land refused the branch on exactly those four I001 errors
(lg-milestone-that-2831).

So the gate runner fingerprints the worktree around every command and turns a
pass that changed an existing file into a FAILED result naming the files, which
the gate autofix commits, or the stage's agent reviews and leaves in the tree
for the stage's own commit. Only files that already
existed are judged: a tracked file, or an untracked one present before the
command. A new untracked file is a report or a cache a gate wrote, and flagging
it would block every workspace whose gates leave output behind.

That guard charges every change in the window to the gate, which is only true
when nothing else is writing the tree. An agent run on the default execution
path holds a live CLI against the workspace's own checkout
(`run_concurrency.runs_writing_tree`), so `attributable` below asks WHO wrote
before it asks WHAT changed: with an agent at work, no file is the gate's and
no verdict over that tree may be kept. The gate's own writes still feed the
keep/discard decision only — a gate that rewrites a file with nothing else in
flight still FAILS, with the message above, which is lg-milestone-that-2831.
"""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from pathlib import Path

from loregarden.services.git.git_subprocess import run_git
from loregarden.services.own_tree_files import excluding_own_files

logger = logging.getLogger(__name__)

#: `git status --porcelain=v1` marks an untracked path with this XY code.
_UNTRACKED = "??"
#: A path that is gone has no content to hash; it still differs from one that is there.
_ABSENT = "absent"


@dataclass(frozen=True)
class TreeFingerprint:
    """The content of every path git reports as differing from HEAD."""

    #: path -> content hash (or `_ABSENT`)
    contents: dict[str, str]
    untracked: frozenset[str]


def fingerprint(repo_root: Path) -> TreeFingerprint | None:
    """The worktree's dirty paths and their content, or None when git cannot say.

    None is logged here: the caller keeps the gate's own verdict, which is the
    only verdict that existed before this guard, and says the guard did not run.
    """
    # Loregarden's own files in a ticket tree (the toolchain link, the handoff
    # export a gate reads) are not the gate's to judge: the runner writes them.
    status = run_git(
        [
            "status",
            "--porcelain=v1",
            "-z",
            "--untracked-files=all",
            *excluding_own_files(repo_root),
        ],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
    )
    if status.returncode != 0:
        logger.warning(
            "gate tree guard: git status failed in %s (%s); a gate that rewrites "
            "files will not be caught this transition",
            repo_root,
            (status.stderr or b"").decode(errors="replace").strip(),
        )
        return None
    contents: dict[str, str] = {}
    untracked: set[str] = set()
    entries = status.stdout.decode(errors="surrogateescape").split("\0")
    index = 0
    while index < len(entries):
        entry = entries[index]
        index += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        if code[0] in "RC":
            # A rename or copy carries its source as the next NUL field.
            index += 1
        if code == _UNTRACKED:
            untracked.add(path)
        contents[path] = _content_hash(repo_root / path)
    return TreeFingerprint(contents=contents, untracked=frozenset(untracked))


def rewritten(before: TreeFingerprint, after: TreeFingerprint) -> list[str]:
    """Existing files whose content the command changed, sorted.

    A path dirty only afterwards counts when it is tracked (a clean file the
    command edited); an untracked one is new output. A path dirty only before
    was put back to HEAD or deleted, which is also a change to an existing file.
    """
    changed = {
        path
        for path, digest in after.contents.items()
        if (path in before.contents and before.contents[path] != digest)
        or (path not in before.contents and path not in after.untracked)
    }
    changed |= {path for path in before.contents if path not in after.contents}
    return sorted(changed)


def _content_hash(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except IsADirectoryError:
        # A nested repository or submodule: its own status, not this one's.
        return "directory"
    except FileNotFoundError:
        return _ABSENT
    except OSError as exc:
        # Unreadable before and after reads the same, so it is no rewrite; it is
        # still said, since a file this guard cannot read is one it cannot judge.
        logger.warning("gate tree guard: cannot read %s (%s)", path, exc)
        return f"unreadable:{type(exc).__name__}"


def attributable(
    before: TreeFingerprint, after: TreeFingerprint, *, agent_worked: bool
) -> list[str] | None:
    """The files this command is answerable for, or None when it is answerable for none.

    ``[]`` and ``None`` are different answers and the caller turns on the
    difference: ``[]`` is "nothing changed, keep the verdict", ``None`` is "the
    tree moved under this command, so there is no verdict to keep".

    Conservative on purpose when an agent worked: an agent that wrote and
    reverted inside the window leaves a fingerprint pair identical to one
    nobody touched, so the file list cannot be used to rescue the result.
    """
    if agent_worked:
        return None
    return rewritten(before, after)


#: How many rewritten paths the failure names before counting the rest.
_NAMED = 12


def rewrite_message(paths: list[str]) -> str:
    return (
        f"the gate exited 0 but rewrote {len(paths)} file(s) it was judging: {_named(paths)}. "
        "It passed a tree that is not the one the stage will commit. Review the rewrite "
        "and leave it in the tree, where the stage's own commit takes it (do not commit "
        "it by hand), and make the gate fail when it fixes, e.g. "
        "ruff --exit-non-zero-on-fix."
    )


#: A window an agent wrote in, twice running. UNAVAILABLE and never FAILED
#: (D3): FAILED routes the block to the stage's own agent, and no agent can
#: stop another agent writing the checkout. The exhaustion lands in the
#: machinery that already routes a reached-no-verdict outcome to a person.
#: The opening sentence is held to 109 characters, not D1's 140: a message over
#: `artifact_service.BLOCKING_ISSUE_INLINE_LIMIT` keeps only its opening plus a
#: pointer naming the stage, and that pointer is as long as the key inside it.
#: The longest live key is `domain_consultation` (19 characters, a timeout floor
#: in `stage_timeouts.STAGE_TIMEOUT_BUDGETS`, a branch in `gate_eval_classify`
#: and a stage three workflow templates route through), where the pointer costs
#: 90 and leaves the opening 110 — and the cut falls back to a word boundary, so
#: a first line of exactly 110 loses its last word. An earlier bound of 118 read
#: `test-design` as the longest key; at 125, and again at 111, the next act
#: ("then re-run.") was cut off the row the operator reads it in.
#: The subject is bounded at `_RUN_CODE_CHARS`, so the sentence fits whatever
#: `_subject` names: 90 characters at a real run code, 104 at the cap.
CONTENDED_MESSAGE = (
    "Discarded twice: an agent wrote the tree, so no verdict. "
    "Wait for {run}, then re-run.\n"
    "Held by: {runs}.\nChanged while it ran: {files}.\nThe command was: {command}"
)
#: git could not say what the tree held, so the guard above did not run at all.
#: The command's own verdict stands — it is the only one that existed before
#: this guard — and the result says it was not checked rather than implying it was.
UNGUARDED_MESSAGE = (
    "The tree guard could not run here: git status failed, so the verdict below "
    "was not checked. Read it as unguarded."
)


#: Longest thing `_subject` will name outright. A run code is `run_` plus six
#: hex digits (`run_concurrency.new_run_code`); anything longer is not one, and
#: a count reads better than an identifier that does not fit the row either.
_RUN_CODE_CHARS = 24


def _named(items: list[str]) -> str:
    """At most `_NAMED` of them, then a count of the rest; "" for none.

    One cap for every list these messages carry, rather than a second number
    per message: a person reading a block row can hold about a dozen.
    """
    if not items:
        return ""
    more = f" and {len(items) - _NAMED} more" if len(items) > _NAMED else ""
    return f"{', '.join(items[:_NAMED])}{more}"


def _subject(runs: list[str]) -> str:
    """Who the opening sentence says to wait for, bounded whatever the arity.

    One run is named outright: that is the case an operator can act on. More
    than one is a COUNT, because joining them ran the opening sentence past the
    140-character row it is read in — 149 characters at three runs and 185 at
    six — and more than one is reachable, since
    `gate_runner._run_judging_an_unchanged_tree` unions two attempts'
    contenders and `run_concurrency.runs_writing_tree` returns every run
    holding the shared checkout. The full list is on the continuation line,
    capped like every other list here.
    """
    if not runs:
        return "the agent run"
    if len(runs) == 1 and len(runs[0]) <= _RUN_CODE_CHARS:
        return runs[0]
    return f"{len(runs)} agent run(s)"


def contended_message(runs: list[str], paths: list[str], command: str) -> str:
    """The discarded-twice verdict, naming the runs, the files and the command."""
    return CONTENDED_MESSAGE.format(
        run=_subject(runs),
        runs=_named(runs) or "a run this guard could not name",
        files=_named(paths) or "nothing this guard could see",
        command=command,
    )
