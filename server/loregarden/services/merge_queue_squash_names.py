"""Every ticket a merge-queue entry names, in the one shape the done ledger reads.

`delivered_by_trailer` settles a done ticket when a commit on the base carries
``Ticket: <external id>`` on a line of its own. Nothing the queue landed ever
did: `MergeQueueLoop._staged_message` composed a subject prefix
(``lg-x-1: title``) for a tree entry and copied the author's title and body for
a pull request admitted by number, and GitHub names a one-commit squash after
that commit. 221 of main's last 300 commits name a ticket somewhere, or name
none, and all 221 are invisible to that reader.

A name a person can see is not a name a reader can read, so this module's job
is to **translate**: collect the names an entry carries, whatever shape they
arrive in, and emit them as the bare lines `TICKET_TRAILER` matches.

Two shapes count as a commit naming a ticket, and only two:

- a bare ``Ticket: <id>`` line, read with `delivered_by_trailer`'s own regex
  rather than a second spelling of it;
- an ``<id>: `` prefix opening its subject, which is how every orchestrator
  stage commit and every tree publish names its ticket.

An id anywhere else is prose. Counting any mention took one live branch from 35
distinct ids to 41, and the six extra were context ("lg-…-2917 falsified
that"); a prose mention emitted as a trailer would settle a done ticket against
a commit that did not deliver it.

The collector is a pure leaf — no session, no database — so it can be tested
alone, and it resolves nothing against the ticket table. The wrong-settlement
risk that leaves is bounded where it already was: `delivered_by_trailer`
settles only a DONE ticket with both `landed_sha` and `on_base_sha` empty.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

# The reader's own regex, imported rather than re-spelled. Two divergent
# readings of one trailer is the defect this fix exists to close, so a copy
# here would be the same mistake one layer down.
from loregarden.services.delivered_by_trailer import TICKET_TRAILER
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.worktree_snapshot import git_reading

logger = logging.getLogger(__name__)

#: One external id: lowercase words joined by hyphens, ending in a number. The
#: same shape `merge_queue_landed_tickets` reads out of a pull request body.
_ID = r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*-\d+"

#: ``<id>: `` opening a commit's subject — the orchestrator's stage commits and
#: every tree publish. Matched against the subject line alone, never the body:
#: a body line that happens to open with an id is prose with a colon in it.
_SUBJECT_PREFIX = re.compile(rf"^({_ID}):\s")

#: \x01 between commits. A commit message holds newlines and blank lines, so no
#: line-oriented separator is safe.
_RECORD = "\x01"
_FORMAT = f"%B{_RECORD}"


def names_in(messages: Iterable[str]) -> list[str]:
    """The ids `messages` name, under the two shapes, de-duplicated in first-seen order."""
    found: list[str] = []
    for message in messages:
        subject = message.lstrip("\n").partition("\n")[0]
        prefix = _SUBJECT_PREFIX.match(subject)
        for name in ([prefix.group(1)] if prefix else []) + TICKET_TRAILER.findall(message):
            if name not in found:
                found.append(name)
    return found


def squashed_commits(
    repo_root: Path,
    *,
    head_sha: str,
    base_branch: str,
    note: Callable[[str], None] | None = None,
) -> list[str] | None:
    """The messages of the commits a squash of `head_sha` onto `base_branch` collapses.

    ``git log --no-merges <head> --not <base refs>``, never a two-dot range: a
    base that moved under the entry would widen a two-dot range arbitrarily.
    Both the local and the remote base ref are excluded, whichever of them the
    repository holds — this runs before `cut`'s `fetch_base`, so the base is
    the one the checkout already has, and a clone that has fetched without
    merging holds work on `origin/<base>` that its own branch lacks.

    None is "git could not answer", handed git's own words through `note`. Never
    an empty list for a failure: an empty range and an unreadable one are
    different answers, and the caller reports one and stages with what it had.
    """
    if not head_sha:
        return []
    excluded = [ref for ref in (base_branch, f"origin/{base_branch}") if _is_ref(repo_root, ref)]
    if not excluded:
        if note is not None:
            note(f"neither {base_branch} nor origin/{base_branch} is a ref in {repo_root}")
        return None
    read = git_reading(
        ["log", "--no-merges", f"--format={_FORMAT}", head_sha, "--not", *excluded],
        repo_root=repo_root,
        # The whole argument, not an abbreviation of it: this text is what
        # reaches the cycle report, and a truncated ref reads as a different ref.
        describing=f"log {head_sha} --not {' '.join(excluded)}",
        note=note,
    )
    if read is None:
        return None
    return [record for record in read.stdout.split(_RECORD) if record.strip()]


def _is_ref(repo_root: Path, ref: str) -> bool:
    """Whether `ref` names a commit here.

    Not through `git_reading`: a ref the repository does not hold is an *answer*
    to this question, and routing it there would log a warning every cycle for
    every clone with no `origin`. A repository git cannot be run against at all
    answers False, and the caller then reports a range it could not read rather
    than a range it read as empty.
    """
    try:
        found = run_git(
            ["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        logger.warning("could not read %s in %s: %s", ref, repo_root, exc)
        return False
    return found.returncode == 0


def with_trailers(message: str, names: Sequence[str]) -> str:
    """`message` with one bare ``Ticket:`` line per name the message does not already carry.

    An entry that names nothing gets its message back byte for byte: no line, no
    added blank line, no trailing whitespace. A name the message already states
    as a readable bare trailer — 79 of main's last 300 commits carry one,
    copied out of the pull request body — is emitted once, not twice.
    """
    already = set(TICKET_TRAILER.findall(message))
    missing = [name for name in names if name not in already]
    if not missing:
        return message
    return message + "\n\n" + "\n".join(f"Ticket: {name}" for name in missing)
