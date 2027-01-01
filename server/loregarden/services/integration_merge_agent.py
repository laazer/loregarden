"""Let an agent merge the base into an integration branch that conflicts with it.

When `main` moves with a change that conflicts with a tree's integration
branch, every stage run in the tree refuses to start (the refresh in
`target_branch`). Before this, the only way forward was a person: the inbox
card in `integration_conflict_card` asked someone to do the merge by hand,
and until they did, an autopilot dispatching the tree's tickets watched each
one block within two seconds and paused itself (init-pre-tinkercg-3, after
#578/#583/#592 touched three files the tree had also changed).

A landing conflict already gets a resolution turn (`landing`), under the same
two switches this honours: `auto_resolve_conflicts`, and
`max_conflict_resolve_attempts` per integration tip. This is that turn for the
integration branch itself. It runs the `repair` agent in a throwaway worktree
detached at the branch's tip, mid-merge. The agent stages its resolution; this
module writes the merge commit with `commit-tree`, signed as `git_merge_noco`
signs, and moves the branch only when the commit holds both tips, no conflict
marker, and passes the workspace gates on what the resolution itself wrote. The move
is a compare-and-swap, so a sibling that landed meanwhile is never lost; the
next dispatch merges again.

The commit is not made with `git commit` because pre-commit grades the staged
files, and a merge stages every file the base changed: a finding the base
already carries refused the merge as if this turn wrote it
(lg-milestone-that-491: three conflicts resolved, 214 tests green, refused for
`enums.py` being over the size cap on `main`). The gates run here instead.

They grade the resolution, not the branch. Graded only from the base tip, the
branch's own commits were graded again under rules adopted after they landed:
lor-shared-groundwork-52's turns resolved both conflicts and were refused twice
for an `isinstance` and a silent except its children had landed weeks before,
so every child in the tree stayed blocked on debt the merge did not write and
could not clear. A line the resolution wrote is new against *both* tips, so it
appears in a grading from the base tip and in one from the branch tip; only
findings in both refuse the turn. The branch's own debt is graded where it
belongs, once, on the tree's pull request to the base.

The turn is recorded as an `AgentRun` on the tree's root, so the operator can
read what it did, and its failures are what the attempt budget counts. When
the switch is off, the budget is spent or the turn fails, the caller files the
card as before, naming why the agent did not resolve it.

Kept free of `target_branch` imports so `target_branch` can call it.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

from loregarden.agents.executors import run_evidence
from loregarden.agents.registry import REPAIR_AGENT_ID, get_agent
from loregarden.agents.usage_absent import ensure_terminal_usage_status, mark_usage_absent
from loregarden.models.domain import (
    AgentRun,
    BlockKind,
    RunStatus,
    RunUsageStatus,
    Ticket,
    Workspace,
    utcnow,
)
from loregarden.services.abandoned_checkouts import free_branch
from loregarden.services.block_classification import classify_block_message
from loregarden.services.cli_agent_runner import (
    CliAgentProfile,
    CliInvocation,
    CliTurnTimeout,
    UsageSink,
    resolve_agent_timeout,
    run_cli_agent_turn,
    stub_response,
)
from loregarden.services.cli_auth_errors import format_cli_auth_hint, format_cli_missing_hint
from loregarden.services.cli_output import extract_triage_reply
from loregarden.services.git.git_automation_config import resolve_git_automation
from loregarden.services.git.git_merge_noco import (
    MoveRef,
    is_ancestor,
    rev,
    signs_commits,
)
from loregarden.services.git.git_subprocess import git_in, git_words
from loregarden.services.git.ignored_files import ignored_paths
from loregarden.services.git.landed_base import landed_base_tips
from loregarden.services.integration_branch_moves import mover
from loregarden.services.integration_merge_budget import (
    INTEGRATION_MERGE_STAGE,
    harness_retry_at,
    merge_turn_refusal,
    refused_turns,
    turn_report,
)
from loregarden.services.merge_turn_providers import run_on_available_provider
from loregarden.services.organization_gate_service import (
    CheckerResult,
    OrganizationScope,
    check_merge_drops,
    check_repo,
)
from loregarden.services.runs import run_state
from loregarden.services.runs.run_concurrency import new_run_code
from loregarden.services.runs.run_lease import lease_renewal
from loregarden.services.runs.run_log_stream import bootstrap_run_log, finalize_run_log_artifact
from loregarden.services.tree_preparation import prepare_tree, throwaway_tree
from sqlmodel import Session

logger = logging.getLogger(__name__)

INTEGRATION_MERGE_CLI_PROFILE = CliAgentProfile(
    agent_id=REPAIR_AGENT_ID,
    assistant_label="Integration merge",
    cli_label="Integration merge",
    stub_env="LOREGARDEN_INTEGRATION_MERGE_STUB_RESPONSE",
    timeout_env="LOREGARDEN_INTEGRATION_MERGE_TIMEOUT",
    tmp_prefix="loregarden-integration-merge-",
    reply_cap=8000,
    judged_on_work=True,
)

#: Markers git writes into a conflicted file. `=======` alone is left out: it is
#: ordinary Markdown and reStructuredText.
_MARKER_PATTERN = r"^(<<<<<<<|>>>>>>>)( |$)"

_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


@dataclass(frozen=True)
class MergeResolution:
    """Whether ``branch`` now holds the base; ``detail`` says why not.

    ``kind`` is why a turn failed, recorded on its run: `WORK` when it tried
    and was refused (it spends an attempt), `HARNESS` when it never got to try
    (it does not; `integration_merge_budget`). None on success, and when no
    turn was started.
    """

    ok: bool
    detail: str = ""
    kind: BlockKind | None = None
    #: The turn was handed a failure and left the code as it was. The cause may
    #: sit outside the code (a stale ticket record it corrected over MCP), so
    #: the caller asks the failed step again before it asks a person.
    unchanged: bool = False


def _refused(detail: str, *, unchanged: bool = False) -> MergeResolution:
    """The turn tried, and what it produced was not accepted."""
    return MergeResolution(False, detail, BlockKind.WORK, unchanged=unchanged)


def _unable(detail: str) -> MergeResolution:
    """The turn never got to try, or loregarden failed around it."""
    return MergeResolution(False, detail, BlockKind.HARNESS)


def _lock_for(repo_root: Path, branch: str) -> threading.Lock:
    """One merge per branch at a time: two siblings dispatched together hit the
    same conflict, and the second should wait for the first's merge, not race it."""
    key = (str(repo_root.resolve()), branch)
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def merge_base_by_agent(
    session: Session,
    workspace: Workspace,
    root: Ticket,
    *,
    repo_root: Path,
    branch: str,
    base: str,
    files: tuple[str, ...],
    about: str = "",
    failing: str = "",
    failing_at: str = "",
) -> MergeResolution:
    """Have the repair agent merge ``base`` into ``branch``. Blocks while it runs.

    ``about`` tells the agent what ``branch`` is and what each side holds; the
    default describes ``root``'s integration branch.

    ``failing`` is the output of tests that fail on a merge git makes cleanly
    (`waiting_tree_check`). With it the agent runs even when there is no
    conflict, and a turn that leaves the clean merge unchanged is refused: the
    branch would take the base and still fail.

    ``failing_at`` is the tip ``failing`` was seen on. A branch still there gets
    the turn even when it already holds ``base``, with nothing to merge and only
    the failure to fix; one that has moved has answered it, and gets none.

    ``ok`` means the caller's refresh can be retried: the branch was merged
    here, or by a concurrent caller while this one waited for the lock.
    """
    if not resolve_git_automation(workspace, root).auto_resolve_conflicts:
        return MergeResolution(False, "auto_resolve_conflicts is off for this tree")
    with _lock_for(repo_root, branch):
        tips = landed_base_tips(repo_root, branch, base)
        branch_sha, base_sha = tips.of(branch), tips.of(base)
        if not branch_sha or not base_sha:
            return MergeResolution(False, tips.error or f"cannot read {branch} and {base}")
        if failing_at and branch_sha != failing_at:
            return MergeResolution(True, f"{branch} moved past {failing_at[:12]} already")
        if is_ancestor(repo_root, base_sha, branch_sha) and not (failing and failing_at):
            return MergeResolution(True, "already merged by a concurrent turn")
        refusal = merge_turn_refusal(session, workspace, root, branch_sha=branch_sha)
        if refusal:
            return MergeResolution(False, refusal)
        refused = refused_turns(session, root, branch_sha=branch_sha)
        run = _start_run(session, workspace, root, branch=branch, branch_sha=branch_sha)
        logger.warning(
            "Branch %s cannot take %s (%s); running merge turn %s",
            branch,
            base,
            f"conflicts in {', '.join(files)}" if files else "the result fails its tests",
            run.run_code,
        )

        priced: list[bool] = []

        def price(invocation: CliInvocation, stdout: str) -> None:
            """What the turn ran on and what it cost, onto its own run row.

            Built here because this is the one place `session` and `run` are both
            in scope, and `_run_agent` deliberately takes neither. The CLI's own
            usage event wins; the invocation's pins are the fallback and are all
            a killed turn has; anything neither knows stays NULL rather than
            becoming a zero in a cost average (lg-milestone-that-1428).

            Appending here is what lets `_finish_run` tell a turn that ran and
            could not be priced from a run that never spent a turn at all; the
            second is not a missing measurement and must not read as one. It is
            appended *before* the recorder on purpose: a turn that ran and
            recorded nothing leaves `(model NULL, usage_status UNKNOWN)`, which
            is exactly the row `merge_runs_that_recorded_no_usage` is there to
            report, and `NO_TURN` would be a lie about a turn that happened.

            The rollback is the whole reason this is a `try`. `_price` swallows a
            raising sink so the recorder cannot become the turn's outcome, but a
            failure *inside* `session.commit()` deactivates this Session's
            transaction, so the swallow would leave the next write — `_finish_run`
            — raising `PendingRollbackError` and reporting bookkeeping as the
            merge turn's answer. Rolling back here hands `_price` a Session that
            still works; it logs, and the turn's own outcome stands. It belongs
            in this closure rather than in `record_usage`, which has no idea
            whose Session it was given (lg-milestone-that-2593).
            """
            priced.append(True)
            try:
                run_evidence.record_usage(session, run, stdout=stdout, invocation=invocation)
            except Exception:
                # Not a swallow: `_price` logs it. This only restores the Session
                # the failed commit left unusable, so `_finish_run` can settle the row.
                session.rollback()
                raise

        try:
            # Renewed like every supervised run: a merge turn outlives the 10-minute
            # lease, and an unrenewed one was reaped mid-turn as abandoned (954,
            # 2026-10-16).
            with lease_renewal(run.id):
                resolution, reply = _merge_in_worktree(
                    session,
                    workspace,
                    root,
                    run,
                    usage_sink=price,
                    repo_root=repo_root,
                    branch=branch,
                    base=base,
                    tips=(branch_sha, base_sha),
                    files=files,
                    # A retry on the same tip is told why the last one was refused
                    # and what it said, so it is not the same turn again.
                    refused=turn_report(refused[-1]) if refused else "",
                    about=about,
                    failing=failing,
                    move=mover(
                        session,
                        workspace,
                        writer="integration_merge_agent.merge_turn",
                        why=f"merge {base} into {branch} (turn {run.run_code})",
                        run_id=run.id,
                        repo_root=repo_root,
                    ),
                )
        except Exception as exc:
            # Loregarden's own failure, not the agent's: settle the run so it
            # neither stays RUNNING nor spends an attempt, then let it surface.
            _finish_run(
                session,
                run,
                _unable(f"the merge turn crashed: {exc}"),
                "",
                priced=bool(priced),
            )
            raise
        _finish_run(session, run, resolution, reply, priced=bool(priced))
        if resolution.kind is BlockKind.HARNESS:
            retry_at = harness_retry_at(session, root, branch_sha=branch_sha)
            when = f"after {retry_at:%Y-%m-%d %H:%M} UTC" if retry_at else "on the next sweep"
            return replace(
                resolution,
                detail=(
                    f"the merge turn could not attempt the merge (harness failure, not "
                    f"counted against the attempt budget; the next turn runs {when}): "
                    f"{resolution.detail}"
                ),
            )
        return resolution


def _start_run(
    session: Session, workspace: Workspace, root: Ticket, *, branch: str, branch_sha: str
) -> AgentRun:
    run = AgentRun(
        run_code=new_run_code(),
        ticket_id=root.id,
        workspace_id=workspace.id,
        agent_id=REPAIR_AGENT_ID,
        stage_key=INTEGRATION_MERGE_STAGE,
        status=RunStatus.RUNNING,
        started_at=utcnow(),
        start_branch=branch,
        start_head_sha=branch_sha,
        auto_approve=True,
    )
    session.add(run)
    session.commit()
    session.refresh(run)
    return run


def _finish_run(
    session: Session,
    run: AgentRun,
    resolution: MergeResolution,
    reply: str,
    *,
    priced: bool,
) -> None:
    """Settle the row, and say so when no CLI turn was ever run on it.

    Two of this lane's exits never build an invocation, so the usage sink cannot
    fire on either: a conflict-free `git merge --no-ff --no-commit` in the
    worktree is committed here with no agent turn, and a stubbed profile answers
    before `_run_agent` reaches the CLI. Both used to leave the row at
    `(model NULL, usage_status '')`, which is the exact shape
    `merge_runs_that_recorded_no_usage` calls a defect — a report-only
    invariant, so every such row became a permanent finding about a turn that
    never ran. `NO_TURN` is the honest record: nothing was going to price it
    (lg-milestone-that-1428).

    `priced` is only ever False where no invocation existed; a turn that ran and
    could not be read records `UNAVAILABLE` through `record_usage`, and that is a
    measurement this must not overwrite.

    `ensure_terminal_usage_status` then closes what is still UNKNOWN, because a
    merge settle skips `complete_run` and its NOT_RUN backstop
    (lg-cycles-one-2849). It only rewrites UNKNOWN, so the `NO_TURN` stamped
    just above stands.
    """
    if not priced:
        # Through the one writer of an absent status, never by assignment:
        # `test_run_usage_recording` enumerates every module that touches
        # `usage_status` and this lane is not one of its allowed writers.
        mark_usage_absent(session, run, why=RunUsageStatus.NO_TURN)
    if not resolution.ok and resolution.kind is None:
        # Every failure path below names its kind; one that does not is
        # counted, so a missed path costs a retry rather than buying endless ones.
        logger.warning("Merge turn %s failed without a kind; counting it", run.run_code)
    ensure_terminal_usage_status(session, run)
    run_state.transition(
        run,
        RunStatus.SUCCEEDED if resolution.ok else RunStatus.FAILED,
        failure_kind=resolution.kind or BlockKind.WORK,
        caller="integration_merge_agent._finish_run",
    )
    run.stdout = reply
    run.stderr = "" if resolution.ok else resolution.detail[:4000]
    run.finished_at = utcnow()
    session.add(run)
    session.commit()
    finalize_run_log_artifact(run, status=run.status, stderr=run.stderr)
    if resolution.ok:
        logger.info("Merge turn %s resolved %s", run.run_code, run.start_branch)
    else:
        logger.warning(
            "Merge turn %s left %s unresolved: %s",
            run.run_code,
            run.start_branch,
            resolution.detail,
        )


def _merge_in_worktree(
    session: Session,
    workspace: Workspace,
    root: Ticket,
    run: AgentRun,
    *,
    usage_sink: UsageSink,
    repo_root: Path,
    branch: str,
    base: str,
    tips: tuple[str, str],
    files: tuple[str, ...],
    refused: str,
    about: str,
    failing: str,
    move: MoveRef,
) -> tuple[MergeResolution, str]:
    branch_sha, base_sha = tips
    # Asked before the agent runs: a resolution the branch cannot take is thrown away.
    in_the_way = free_branch(repo_root, branch)
    if in_the_way:
        return _unable(f"{branch} cannot move: {in_the_way}"), ""
    with throwaway_tree(
        repo_root,
        branch_sha,
        prefix="loregarden-integration-merge-",
        workspace=workspace,
        prepare=False,
    ) as cut:
        if cut.path is None:
            return _unable(f"cannot cut a worktree: {cut.refusal}"), ""
        tree = cut.path
        # `--no-commit` either way: the commit is written below, never by a hook-run `git commit`.
        merged = git_in(tree, "merge", "--no-ff", "--no-commit", base_sha)
        turn = AgentTurn(reply="git merged cleanly in a checkout; no agent turn was needed.")
        ignored: frozenset[str] = frozenset()
        clean_tree = _clean_merge_tree(tree) if merged.returncode == 0 and failing else ""
        if merged.returncode != 0 or failing:
            # Exit 1 with conflicts is the expected start; the agent finishes it.
            # A clean merge with failing tests is the other: the agent fixes them.
            # Prepared like a ticket tree (`tree_preparation`) only now, so a
            # merge git settles alone pays no install: the agent runs tests
            # here, and cannot in a tree with no environment.
            prepare_tree(repo_root, tree, workspace)
            ignored = ignored_paths(tree)
            turn = _attempt(
                run,
                branch,
                lambda: _run_agent(
                    session,
                    workspace,
                    root,
                    run,
                    usage_sink=usage_sink,
                    tree=tree,
                    branch=branch,
                    base=base,
                    tips=tips,
                    files=files,
                    refused=refused,
                    about=about,
                    failing=failing,
                ),
            )
        verdict = _settle(repo_root, tree, branch=branch, base=base, tips=tips, files=files)
        if verdict.ok and clean_tree:
            verdict = _changed_the_clean_merge(tree, clean_tree, ignored)
        if not verdict.ok:
            if turn.error:
                # An agent that never got to try leaves the conflicts as git left
                # them; that is the harness's failure, not a refused resolution.
                kind = BlockKind.HARNESS if turn.never_ran else verdict.kind
                return MergeResolution(
                    False, f"the merge turn failed ({turn.error}); {verdict.detail}", kind
                ), turn.reply
            return verdict, turn.reply
        return _move_branch(tree, branch=branch, expected=branch_sha, move=move), turn.reply


@dataclass(frozen=True)
class AgentTurn:
    """What the agent's turn returned, or why it did not finish."""

    reply: str = ""
    #: The error the turn ended on; "" when it returned.
    error: str = ""
    #: True when the error left the agent no chance at the merge: the CLI could
    #: not start, the agent is not configured, or the CLI refused the turn.
    never_ran: bool = False


def _cli_refused(detail: str) -> bool:
    """Whether a CLI's failure is a refusal to run at all: a usage limit, auth."""
    return (
        format_cli_auth_hint(detail) is not None
        or classify_block_message(detail) is BlockKind.HARNESS
    )


def _attempt(run: AgentRun, branch: str, turn: Callable[[], str]) -> AgentTurn:
    """Run the agent's ``turn`` (`_run_agent`, bound by the caller). Its failure is
    not final on its own: a turn that staged the resolution and then timed out
    still did the work, and the tree, not the reply, is what `_settle` checks."""
    try:
        return AgentTurn(reply=turn())
    except CliTurnTimeout as exc:
        # First: TimeoutError is an OSError. The agent ran out of time on the merge;
        # what it said until then is kept, so the run shows how far it got.
        logger.warning("Merge turn %s for %s timed out: %s", run.run_code, branch, exc)
        return AgentTurn(reply=extract_triage_reply(exc.output), error=str(exc))
    except TimeoutError as exc:
        logger.warning("Merge turn %s for %s timed out: %s", run.run_code, branch, exc)
        return AgentTurn(error=str(exc))
    except (OSError, ValueError) as exc:
        # The CLI could not be started, or the agent is not configured.
        detail = format_cli_missing_hint(str(exc), exc) or str(exc)
        logger.warning("Merge turn %s for %s could not start: %s", run.run_code, branch, detail)
        return AgentTurn(error=detail, never_ran=True)
    except RuntimeError as exc:
        # The CLI exited non-zero: a usage limit or auth refusal never reached the merge.
        detail = str(exc)
        logger.warning("Merge turn %s for %s did not finish: %s", run.run_code, branch, detail)
        # The CLI's own words, not a hint: the card and `classify_refusal` read them.
        return AgentTurn(error=detail, never_ran=_cli_refused(detail))


def _settle(
    repo_root: Path,
    tree: Path,
    *,
    branch: str,
    base: str,
    tips: tuple[str, str],
    files: tuple[str, ...],
) -> MergeResolution:
    """Commit what the turn staged, then check the commit; ``tree``'s HEAD is it on success."""
    branch_sha, base_sha = tips
    committed = _commit_staged_merge(
        repo_root, tree, subject=_subject(tree, branch=branch, base=base), tips=tips
    )
    if not committed.ok:
        return committed
    verdict = _verify(tree, branch_sha=branch_sha, base_sha=base_sha, files=files)
    if not verdict.ok:
        return verdict
    verdict = _keeps_branch_work(tree, branch=branch, tips=tips)
    if not verdict.ok:
        return verdict
    return _grade(tree, base=base, base_sha=base_sha, branch_sha=branch_sha)


def _subject(tree: Path, *, branch: str, base: str) -> str:
    if rev(tree, "MERGE_HEAD"):
        return f"Merge {base} into {branch}"
    return f"Fix what fails on {branch}'s landing"


def _clean_merge_tree(tree: Path) -> str:
    """The tree git's own clean merge staged, before the agent touches it."""
    written = git_in(tree, "write-tree")
    if written.returncode != 0 or not written.stdout.strip():
        raise RuntimeError(f"cannot read the clean merge: {git_words(written, 'git write-tree')}")
    return written.stdout.strip()


def _changed_the_clean_merge(
    tree: Path, clean_tree: str, ignored: frozenset[str]
) -> MergeResolution:
    """Refuse a turn handed failing tests that committed git's merge unchanged.

    Names the gitignored paths it made since ``ignored`` was read. Two turns on
    blob-rust-terrain-108 each built the library the check was missing, saw it
    work, and left nothing to commit; "changed nothing" told the second one
    nothing about why the first had failed.
    """
    committed = git_in(tree, "rev-parse", "--verify", "HEAD^{tree}")
    if committed.returncode != 0:
        return _unable(f"cannot read the merge commit: {git_words(committed, 'git rev-parse')}")
    if committed.stdout.strip() == clean_tree:
        return _refused(
            "the turn changed nothing over git's clean merge, so the tests it was handed "
            f"still fail on it{_built_only_here(sorted(ignored_paths(tree) - ignored))}",
            unchanged=True,
        )
    return MergeResolution(True)


def _built_only_here(made: list[str]) -> str:
    if not made:
        return ""
    more = f" and {len(made) - 10} more" if len(made) > 10 else ""
    return (
        f". It made gitignored files that no commit carries: {', '.join(made[:10])}{more}. The "
        "check runs in a new checkout without them. If the failure needs one, make the script "
        "that needs it build it, and stage that script"
    )


def _keeps_branch_work(tree: Path, *, branch: str, tips: tuple[str, str]) -> MergeResolution:
    """Refuse a resolution that deleted a file only ``branch`` added.

    Such a file holds a landing the base has never had, and dropping it is a
    person's decision (8ee19bc68 dropped lg-milestone-that-1316's six files
    this way, and every ancestry check read them as held). The gate reads
    merges only, so a fix with no merge under it is asked the same thing here:
    deleting the failing test is not a fix.
    """
    branch_sha, base_sha = tips
    if rev(tree, "HEAD^") == branch_sha and not rev(tree, "HEAD^2"):
        dropped, error = _paths(
            tree, "diff", "--name-only", "-M", "--diff-filter=D", branch_sha, "HEAD"
        )
        if error:
            return _unable(error)
        own = [
            path
            for path in filter(None, dropped.split(", "))
            if git_in(tree, "cat-file", "-e", f"{base_sha}:{path}").returncode != 0
        ]
        if not own:
            return MergeResolution(True)
        return _refused(f"the fix deletes files only {branch} added: {', '.join(own)}. Keep them.")
    checked = check_merge_drops(tree, "HEAD")
    if checked.ok:
        return MergeResolution(True)
    if not checked.findings:
        return _unable(f"cannot check what the merge deleted: {checked.message}")
    return _refused(
        f"the merge deletes files only {branch} added, so the work they hold would never "
        f"reach the base: {', '.join(checked.findings)}. Keep them; if dropping one is "
        "right, leave its conflict unresolved and say why, so a person decides."
    )


def _paths(tree: Path, *args: str) -> tuple[str, str]:
    """The paths a listing command names, or why it could not list them."""
    listed = git_in(tree, *args)
    if listed.returncode != 0:
        return "", f"cannot read the merge tree: {git_words(listed, 'git ' + args[0])}"
    return ", ".join(sorted(set(listed.stdout.split()))), ""


def _all_staged(tree: Path) -> MergeResolution:
    """Whether the turn left nothing behind that its commit would silently drop."""
    for args, problem in (
        (("diff", "--name-only", "--diff-filter=U"), "left conflicts unresolved in"),
        (("diff", "--name-only"), "left changes it did not stage in"),
        (("ls-files", "--others", "--exclude-standard"), "left untracked files"),
    ):
        named, error = _paths(tree, *args)
        if error or named:
            return _unable(error) if error else _refused(f"the merge turn {problem}: {named}")
    return MergeResolution(True)


def _commit_staged_merge(
    repo_root: Path, tree: Path, *, subject: str, tips: tuple[str, str]
) -> MergeResolution:
    """Write the merge the turn staged as a commit of both tips, and point HEAD at it.

    A turn that committed the merge itself has nothing staged left; its commit
    is checked by `_verify` like this one. On a branch that already held the
    base there is no merge: what is staged is a fix, a commit of one parent.
    """
    branch_sha, base_sha = tips
    merging = bool(rev(tree, "MERGE_HEAD"))
    if not merging:
        staged, error = _paths(tree, "diff", "--cached", "--name-only")
        if error:
            return _unable(error)
        if not staged:
            committed = rev(tree, "HEAD") != branch_sha
            return MergeResolution(True) if committed else _all_staged(tree)
    if rev(tree, "HEAD") != branch_sha:
        return _refused("HEAD moved during the merge; nothing was committed")
    unstaged = _all_staged(tree)
    if not unstaged.ok:
        return unstaged
    written = git_in(tree, "write-tree")
    if written.returncode != 0:
        return _unable(f"cannot write the merge: {git_words(written, 'write-tree')}")
    sign = ["-S"] if signs_commits(repo_root) else []
    commit = git_in(
        tree,
        "commit-tree",
        written.stdout.strip(),
        *sign,
        "-p",
        branch_sha,
        *(["-p", base_sha] if merging else []),
        "-m",
        subject,
    )
    if commit.returncode != 0:
        return _unable(f"cannot commit the merge: {git_words(commit, 'commit-tree')}")
    # Leave the merge (index and files stay) and stand on the commit, so the
    # gates' diff from the base tip reads this commit and nothing else.
    leave = (("merge", "--quit"),) if merging else ()
    for args in (*leave, ("reset", "--soft", commit.stdout.strip())):
        moved = git_in(tree, *args)
        if moved.returncode != 0:
            return _unable(f"cannot check out the merge: {git_words(moved, args[0])}")
    return MergeResolution(True)


def _run_agent(
    session: Session,
    workspace: Workspace,
    root: Ticket,
    run: AgentRun,
    *,
    usage_sink: UsageSink,
    tree: Path,
    branch: str,
    base: str,
    tips: tuple[str, str],
    files: tuple[str, ...],
    refused: str,
    about: str,
    failing: str,
) -> str:
    stub = stub_response(INTEGRATION_MERGE_CLI_PROFILE)
    if stub is not None:
        return stub
    agent = get_agent(REPAIR_AGENT_ID)
    if not agent:
        raise ValueError(f"Unknown integration merge agent: {REPAIR_AGENT_ID}")
    budget = resolve_agent_timeout(agent, INTEGRATION_MERGE_CLI_PROFILE.timeout_env)
    prompt = merge_brief(
        root,
        branch=branch,
        base=base,
        tips=tips,
        files=files,
        refused=refused,
        about=about,
        failing=failing,
        budget_seconds=budget,
        merging=bool(rev(tree, "MERGE_HEAD")),
    )
    # Streamed into the run's log as it arrives: a turn killed by its timeout
    # still shows what it did (both turns on lg-milestone-that-1216 left nothing).
    log = bootstrap_run_log(run)
    return run_on_available_provider(
        session,
        workspace,
        run,
        lambda pinned, adapter: run_cli_agent_turn(
            INTEGRATION_MERGE_CLI_PROFILE,
            workspace=pinned,
            prompt=prompt,
            run_id=run.id,
            workspace_slug=workspace.slug or "",
            workspace_root=tree,
            thinking_sink=log,
            # Fires at every exit, which is the point: the runs worth pricing are the
            # ones that timed out or were refused, and those are exactly the rows the
            # two lg-milestone-that-1216 turns left blank.
            usage_sink=usage_sink,
            adapter=adapter,
        ),
    )


def merge_brief(
    root: Ticket,
    *,
    branch: str,
    base: str,
    tips: tuple[str, str],
    files: tuple[str, ...],
    refused: str = "",
    about: str = "",
    failing: str = "",
    budget_seconds: int | None = None,
    merging: bool = True,
) -> str:
    branch_sha, base_sha = tips
    about = about or (
        f"`{branch}` is the integration branch of {root.external_id} ({root.title}): every "
        f"ticket in that tree lands on it, and none can start while it cannot take `{base}`. "
        f"`{base}` holds work that already shipped; `{branch}` holds this tree's landed tickets."
    )
    listed = "\n".join(f"- {path}" for path in files) or "- (git named no paths; run `git status`)"
    previous = (
        "## The last attempt on this tip was refused\n"
        f"```\n{refused.strip()[:3000]}\n```\n"
        "Resolve the conflicts again, and fix what that names too.\n\n"
        if refused.strip()
        else ""
    )
    # Both turns on lg-milestone-that-1216 (2026-10-19) had every conflict
    # resolved within seven minutes and then ran tests until the timeout killed
    # them with nothing staged, so the resolution was thrown away with the tree.
    # Staging comes before testing, and the budget is stated, so a turn that runs
    # out of time still hands over its resolution.
    budget = (
        f"You have {budget_seconds // 60} minutes. When they run out the turn is killed, and "
        "only what you have staged by then counts.\n\n"
        if budget_seconds
        else ""
    )
    if failing.strip():
        return _failing_brief(
            branch=branch,
            base=base,
            tips=tips,
            about=about,
            failing=failing,
            previous=previous,
            budget=budget,
            merging=merging,
        )
    return (
        f"# Merge `{base}` into `{branch}`\n\n"
        f"{about}\n\n"
        f"This working tree is detached at `{branch}` ({branch_sha[:12]}) and mid-merge with "
        f"`{base}` ({base_sha[:12]}). git stopped on conflicts in:\n{listed}\n\n"
        f"{budget}"
        f"{previous}"
        "## Do\n"
        f"1. For each file, read what each side meant: `git log --oneline HEAD...MERGE_HEAD -- <file>` "
        "and the commits it lists.\n"
        "2. Resolve every conflict so both intents survive. Do not drop either side to make "
        "the conflict go away.\n"
        "3. `git add` each file as soon as it is resolved, before running anything.\n"
        "4. Run the tests that cover the files you resolved, once, and fix what the merge "
        "broke. `git add` every fix as you make it. Leave no unstaged change and no "
        "untracked file.\n\n"
        "Do not commit. Loregarden writes the merge commit from what you staged, then runs the "
        f"workspace gates on what the merge adds over `{base}`, and moves `{branch}` only if "
        "they pass.\n\n"
        "## Do not\n"
        "- commit, push, switch branches, rebase, reset, or abort the merge;\n"
        f"- delete a file that only `{branch}` added: it holds a landed ticket's work, and a "
        "merge that drops it is refused;\n"
        "- build another checkout or worktree to compare test results against; a failure "
        "this merge did not cause is not yours to fix here;\n"
        "- run the whole suite, or rerun a test file that already passed;\n"
        "- edit files the merge did not touch, beyond what a broken test or a gate finding "
        "needs.\n\n"
        "If a conflict needs a decision only a person can make, leave it unresolved and say why "
        "in your reply: the branch is not moved, and a person is asked instead."
    )


def _verify(
    tree: Path, *, branch_sha: str, base_sha: str, files: tuple[str, ...]
) -> MergeResolution:
    """HEAD is a finished merge of both tips, with nothing left half-resolved."""
    status = git_in(tree, "status", "--porcelain")
    if status.returncode != 0:
        return _unable(f"cannot read the merge tree: {git_words(status, 'git status')}")
    if status.stdout.strip():
        return _refused(f"the merge turn left uncommitted changes:\n{status.stdout.strip()[:1500]}")
    head = rev(tree, "HEAD")
    if not (is_ancestor(tree, branch_sha, head) and is_ancestor(tree, base_sha, head)):
        return _refused(
            f"HEAD {head[:12] or '?'} does not contain both {branch_sha[:12]} and {base_sha[:12]}"
        )
    if files:
        markers = git_in(tree, "grep", "-n", "-E", _MARKER_PATTERN, "HEAD", "--", *files)
        if markers.returncode == 0:
            return _refused(f"conflict markers were committed:\n{markers.stdout.strip()[:1500]}")
        if markers.returncode != 1:
            return _unable(f"cannot check for markers: {git_words(markers, 'git grep')}")
    return MergeResolution(True)


def _grade(tree: Path, *, base: str, base_sha: str, branch_sha: str) -> MergeResolution:
    """The workspace gates on what the resolution at HEAD wrote.

    `worktree` scope diffs from `merge-base(<tip>, HEAD)`, which is the tip
    itself once HEAD contains it. From the base tip that is the branch's work
    plus the resolution; from the branch tip, the base's work plus the
    resolution. The resolution is the only part of both, so a gate fails the
    turn only with a finding both gradings report, or when it could not run in
    either. Every gate is diff-scoped by location, so a finding on a line the
    resolution wrote is the same text in both.
    """
    from_base = check_repo(tree, OrganizationScope.WORKTREE, base=base_sha)
    if all(result.ok for result in from_base):
        return MergeResolution(True)
    from_branch = {
        result.checker: result
        for result in check_repo(tree, OrganizationScope.WORKTREE, base=branch_sha)
    }
    failing = _resolution_failures(from_base, from_branch)
    if not failing:
        return MergeResolution(True)
    lines: list[str] = []
    for result in failing:
        # A gate that could not run has a message and no findings.
        lines += [f"{result.checker}: {finding}" for finding in result.findings] or [
            f"{result.checker}: {result.message}"
        ]
    detail = (
        f"the merge fails the workspace gates on what it adds over {base}:\n"
        + "\n".join(lines)[:3000]
    )
    # A finding is the resolution's to fix; a gate that could not run is not.
    if any(result.findings for result in failing):
        return _refused(detail)
    return _unable(detail)


def _resolution_failures(
    from_base: list[CheckerResult], from_branch: dict[str, CheckerResult]
) -> list[CheckerResult]:
    """The gates the resolution fails: failing from both tips, findings in common.

    A gate that passes from either tip passed on every line the resolution
    wrote. A gate that ran in neither grading, or in only one, cannot be
    narrowed and is kept whole: it is the turn's "could not grade", not a pass.
    """
    failing: list[CheckerResult] = []
    for result in from_base:
        other = from_branch.get(result.checker)
        if result.ok or (other is not None and other.ok):
            continue
        if other is None or not (result.findings and other.findings):
            failing.append(result)
            continue
        theirs = set(other.findings)
        shared = [finding for finding in result.findings if finding in theirs]
        if shared:
            failing.append(replace(result, findings=shared))
    return failing


def _move_branch(tree: Path, *, branch: str, expected: str, move: MoveRef) -> MergeResolution:
    head = rev(tree, "HEAD")
    refused = move(branch, head, expected)
    if refused:
        # A sibling landed, or a checkout was edited, while the turn ran. The next
        # dispatch finds the branch still behind the base and merges again.
        return _unable(f"{branch} did not take the merge {head[:12]}: {refused}")
    logger.warning("Merged the base into %s as %s (was %s)", branch, head[:12], expected[:12])
    return MergeResolution(True)


def _failing_brief(
    *,
    branch: str,
    base: str,
    tips: tuple[str, str],
    about: str,
    failing: str,
    previous: str,
    budget: str,
    merging: bool,
) -> str:
    """The brief for a branch whose landing checks fail with no conflict to resolve."""
    branch_sha, base_sha = tips
    span = "HEAD...MERGE_HEAD" if merging else f"{base_sha[:12]}..HEAD"
    standing = (
        f"This working tree is detached at `{branch}` ({branch_sha[:12]}) and mid-merge with "
        f"`{base}` ({base_sha[:12]}). git merged without conflicts, but the checks fail on the "
        f"result. If the branch passed on the `{base}` it last took, the failure comes from "
        f"`{base}`'s newer commits meeting this branch's work: a renamed import, a changed "
        "fixture, a test that now contradicts a change on the other side."
        if merging
        else f"This working tree is detached at `{branch}` ({branch_sha[:12]}), which already "
        f"holds `{base}` ({base_sha[:12]}): there is nothing to merge. The checks its landing "
        "runs fail on it as it stands."
    )
    return (
        f"# Fix `{branch}` so it passes on `{base}`\n\n"
        f"{about}\n\n"
        f"{standing}\n\n"
        "## What failed\n"
        f"```\n{_tail(failing, 6000)}\n```\n\n"
        f"{budget}"
        f"{previous}"
        "## Do\n"
        "1. Read the first failure, not the loudest. For the file it names, read what each side "
        f"meant: `git log --oneline {span} -- <file>`.\n"
        "2. Fix it so both intents survive. Do not revert either side's change to make a test "
        "pass.\n"
        "3. `git add` each fix as soon as you make it, before running anything.\n"
        "4. Run the failing tests named above, once, and fix what is still red. Leave no "
        "unstaged change and no untracked file.\n\n"
        "The failed check runs again in a new checkout that holds only committed files. A "
        "gitignored file you build or install here (a compiled library, a cache) is missing "
        "there, so building it fixes nothing. That cause is in the code: make the script that "
        "needs the file build it, and stage that script.\n\n"
        "Your turn ends with your reply. Run tests in the foreground and wait for them: a "
        "result that arrives in the background after you reply is lost.\n\n"
        "Do not commit. Loregarden writes the commit from what you staged, runs the workspace "
        f"gates on what it adds over `{base}`, and moves `{branch}` only if they pass and you "
        "changed something: the tree as it stands is what fails. When the cause is not in the "
        "code (a ticket's stale fix-coverage record, say), correct it with the loregarden tools, "
        "stage nothing, and say what you corrected: the failed check is then run again.\n\n"
        "## Do not\n"
        "- commit, push, switch branches, rebase, reset, or abort the merge;\n"
        f"- delete a file that only `{branch}` added;\n"
        "- skip, xfail or delete a failing test instead of fixing what it found;\n"
        "- run the whole suite, or build another checkout to compare against.\n\n"
        "If the fix needs a decision only a person can make, stage nothing and say why in your "
        "reply: the branch is not moved, and a person is asked instead."
    )


def _tail(text: str, room: int) -> str:
    """The end of ``text``, where a test run puts its failures and summary."""
    text = text.strip()
    return text if len(text) <= room else "…\n" + text[-room:]
