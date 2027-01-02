"""CI results for tickets' pull requests, and the auto-fix loop they drive.

One pipeline, fed by the poller (`ci_poll_scheduler`) and by a GitHub webhook
when one can reach this server. Both of them call `observe`:

1. **Record.** One `CIRunResult` per (ticket, head commit), updated as its
   checks settle. When a commit first reads as failing, the failed jobs' logs
   are fetched once and kept on the row.
2. **Settle.** A running `AutoFixAttempt` is closed by the first settled
   result on a *newer* commit (passing → succeeded, failing → failed), or by
   the ticket coming back without one: blocked, abandoned, or done with the
   branch tip unchanged.
3. **Fix.** A settled failure on a `done` ticket reopens it for one repair
   turn (`ci_autofix_dispatch`), at most `ci_retry_limit` times between
   passing results. When that budget is spent the ticket is blocked for a person.
   A tree root's PR is on its integration branch: the root's own branch takes
   that branch first, so the turn fixes what CI ran (`root_integration_sync`).

Every refusal is an `AutoFixOutcome` carrying the reason. On the automatic
path a refusal that someone must act on is also written down as a `REFUSED`
attempt and logged at warning. The expected ones are not: the ticket is still
in flight, or this commit has already had its attempt. `withheld` says which
one holds for the latest result, for the CI panel.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import StrEnum
from pathlib import Path

from loregarden.config import settings
from loregarden.models.domain import (
    AutoFixAttempt,
    AutoFixStatus,
    CIRunResult,
    CIStatus,
    PullRequestCheckOutcome,
    Ticket,
    TicketState,
    Workspace,
)
from loregarden.services import ci_commit_refusals
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.ci_autofix_dispatch import block_for_ci, dispatch_ci_fix
from loregarden.services.ci_checks import (
    FailureLogs,
    OpenPullRequest,
    actions_job_id,
    check_key,
    check_name,
    failing_checks,
    failure_logs,
    refused_checks,
    rollup,
)
from loregarden.services.ci_never_started import owner_is_organization
from loregarden.services.ci_refused_cards import Refusal, file_refused_card
from loregarden.services.ci_refused_cards import close_cards as close_refused_cards
from loregarden.services.git.git_merge_noco import carries_tip, rev
from loregarden.services.github_pr_listing import GitHubReadError
from loregarden.services.publish_tree import published_branch
from loregarden.services.root_integration_sync import take_integration_branch
from loregarden.services.target_branch import (
    TargetBranchError,
    integration_branch_for,
    subtree_root,
)
from loregarden.services.tickets.ticket_ids import resolve as resolve_external_id
from loregarden.services.tickets.ticket_pull_request import GhCheck, check_outcome
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

GITHUB_PROVIDER = "github_actions"
#: Attempt states that spent a fix turn, and so count against `ci_retry_limit`.
_CHARGED = (AutoFixStatus.RUNNING, AutoFixStatus.SUCCEEDED, AutoFixStatus.FAILED)
_IN_FLIGHT = (AutoFixStatus.PENDING, AutoFixStatus.RUNNING)
#: The verdicts that close a running attempt when they land on a newer commit.
_SETTLING = {
    CIStatus.PASSING: AutoFixStatus.SUCCEEDED,
    CIStatus.SKIPPED: AutoFixStatus.SUCCEEDED,
    CIStatus.FAILING: AutoFixStatus.FAILED,
    # The attempt did not fix it, and charges nothing new: `_CHARGED` counted it
    # at RUNNING. Leaving the member out would strand a running attempt
    # IN_FLIGHT forever, which the liveness invariants then flag.
    CIStatus.NEVER_STARTED: AutoFixStatus.FAILED,
}


#: `https://github.com/<owner>/<repo>/pull/<n>` — the URL GitHub gives for a PR.
_PR_URL = re.compile(r"github\.com/([^/]+)/([^/]+)/pull/")


def _owner_repo(pr_url: str) -> tuple[str, str]:
    """The owner and repository a pull request URL names; ("", "") when it names none."""
    match = _PR_URL.search(pr_url)
    return (match.group(1), match.group(2)) if match else ("", "")


class AutoFixRefusal(StrEnum):
    """Why no fix turn was dispatched."""

    DISABLED = "disabled"
    NOT_FAILING = "not_failing"
    #: This commit already had its attempt (the automatic path only).
    ALREADY_ATTEMPTED = "already_attempted"
    IN_FLIGHT = "in_flight"
    #: The ticket is not done; its own workflow publishes the next commit.
    TICKET_NOT_DONE = "ticket_not_done"
    BUDGET_SPENT = "budget_spent"
    #: The PR is on neither the ticket's own branch nor the integration branch it roots.
    UNREACHABLE_BRANCH = "unreachable_branch"
    #: A tree root's branch could not take its integration branch before the turn.
    BRANCH_SYNC_FAILED = "branch_sync_failed"
    #: The PR's head is not the local branch tip, so a fix would be built on stale work.
    HEAD_MOVED = "head_moved"
    DISPATCH_FAILED = "dispatch_failed"
    #: GitHub refused to run the jobs, so there is nothing an agent can fix and
    #: no retry that can pass. Deliberately NOT in `_QUIET`: a quiet refusal is
    #: the silence this ticket exists to end (`ci_never_started`).
    NEVER_STARTED = "never_started"


#: Refusals that need nobody: the automatic path records nothing for them.
_QUIET = frozenset(
    {
        AutoFixRefusal.DISABLED,
        AutoFixRefusal.NOT_FAILING,
        AutoFixRefusal.ALREADY_ATTEMPTED,
        AutoFixRefusal.IN_FLIGHT,
        AutoFixRefusal.TICKET_NOT_DONE,
    }
)


@dataclass(frozen=True)
class AutoFixOutcome:
    attempt: AutoFixAttempt | None
    refusal: AutoFixRefusal | None = None
    detail: str = ""

    @property
    def dispatched(self) -> bool:
        return self.refusal is None


#: Written into a FAILING row's summary once GitHub has been asked whether it
#: refused the commit's checks and ANSWERED that it had not. The answer cannot
#: change for a finished run, so the mark is what keeps the re-judge to one read
#: per row instead of three every poll (criterion 10). A row recorded before
#: this verdict existed carries no mark, which is what earns it its one repair —
#: and so does a row whose annotations read did not answer (`FailureLogs
#: .unanswered`), because a rate-limited read is not GitHub saying no, and
#: marking it would strand a commit GitHub refused as FAILING for ever.
_ASKED_MARK = "GitHub was asked whether it refused these checks and it had not."


def _an_actions_check_passed(checks: list[GhCheck]) -> bool:
    """Whether one of ``checks`` is an Actions check run that passed.

    A `statusCheckRollup` entry is not always a check run. A legacy
    StatusContext — codecov, Vercel, Datadog — carries only `context` and
    `state`, has no runner, no job and no steps, and `check_outcome` reads its
    SUCCESS as PASSING like any other. So a commit whose paths trip no
    workflow's filter can roll up PASSING on a third-party status alone while
    every Actions job in the workspace is still refused. The identity that tells
    them apart is the one `check_key` already derives: an Actions check run's
    details URL names its job.
    """
    return any(
        check_outcome(check) is PullRequestCheckOutcome.PASSING
        and actions_job_id(check.details_url or check.target_url) is not None
        for check in checks
    )


def _a_step_ran(status: CIStatus, checks: list[GhCheck], *, captured_log: bool) -> bool:
    """Whether this poll is evidence that a check run reached its first step (D8).

    The `CI refused:` card's one closing condition, and it has to be evidence
    rather than the absence of a refusal. Three verdicts are reached with no
    step having run anywhere: SKIPPED (a person pressed Skip CI check), a
    FAILING verdict reached because the refusal read itself failed, and a
    PASSING rollup carried by a third-party status with no runner behind it.

    Two facts count: a commit that passed an **Actions** check had a runner
    reach every step of that check, and a failing commit that captured a log had
    one reach the step that wrote it (`failure_logs` reads Actions jobs and
    nothing else, so a captured log is an Actions job's log). PENDING, SKIPPED,
    NEVER_STARTED, a log-less failure and a third-party green are all silence.
    """
    if status is CIStatus.PASSING:
        return _an_actions_check_passed(checks)
    return status is CIStatus.FAILING and captured_log


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    # SQLite hands datetimes back naive; they were written as UTC.
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


class CIService:
    """CI results, attempts, and the fix loop, for one session."""

    def __init__(self, session: Session):
        self.session = session

    # -- Reads ---------------------------------------------------------------

    def latest_result(self, ticket_id: str) -> CIRunResult | None:
        return self.session.exec(
            select(CIRunResult)
            .where(CIRunResult.ticket_id == ticket_id)
            .order_by(col(CIRunResult.updated_at).desc())
        ).first()

    def attempts(self, ticket_id: str) -> list[AutoFixAttempt]:
        """Every attempt on this ticket, oldest first."""
        return list(
            self.session.exec(
                select(AutoFixAttempt)
                .join(CIRunResult, col(CIRunResult.id) == col(AutoFixAttempt.ci_run_result_id))
                .where(CIRunResult.ticket_id == ticket_id)
                .order_by(col(AutoFixAttempt.created_at))
            ).all()
        )

    def _result_for(self, ticket_id: str, head_sha: str) -> CIRunResult | None:
        return self.session.exec(
            select(CIRunResult).where(
                CIRunResult.ticket_id == ticket_id, CIRunResult.head_sha == head_sha
            )
        ).first()

    def _is_latest(self, ticket_id: str, result: CIRunResult) -> bool:
        """Whether ``result`` is what `latest_result` reports for the ticket.

        A head pushed back to an older commit re-observes that commit's row,
        which must be touched again to become the latest.
        """
        latest = self.latest_result(ticket_id)
        return latest is not None and latest.id == result.id

    def _last_pass_at(self, ticket_id: str) -> datetime | None:
        row = self.session.exec(
            select(CIRunResult)
            .where(CIRunResult.ticket_id == ticket_id, CIRunResult.status == CIStatus.PASSING)
            .order_by(col(CIRunResult.updated_at).desc())
        ).first()
        return _as_utc(row.updated_at) if row else None

    def charged_attempts(self, ticket_id: str) -> int:
        """Fix turns spent since CI last passed on this ticket."""
        since = self._last_pass_at(ticket_id)
        return sum(
            1
            for attempt in self.attempts(ticket_id)
            if attempt.status in _CHARGED and (since is None or _as_utc(attempt.created_at) > since)
        )

    # -- Mapping a pull request to its ticket --------------------------------

    def ticket_for_branch(self, workspace: Workspace, branch: str) -> Ticket | None:
        """The ticket whose published branch is ``branch``, or None.

        A ticket's own branch name is stored when it was set by hand; otherwise
        the branch ends in the ticket's id (`loregarden/lg-…`, `integration/lg-…`).
        Either way the match is confirmed against the branch the ticket actually
        publishes, so a PR whose name only happens to end like an id is not
        claimed.
        """
        if not branch:
            return None
        ticket = self.session.exec(
            select(Ticket).where(Ticket.workspace_id == workspace.id, Ticket.branch == branch)
        ).first() or resolve_external_id(
            self.session, branch.rsplit("/", 1)[-1], workspace_id=workspace.id
        )
        if ticket is None:
            return None
        own = resolve_ticket_branch(ticket)
        if branch == own:
            return ticket
        try:
            publishes, _ = published_branch(resolve_workspace_root(workspace), ticket)
        except TargetBranchError:
            return None
        return ticket if branch == publishes else None

    # -- The pipeline --------------------------------------------------------

    def observe(
        self, ticket: Ticket, workspace: Workspace, pr: OpenPullRequest
    ) -> tuple[CIRunResult, AutoFixOutcome | None]:
        """Record what GitHub reports for ``pr`` and act on it. See the module docstring."""
        repo_root = resolve_workspace_root(workspace)
        result = self._record(ticket, workspace, pr, repo_root)
        if _a_step_ran(result.status, pr.checks, captured_log=bool(result.full_logs)):
            # The card's one closing condition (D8), and it is evidence that a
            # check run reached its first step — not the absence of a refusal.
            # Three verdicts are reached with no step having run: a person's
            # Skip CI check (SKIPPED), a refusal read that failed, which leaves
            # the verdict FAILING by design, and a PASSING rollup carried by a
            # third-party status with no runner. Closing on any of them takes
            # the only surface naming the account action out of the inbox while
            # GitHub is still refusing, and nothing re-files it for that commit.
            close_refused_cards(
                self.session, workspace, reason="a check run reached its first step"
            )
        self.settle_attempts(ticket, result, repo_root=repo_root, branch=pr.branch)
        if result.status is not CIStatus.FAILING:
            return result, None
        outcome = self.trigger_auto_fix(
            ticket, result, branch=pr.branch, repo_root=repo_root, manual=False
        )
        return result, outcome

    def _record(
        self, ticket: Ticket, workspace: Workspace, pr: OpenPullRequest, repo_root: Path
    ) -> CIRunResult:
        existing = self._result_for(ticket.id, pr.head_sha)
        # Read before anything is mutated, so this query flushes nothing.
        was_latest = existing is not None and self._is_latest(ticket.id, existing)
        result = existing or CIRunResult(
            workspace_id=workspace.id,
            ticket_id=ticket.id,
            provider=GITHUB_PROVIDER,
            head_sha=pr.head_sha,
            pr_number=pr.number,
            logs_url=pr.url,
        )
        before = (result.status, result.failure_summary)
        status = rollup(pr.checks)
        # A person skipped CI for this commit (`skip_ci_check`); the checks
        # GitHub still reports do not overrule them. A new commit is a new row.
        if result.status is not CIStatus.SKIPPED:
            if status is CIStatus.FAILING:
                status = self._failing_verdict(result, workspace, pr, repo_root)
            result.status = status
        if was_latest and (result.status, result.failure_summary) == before:
            # Nothing new: no write, so no database lock. Touching `updated_at`
            # on every tick for every open PR was a write per PR every two
            # minutes, each one a chance to queue behind another writer and
            # fail with "database is locked". `updated_at` means the last
            # change, which is what `latest_result`, `_last_pass_at` and
            # `prune_logs` read it as.
            return result
        result.updated_at = _now()
        self.session.add(result)
        self.session.commit()
        self.session.refresh(result)
        return result

    def _failing_verdict(
        self, result: CIRunResult, workspace: Workspace, pr: OpenPullRequest, repo_root: Path
    ) -> CIStatus:
        """FAILING, or NEVER_STARTED when GitHub refused every one of the failing checks.

        Three readings of a row whose checks roll up FAILING, and the reason
        each costs what it does:

        * Nothing read yet — read the logs and judge. Once per failing commit.
        * Already NEVER_STARTED — keep it, with no read at all. A finished run's
          checks do not change, and re-reading would be GitHub calls per tick to
          learn the same thing. Without this the next poll reads FAILING again
          and the retry loop this ticket exists to stop resumes.
        * Already FAILING, and already asked — FAILING, with no read. The
          summary of a row this verdict has judged carries `_ASKED_MARK`, so the
          answer is on the row and GitHub is not asked again. Without this bound
          a failing check whose log cannot be read paid three `gh` reads every
          two-minute poll, for ever, for an answer that cannot change
          (criterion 10).
        * Already FAILING, never asked — re-judge, once. A row with no log and
          no mark is what a row recorded before this verdict existed looks like,
          so the 19 commits already recorded `failing` for a run GitHub refused
          are rewritten on the next poll of the same head_sha instead of needing
          a migration. A row that did capture a log had something run, so it is
          FAILING and costs nothing.

        The one read this does not bound is the refusal read *failing*: a row
        whose `GitHubReadError` left the verdict FAILING carries no mark, so the
        next poll asks again. Nothing was learned, and the alternative is a
        commit GitHub refused stranded as FAILING until it is pushed again.
        """
        if result.failure_summary is None:
            return self._attach_failure(result, workspace, pr, repo_root)
        if result.status is CIStatus.NEVER_STARTED:
            return CIStatus.NEVER_STARTED
        if result.full_logs or _ASKED_MARK in result.failure_summary:
            return CIStatus.FAILING
        return self._attach_failure(result, workspace, pr, repo_root)

    def _attach_failure(
        self, result: CIRunResult, workspace: Workspace, pr: OpenPullRequest, repo_root: Path
    ) -> CIStatus:
        """Fetched once per failing commit: the logs do not change after the run.

        Returns the verdict the read settles. A commit every one of whose
        failing checks GitHub refused to run is NEVER_STARTED, not FAILING, and
        files the workspace's `CI refused:` card; a commit mixing one refusal
        with one genuine failure stays FAILING, because the code was judged on
        the one that ran.

        A `GitHubReadError` while asking about the jobs leaves the verdict
        FAILING: a GitHub hiccup must become silence, never a verdict nothing
        retries. Silence is also not an answer, so no read that did not answer
        is marked as one — see `_ASKED_MARK`.
        """
        names = [check_name(check) for check in failing_checks(pr.checks)]
        logs = failure_logs(repo_root, pr.checks)
        summary = f"{len(names)} failing check(s): {', '.join(names)}"
        if logs.errors:
            summary += ". No log for: " + "; ".join(logs.errors)
            logger.warning(
                "CI logs for %s @ %s incomplete: %s",
                pr.head,
                pr.head_sha[:12],
                "; ".join(logs.errors),
            )
        status, asked, messages = self._judge_refusal(workspace, pr, repo_root, logs)
        if status is CIStatus.NEVER_STARTED:
            summary = (
                f"{len(names)} failing check(s): {', '.join(names)}. GitHub refused to run "
                f"{'it' if len(messages) == 1 else 'them'}: {'; '.join(messages)}"
            )
        elif not logs.text and asked:
            # Nothing ran that left a log, and GitHub has been asked whether it
            # refused these checks AND answered. Recording that is what stops the
            # next poll paying for the same three reads (criterion 10); recording
            # it for a read that did not answer would make a refusal GitHub is
            # still publishing permanent, because the bound then refuses every
            # later poll the read that would correct it.
            summary += f" {_ASKED_MARK}"
        result.failure_summary = summary
        result.full_logs = logs.text or None
        return status

    def _judge_refusal(
        self,
        workspace: Workspace,
        pr: OpenPullRequest,
        repo_root: Path,
        logs: FailureLogs,
    ) -> tuple[CIStatus, bool, list[str]]:
        """Ask GitHub whether it refused this commit's failing checks, once.

        Returns the verdict, whether GitHub *answered*, and the failure-level
        messages it gave. Files the workspace's card and records the commit's
        judgment, so the two callers — a PR a ticket publishes and one nobody
        does — cannot reach different answers about one commit.

        A `GitHubReadError` while asking about the jobs leaves the verdict
        FAILING: a GitHub hiccup must become silence, never a verdict nothing
        retries. Silence is not an answer, so nothing is recorded for it and the
        next poll asks again.
        """
        asked = not logs.unanswered
        try:
            refused = refused_checks(repo_root, pr.checks, logs)
        except GitHubReadError as exc:
            logger.warning(
                "Could not tell whether GitHub refused %s @ %s: %s", pr.head, pr.head_sha[:12], exc
            )
            refused = {}
            asked = False
        status = rollup(pr.checks, refused=tuple(refused))
        messages = list(dict.fromkeys(m for ms in refused.values() for m in ms))
        refused_runs = [check for check in failing_checks(pr.checks) if check_key(check) in refused]
        if status is CIStatus.NEVER_STARTED:
            self._file_refusal_card(workspace, pr, repo_root, refused_runs, messages)
        if asked:
            # By commit, because `ci_run_results` belongs to a ticket and the
            # Checks column lists every open PR (`ci_commit_refusals`). Recorded
            # for a clean "no" too: that is the answer that keeps an unowned
            # failing PR from being asked about on every poll for ever.
            ci_commit_refusals.record(
                self.session,
                workspace,
                head_sha=pr.head_sha,
                pr_number=pr.number,
                refused=status is CIStatus.NEVER_STARTED,
                checks=[check_name(check) for check in refused_runs],
                messages=messages,
            )
        return status, asked, messages

    def observe_commit(self, workspace: Workspace, pr: OpenPullRequest) -> CIStatus:
        """Judge an open pull request no ticket publishes, and act on a refusal.

        The CI poll observes only the PRs a ticket publishes, because a fix turn
        needs a ticket to run in. A refusal needs none: it is an account fact
        about a commit, the card it raises is the workspace's, and the Checks
        column lists every open PR — 7 of the 8 open loregarden PRs on
        2027-01-01 sit on branches no ticket publishes, and every one of them
        rendered red `Failing` for a job GitHub never ran.

        Costs nothing for a PR that is green, pending or already judged: one
        judgment per commit, recorded so the next poll does not repeat it.
        """
        status = rollup(pr.checks)
        captured_log = False
        if status is CIStatus.FAILING and not ci_commit_refusals.judgment(
            self.session, workspace, pr.head_sha
        ):
            repo_root = resolve_workspace_root(workspace)
            logs = failure_logs(repo_root, pr.checks)
            captured_log = bool(logs.text)
            status, _, _ = self._judge_refusal(workspace, pr, repo_root, logs)
        elif status is CIStatus.FAILING:
            judged = ci_commit_refusals.judgment(self.session, workspace, pr.head_sha)
            status = CIStatus.NEVER_STARTED if judged and judged.refused else status
        if _a_step_ran(status, pr.checks, captured_log=captured_log):
            close_refused_cards(
                self.session, workspace, reason="a check run reached its first step"
            )
        return status

    def _file_refusal_card(
        self,
        workspace: Workspace,
        pr: OpenPullRequest,
        repo_root: Path,
        refused_runs: list[GhCheck],
        messages: list[str],
    ) -> None:
        """Raise the workspace's one `CI refused:` card, naming the account action.

        ``refused_runs`` are the check runs themselves, not their names: two runs
        on one commit can share a name, and the card must link the run GitHub
        actually refused.
        """
        owner, repo = _owner_repo(pr.url)
        details_url = next(
            (check.details_url or check.target_url for check in refused_runs),
            "",
        )
        file_refused_card(
            self.session,
            workspace,
            Refusal(
                pr_number=pr.number,
                checks=[check_name(check) for check in refused_runs],
                messages=messages,
                owner=owner,
                repo=repo,
                owner_is_organization=owner_is_organization(repo_root, owner, repo),
                details_url=details_url,
            ),
        )

    def settle_attempts(
        self, ticket: Ticket, latest: CIRunResult, *, repo_root: Path, branch: str
    ) -> list[AutoFixAttempt]:
        """Close every running attempt on ``ticket`` that ``latest`` decides."""
        settled: list[AutoFixAttempt] = []
        for attempt in self.attempts(ticket.id):
            if attempt.status not in _IN_FLIGHT:
                continue
            origin = self.session.get(CIRunResult, attempt.ci_run_result_id)
            verdict = self._verdict(ticket, attempt, origin, latest, repo_root, branch)
            if verdict is None:
                continue
            attempt.status, attempt.result_summary = verdict
            attempt.completed_at = _now()
            self.session.add(attempt)
            settled.append(attempt)
            log = logger.info if attempt.status is AutoFixStatus.SUCCEEDED else logger.warning
            log("CI auto-fix %s on %s: %s", attempt.status.value, ticket.external_id, verdict[1])
        if settled:
            self.session.commit()
        return settled

    def _verdict(
        self,
        ticket: Ticket,
        attempt: AutoFixAttempt,
        origin: CIRunResult | None,
        latest: CIRunResult,
        repo_root: Path,
        branch: str,
    ) -> tuple[AutoFixStatus, str] | None:
        failing_sha = origin.head_sha if origin else ""
        if latest.head_sha != failing_sha and latest.status in _SETTLING:
            return (
                _SETTLING[latest.status],
                f"CI {latest.status.value} at {latest.head_sha[:12]} after the fix",
            )
        if ticket.state is TicketState.BLOCKED:
            first = (ticket.blocking_issues or "no reason recorded").strip().splitlines()[0]
            return AutoFixStatus.FAILED, f"the fix turn blocked: {first}"
        if ticket.state is TicketState.WONT_DO:
            return AutoFixStatus.FAILED, "the ticket was abandoned during the fix"
        if (
            ticket.state is TicketState.DONE
            and attempt.status is AutoFixStatus.RUNNING
            and not carries_tip(repo_root, failing_sha, rev(repo_root, f"refs/heads/{branch}"))
        ):
            return AutoFixStatus.FAILED, "the fix turn finished without a new commit"
        return None

    def trigger_auto_fix(
        self,
        ticket: Ticket,
        result: CIRunResult,
        *,
        branch: str,
        repo_root: Path,
        manual: bool,
    ) -> AutoFixOutcome:
        """Dispatch one fix turn for ``result``, or say why not.

        ``manual`` is a person asking (the API): it may retry a commit that
        already had its attempt, and its refusals go back to that person rather
        than into the attempt history.
        """
        refusal = self._precheck(ticket, result, manual=manual, branch=branch, repo_root=repo_root)
        if refusal is not None:
            return self._refuse(ticket, result, refusal[0], refusal[1], record=not manual)
        own = resolve_ticket_branch(ticket)
        if branch != own:
            # A tree root: its turn runs on its own branch, so that branch
            # takes what the PR holds first. `publish_tree` folds it back.
            synced = take_integration_branch(repo_root, own=own, integration=branch)
            if not synced.ok:
                return self._refuse(
                    ticket,
                    result,
                    AutoFixRefusal.BRANCH_SYNC_FAILED,
                    synced.detail,
                    record=not manual,
                )

        attempt = self._new_attempt(ticket, result, AutoFixStatus.PENDING, None)
        number, limit = attempt.attempt_number, settings.ci_retry_limit
        reason = (
            f"CI failed on {branch} at {result.head_sha[:12]} ({result.failure_summary}); "
            f"reopened for fix attempt {number} of {limit}."
        )
        dispatch = dispatch_ci_fix(
            self.session,
            ticket,
            brief=_brief(result, branch, own, number, limit),
            reason=reason,
            evidence={
                "pr_number": result.pr_number,
                "head_sha": result.head_sha,
                "attempt": number,
                "ci_run_result_id": result.id,
            },
        )
        if not dispatch.ok:
            attempt.status = AutoFixStatus.REFUSED
            attempt.result_summary = dispatch.detail
            attempt.completed_at = _now()
            self.session.add(attempt)
            self.session.commit()
            logger.warning(
                "CI auto-fix for %s not dispatched: %s", ticket.external_id, dispatch.detail
            )
            return AutoFixOutcome(attempt, AutoFixRefusal.DISPATCH_FAILED, dispatch.detail)
        attempt.status = AutoFixStatus.RUNNING
        self.session.add(attempt)
        self.session.commit()
        return AutoFixOutcome(attempt)

    def _precheck(
        self,
        ticket: Ticket,
        result: CIRunResult,
        *,
        manual: bool,
        branch: str,
        repo_root: Path,
    ) -> tuple[AutoFixRefusal, str] | None:
        if not settings.ci_enabled:
            return AutoFixRefusal.DISABLED, "CI auto-fix is turned off (ci_enabled)"
        if result.status is CIStatus.NEVER_STARTED:
            # Before NOT_FAILING, and apart from it: NOT_FAILING is in `_QUIET`,
            # so reusing it would report a refusal by saying nothing at all.
            return (
                AutoFixRefusal.NEVER_STARTED,
                f"GitHub refused to run this commit's jobs, so there is nothing to fix and no "
                f"retry that can pass: {result.failure_summary or 'no reason was recorded'}",
            )
        if result.status is not CIStatus.FAILING:
            return AutoFixRefusal.NOT_FAILING, f"CI is {result.status.value}, not failing"
        attempts = self.attempts(ticket.id)
        if not manual and any(a.ci_run_result_id == result.id for a in attempts):
            return AutoFixRefusal.ALREADY_ATTEMPTED, "this commit has already had its attempt"
        if any(a.status in _IN_FLIGHT for a in attempts):
            return AutoFixRefusal.IN_FLIGHT, "a fix attempt is already running"
        if ticket.state is not TicketState.DONE:
            return (
                AutoFixRefusal.TICKET_NOT_DONE,
                f"the ticket is {ticket.state.value}; its own workflow publishes the next commit",
            )
        if self.charged_attempts(ticket.id) >= settings.ci_retry_limit:
            return (
                AutoFixRefusal.BUDGET_SPENT,
                f"CI is still failing on {branch} at {result.head_sha[:12]} after "
                f"{settings.ci_retry_limit} fix attempt(s) ({result.failure_summary}). "
                "Fix it on the branch and requeue.",
            )
        reachable = _reachable_branches(self.session, ticket)
        if branch not in reachable:
            return (
                AutoFixRefusal.UNREACHABLE_BRANCH,
                f"{branch} is not a branch a repair turn on this ticket can reach "
                f"({' or '.join(reachable)}). Fix it on the branch by hand.",
            )
        tip = rev(repo_root, f"refs/heads/{branch}")
        moved = carries_tip(repo_root, result.head_sha, tip) if tip else f"{branch} is missing"
        if moved:
            return (
                AutoFixRefusal.HEAD_MOVED,
                f"the pull request's head is not the local {branch} or a publish of it "
                f"({moved}); a fix built here would not apply to it",
            )
        return None

    def _refuse(
        self,
        ticket: Ticket,
        result: CIRunResult,
        refusal: AutoFixRefusal,
        detail: str,
        *,
        record: bool,
    ) -> AutoFixOutcome:
        if not record or refusal in _QUIET:
            return AutoFixOutcome(None, refusal, detail)
        attempt = self._new_attempt(ticket, result, AutoFixStatus.REFUSED, detail)
        logger.warning("CI auto-fix for %s refused: %s", ticket.external_id, detail)
        if refusal is AutoFixRefusal.BUDGET_SPENT:
            blocked = block_for_ci(self.session, ticket, detail)
            if not blocked.ok:
                logger.warning(
                    "Could not block %s for its failing CI: %s",
                    ticket.external_id,
                    blocked.detail,
                )
        return AutoFixOutcome(attempt, refusal, detail)

    def _new_attempt(
        self,
        ticket: Ticket,
        result: CIRunResult,
        status: AutoFixStatus,
        summary: str | None,
    ) -> AutoFixAttempt:
        attempt = AutoFixAttempt(
            ci_run_result_id=result.id,
            attempt_number=self.charged_attempts(ticket.id) + 1,
            status=status,
            result_summary=summary,
            completed_at=_now() if status is AutoFixStatus.REFUSED else None,
        )
        self.session.add(attempt)
        self.session.commit()
        self.session.refresh(attempt)
        return attempt

    # -- Operator actions ----------------------------------------------------

    def trigger_latest(self, ticket: Ticket) -> AutoFixOutcome:
        """A person asking for a fix turn on the ticket's latest CI result."""
        return self._on_latest(
            ticket,
            lambda result, branch, repo_root: self.trigger_auto_fix(
                ticket, result, branch=branch, repo_root=repo_root, manual=True
            ),
        )

    def withheld(self, ticket: Ticket) -> str | None:
        """Why the loop is not fixing the latest failing result; None when nothing fails
        or the next poll would dispatch.

        The automatic path writes no attempt for an expected refusal (`_QUIET`), so
        without this the CI panel showed a failing PR and no word on why nothing ran.
        """
        latest = self.latest_result(ticket.id)
        if latest is None or latest.status not in (CIStatus.FAILING, CIStatus.NEVER_STARTED):
            return None

        def dry_run(result: CIRunResult, branch: str, repo_root: Path) -> AutoFixOutcome:
            refusal = self._precheck(
                ticket, result, manual=False, branch=branch, repo_root=repo_root
            )
            return AutoFixOutcome(None, *refusal) if refusal else AutoFixOutcome(None)

        outcome = self._on_latest(ticket, dry_run)
        return None if outcome.dispatched else outcome.detail

    def _on_latest(
        self, ticket: Ticket, act: Callable[[CIRunResult, str, Path], AutoFixOutcome]
    ) -> AutoFixOutcome:
        """``act`` on the latest result, the branch and the repository a fix runs on, or why not."""
        result = self.latest_result(ticket.id)
        if result is None:
            return AutoFixOutcome(None, AutoFixRefusal.NOT_FAILING, "no CI result for this ticket")
        workspace = workspace_for_ticket(self.session, ticket)
        if workspace is None:
            return AutoFixOutcome(
                None, AutoFixRefusal.DISPATCH_FAILED, "the ticket has no workspace"
            )
        repo_root = resolve_workspace_root(workspace)
        if not (repo_root / ".git").exists():
            return AutoFixOutcome(
                None,
                AutoFixRefusal.DISPATCH_FAILED,
                f"the workspace has no repository at {repo_root}",
            )
        try:
            branch, _ = published_branch(repo_root, ticket)
        except TargetBranchError as exc:
            return AutoFixOutcome(None, AutoFixRefusal.UNREACHABLE_BRANCH, str(exc))
        return act(result, branch, repo_root)

    def skip_ci_check(self, ticket_id: str) -> CIRunResult | None:
        """Mark the latest result SKIPPED: a person decided this commit's CI does not gate it."""
        result = self.latest_result(ticket_id)
        if result is None:
            return None
        result.status = CIStatus.SKIPPED
        result.updated_at = _now()
        self.session.add(result)
        self.session.commit()
        logger.warning("CI check skipped by hand for ticket %s at %s", ticket_id, result.head_sha)
        return result

    def prune_logs(self, now: datetime | None = None) -> int:
        """Drop stored logs older than `ci_log_retention_days`. Returns rows pruned."""
        cutoff = (now or _now()) - timedelta(days=settings.ci_log_retention_days)
        rows = self.session.exec(
            select(CIRunResult).where(
                col(CIRunResult.full_logs).is_not(None), col(CIRunResult.updated_at) < cutoff
            )
        ).all()
        for row in rows:
            row.full_logs = None
            self.session.add(row)
        if rows:
            self.session.commit()
        return len(rows)


def _reachable_branches(session: Session, ticket: Ticket) -> tuple[str, ...]:
    """The PR branches a repair turn on ``ticket`` can commit to: its own, and
    its tree's integration branch.

    This asks for ``subtree_root``'s integration branch directly rather than
    going through ``landing_target``, and deliberately skips its
    ``root.id == ticket.id`` check: a root ticket's repair turn may still
    commit to its own tree's integration branch (its children's work lands
    there before the root's own branch takes it), so the root case is not the
    base-branch case `landing_target` treats it as for PR duplication.
    """
    own = resolve_ticket_branch(ticket)
    try:
        return own, integration_branch_for(subtree_root(session, ticket))
    except TargetBranchError:
        return (own,)


def _brief(result: CIRunResult, branch: str, own: str, attempt: int, limit: int) -> str:
    logs = result.full_logs or "(no log could be read; open the checks on the pull request)"
    tree = (
        f"'{branch}' is this tree's integration branch: every child's work, landed. It has "
        f"been merged into this ticket's branch '{own}', so the failing code is here. The "
        "cause may be in any child's work or in how two of them combine. "
        if branch != own
        else ""
    )
    return (
        f"This ticket was done, but CI failed on its pull request #{result.pr_number} "
        f"({result.logs_url}) at {result.head_sha[:12]} on '{branch}'. "
        f"{result.failure_summary}.\n\n"
        f"{tree}"
        f"You are CI fix attempt {attempt} of {limit}. Reproduce the failure locally, fix "
        "its cause on this branch with the smallest change that does it, commit, and report "
        f"`pass`. Landing pushes your commit to '{branch}' and CI runs again. Do not "
        "weaken, skip or delete a check to make it pass. If the failure is not something "
        "this branch caused (an outage, a flaky runner, a secret it cannot see), report "
        "`blocked` and say so.\n\n"
        f"Failed job logs (tail):\n\n{logs}"
    )
