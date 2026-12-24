"""Land a finished run's work, as far as its workspace allows.

Commit, push, open a PR, queue it to merge — each its own switch, run in that
order and stopped at the first one that is off (see
``git_automation_config.enabled_steps`` for why the order is a chain rather
than four independent choices).

The point is unattended operation: a queue that runs overnight should not stop
at "the work is done, now come and press some buttons". So every step reports
what it did rather than raising, and a step that cannot proceed ends the
pipeline with a reason attached to the run instead of taking the run down with
it. The work is already committed by then; the failure is about publishing it.

Existing single-ticket operations (``commit_and_push_ticket_branch``,
``create_ticket_pull_request``) stay where they are — they run in the workspace
checkout on a human's request, which is a different thing from a run publishing
its own worktree.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from loregarden.models.domain import (
    AgentRun,
    BaxterChatSession,
    Ticket,
    Workspace,
    Worktree,
)
from loregarden.services.branch_names import (
    chat_session_branch,
    validate_branch_name,
)
from loregarden.services.chat_turn_tickets import declared_ticket_ids, trailer_lines
from loregarden.services.git.git_automation_config import enabled_steps
from loregarden.services.git.git_subprocess import run_gh, run_git
from loregarden.services.git.remote_copy import RemoteCopy, remote_copy_of
from loregarden.services.orchestration_profile import GitAutomationConfig
from loregarden.services.own_tree_files import excluding_own_files
from loregarden.services.push_checkout import PushCheckoutError, push_checkout
from loregarden.services.workspace_paths import resolve_run_root, resolve_workspace_root
from sqlmodel import Session

logger = logging.getLogger(__name__)


@dataclass
class StepResult:
    step: str
    ok: bool
    detail: str = ""


@dataclass
class AutomationResult:
    """What the pipeline managed to do, in order."""

    steps: list[StepResult] = field(default_factory=list)
    pr_url: str = ""

    @property
    def ok(self) -> bool:
        return all(step.ok for step in self.steps)

    @property
    def failure(self) -> StepResult | None:
        return next((step for step in self.steps if not step.ok), None)

    def as_dict(self) -> dict:
        return {
            "ok": self.ok,
            "pr_url": self.pr_url,
            "steps": [{"step": s.step, "ok": s.ok, "detail": s.detail} for s in self.steps],
        }


@dataclass(frozen=True)
class PublishSubject:
    """What a run's work is published *as*.

    The pipeline used to read these four strings off a ``Ticket``, which made
    "has a ticket" a precondition for publishing at all — so a Home chat thread,
    which does real work and has no ticket, had no way to commit and left its
    edits loose in the operator's checkout. Naming the fields the steps actually
    need is what lets both owners through the same chain.
    """

    branch: str
    commit_message: str
    pr_title: str
    pr_body: str
    #: A commit to publish *as* ``branch`` instead of the branch's own tip: a
    #: tree publishes one signed commit cut from the base (`squash_onto`, 958).
    #: Each cut is a new commit rather than a descendant of the last, so it is
    #: pushed over the remote branch with a lease on what the remote held.
    head: str = ""
    #: Rewrite the generated part of an already-open PR's description with
    #: ``pr_body`` (`refresh_generated_body`). A tree's PR outlives the landing
    #: that opened it, and a description written once said nothing of the user-
    #: facing changes later landings brought, so the PR UX check failed on them.
    refresh_body: bool = False
    #: What the remote held on ``branch`` before ``head`` was cut: the value the
    #: push stands behind, so a second landing that moved the ref in between has
    #: this push refused by git rather than clobbered over
    #: (`publish_tree.read_publish_lease`, lg-milestone-that-3350). ``""`` leases
    #: on the ref being absent. None means nobody decided, and the push reads the
    #: remote itself, as it did before any caller passed one.
    lease: str | None = None


#: Bracket the part of a PR description loregarden writes; what a person adds
#: outside them survives a refresh. HTML comments, so they render as nothing and
#: the PR UX check strips them before it reads the section.
GENERATED_START = "<!-- loregarden:generated:start -->"
GENERATED_END = "<!-- loregarden:generated:end -->"


def generated_body(text: str) -> str:
    return f"{GENERATED_START}\n{text.strip()}\n{GENERATED_END}"


def generated_text(body: str) -> str | None:
    """The text between the markers in ``body``; None when it has none."""
    start = body.find(GENERATED_START)
    end = body.find(GENERATED_END, start + len(GENERATED_START)) if start >= 0 else -1
    if start < 0 or end < 0:
        return None
    return body[start + len(GENERATED_START) : end]


#: The longest pull request description GitHub accepts; past it `createPullRequest`
#: refuses with "Body is too long (maximum is 65536 characters)". A milestone tree's
#: publish hit it — the ticket description plus the user-facing-surface table, the fix
#: coverage and the asserted-not-proven section of a root with 109 children ran past it —
#: and the refusal failed the publish at `open_pr` with the branch already pushed.
#: https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request
PR_BODY_LIMIT = 65536


#: A tree's generated text holds one ``#### <ticket>: <title>`` block per ticket, and
#: a required landing check reads each block whole: `.github/scripts/pr_fix_coverage_check.py`
#: enumerates the blocks in the body and fails the one whose Prevention or Learning is
#: missing. A cut that lands inside a block removes those fields and the check then fails
#: the landing on text the trim took away, which no rewrite of the ticket can clear
#: (lg-carry-product-817's tree hit this). So blocks are dropped whole, from the end,
#: heading included, and the notice names the ones that went.
_BLOCK_HEADING = re.compile(r"^#### (.+)$", re.MULTILINE)


def _trim_notice(dropped: int, names: tuple[str, ...] = ()) -> str:
    whose = f", dropping the block for {', '.join(names)}" if names else ""
    return (
        f"\n\n_Trimmed to fit GitHub's {PR_BODY_LIMIT}-character body limit: "
        f"{dropped} characters cut{whose}. The whole text is on the ticket._"
    )


def _blocks(inner: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    """``inner`` split into the text before its first block and the blocks themselves.

    Each block is ``(name, text)``, where the name is what the heading says before
    its first colon — the ticket the fix-coverage check reports against.
    """
    starts = [match.start() for match in _BLOCK_HEADING.finditer(inner)]
    if not starts:
        return inner, ()
    bounds = [*starts, len(inner)]
    blocks = []
    for index, start in enumerate(starts):
        text = inner[start : bounds[index + 1]]
        heading = _BLOCK_HEADING.match(text)
        name = heading.group(1).split(":")[0].strip() if heading else ""
        blocks.append((name, text))
    return inner[: starts[0]], tuple(blocks)


def _fit_by_blocks(body: str, inner: str) -> str | None:
    """``body`` fitted by dropping whole blocks off the end of its generated part.

    None when the generated part has no blocks, or when dropping every one of them
    still does not fit — then the caller falls back to cutting characters, which is
    the best available answer for text that is one long run rather than blocks.
    """
    prefix, blocks = _blocks(inner)
    if not blocks:
        return None
    for keep in range(len(blocks) - 1, -1, -1):
        names = tuple(name for name, _ in blocks[keep:])
        text = prefix + "".join(text for _, text in blocks[:keep])
        candidate = splice_generated(
            body, text.rstrip() + _trim_notice(len(inner) - len(text), names)
        )
        if candidate is None:
            return None
        if len(candidate) <= PR_BODY_LIMIT:
            return candidate
    return None


def fit_pr_body(body: str) -> str:
    """``body`` cut down to what GitHub accepts, saying where it was cut.

    The generated part is what gets trimmed, not the body as a whole: the markers
    have to survive so a later refresh still splices into them rather than
    overwriting what a person wrote outside them. When even an empty generated
    part would not fit — more than the whole limit sits outside the markers — the
    body is trimmed flat and loses them, which leaves a later refresh treating it
    as a description a person wrote, unchanged.
    """
    if len(body) <= PR_BODY_LIMIT:
        return body
    inner = generated_text(body)
    if inner is not None:
        within = _fit_inside_markers(body, inner)
        if within is not None:
            return within
    return _trim_to_fit(body, lambda text: text)


def _fit_inside_markers(body: str, inner: str) -> str | None:
    """``body`` with its generated part trimmed to fit, or None when that is not enough."""
    if splice_generated(body, inner) is None:
        return None
    by_blocks = _fit_by_blocks(body, inner)
    if by_blocks is not None:
        return by_blocks
    fitted = _trim_to_fit(inner, lambda text: splice_generated(body, text) or text)
    return fitted if len(fitted) <= PR_BODY_LIMIT else None


def _trim_to_fit(text: str, wrap: Callable[[str], str]) -> str:
    """``wrap`` of ``text`` shortened until it fits, or of nothing when it cannot."""
    keep = len(text)
    while True:
        candidate = wrap(text[:keep].rstrip() + _trim_notice(len(text) - keep))
        over = len(candidate) - PR_BODY_LIMIT
        if over <= 0 or keep == 0:
            return candidate
        keep = max(0, keep - over)


def splice_generated(existing: str, text: str) -> str | None:
    """``existing`` with its generated part replaced by ``text``; None when it has none.

    None, not the new text alone: a description with no markers predates them or
    was rewritten by a person, and replacing it whole would delete their words.
    """
    start = existing.find(GENERATED_START)
    end = existing.find(GENERATED_END, start + len(GENERATED_START)) if start >= 0 else -1
    if start < 0 or end < 0:
        return None
    return existing[:start] + generated_body(text) + existing[end + len(GENERATED_END) :]


def subject_for_chat_session(
    session: Session, run: AgentRun, chat_session: BaxterChatSession
) -> PublishSubject:
    """How a Home chat thread's work is published.

    The commit message names the conversation rather than the turn: a thread
    commits once per acting turn onto one branch, and a message that repeated
    the turn's text would make `git log` a transcript.

    Plus a `Ticket:` line for each ticket the turn DECLARED its work belongs to
    (`services.chat_turn_tickets`), which is what lets `delivered_by_trailer`
    settle a fix a chat turn landed. A turn that declared none publishes exactly
    the message above, unchanged: the rail never reads a ticket out of the diff,
    the branch name or the thread title.
    """
    title = chat_session.title.strip() or "Home chat"
    trailer = trailer_lines(declared_ticket_ids(session, run.id))
    # Both, not one: the branch commit's trailer is what `git log` on the base
    # reads when the branch is merged, and the PR body's is what survives a
    # squash, which discards the branch commits' messages (lg-carry-product-3303).
    message_trailer = ["\n".join(trailer)] if trailer else []
    body_trailer = ["", *trailer] if trailer else []
    return PublishSubject(
        branch=_branch_for_chat_run(session, run, chat_session),
        commit_message="\n\n".join([f"chat: {title}", *message_trailer]),
        pr_title=f"chat: {title}",
        pr_body="\n".join(
            [
                f"Work from the Home chat thread **{title}**.",
                "",
                f"- Chat session: `{chat_session.id}`",
                f"- Run: `{run.run_code}`",
                *body_trailer,
                "",
                "_Opened automatically by the Loregarden chat rail._",
            ]
        ),
    )


def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return run_git(args, cwd=cwd, capture_output=True, text=True)


#: What a hook prints while it waits in the capacity queue (capacity-run.sh):
#: true while printed, noise once the command has ended. A pre-push that waited
#: 33 minutes left a publish failure of nothing but these, every two minutes.
#: The line saying how the wait ended ("holding …", "exited …", "could not
#: reserve …") is kept.
_QUEUE_PROGRESS = re.compile(
    r"^capacity:\s+(waiting for host capacity|ahead:|… and \d+ more holding)"
)

#: How much of a refused command's stderr the failure keeps. A pre-push run's
#: whole output once made one chat message 1,979 lines long; the reason a push
#: or commit stopped is at its end.
_STDERR_TAIL_LINES = 25

#: How much of a refused command's stdout the failure keeps: enough of the end
#: to name what failed and why.
_STDOUT_TAIL_LINES = 15


def _tail(text: str, keep: int) -> list[str]:
    """The last ``keep`` lines of ``text`` that are not queue progress."""
    lines = [line for line in text.strip().splitlines() if not _QUEUE_PROGRESS.match(line)]
    if len(lines) <= keep:
        return lines
    return [f"… {len(lines) - keep} earlier lines omitted", *lines[-keep:]]


def _fail_text(result: subprocess.CompletedProcess, fallback: str) -> str:
    text = (result.stderr or result.stdout or "").strip()
    return "\n".join(_tail(text, _STDERR_TAIL_LINES)) or fallback


def _refusal(result: subprocess.CompletedProcess[str], fallback: str, label: str) -> str:
    """stderr, then the end of stdout, for a git command that failed.

    stderr alone can hide the reason. A push's pre-push report is on stdout.
    A commit's hooks write to stderr, but git's own reason goes to stdout: a
    refused publish once said only "summary: (done in 0.13 seconds)", lefthook's
    line, while stdout said "nothing added to commit but untracked files present".
    """
    refusal = _fail_text(result, fallback)
    tail = _tail(result.stdout or "", _STDOUT_TAIL_LINES)
    if not tail or not result.stderr:
        return refusal
    return refusal + f"\n{label} output ends:\n" + "\n".join(tail)


def _commit(repo_root: Path, subject: PublishSubject) -> StepResult:
    add = _git(["add", "-A", *excluding_own_files(repo_root)], repo_root)
    if add.returncode != 0:
        return StepResult("commit", False, _fail_text(add, "git add failed"))

    # Asked of the index, not of git commit's wording. A stage that only read
    # the codebase, or whose work a previous stage already committed, has
    # nothing of its own, and stopping here would block a PR that should open.
    # The wording was the test before: a tree whose only change was one of
    # loregarden's own files (`add` leaves those out) made git say "nothing
    # *added* to commit", which did not match, and a Drive thread's three
    # commits sat unpushed behind a "failure" quoting lefthook's summary line.
    staged = _git(["diff", "--cached", "--quiet"], repo_root)
    if staged.returncode == 0:
        return StepResult("commit", True, "nothing to commit")
    if staged.returncode != 1:
        return StepResult("commit", False, _fail_text(staged, "git diff --cached failed"))

    message = subject.commit_message
    commit = _git(["commit", "-m", message], repo_root)
    if commit.returncode != 0:
        if "nothing to commit" in f"{commit.stdout}\n{commit.stderr}".lower():
            # A pre-commit hook that restaged its fixes can leave the index
            # matching HEAD; that is still nothing of this stage's own.
            return StepResult("commit", True, "nothing to commit")
        return StepResult("commit", False, _refusal(commit, "git commit failed", "git commit"))
    return StepResult("commit", True, message)


def _remote_holds(repo_root: Path, branch: str, carried: str) -> str:
    """The sha the *remote* holds for ``branch`` when it is exactly ``carried``, else "".

    Asked of `git ls-remote`, never of `origin/<branch>`: a remote-tracking ref
    is whatever the last fetch left behind, so a stale one would let a genuine
    refusal read as a win (lg-carry-product-3362 C3). An ls-remote that itself
    fails answers "" — unknown is not already-there.
    """
    if not carried:
        return ""
    listed = _git(["ls-remote", "origin", f"refs/heads/{branch}"], repo_root)
    if listed.returncode != 0:
        return ""
    fields = listed.stdout.split()
    held = fields[0] if fields else ""
    return held if held == carried else ""


def _push_outcome(
    push: subprocess.CompletedProcess[str], repo_root: Path, branch: str, carried: str
) -> StepResult:
    """Read a refused push against what the remote actually holds.

    Two pushes of one ref race: `push_once.py` dedupes the suite, but once the
    winner has moved the ref, git still sends its update with the old-value it
    planned against and the server refuses it. The desired state is reached, so
    a refusal whose ref now holds exactly the sha we pushed is success — said in
    those words, because "pushed <branch>" alone reads as "this push moved it".
    A refusal where the remote holds something else, or nothing, keeps git's own
    text and the pre-push tail (C2).
    """
    if push.returncode == 0:
        return StepResult("push", True, f"pushed {branch}")
    held = _remote_holds(repo_root, branch, carried)
    if held:
        return StepResult(
            "push",
            True,
            f"git refused the ref update, and origin/{branch} already holds {held[:12]}, "
            "exactly the commit this push carried: another push of the same tip won the race",
        )
    return StepResult("push", False, _push_failure(push))


def _push(
    repo_root: Path, branch: str, head: str = "", *, base: str = "main", lease: str | None = None
) -> StepResult:
    if head:
        return push_commit_as(repo_root, branch, head, base=base, lease=lease)
    carried = _git(["rev-parse", branch], repo_root)
    tip = carried.stdout.strip() if carried.returncode == 0 else ""
    push = _git(["push", "-u", "origin", branch], repo_root)
    outcome = _push_outcome(push, repo_root, branch, tip)
    if outcome.ok or not tip:
        return outcome
    copy = remote_copy_of(repo_root, branch, tip, base)
    if copy is None:
        return outcome
    return _replace_copy(repo_root, branch, tip, copy)


def _replace_copy(repo_root: Path, branch: str, tip: str, copy: RemoteCopy) -> StepResult:
    """Push ``tip`` over a remote tip that only copies its work, leased on that tip.

    The lease names the exact commit judged a copy, so a push anyone makes in
    between is refused, never overwritten.
    """
    push = _git(  # py-org: allow-ref-write - a chat thread's own PR branch, leased on the exact remote commit just judged a copy of its work
        ["push", "-u", f"--force-with-lease=refs/heads/{branch}:{copy.sha}", "origin", branch],
        repo_root,
    )
    if push.returncode != 0:
        return StepResult("push", False, _push_failure(push))
    return StepResult(
        "push",
        True,
        f"pushed {tip[:12]} over origin/{branch} at {copy.sha[:12]}, which held only a "
        f"rewritten copy of this work: {copy.why}",
    )


#: Names the commit a staging push carries, for the pre-push hook's `skip`
#: condition (`.lefthook/scripts/staged-push.sh`). That hook re-checks the
#: commit is one cut on the remote base's tip before skipping anything.
PUSH_STAGED_ENV = "LOREGARDEN_PUSH_STAGED"
PUSH_STAGED_BASE_ENV = "LOREGARDEN_PUSH_STAGED_BASE"
#: Loregarden's own copy of that check: the one `capacity-run.sh` runs for every
#: workspace's pre-push command, so it answers for any repository it is given.
STAGED_PUSH_CHECK = Path(__file__).resolve().parents[4] / ".lefthook" / "scripts" / "staged-push.sh"


def _skip_refusal(checkout: Path, env: dict[str, str]) -> str:
    """Why the pre-push hook ran its suites for a staging push, or "" if it skipped them.

    lefthook discards a `skip` condition's output, so a refused skip left only
    what the suite then printed: lg-carry-product-817's publish on 2026-12-17
    failed saying "client/node_modules missing or incomplete", a symptom of a
    suite that should never have run, and nothing said why it had. Asked again
    of the same check, in the same checkout and environment, after the push.
    """
    if not STAGED_PUSH_CHECK.is_file():
        return (
            f"{STAGED_PUSH_CHECK} is missing, so whether the pre-push suites skipped "
            "this staging push is unknown"
        )
    check = subprocess.run(
        ["bash", str(STAGED_PUSH_CHECK), "the pre-push suites", str(checkout)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if check.returncode == 0:
        return ""
    said = (check.stderr or check.stdout).strip()
    return said or f"{STAGED_PUSH_CHECK.name} refused the skip (exit {check.returncode})"


def push_commit_as(
    repo_root: Path, branch: str, head: str, *, base: str = "main", lease: str | None = None
) -> StepResult:
    """Push ``head`` as ``branch``, replacing what the remote held and nothing newer.

    The lease is the value just read from the remote, not a remote-tracking ref
    that may be stale: a push someone made to the PR branch since is refused,
    never overwritten. An absent branch leases on absence. A caller that has
    already decided what it may overwrite passes that commit as ``lease``.

    ``head`` is a commit cut on ``base``'s remote tip — a tree's publish
    (`squash_onto`) or the merge queue's staging cut — so the push names it to
    the pre-push hook, which skips the test suites for exactly that shape: they
    would run on the checkout the push fired from, not on ``head``, and
    ``head`` cannot land before its own required checks pass on it.
    """
    ref = f"refs/heads/{branch}"
    if lease is None:
        listed = _git(["ls-remote", "origin", ref], repo_root)
        if listed.returncode != 0:
            return StepResult("push", False, _fail_text(listed, "git ls-remote failed"))
        held = listed.stdout.split()[0] if listed.stdout.split() else ""
    else:
        held = lease
    try:
        # From a checkout on ``head``, not ``repo_root``: the pre-push hook reads
        # the checkout's lefthook.yml, and the primary checkout may be behind or
        # dirty (services/push_checkout.py).
        env = {**os.environ, PUSH_STAGED_ENV: head, PUSH_STAGED_BASE_ENV: base}
        with push_checkout(repo_root, head) as checkout:
            push = run_git(  # py-org: allow-ref-write - a PR branch on the remote, leased on the head just read; integration_branch_moves governs integration branches, not PR heads
                ["push", f"--force-with-lease={ref}:{held}", "origin", f"{head}:{ref}"],
                cwd=checkout,
                capture_output=True,
                text=True,
                env=env,
            )
            refused_skip = _skip_refusal(checkout, env) if push.returncode != 0 else ""
    except PushCheckoutError as exc:
        return StepResult("push", False, f"could not check out {head[:12]} to push from: {exc}")
    if push.returncode != 0:
        settled = _remote_holds(repo_root, branch, head)
        if settled:
            return StepResult(
                "push",
                True,
                f"git refused the ref update, and origin/{branch} already holds "
                f"{settled[:12]}, exactly the commit this push carried: another push of the "
                "same tip won the race",
            )
        failure = _push_failure(push)
        if refused_skip:
            failure = f"the pre-push suites ran, not skipped: {refused_skip}\n{failure}"
        return StepResult("push", False, failure)
    return StepResult("push", True, f"pushed {head[:12]} as {branch}")


def _push_failure(push: subprocess.CompletedProcess[str]) -> str:
    """Git's own refusal, then the end of what a pre-push hook printed.

    Git writes "failed to push some refs" to stderr, while lefthook reports the
    failing command on stdout; the stderr alone left blobert#117 saying only
    that six pushes failed, never that its pre-push suite had refused them.
    """
    return _refusal(push, "git push failed", "pre-push")


def _gh(args: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    return run_gh(args, cwd=cwd)


def _existing_pr_url(repo_root: Path, branch: str) -> str:
    """The branch's *open* PR, or "".

    `gh pr view <branch>` answers with the branch's latest PR whatever its
    state. A tree's branch outlives each PR it publishes, so that answer was a
    merged one: lg-initiatives-cross-724's publish read #411 (merged 2026-09-25)
    as "already open", skipped opening a PR for 16 newer commits, and recorded
    the tip as published.
    """
    listed = _gh(
        [
            "pr",
            "list",
            "--head",
            branch,
            "--state",
            "open",
            "--json",
            "url",
            "--jq",
            '.[0].url // ""',
        ],
        repo_root,
    )
    if listed.returncode != 0:
        return ""
    url = listed.stdout.strip()
    return url if url.startswith("http") else ""


def _open_pr(repo_root: Path, subject: PublishSubject, base: str) -> tuple[StepResult, str]:
    # A rerun of a stage on the same branch must not fail the pipeline just
    # because the PR it would open is already open.
    existing = _existing_pr_url(repo_root, subject.branch)
    if existing:
        if subject.refresh_body:
            return _refresh_body(repo_root, existing, subject.pr_body), existing
        return StepResult("open_pr", True, f"already open: {existing}"), existing

    result = _gh(
        [
            "pr",
            "create",
            "--title",
            subject.pr_title,
            "--body",
            fit_pr_body(subject.pr_body),
            "--head",
            subject.branch,
            "--base",
            base,
        ],
        repo_root,
    )
    if result.returncode != 0:
        return StepResult("open_pr", False, _fail_text(result, "gh pr create failed")), ""

    url = result.stdout.strip().splitlines()[-1].strip() if result.stdout.strip() else ""
    if not url.startswith("http"):
        return StepResult("open_pr", False, f"unexpected gh output: {result.stdout!r}"), ""
    return StepResult("open_pr", True, url), url


def refresh_open_pr_body(repo_root: Path, subject: PublishSubject) -> tuple[StepResult, str]:
    """Rewrite the generated part of ``subject.branch``'s open PR; its URL, or "" when none is open.

    For a branch already pushed at this tip: nothing to push or open, but the
    sections its description is assembled from may have been recorded since.
    """
    existing = _existing_pr_url(repo_root, subject.branch)
    if not existing:
        return StepResult("open_pr", True, f"no open pull request for {subject.branch}"), ""
    return _refresh_body(repo_root, existing, subject.pr_body), existing


def _refresh_body(repo_root: Path, pr_url: str, body: str) -> StepResult:
    """Rewrite the generated part of the open PR's description with ``body``'s."""
    viewed = _gh(["pr", "view", pr_url, "--json", "body", "--jq", ".body"], repo_root)
    if viewed.returncode != 0:
        return StepResult("open_pr", False, _fail_text(viewed, "gh pr view failed"))
    current = viewed.stdout.rstrip("\n")
    inner = generated_text(body)
    spliced = splice_generated(current, body if inner is None else inner)
    if spliced is None:
        logger.warning(
            "%s's description has no loregarden markers; left as a person may have written it",
            pr_url,
        )
        return StepResult(
            "open_pr", True, f"already open: {pr_url} (description predates markers; unchanged)"
        )
    spliced = fit_pr_body(spliced)
    if spliced == current:
        return StepResult("open_pr", True, f"already open: {pr_url}")
    edited = _gh(["pr", "edit", pr_url, "--body", spliced], repo_root)
    if edited.returncode != 0:
        return StepResult("open_pr", False, _fail_text(edited, "gh pr edit failed"))
    return StepResult("open_pr", True, f"already open: {pr_url} (description refreshed)")


#: How a publish hands its pull request to the merge queue: called with the PR's
#: URL once it is open, answering whether the queue took it. The caller binds the
#: ticket and the work; this module has no session and no ticket.
Enqueue = Callable[[str], StepResult]


def _auto_merge(pr_url: str, enqueue: Enqueue | None) -> StepResult:
    """Hand the PR to the merge queue (lg-milestone-that-967); never `gh pr merge --auto`.

    `--auto` merged on the PR's own checks with nothing asserting that the tree
    GitHub merges is the tree they ran on, and nothing restaging a PR that went
    stale behind the base. The queue does both. A caller with nothing to queue
    — a chat turn, which has no ticket — fails closed with a reason rather than
    falling back to the unchecked merge.
    """
    if not pr_url:
        return StepResult("auto_merge", False, "no pull request to merge")
    if enqueue is None:
        return StepResult(
            "auto_merge",
            False,
            "auto-merge lands through the merge queue, which takes ticket work only; "
            "this PR has no ticket to queue it under, so it merges by hand",
        )
    return enqueue(pr_url)


def publish_run(
    session: Session,
    run: AgentRun,
    workspace: Workspace,
    subject: PublishSubject,
    config: GitAutomationConfig,
    enqueue: Enqueue | None = None,
) -> AutomationResult:
    """Run the configured publish steps for a finished run's checkout.

    Owner-agnostic: everything owner-specific is already decided in ``subject``.
    ``chat_publish.publish_chat_turn`` is its caller. A ticket's work reaches
    the base through ``landing`` and ``publish_tree`` instead, once its
    workflow finishes, not per run.
    """
    result = AutomationResult()
    if not config.commit:
        return result

    workspace_root = resolve_workspace_root(workspace)
    repo_root = resolve_run_root(session, run, workspace_root)
    if not (repo_root / ".git").exists():
        result.steps.append(StepResult("resolve", False, f"not a git repository: {repo_root}"))
        return result

    try:
        validate_branch_name(subject.branch)
    except ValueError as exc:
        result.steps.append(StepResult("resolve", False, str(exc)))
        return result

    return _run_chain(
        result,
        repo_root,
        subject,
        config,
        enqueue,
        commit=lambda: _commit(repo_root, subject),
        push=lambda: _push(repo_root, subject.branch, base=config.base_branch),
    )


def publish_branch(
    repo_root: Path,
    subject: PublishSubject,
    config: GitAutomationConfig,
    enqueue: Enqueue | None = None,
) -> AutomationResult:
    """The publish chain for a branch that is never checked out.

    An integration branch (768) exists only as a ref: every commit on it was
    made without a working tree, so the ``commit`` step has nothing to act on
    and is skipped — not turned off. ``commit`` still gates the chain, because
    a workspace that switched it off asked for no automation at all, and
    `enabled_steps` stops there.
    """
    result = AutomationResult()
    try:
        validate_branch_name(subject.branch)
    except ValueError as exc:
        result.steps.append(StepResult("resolve", False, str(exc)))
        return result

    return _run_chain(
        result,
        repo_root,
        subject,
        config,
        enqueue,
        commit=None,
        push=lambda: _push(
            repo_root, subject.branch, subject.head, base=config.base_branch, lease=subject.lease
        ),
    )


def _run_chain(
    result: AutomationResult,
    repo_root: Path,
    subject: PublishSubject,
    config: GitAutomationConfig,
    enqueue: Enqueue | None,
    *,
    commit: Callable[[], StepResult] | None,
    push: Callable[[], StepResult],
) -> AutomationResult:
    """Run the enabled steps in order onto ``result``, stopping at the first failure.

    `enabled_steps` owns the chain. Re-deriving it per caller with a ladder of
    `if not config.x: return` is how the two drift apart; the callers differ
    only in how they commit (``None``: nothing to commit, the step is skipped,
    not turned off) and push.
    """
    for step in enabled_steps(config):
        if step == "commit":
            if commit is not None:
                result.steps.append(commit())
        elif step == "push":
            result.steps.append(push())
        elif step == "open_pr":
            pr_step, pr_url = _open_pr(repo_root, subject, config.base_branch)
            result.steps.append(pr_step)
            result.pr_url = pr_url
        elif step == "auto_merge":
            result.steps.append(_auto_merge(result.pr_url, enqueue))

        # A step that failed makes every later one meaningless — an unpushed
        # branch has no PR to open, and an unopened PR has nothing to merge.
        if not result.ok:
            return result
    return result


def _branch_for_chat_run(session: Session, run: AgentRun, chat_session: BaxterChatSession) -> str:
    """Same, for a chat thread: what the tree has checked out beats either name.

    A thread renamed after its first acting turn derives a different branch than
    the one its worktree is checked out on, and pushing the derived name from
    that tree pushes commits that are not there.

    The recorded branch goes stale the same way. A turn that cut a fix branch in
    its own tree leaves `worktrees.branch` naming the thread branch, whose local
    ref still sits where the last landing left it — so `push` pushed commits
    already on main and `open_pr` reopened a pull request for them (#1353,
    #1357), while the turn's actual work went unpublished. The checkout's own
    HEAD is the only reading that is never behind the work.
    """
    worktree = session.get(Worktree, run.worktree_id) if run.worktree_id else None
    if worktree and worktree.worktree_path:
        checked_out = _current_branch(Path(worktree.worktree_path))
        if checked_out:
            return checked_out
    if worktree and worktree.branch:
        return worktree.branch
    initiative = (
        session.get(Ticket, chat_session.initiative_id) if chat_session.initiative_id else None
    )
    return chat_session_branch(chat_session, initiative)


def _current_branch(repo_root: Path) -> str:
    """The branch `repo_root` has checked out; "" on a detached HEAD or no repo.

    Empty rather than raising: the callers below have two further names to fall
    back to, and a tree git will not answer about is not a reason to publish
    nothing.
    """
    read = run_git(
        ["symbolic-ref", "--quiet", "--short", "HEAD"],
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
    )
    if read.returncode != 0:
        logger.warning(
            "Could not read the checked-out branch in %s: %s",
            repo_root,
            (read.stderr or "").strip() or "detached HEAD",
        )
        return ""
    return read.stdout.strip()
