"""Publish a finished root's work to the base (lg-milestone-that-771).

The last leg. Tickets in a tree land on its integration branch (768), and the
branch goes to the base through the workspace's publish chain — push, and then
a PR and auto-merge only if the workspace says so (`tree_open_pr`,
`tree_auto_merge`). One PR per tree rather than one per ticket.

It publishes after every landing on the branch (`tree_publish_scheduler`, 958),
and again when the root completes. Publishing only at completion kept a branch
alive as long as its milestone, weeks against a base taking ~96 commits a week,
and every integration conflict filed was on such a branch (491: 29 commits
unpublished since 09-21).

What is pushed is not the branch's history but one commit cut from the
remote's base tip, fetched for the purpose (`publish_base`), carrying the branch merged into it, signed where the repository signs
(`git_merge_noco.squash_onto`). The PR is the tree's net change, and the
branch's own commits never reach the base. That history can carry unsigned
commits: a ticket branch cut before 782 brought seven back into 491's branch
on 2026-10-14, a PR with them can never merge under a signed-commits rule
(PR #400, superseded by #402 for exactly that), and refusing the push, as this
module did until then, held the tree's every later landing back with them.

The commit is pushed as ``publish/<branch>``, never as the branch: a squash
under the branch's own name was merged into a ticket branch as if it were the
branch, and broke every later merge of the real one (`publish_ref`).

A top-level ticket with no tree is its own root. Nothing lands on an
integration branch for it, because its target is the base, so what it
publishes is its own branch. Before this, it found no integration branch,
skipped, and reached `done` with its work only on a local branch.

The default is push and stop. A workspace that turns the merge step on
(`tree_auto_merge`) hands the PR to the merge queue (lg-milestone-that-967),
which lands it only once the required checks passed on the merged result it
staged on the base's tip — never `gh pr merge --auto`.

Runs once per tip: a root that completes again (a requeue, a re-run) with
nothing new on the branch publishes nothing, and neither does a branch the
base already contains. A failure is recorded on the root ticket and emitted,
never only logged — the tree looked finished, and this is the step that
decides whether it is.

Commits a CI repair turn made on the root's own branch are folded into the
integration branch first, so they are what gets pushed (`root_integration_sync`).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from pathlib import Path

from loregarden.core.event_bus import event_bus
from loregarden.models.domain import (
    EventType,
    MergeQueueAdmission,
    Ticket,
    Workspace,
)
from loregarden.services import merge_queue
from loregarden.services.asserted_not_proven.tree_section import asserted_not_proven_section
from loregarden.services.base_delivery import record_workspace
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.canary_guard import canary_refusal
from loregarden.services.git.git_automation import (
    AutomationResult,
    Enqueue,
    PublishSubject,
    StepResult,
    generated_body,
    publish_branch,
    refresh_open_pr_body,
)
from loregarden.services.git.git_automation_config import (
    base_branch,
    enabled_steps,
    resolve_git_automation,
)
from loregarden.services.git.git_merge_noco import (
    MergeOutcome,
    adds_nothing_to,
    rev,
    squash_onto,
)
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.git.remote_base import fetch_base
from loregarden.services.integration_branch_moves import mover
from loregarden.services.land_verification import VerifyOutcome, land_verifier
from loregarden.services.landing_state import land
from loregarden.services.orchestration_profile import GitAutomationConfig
from loregarden.services.publish_ref import publish_ref_for
from loregarden.services.publish_refusal import (
    FixCoverageRefusal,
    StandingRefusal,
    arm_record_turns,
    coverage_inputs,
    refusal_detail,
    refusal_from,
    remember_refusal,
    standing_detail,
    standing_refusal,
)
from loregarden.services.root_integration_sync import fold_root_branch
from loregarden.services.target_branch import integration_branch_for, subtree_root
from loregarden.services.tree_fix_section import tree_fix_section
from loregarden.services.tree_publish_claims import record_cut
from loregarden.services.tree_ux_section import (
    TreeUxSection,
    close_missing_ux_answers,
    report_missing_ux_answers,
    tree_ux_section,
)
from loregarden.services.work_landed import work_is_on
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session

logger = logging.getLogger(__name__)

_PR_NUMBER = re.compile(r"/pull/(\d+)/?$")


@dataclass(frozen=True)
class PublishOutcome:
    ok: bool
    branch: str
    tip: str = ""
    pr_url: str = ""
    detail: str = ""
    #: Nothing to do: not a root, no branch to publish, a tip the base
    #: already contains, or a tip already published.
    skipped: bool = False
    #: The chain step that failed (`push`, `open_pr`, `auto_merge`), or "" when
    #: the publish failed before the chain ran. Every step before it succeeded.
    failed_step: str = ""
    #: Whose stale fix-coverage record refused this publish, when one did
    #: (`publish_refusal`). The card is composed from this rather than from
    #: `detail`, so it can name the ticket, the field and the value.
    refusal: FixCoverageRefusal | None = None
    #: The verification that refused the cut, when one ran: whether anything was
    #: judged, and what a repair turn is shown.
    verdict: VerifyOutcome | None = None
    #: The paths that conflict with the base, when that is why nothing was cut.
    conflicted_files: tuple[str, ...] = ()
    #: The publish raised before it could answer; nothing was judged.
    crashed: bool = False


def publish_tree(session: Session, ticket: Ticket, workspace: Workspace) -> PublishOutcome:
    """Push the work ``ticket`` roots, if it is a root and the tip is new."""
    refused = canary_refusal(session, ticket, writer="publish_tree")
    if refused is not None:
        return PublishOutcome(ok=False, branch="", detail=refused)
    return _publish(session, ticket, workspace)


def _publish(session: Session, ticket: Ticket, workspace: Workspace) -> PublishOutcome:
    """`publish_tree` for a ticket that may publish."""
    repo_root = resolve_workspace_root(workspace)
    if subtree_root(session, ticket).id != ticket.id or not (repo_root / ".git").exists():
        return PublishOutcome(ok=True, branch="", skipped=True)
    base = base_branch(workspace)
    integration = integration_branch_for(ticket)
    folded = fold_root_branch(
        repo_root,
        ticket,
        integration,
        move=mover(
            session,
            workspace,
            writer="publish_tree.fold",
            why=f"fold the root's own commits into {integration} before publishing",
            repo_root=repo_root,
        ),
    )
    if folded is not None and not folded.ok:
        failed = PublishOutcome(
            ok=False,
            branch=integration,
            detail=f"the root's branch could not be folded into {integration}: {folded.detail}",
        )
        _emit(session, ticket, base, failed)
        return failed
    branch, tip = published_branch(repo_root, ticket)
    if not tip:
        return PublishOutcome(ok=True, branch=branch, skipped=True)
    if ticket.landed_branch == branch and ticket.landed_sha == tip:
        return _refresh_description(
            session, repo_root, ticket, workspace, branch=branch, tip=tip, base=base
        )

    config = resolve_git_automation(workspace, ticket)
    chain = tree_chain(config)
    base_sha, already_there, failure = _base_holding(repo_root, tip, base, chain)
    if failure:
        failed = PublishOutcome(ok=False, branch=branch, tip=tip, detail=failure)
        _emit(session, ticket, base, failed)
        return failed
    if already_there:
        # A ticket that committed nothing, or work the base took by a route
        # ancestry CAN see. A push would publish a branch with nothing on it,
        # and its PR would be empty. The tree's work is on the base, so its
        # landings are recorded there, the same conclusion the equal-tree arm
        # below reaches by comparing trees (lg-carry-product-3394).
        return _settled_on_base(
            session,
            ticket,
            workspace,
            branch=branch,
            tip=tip,
            base=base,
            why=f"{base} already holds every commit of {branch}",
        )
    nothing_new = _nothing_to_publish(
        session, repo_root, ticket, workspace, branch=branch, tip=tip, base=base, base_sha=base_sha
    )
    if nothing_new is not None:
        return nothing_new
    inputs = coverage_inputs(session, ticket, workspace, branch=branch)
    held = standing_refusal(
        session, ticket, branch=branch, base_sha=base_sha, tip=tip, inputs=inputs
    )
    if held is not None:
        return _refused_already(session, ticket, workspace, held, base=base)
    return _cut_and_publish(
        session,
        repo_root,
        ticket,
        workspace,
        branch=branch,
        tip=tip,
        base=base,
        base_sha=base_sha,
        chain=chain,
        inputs=inputs,
    )


def _refused_already(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    held: StandingRefusal,
    *,
    base: str,
) -> PublishOutcome:
    """Report a refusal that still stands, having cut nothing.

    A failing fix-coverage check does not change its mind, so until one of
    (base_sha, tip, inputs_digest) moves there is nothing a fresh candidate could
    say that the last one did not. Seven cuts were taken on 2026-12-24 for one
    answer. The turns are armed again, because the record is still unfixed and
    the previous turn may have been spent or never consumed.
    """
    logger.info(
        "Not cutting %s: its last cut %s was refused and nothing it depends on has moved",
        held.branch,
        held.tip[:12],
    )
    arm_record_turns(session, ticket, workspace, held.refusal, branch=held.branch)
    failed = PublishOutcome(
        ok=False,
        branch=held.branch,
        tip=held.tip,
        detail=standing_detail(held),
        refusal=held.refusal,
    )
    _emit(session, ticket, base, failed)
    return failed


def _cut_and_publish(
    session: Session,
    repo_root: Path,
    ticket: Ticket,
    workspace: Workspace,
    *,
    branch: str,
    tip: str,
    base: str,
    base_sha: str,
    chain: GitAutomationConfig,
    inputs: str,
) -> PublishOutcome:
    """Cut the commit, verify it, and run the chain over it: the publish itself.

    Everything above this in `_publish` decides *whether* to publish; this is
    what publishing is.
    """
    prepared = _prepare(
        session, repo_root, ticket, branch=branch, base_sha=base_sha, tip=tip, config=chain
    )
    record_cut(session, ticket.id, leased=prepared.leased, cut=prepared.subject.head)
    verdict = _verify_cut(session, ticket, workspace, prepared)
    stale = _fix_coverage_refusal(
        session,
        ticket,
        workspace,
        verdict,
        branch=branch,
        base_sha=base_sha,
        tip=tip,
        inputs=inputs,
    )
    refused = prepared.failure or _refusal(session, ticket, verdict, branch=branch)
    if refused:
        failed = PublishOutcome(
            ok=False,
            branch=branch,
            tip=tip,
            detail=refused,
            refusal=stale,
            verdict=verdict[1] if verdict else None,
            conflicted_files=prepared.conflicted_files,
        )
        _emit(session, ticket, base, failed)
        return failed
    superseded = _publish_ref_moved_past(
        repo_root, branch, leased=prepared.leased, cut=prepared.subject.head
    )
    if superseded:
        return _superseded(session, ticket, branch=branch, tip=tip, base=base, why=superseded)
    taken = _taken_while_verifying(
        session,
        repo_root,
        ticket,
        workspace,
        branch=branch,
        tip=tip,
        base=base,
        base_sha=base_sha,
        chain=chain,
    )
    if taken is not None:
        return taken
    enqueue = _enqueue_into_queue(
        session, ticket, workspace, branch=branch, subject=prepared.subject, tip=tip, base=base
    )
    result = publish_branch(repo_root, prepared.subject, chain, enqueue)
    if not result.ok and result.failure is not None and result.failure.step == "push":
        # The ref moved between the re-read above and the push itself, so the
        # lease did its job and git refused us. Not a publish failure: a card
        # here sends a person to republish a tree the winner already published
        # correctly (AC10).
        outran = _publish_ref_moved_past(
            repo_root, branch, leased=prepared.leased, cut=prepared.subject.head
        )
        if outran:
            return _superseded(session, ticket, branch=branch, tip=tip, base=base, why=outran)
    if result.ok and result.pr_url:
        _settle_ux_card(session, ticket, prepared.section, result.pr_url)
    outcome = PublishOutcome(
        ok=result.ok,
        branch=branch,
        tip=tip,
        pr_url=result.pr_url,
        detail=_detail(result),
        skipped=not result.steps,
        failed_step=result.failure.step if result.failure else "",
    )
    if result.ok and result.steps:
        land(session, ticket, sha=tip, branch=branch, source=branch, target=base, verdict=verdict)
        logger.info("Published %s at %s for %s", branch, tip[:12], ticket.external_id)
    _emit(session, ticket, base, outcome)
    return outcome


def _nothing_to_publish(
    session: Session,
    repo_root: Path,
    ticket: Ticket,
    workspace: Workspace,
    *,
    branch: str,
    tip: str,
    base: str,
    base_sha: str,
) -> PublishOutcome | None:
    """The outcome for a candidate whose tree is already the base tip's, or None to publish.

    Ancestry cannot see work the base took by another route — a hand merge, or
    this branch's own squash-merged PR — so `_base_holding` says "not there"
    while every change is in fact there. The cut would then be a commit whose
    tree equals the base tip's: an empty PR that burns a full CI run and holds
    the queue's head slot (#1406, #1437). Nothing is cut, pushed or enqueued;
    the tree's landings are recorded against the base tip instead, which is
    where their work is.

    Undecided (git failed, or the merge conflicts) is not "empty": the publish
    goes on and reports the conflict in its own words.
    """
    verdict = adds_nothing_to(repo_root, base_sha, tip)
    if not verdict.decided:
        if verdict.detail:
            logger.warning(
                "Could not tell whether %s adds anything to %s: %s",
                branch,
                base[:12],
                verdict.detail,
            )
        return None
    if not verdict.empty:
        return None
    return _settled_on_base(
        session,
        ticket,
        workspace,
        branch=branch,
        tip=tip,
        base=base,
        why=(
            f"{branch} adds nothing to {base}: its merge onto {base_sha[:12]} has that "
            f"commit's own tree {verdict.tree[:12]}"
        ),
    )


def _taken_while_verifying(
    session: Session,
    repo_root: Path,
    ticket: Ticket,
    workspace: Workspace,
    *,
    branch: str,
    tip: str,
    base: str,
    base_sha: str,
    chain: GitAutomationConfig,
) -> PublishOutcome | None:
    """`_nothing_to_publish`, asked again of the base as it stands after verification.

    The first answer is about the base fetched when the publish began, and the
    cut's verification can wait in line for host capacity for half an hour or
    more. 817's waited while #1505, its own earlier PR, merged, then pushed and
    enqueued #1508 with an empty diff against the base it targets
    (lg-monitor-escalations-3432). A base that has not moved is not asked again.
    """
    current, failure = publish_base(repo_root, base, chain)
    if failure:
        # the queue's staging asks the same question of the tip it cuts onto
        logger.warning("Could not re-read %s after verifying %s: %s", base, branch, failure)
        return None
    if not current or current == base_sha:
        return None
    return _nothing_to_publish(
        session, repo_root, ticket, workspace, branch=branch, tip=tip, base=base, base_sha=current
    )


def _superseded(
    session: Session,
    ticket: Ticket,
    *,
    branch: str,
    tip: str,
    base: str,
    why: str,
) -> PublishOutcome:
    """End a landing the publish ref has moved past: push nothing, move nothing, card nothing.

    `skipped=True` and `ok=True`, because the tree IS published — by the landing
    that won — and `report_publish_failure` would otherwise file "`<branch>` was
    not pushed... Publish again", sending a person to republish a tree that is
    already correct (lg-milestone-that-3350).
    """
    outcome = PublishOutcome(ok=True, branch=branch, tip=tip, skipped=True, detail=why)
    logger.warning("Published nothing for %s: %s", ticket.external_id, why)
    _emit(session, ticket, base, outcome)
    return outcome


def _settled_on_base(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    *,
    branch: str,
    tip: str,
    base: str,
    why: str,
) -> PublishOutcome:
    """Publish nothing, and record where the tree's work already is.

    Both arms that conclude "the base has this work" end here, because both owe
    the same two things: the holdings written, and a sentence saying so. The
    `already_there` arm used to return a bare ``skipped=True`` with no detail
    and no record, which reads exactly like "nothing happened" and left every
    ticket in the tree unsettleable on the done ledger — `record_delivery`
    refuses them while the pipeline landing is still reachable, and nothing
    else ever wrote the holding (lg-carry-product-3394).
    """
    recorded = record_workspace(session, workspace)
    detail = f"{why}, so no commit was cut, no PR opened and nothing enqueued; {recorded} landing(s) recorded on the base"
    outcome = PublishOutcome(ok=True, branch=branch, tip=tip, skipped=True, detail=detail)
    logger.info("Published nothing for %s: %s", ticket.external_id, detail)
    _emit(session, ticket, base, outcome)
    return outcome


def _refresh_description(
    session: Session,
    repo_root: Path,
    ticket: Ticket,
    workspace: Workspace,
    *,
    branch: str,
    tip: str,
    base: str,
) -> PublishOutcome:
    """A tip already published: nothing to push, but bring its PR's description up to date.

    UX answers, fix coverage and asserted-not-proven claims recorded after the
    publish otherwise never reach the PR (lg-carry-product-817's UX check failed
    three times on an empty section the ticket had answered). A tip the base
    already holds has no open PR to refresh.
    """
    chain = tree_chain(resolve_git_automation(workspace, ticket))
    if "open_pr" not in enabled_steps(chain):
        return PublishOutcome(ok=True, branch=branch, tip=tip, skipped=True)
    base_sha, already_there, failure = _base_holding(repo_root, tip, base, chain)
    if failure:
        return PublishOutcome(ok=True, branch=branch, tip=tip, skipped=True, detail=failure)
    if already_there:
        # The same conclusion `_publish`'s own `already_there` arm reaches, and
        # it owes the same record: the base has this tree's work, so its
        # landings are written against the base commit carrying them. Returning
        # a bare `skipped=True` here left every ticket in the tree reading
        # "landed, not on main" with nothing that would ever change it —
        # lor-what-new-65 sat there after its tree's publish merged as 786be473,
        # because this arm, not the one below, is where a re-landed root lands
        # once `landed_sha` already equals the tip (lg-carry-product-3394 again).
        return _settled_on_base(
            session,
            ticket,
            workspace,
            branch=branch,
            tip=tip,
            base=base,
            why=f"{base} already holds every commit of {branch}",
        )
    prepared = _prepare(
        session, repo_root, ticket, branch=branch, base_sha=base_sha, tip=tip, config=chain
    )
    if prepared.failure:
        failed = PublishOutcome(ok=False, branch=branch, tip=tip, detail=prepared.failure)
        _emit(session, ticket, base, failed)
        return failed
    step, pr_url = refresh_open_pr_body(repo_root, prepared.subject)
    if step.ok and pr_url:
        _settle_ux_card(session, ticket, prepared.section, pr_url)
    return PublishOutcome(
        ok=step.ok,
        branch=branch,
        tip=tip,
        pr_url=pr_url,
        detail=step.detail,
        skipped=True,
        failed_step="" if step.ok else step.step,
    )


@dataclass(frozen=True)
class _Prepared:
    """What to publish, or why it cannot be: the PR's subject and UX section."""

    subject: PublishSubject
    section: TreeUxSection = TreeUxSection()
    failure: str = ""
    conflicted_files: tuple[str, ...] = ()

    @property
    def leased(self) -> str | None:
        """What the publish ref held before the cut; None when it could not be read."""
        return self.subject.lease


def _prepare(
    session: Session,
    repo_root: Path,
    ticket: Ticket,
    *,
    branch: str,
    base_sha: str,
    tip: str,
    config: GitAutomationConfig,
) -> _Prepared:
    """Cut the commit to publish, and describe it, user-facing surfaces and fix coverage included."""
    subject = _subject(ticket, branch)
    if "push" not in enabled_steps(config):
        return _Prepared(subject)
    # Read BEFORE the cut: the ~30 minute verification sits between here and the
    # push, and a lease read after it is satisfied by whatever a second landing
    # put there meanwhile (lg-milestone-that-3350).
    lease = read_publish_lease(repo_root, branch)
    cut = squash_onto(repo_root, base_sha, tip, message=subject.commit_message)
    if not cut.ok:
        return _Prepared(
            subject,
            failure=_cut_failure(branch, config, cut),
            conflicted_files=tuple(cut.conflicted_files),
        )
    try:
        section = tree_ux_section(
            session,
            repo_root,
            ticket,
            branch=branch,
            base_sha=base_sha,
            head_sha=cut.sha,
            tip=tip,
        )
    except RuntimeError as exc:
        return _Prepared(
            subject, failure=f"could not tell which user-facing files {branch} changes: {exc}"
        )
    fixes = tree_fix_section(session, ticket, branch=branch)
    unproven = asserted_not_proven_section(session, ticket, branch=branch, repo_root=repo_root)
    body = generated_body(subject.pr_body + section.text + fixes + unproven)
    return _Prepared(
        replace(
            subject,
            branch=publish_ref_for(branch),
            head=cut.sha,
            pr_body=body,
            refresh_body=True,
            lease=lease,
        ),
        section=section,
    )


def _verify_cut(
    session: Session, ticket: Ticket, workspace: Workspace, prepared: _Prepared
) -> tuple[str, VerifyOutcome] | None:
    """The land verification, run on the cut itself, or None when nothing was cut.

    Every landing on the branch was verified against the branch as it stood, but
    the cut is the branch merged onto the base's tip, a tree nobody had run:
    #1261 published `integration/lg-construction-view-2892` with a module that
    imported `services.ticket_detail_view` after main had moved it to
    `services/tickets/`, two clean merges each correct on its own, and every
    server shard of its merge-queue run failed at import. The cut is what the PR
    carries, so it is what is verified, with the PR's own fix-coverage section
    proved against it too (`fix_coverage_proof`). The verdict is the receipt
    `landing_state.land` files with the publish.
    """
    head = prepared.subject.head
    if prepared.failure or not head:
        return None
    return head, land_verifier(session, ticket, workspace, fix_coverage=prepared.subject.pr_body)(
        head
    )


def _refusal(
    session: Session, ticket: Ticket, verdict: tuple[str, VerifyOutcome] | None, *, branch: str
) -> str:
    """Why the cut must not be pushed, or "". A refusal files the publish card."""
    if verdict is None or verdict[1].ok:
        return ""
    head, outcome = verdict
    return refusal_detail(session, ticket, outcome, branch=branch, head=head)


def _fix_coverage_refusal(
    session: Session,
    ticket: Ticket,
    workspace: Workspace,
    verdict: tuple[str, VerifyOutcome] | None,
    *,
    branch: str,
    base_sha: str,
    tip: str,
    inputs: str,
) -> FixCoverageRefusal | None:
    """Remember and route a refusal a done ticket's fix-coverage record caused.

    Recorded against (base_sha, tip, inputs_digest) so the next pass cuts
    nothing while they hold, and routed to the ticket that owes each record —
    both the things `publish_tree` did not do, and both already built for the
    landing path (`publish_refusal`).
    """
    if verdict is None:
        return None
    stale = refusal_from(verdict[1])
    if stale is None:
        return None
    remember_refusal(
        session,
        ticket,
        branch=branch,
        base_sha=base_sha,
        tip=tip,
        inputs=inputs,
        refusal=stale,
    )
    arm_record_turns(session, ticket, workspace, stale, branch=branch)
    return stale


def _enqueue_into_queue(
    session: Session,
    root: Ticket,
    workspace: Workspace,
    *,
    branch: str,
    subject: PublishSubject,
    tip: str,
    base: str,
) -> Enqueue:
    """The chain's merge step for a tree: admit its PR to the merge queue (973).

    The candidate is the integration branch's tip — the work — not the cut the
    push published: the queue cuts it onto the base again whenever the base
    moves, and the PR's head follows. Already queued for this exact tip is
    success; any other refusal fails the step with the queue's own reason.
    """

    def enqueue(pr_url: str) -> StepResult:
        number = pull_request_number(pr_url)
        admission = merge_queue.enqueue(
            session,
            root,
            workspace,
            merge_queue.Candidate(
                pr_number=number,
                pr_url=pr_url,
                pr_head_branch=subject.branch,
                source_branch=branch,
                head_sha=tip,
                # The cut this push published: the PR's head, and the only one
                # of the two the remote has (lg-carry-product-3277).
                pr_head_sha=subject.head,
                base_branch=base,
            ),
        )
        ok = admission.admitted or admission.outcome is MergeQueueAdmission.DUPLICATE_HEAD
        return StepResult("auto_merge", ok, f"merge queue: {admission.detail}")

    return enqueue


def pull_request_number(pr_url: str) -> int:
    """The number at the end of a pull request URL; 0 when it names none."""
    match = _PR_NUMBER.search(pr_url)
    return int(match.group(1)) if match else 0


def _settle_ux_card(session: Session, root: Ticket, section: TreeUxSection, pr_url: str) -> None:
    """Name the tickets the PR's UX section lacks answers from, or close the card."""
    if section.missing:
        report_missing_ux_answers(session, root, section.missing, pr_url)
    else:
        close_missing_ux_answers(session, root)


def _emit(session: Session, ticket: Ticket, base: str, outcome: PublishOutcome) -> None:
    event_bus.publish(
        session,
        EventType.TICKET_LANDED,
        workspace_id=ticket.workspace_id,
        ticket_id=ticket.id,
        payload={
            "ok": outcome.ok,
            "branch": outcome.branch,
            "target": base,
            "landed_sha": outcome.tip if outcome.ok else "",
            "pr_url": outcome.pr_url,
            "published": True,
            "skipped": "already_published" if outcome.skipped else "",
            "detail": outcome.detail,
        },
    )


def published_branch(repo_root: Path, root: Ticket) -> tuple[str, str]:
    """The branch a root publishes, and its tip ("" when it has none).

    The integration branch when the root has a tree on one, else its own.
    """
    integration = integration_branch_for(root)
    tip = rev(repo_root, f"refs/heads/{integration}")
    if tip:
        return integration, tip
    own = resolve_ticket_branch(root)
    return own, rev(repo_root, f"refs/heads/{own}")


def _base_holding(
    repo_root: Path, tip: str, base_branch: str, config: GitAutomationConfig
) -> tuple[str, bool, str]:
    """The base tip to cut from, whether it already holds ``tip``, and why not ("" when known)."""
    base_sha, failure = publish_base(repo_root, base_branch, config)
    if failure:
        return "", False, failure
    try:
        return base_sha, work_is_on(repo_root, tip, base_sha), ""
    except RuntimeError as exc:
        return base_sha, False, str(exc)


def publish_base(repo_root: Path, base_branch: str, config: GitAutomationConfig) -> tuple[str, str]:
    """The base tip to cut the publish from, and why it could not be read ("" when it was).

    A chain that pushes cuts from the remote's base, fetched now: the PR merges
    into that, not into whatever the checkout last pulled. The primary
    checkout's `main` sat at f05dce1d while the remote took #661 and #733, and
    lg-external-harness-463's cut from it conflicted with the base its PR
    targets (#692) though the branch itself merged the remote's base cleanly.
    A chain that never pushes has no remote to answer to, and cuts nothing.
    """
    if "push" not in enabled_steps(config):
        return rev(repo_root, f"refs/heads/{base_branch}"), ""
    tip, failure = fetch_base(repo_root, base_branch)
    if failure:
        return "", f"cannot cut the publish: {failure}"
    return tip, ""


def read_publish_lease(repo_root: Path, branch: str) -> str | None:
    """What the remote holds on ``publish/<branch>`` right now: the value a push leases on.

    Read from the remote, not a tracking ref, and read BEFORE the cut: that is
    the whole point. `push_commit_as` without a lease reads the remote
    microseconds before it pushes, so its lease is satisfied by whatever a second
    landing pushed in the half hour its own cut spent verifying, and the later of
    two landings always won whatever it was carrying (lg-milestone-that-3350).

    Three answers, and the difference between the last two is the trap:

    - a sha: the ref holds that commit;
    - ``""``: the ref is genuinely absent, which every first publish of a tree
      finds, and `--force-with-lease=<ref>:` leases on exactly that;
    - ``None``: the read FAILED, said at WARNING. Not ``""`` — that would lease
      on absence, and git refuses such a push against a ref that holds
      something, so a failed read would refuse every publish of a tree that has
      published before. None hands the lease back to `push_commit_as`'s own
      fresh read, which is how the push behaved before any lease was passed.
    """
    ref = f"refs/heads/{publish_ref_for(branch)}"
    listed = run_git(
        ["ls-remote", "origin", ref],
        cwd=str(repo_root),
        check=False,
        capture_output=True,
        text=True,
    )
    if listed.returncode != 0:
        reason = (listed.stderr or listed.stdout or "").strip()
        logger.warning(
            "Could not read %s to lease this publish of %s on it: %s; the push reads the remote "
            "itself instead",
            ref,
            branch,
            reason,
        )
        return None
    fields = listed.stdout.split()
    return fields[0] if fields else ""


def _publish_ref_moved_past(repo_root: Path, branch: str, *, leased: str | None, cut: str) -> str:
    """Why this landing can no longer ship, or "" when it still can.

    Two values this landing may legitimately find on its publish ref: what it
    read there before it cut, and the commit it cut. Anything else is another
    landing of the same ticket having published while this one verified, and
    pushing over it would reset the PR's head to a tree that landing had already
    superseded — on 2026-12-15 a tree with neither of the test fixes that were
    blocking the landing (lg-milestone-that-3350).

    The comparison is against what this landing RECORDED, never "my cut is not
    the publish tip": nothing is pushed until the verification passes, so a cut
    that is not the tip is what every honest landing in flight looks like.
    Undecidable — the read failed at cut time, or fails now — is not superseded:
    the push's own lease is still in front of the clobber.
    """
    if leased is None:
        return ""
    held = read_publish_lease(repo_root, branch)
    if held is None or held in (leased, cut):
        return ""
    return (
        f"{publish_ref_for(branch)} holds {held[:12]}, which is neither "
        f"{leased[:12] or 'the absent ref'} — what this landing leased before it cut — nor its "
        f"own cut {cut[:12]}: another landing of this ticket published while this one verified, "
        "so nothing was pushed and the ref was not moved"
    )


def tree_chain(config: GitAutomationConfig) -> GitAutomationConfig:
    """``config`` with the tree switches folded into the PR and merge steps."""
    return config.model_copy(
        update={
            "open_pr": config.open_pr or config.tree_open_pr,
            "auto_merge": config.auto_merge or config.tree_auto_merge,
        }
    )


def _cut_failure(branch: str, config: GitAutomationConfig, cut: MergeOutcome) -> str:
    """Why the commit to publish could not be cut, and what clears it."""
    base = config.base_branch
    if cut.conflicted:
        return (
            f"{branch} conflicts with {base} in {', '.join(cut.conflicted_files)}, so no "
            f"commit could be cut from {base} to publish it. It publishes once the branch "
            f"takes {base}: the integration sweep gives the conflict a merge turn."
        )
    return f"could not cut the commit that publishes {branch} onto {base}: {cut.detail}"


def _subject(ticket: Ticket, branch: str) -> PublishSubject:
    title = f"{ticket.external_id}: {ticket.title}"
    return PublishSubject(
        branch=branch,
        commit_message=title,
        pr_title=title,
        pr_body="\n".join(
            [
                ticket.description.strip() or "_No description._",
                "",
                f"- Ticket: `{ticket.external_id}`",
                f"- Branch: `{branch}`",
                "",
                "_Opened by the Loregarden orchestrator, and updated each time work lands on "
                "the branch._",
            ]
        ),
    )


def _detail(result: AutomationResult) -> str:
    failure = result.failure
    if failure is not None:
        return f"{failure.step} failed: {failure.detail}"
    return "; ".join(f"{step.step}: {step.detail}" for step in result.steps)
