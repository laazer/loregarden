"""Invariant: no landing verifies a tree the publish ref has moved past.

Two landings of `lg-carry-product-817` ran a minute apart on 2026-12-15 and each
cut its own publish commit. Fifteen minutes later the loser was still verifying,
holding this machine's one heavy slot (3 cpus of a 7-cpu ceiling, 732 seconds in)
ahead of the pre-push suite for the one commit that would have unblocked the same
ticket. Nothing in its path re-read whether the publish ref had moved on since it
cut (lg-milestone-that-3350).

The landing lock (`tree_publish_claims.write_claim`) is why there is no second
landing to find any more, and `publish_tree._publish_ref_moved_past` is why one
that exists anyway — across a process boundary, or after a crash — pushes
nothing. This reads the ledger back and says when a superseded landing is live
regardless.

**The discriminator is the value the landing RECORDED**, `leased_publish_sha`,
never "this run's cut is not the publish tip" — and only when the landing
recorded one: NULL there means the cut-time read failed, which is undecidable
rather than superseded. Measured on the live board at
2026-12-19T00:52Z: the single healthy land-verify lease on the machine held cut
`aa40f234fa8f` while the publish tip and PR #1512's head were both
`099257607bff`. A healthy landing in flight is, by construction, holding a sha
that is not the tip — nothing is pushed until the verification passes — so the
literal predicate names the only landing running, and a repair written from it
releases that landing's capacity lease.

**And releasing a lease is not stopping the work it covers.** The incident needed
`kill` on pids 93117 and 28140. A repair that frees a ledger entry whose process
is still spending 3 cpus leaves admission free to grant them again: a wasted slot
turned into an overcommitted machine, which is worse than the state repaired. So
the release is conditioned on the holder being provably gone, and a live holder's
pid goes in the report for a person to run the kill on.
"""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

from loregarden.core.process_liveness import pid_alive
from loregarden.models.domain import InvariantReentry, Ticket, TreePublishClaim, Workspace
from loregarden.models.domain.docker_tables import DockerLease
from loregarden.models.domain.enums_capacity import DockerLeaseEndReason, DockerLeaseStatus
from loregarden.services.branch_names import resolve_ticket_branch
from loregarden.services.capacity.docker_leases import release_lease
from loregarden.services.capacity.docker_ledger import OCCUPYING
from loregarden.services.git.git_merge_noco import rev
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.invariants import Invariant, Violation
from loregarden.services.land_verify_label import LAND_VERIFY_LABEL_PREFIX
from loregarden.services.publish_ref import publish_ref_for
from loregarden.services.target_branch import integration_branch_for
from loregarden.services.workspace_paths import resolve_workspace_root
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: The prevention test for the guard this invariant watches for re-entry of.
_PREVENTED_BY = (
    "server/tests/test_landing_lock.py::"
    "test_two_concurrent_landings_for_one_ticket_cut_one_publish_commit"
)


def _published_branch(repo_root: Path, root: Ticket) -> str:
    """The branch ``root`` publishes: its tree's integration branch, else its own.

    `publish_tree.published_branch` by the same rule, read here rather than
    imported so the invariant registry's import does not pull the publisher, the
    verifier and the merge queue in behind it.
    """
    integration = integration_branch_for(root)
    if rev(repo_root, f"refs/heads/{integration}"):
        return integration
    return resolve_ticket_branch(root)


def _remote_publish_sha(repo_root: Path, branch: str) -> str | None:
    """What the remote holds on ``publish/<branch>``; None when it could not be read.

    None is not "" — unknown is not absent, and a detector that read a failed
    `ls-remote` as "the ref is gone" would name every live landing during a
    network outage and a repair would free every one of their leases.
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
        logger.warning(
            "Could not read %s, so whether %s's landing was superseded is unknown: %s",
            ref,
            branch,
            (listed.stderr or listed.stdout or "").strip(),
        )
        return None
    fields = listed.stdout.split()
    return fields[0] if fields else ""


def _land_verify_lease(session: Session, root: Ticket) -> DockerLease | None:
    """The land-verify capacity lease this ticket is holding or waiting on.

    Keyed on the ticket as well as the label prefix: a repair that queried the
    prefix alone would release another ticket's healthy landing.
    """
    return session.exec(
        select(DockerLease)
        .where(
            DockerLease.ticket_id == root.id,
            col(DockerLease.status).in_((DockerLeaseStatus.WAITING, *OCCUPYING)),
            col(DockerLease.holder_label).startswith(LAND_VERIFY_LABEL_PREFIX),
        )
        .order_by(col(DockerLease.requested_at).desc())
    ).first()


def _superseded_claim(session: Session, claim: TreePublishClaim) -> Violation | None:
    """``claim`` as a violation, or None when its landing can still ship."""
    if not claim.cut_sha:
        # The row exists from the moment the publish starts; before `_prepare`
        # runs there is no leased value and no cut, and comparing against a ref
        # that holds something names every publish in its first seconds.
        return None
    if claim.leased_publish_sha is None:
        # The cut-time `ls-remote` failed, so there is no value to compare the
        # ref against. Undecidable is not superseded — the same rule
        # `publish_tree._publish_ref_moved_past` applies in-process — and the
        # push's own lease is still in front of the clobber. Read as "" instead,
        # this named every healthy landing on a tree that had published before.
        return None
    root = session.get(Ticket, claim.root_id)
    workspace = session.get(Workspace, claim.workspace_id)
    if root is None or workspace is None:
        logger.warning(
            "Publish claim on %s names no ticket or workspace; leaving it", claim.root_id
        )
        return None
    repo_root = resolve_workspace_root(workspace)
    if not (repo_root / ".git").exists():
        return None
    branch = _published_branch(repo_root, root)
    held = _remote_publish_sha(repo_root, branch)
    if held is None or held in (claim.leased_publish_sha, claim.cut_sha):
        return None
    lease = _land_verify_lease(session, root)
    spending = (
        f"its land-verify lease {lease.id} (pid {lease.holder_pid}) is still held"
        if lease is not None
        else "it holds no land-verify lease"
    )
    return Violation(
        subject_id=claim.root_id,
        ticket_id=claim.root_id,
        entered_at=claim.started_at,
        detail=(
            f"{root.external_id}'s landing under pid {claim.server_pid} cut {claim.cut_sha[:12]} "
            f"against {publish_ref_for(branch)} at "
            f"{claim.leased_publish_sha[:12] or 'an absent ref'}, and the ref now holds "
            f"{held[:12]}: another landing of this ticket published while this one verified, so "
            f"it can never be the PR head. {spending}"
        ),
    )


def superseded_landings(session: Session) -> list[Violation]:
    """Live landings whose publish ref holds neither the sha they leased nor the sha they cut.

    Read-only. A claim row that has not cut yet, a ref that reads the leased
    value, and a ref already holding this landing's own cut (its push won) are
    all healthy and named by none of this.
    """
    violations: list[Violation] = []
    for claim in session.exec(
        select(TreePublishClaim).order_by(col(TreePublishClaim.started_at))
    ).all():
        found = _superseded_claim(session, claim)
        if found is not None:
            violations.append(found)
    return violations


def live_superseded_landing_count(session: Session) -> int:
    """How many live landings are superseded right now. Read-only, repeatable."""
    return len(superseded_landings(session))


def release_superseded_landings(session: Session, violations: list[Violation]) -> int:
    """Hand back the capacity of every superseded landing nothing is still spending.

    Returns how many leases were released. The liveness condition is either
    answer: the lease's own `holder_pid` is gone, or the claim's `server_pid` is.
    With a live holder nothing is released and the violation's detail carries the
    pid, because the ledger saying 3 cpus are free while `pytest` spends them is
    strictly worse than the wasted slot.
    """
    released = 0
    for violation in violations:
        claim = session.get(TreePublishClaim, violation.subject_id)
        root = session.get(Ticket, violation.subject_id)
        if claim is None or root is None:
            continue
        # The world may have moved between detect and repair.
        if _superseded_claim(session, claim) is None:
            continue
        lease = _land_verify_lease(session, root)
        if lease is None:
            continue
        holder_alive = lease.holder_pid is not None and pid_alive(lease.holder_pid)
        if holder_alive and pid_alive(claim.server_pid):
            logger.warning(
                "Leaving %s's superseded land-verify lease %s held: pid %s is still running it. "
                "Releasing it would hand its %s cpus to admission while they are still spent; "
                "kill the process tree first",
                root.external_id,
                lease.id,
                lease.holder_pid,
                lease.cpus,
            )
            continue
        logger.warning(
            "Releasing %s's superseded land-verify lease %s (holder pid %s, claim pid %s): the "
            "publish ref moved past the sha this landing leased, so its tests can never ship",
            root.external_id,
            lease.id,
            lease.holder_pid,
            claim.server_pid,
        )
        if release_lease(session, lease.id, reason=DockerLeaseEndReason.FORCE_RELEASED):
            released += 1
    return released


NO_LANDING_VERIFIES_A_TREE_THE_PUBLISH_REF_MOVED_PAST = Invariant(
    name="no_landing_verifies_a_tree_the_publish_ref_moved_past",
    ticket="lg-milestone-that-3350",
    statement=(
        "every live landing's publish ref still holds either the sha it leased before it cut "
        "or the sha it cut"
    ),
    detect=superseded_landings,
    repair=release_superseded_landings,
    reentry=InvariantReentry.DEFECT,
    prevented_by=_PREVENTED_BY,
    unrepaired_action=(
        "the lease is left held because its process is still running the suite: kill the pid "
        "named in the detail (and its land-verify tmux panes) and the next pass releases the "
        "lease, or force-release the lease once nothing is spending it"
    ),
    since=date(2026, 12, 19),
)
