"""The invariant: no landing verifies a tree the publish ref has moved past.

The detector reads the value each landing RECORDED when it read the publish ref
(`TreePublishClaim.leased_publish_sha`), never "this run's cut is not the publish
tip". Measured on the live board at 2026-12-19T00:52Z: the single healthy
land-verify lease on the machine held cut `aa40f234fa8f` while the publish tip
and PR #1512's head were both `099257607bff`, so the literal predicate names the
only landing running and a repair written from it releases that landing's
capacity lease. A healthy landing in flight is, by construction, holding a sha
that is not the tip — nothing is pushed until the verification passes.

So the first test here is the one that matters: a real in-flight landing, a claim
row and a held land-verify lease with nothing pushed, must return `[]`. Validating
such a detector against an empty database proves nothing.

And releasing a lease is not stopping the work it covers: the incident needed
`kill` on pids 93117 and 28140. A repair that frees a ledger entry whose process
is still spending 3 cpus turns a wasted slot into an overcommitted machine, which
is worse than the state it repairs.
"""

from __future__ import annotations

import os
import subprocess
import sys
from itertools import count
from pathlib import Path

import pytest
from loregarden.models.domain import InvariantReentry, TreePublishClaim
from loregarden.models.domain.docker_tables import DockerLease
from loregarden.models.domain.enums_capacity import (
    CapacityPool,
    DockerFootprint,
    DockerHolderKind,
    DockerLeaseStatus,
)
from loregarden.services.capacity import docker_leases
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.land_verify_label import LAND_VERIFY_TRANSITION
from loregarden.services.publish_ref import publish_ref_for
from loregarden.services.reconciliation import PERIODIC_STEPS
from loregarden.services.superseded_publish_invariant import (
    NO_LANDING_VERIFIES_A_TREE_THE_PUBLISH_REF_MOVED_PAST as MOVED_PAST,
)
from loregarden.services.superseded_publish_invariant import (
    live_superseded_landing_count,
    release_superseded_landings,
    superseded_landings,
)
from loregarden.services.tree_publish_claims import record_cut, write_claim
from sqlmodel import Session
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.tree_publish_helpers import (
    clear_process_state,
    landed_tree,
    make_workspace,
    repo_with_remote,
)
from tests.worktree_helpers import git

#: A pid no process of this test run has: the server that was mid-publish.
DEAD_PID = 2**22 + 17

PUSH_ONLY = {"commit": True, "push": True, "open_pr": False}

#: The prevention test this invariant's guard is proved by (AC8).
PREVENTED_BY = (
    "server/tests/test_landing_lock.py::"
    "test_two_concurrent_landings_for_one_ticket_cut_one_publish_commit"
)


@pytest.fixture(autouse=True)
def _fresh_process_state():
    clear_process_state()
    yield
    clear_process_state()


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "superseded-invariant")


def _sha(repo, ref="HEAD") -> str:
    return git(repo, "rev-parse", ref).stdout.strip()


#: Distinguishes successive `_a_cut` commits. `commit-tree` is a pure function of
#: its tree, parents, message and timestamps, and the timestamps have one-second
#: resolution — so two calls inside one second returned the SAME sha, and a test
#: that moved the publish ref to "another landing's cut" moved it to this
#: landing's own cut, which is a won race and correctly no violation. The whole
#: file then passed or failed on whether a second boundary fell between two lines.
_CUTS = count()


def _a_cut(repo) -> str:
    """A commit cut on the base tip: what a landing verifies and has not pushed.

    Each call is a distinct commit, so two of them are two landings.
    """
    head = _sha(repo, "main")
    made = git(
        repo,
        "commit-tree",
        f"{head}^{{tree}}",
        "-p",
        head,
        "-m",
        f"a cut under verification {next(_CUTS)}",
    )
    return made.stdout.strip()


def _set_publish_ref(repo, branch: str, sha: str) -> None:
    git(repo, "push", "-q", "-f", "origin", f"{sha}:refs/heads/{publish_ref_for(branch)}")


def _in_flight(
    session,
    workspace,
    root,
    branch: str,
    *,
    leased: str,
    cut: str,
    claim_pid: int | None = None,
    lease_pid: int | None = None,
) -> tuple[TreePublishClaim, DockerLease]:
    """A landing in flight: its claim row, and the heavy land-verify lease it holds.

    Nothing is pushed — which is what every honest landing looks like while its
    cut is being verified.
    """
    claim = TreePublishClaim(
        root_id=root.id,
        workspace_id=workspace.id,
        server_pid=os.getpid() if claim_pid is None else claim_pid,
        leased_publish_sha=leased,
        cut_sha=cut,
    )
    session.add(claim)
    session.commit()
    session.refresh(claim)
    reservation = docker_leases.reserve(
        session,
        holder_label=(
            f"gates {LAND_VERIFY_TRANSITION} {cut[:12]} · {workspace.slug} · {root.external_id}"
        ),
        footprint=DockerFootprint.CUSTOM,
        pool=CapacityPool.HOST,
        holder_kind=DockerHolderKind.AD_HOC,
        cpus=3.0,
        memory_mb=8192,
        ticket_id=root.id,
        workspace_id=workspace.id,
        holder_pid=os.getpid() if lease_pid is None else lease_pid,
        ttl_seconds=3000,
    )
    assert reservation.granted, reservation.message
    lease = session.get(DockerLease, reservation.lease_id)
    assert lease.status is DockerLeaseStatus.HELD
    return claim, lease


def _status(session, lease) -> DockerLeaseStatus:
    session.expire_all()
    return session.get(DockerLease, lease.id).status


# --- AC6: the detector names a superseded landing and nothing else -------------------------


def test_a_healthy_in_flight_landing_is_not_a_violation(session, workspace, repo):
    """AC6, and the whole reason the predicate was reworded.

    A claim row, a held heavy land-verify lease, and nothing pushed: the shape
    of every landing on this machine while its cut is verified. A detector
    written as "the cut is not the publish tip" names this row.
    """
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    leased = _sha(repo, "main")
    _set_publish_ref(repo, target, leased)
    _in_flight(session, workspace, ms, target, leased=leased, cut=_a_cut(repo))

    assert superseded_landings(session) == []
    assert live_superseded_landing_count(session) == 0


def test_a_publish_ref_moved_past_the_leased_value_is_exactly_one_violation(
    session, workspace, repo
):
    """AC6. The second landing pushed, so the first can never be the PR head."""
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    leased = _sha(repo, "main")
    _set_publish_ref(repo, target, leased)
    claim, _ = _in_flight(session, workspace, ms, target, leased=leased, cut=_a_cut(repo))
    _set_publish_ref(repo, target, _a_cut(repo))

    [found] = superseded_landings(session)

    assert found.subject_id == ms.id
    assert found.ticket_id == ms.id
    assert found.entered_at == claim.started_at, "entry time decides backlog from re-entry"
    assert live_superseded_landing_count(session) == 1


def test_a_publish_ref_holding_this_landings_own_cut_is_not_a_violation(session, workspace, repo):
    """AC6's second arm. Its push won; the row is a landing that finished, not one that lost.

    A detector comparing only against `leased_publish_sha` names every landing
    the moment its own push lands, in the window before its claim is dropped.
    """
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    cut = _a_cut(repo)
    _in_flight(session, workspace, ms, target, leased=_sha(repo, "main"), cut=cut)
    _set_publish_ref(repo, target, cut)

    assert superseded_landings(session) == []


def test_a_claim_that_has_not_cut_yet_is_not_a_violation(session, workspace, repo):
    """AC6's null case: the row exists from the moment the publish thread starts.

    Before `_prepare` runs there is no leased value and no cut, and comparing ""
    against a publish ref that holds something names every publish in its first
    seconds — including the one that is about to do the right thing.
    """
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    _set_publish_ref(repo, target, _a_cut(repo))
    _in_flight(session, workspace, ms, target, leased="", cut="")

    assert superseded_landings(session) == []


def test_an_empty_database_names_nothing(session):
    """AC6. The case that proves nothing on its own, asserted so it cannot be the only one."""
    assert superseded_landings(session) == []
    assert live_superseded_landing_count(session) == 0


def test_the_count_helper_reads_and_changes_nothing(session, workspace, repo):
    """AC9. The census implement runs against the live database before it repairs anything.

    A "count" that releases, deletes or stamps a row cannot be run to find out
    how bad the state is, which is the only thing it is for.
    """
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    leased = _sha(repo, "main")
    _set_publish_ref(repo, target, leased)
    claim, lease = _in_flight(session, workspace, ms, target, leased=leased, cut=_a_cut(repo))
    _set_publish_ref(repo, target, _a_cut(repo))

    assert live_superseded_landing_count(session) == 1
    assert live_superseded_landing_count(session) == 1, "the count is not repeatable"

    assert _status(session, lease) is DockerLeaseStatus.HELD
    session.expire_all()
    still = session.get(TreePublishClaim, ms.id)
    assert (still.server_pid, still.leased_publish_sha, still.cut_sha) == (
        claim.server_pid,
        claim.leased_publish_sha,
        claim.cut_sha,
    )


# --- AC7: the repair releases only what nothing is spending ---------------------------------


def test_a_superseded_landing_whose_server_is_gone_has_its_lease_released(session, workspace, repo):
    """AC7. The capacity the incident needed back, once nothing is spending it."""
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    leased = _sha(repo, "main")
    _set_publish_ref(repo, target, leased)
    _, lease = _in_flight(
        session,
        workspace,
        ms,
        target,
        leased=leased,
        cut=_a_cut(repo),
        claim_pid=DEAD_PID,
        lease_pid=DEAD_PID,
    )
    _set_publish_ref(repo, target, _a_cut(repo))
    found = superseded_landings(session)

    assert release_superseded_landings(session, found) == 1
    assert _status(session, lease) not in (DockerLeaseStatus.HELD, DockerLeaseStatus.WAITING)


def test_a_superseded_landing_whose_process_is_alive_keeps_its_lease(session, workspace, repo):
    """AC7. A released lease is not a stopped suite.

    The ledger would say the 3 cpus are free while `pytest` still spends them,
    and admission would grant them again — an overcommitted machine, strictly
    worse than the wasted slot being repaired. The pid goes in the report so a
    person can run the kill.
    """
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    leased = _sha(repo, "main")
    _set_publish_ref(repo, target, leased)
    _, lease = _in_flight(session, workspace, ms, target, leased=leased, cut=_a_cut(repo))
    _set_publish_ref(repo, target, _a_cut(repo))
    [found] = superseded_landings(session)

    assert release_superseded_landings(session, [found]) == 0
    assert _status(session, lease) is DockerLeaseStatus.HELD
    assert str(os.getpid()) in found.detail, found.detail
    assert "kill" in MOVED_PAST.unrepaired_action.lower(), MOVED_PAST.unrepaired_action


def test_a_lease_whose_holder_pid_is_gone_is_released_even_with_a_live_claim(
    session, workspace, repo
):
    """AC7. Either liveness answer frees it: "the lease's holder_pid OR the claim's server_pid"."""
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    leased = _sha(repo, "main")
    _set_publish_ref(repo, target, leased)
    _, lease = _in_flight(
        session, workspace, ms, target, leased=leased, cut=_a_cut(repo), lease_pid=DEAD_PID
    )
    _set_publish_ref(repo, target, _a_cut(repo))

    assert release_superseded_landings(session, superseded_landings(session)) == 1
    assert _status(session, lease) is not DockerLeaseStatus.HELD


def test_the_repair_releases_no_lease_of_another_ticket(session, workspace, repo):
    """AC7's blast radius: the label query must be keyed on this ticket, not the prefix alone."""
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    other, _, other_target = landed_tree(
        session, workspace, repo, root_id="ms2", chain=PUSH_ONLY, filename="c2.txt"
    )
    leased = _sha(repo, "main")
    _set_publish_ref(repo, target, leased)
    _in_flight(session, workspace, ms, target, leased=leased, cut=_a_cut(repo), claim_pid=DEAD_PID)
    _, healthy = _in_flight(
        session, workspace, other, other_target, leased="", cut=_a_cut(repo), claim_pid=DEAD_PID
    )
    _set_publish_ref(repo, target, _a_cut(repo))

    release_superseded_landings(session, superseded_landings(session))

    assert _status(session, healthy) is DockerLeaseStatus.HELD


def test_the_repair_is_idempotent(session, workspace, repo):
    """AC7. The reconcile pass runs it every tick; a second pass must repair nothing."""
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    leased = _sha(repo, "main")
    _set_publish_ref(repo, target, leased)
    _in_flight(
        session,
        workspace,
        ms,
        target,
        leased=leased,
        cut=_a_cut(repo),
        claim_pid=DEAD_PID,
        lease_pid=DEAD_PID,
    )
    _set_publish_ref(repo, target, _a_cut(repo))

    assert release_superseded_landings(session, superseded_landings(session)) == 1
    assert release_superseded_landings(session, superseded_landings(session)) == 0


# --- AC8: registered in both places ---------------------------------------------------------


def test_it_is_registered_as_a_defect_and_scheduled_once():
    """AC8. Registering an invariant is two edits, and only one test says so."""
    assert MOVED_PAST in INVARIANTS
    assert MOVED_PAST.reentry is InvariantReentry.DEFECT
    assert [step.name for step in PERIODIC_STEPS].count(MOVED_PAST.name) == 1


def test_it_names_the_concurrency_test_as_its_prevention():
    """AC8. The guard's proof is the landing lock's race test, by path and name."""
    assert MOVED_PAST.prevented_by == PREVENTED_BY
    path, _, name = PREVENTED_BY.partition("::")
    source = OWN_CHECKOUT_ROOT / path
    assert source.is_file(), source
    assert f"def {name}(" in source.read_text()


# --- the import graph (the registry is reached from OrchestrationService) --------------------


#: Imported first in a fresh interpreter, each of these must load. A cycle is an
#: ImportError at whichever boot happens to import one of them first, which no
#: unit test on the detector would ever see. `services.invariants` already
#: reaches `publish_tree`, `landing_status` and `land_verification` through
#: `monitor_escalation`, so "the invariant must not import them" cannot be
#: checked as absence from `sys.modules` — only the cycle can be checked.
IMPORT_FIRST = (
    "loregarden.services.superseded_publish_invariant",
    "loregarden.services.invariant_registry",
    "loregarden.services.land_verify_label",
    "loregarden.services.publish_tree",
)


@pytest.mark.parametrize("module", IMPORT_FIRST)
def test_the_invariant_and_its_publisher_import_in_either_order(module):
    done = subprocess.run(
        [sys.executable, "-c", f"import {module}; import loregarden.services.invariant_registry"],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def test_the_land_verify_label_is_a_leaf_module():
    """Why the constant moved: the invariant needs the label, not the verifier.

    Reading it off `land_verification` would pull the capacity layer and the
    verifier into the registry's own import, which is the edge the plan refused.
    A leaf is a module importing nothing of loregarden's; the test is the source,
    because a later import added here would be invisible otherwise.
    """
    source = Path(__file__).resolve().parents[1] / "loregarden/services/land_verify_label.py"
    assert source.is_file(), source
    offenders = [
        line.strip()
        for line in source.read_text().splitlines()
        if line.startswith(("import ", "from ")) and "loregarden" in line
    ]
    assert offenders == [], offenders


def test_the_verifier_and_the_landing_status_read_the_label_from_the_leaf():
    """One spelling of the lease label, so the detector's query cannot drift from it."""
    services = Path(__file__).resolve().parents[1] / "loregarden/services"
    for name in ("land_verification.py", "landing_status.py"):
        text = (services / name).read_text()
        assert "land_verify_label import" in text, name
        assert 'LAND_VERIFY_TRANSITION = "' not in text, f"{name} re-spells the label"


def test_a_landing_whose_cut_time_read_failed_is_not_a_violation(session, workspace, repo):
    """AC6. A failed `ls-remote` at cut time is "cannot say", not "superseded".

    `read_publish_lease` answers None when the read fails, and AC5 keeps None
    apart from "" because they mean different things. `record_cut` then stores
    that None as "", so the row is indistinguishable from a landing that found
    the ref genuinely absent — and the detector, comparing a ref that holds the
    tree's PREVIOUS publish against "", names a landing that is healthy, in
    flight, and the only one running. Every tree that has published before plus
    one network blip reaches this.
    """
    ms, _, target = landed_tree(session, workspace, repo, chain=PUSH_ONLY)
    previously_published = _a_cut(repo)
    _set_publish_ref(repo, target, previously_published)
    # The claim this landing's own `record_cut` writes when `read_publish_lease`
    # could not read the ref: leased None, a real cut, nothing pushed.
    write_claim(session, ms.id, workspace.id)
    record_cut(session, ms.id, leased=None, cut=_a_cut(repo))

    assert superseded_landings(session) == [], (
        "a landing whose cut-time read failed is undecidable, not superseded: "
        "the push's own lease is still in front of the clobber"
    )
    assert live_superseded_landing_count(session) == 0
