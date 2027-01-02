"""One ticket, one land-verify: the landing claim on `TicketLandingClaim`.

The publish claim guards the publish; the cost is spent one step ABOVE it. On
2026-12-25 the control plane's background `land_ticket` (uv run, pid 75188) was
35 minutes into its land-verify in
`/Volumes/lg-scratch/tmp/loregarden-land-verify-e7da8hrv` when its launcher
wrapper reported "exited with code 144 - no .rc file". The retry was not
refused: it queued a second heavy slot for the same tree — "Gates land-verify
a64ae8e45546 ... queued at place 3 in line. Expected to start in about 35m" —
on a host whose starvation had already killed nine publish cuts of
`integration/lg-carry-product-817` (lg-carry-product-3534).

So the claim is taken at the top of `land_ticket`, before
`ensure_integration_branch`, before `land_verifier`, and a long way before
`land_verification._holding`'s `acquire_gate_capacity` (land_verification.py:994)
— the instant the 35-minute queue is joined and the instant the cost is
committed.

Every refusal test here has a CONTROL beside it that runs the same fixture with
no claim row and asserts the landing DOES reach the verifier. Without that
control, a take placed too low — or a `land_ticket` that refuses everything —
passes the whole file.
"""

from __future__ import annotations

import logging
import os
from unittest import mock

import pytest
from loregarden.models.domain import TicketLandingClaim, TreePublishClaim
from loregarden.services import land_ticket as land_ticket_module
from loregarden.services import land_verification as land_verification_module
from loregarden.services import landing_claims, process_claims
from loregarden.services import tree_publish_claims as tree_publish_claims_module
from loregarden.services.land_ticket import land_ticket
from loregarden.services.landing_claims import holding_the_landing
from loregarden.services.tree_publish_claims import drop_claim, write_claim
from sqlmodel import Session
from tests.landing_claim_helpers import (
    D2_REFUSAL,
    DEAD_PID,
    LIVE_OTHER_PID,
    claim_rows,
    d1_refusal,
    d3_takeover,
    foreign_claim,
)
from tests.tree_publish_helpers import (
    clear_process_state,
    make_workspace,
    tree_with_child_branch,
)
from tests.worktree_helpers import commit_on, git, make_repo, make_tree_ticket

#: Push only. The PR and merge steps need `gh` and the queue, and the landing
#: claim is above all three.
PUSH_ONLY = {"commit": True, "push": True, "open_pr": False}


@pytest.fixture(scope="module", autouse=True)
def _templates_built(tmp_path_factory, schema_template):
    """Build the repository and schema templates before any test's own setup wants them.

    A once-per-process build otherwise lands on whichever test ran first and
    charges it the whole cost — 2.25 s of setup on the first test here, measured
    — crossing the per-test ceiling for something none of the others pay. Only
    function-scoped setup is counted against that ceiling
    (`tests/slow_test_ceiling.py`), so a module-scoped build is the right home.
    """
    assert schema_template.exists()
    make_repo(tmp_path_factory.mktemp("repo-template"))


@pytest.fixture(autouse=True)
def _fresh_process_state():
    """`clear_process_state` must reset the LANDING registry too.

    Deliberately the shared helper and not `landing_claims.reset_process_state`
    directly: trap 4 of the plan is that a helper resetting only the publish
    registry lets these suites pollute each other, and the only way a test can
    hold that edit in place is to depend on it.
    """
    clear_process_state()
    yield
    clear_process_state()


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    """A repository with no remote: nothing here pushes.

    `repo_with_remote` copies a bare `origin` beside the project on every test,
    and the landing claim is two steps above the publish that would need it.
    """
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "landing-claim")


@pytest.fixture(name="tree")
def tree_fixture(session, workspace, repo):
    """A milestone and a child with one commit on its branch, nothing landed yet.

    The child is what lands: `land_ticket` on a root returns
    `LandSkip.BASE_TARGET` before any of the work the claim guards.
    """
    return tree_with_child_branch(session, workspace, repo, chain=PUSH_ONLY)


@pytest.fixture(name="spies")
def spies_fixture():
    """The two places the cost is committed, watched and never run.

    `land_verifier` is the factory `land_ticket` calls; `acquire_gate_capacity`
    is the 35-minute queue itself, reached from inside the verifier it returns.
    A refusal that is above the claim's whole point touches neither.
    """
    with (
        mock.patch.object(
            land_ticket_module, "land_verifier", wraps=land_ticket_module.land_verifier
        ) as verifier,
        mock.patch.object(
            land_verification_module,
            "acquire_gate_capacity",
            wraps=land_verification_module.acquire_gate_capacity,
        ) as capacity,
    ):
        yield verifier, capacity


# --- AC1: the second landing is refused above the queue and above the tests ---------------


def test_a_landing_reaches_the_verifier_when_no_claim_is_held(session, workspace, tree, spies):
    """AC1's control, and it has to come first.

    Every assertion below is "the verifier was NOT reached". That is also true of
    a fixture that could never reach it — an unbuilt branch, a missing repo, a
    `land_ticket` that refuses everything — so this test is what gives the
    others their meaning.
    """
    _, child, _ = tree
    verifier, _ = spies

    result = land_ticket(session, child, workspace)

    assert result.ok, result.detail
    assert verifier.call_count == 1, "the fixture never reaches the land verifier"


def test_a_second_landing_is_refused_before_it_queues_or_tests(session, workspace, tree, spies):
    """AC1. The refusal happens above `ensure_integration_branch` and above the suite.

    A take placed inside `_land` — after the merge, the tips read or the
    `commit-tree` — still refuses, and still spends the thirty-five minutes this
    ticket is about. So the assertion is not only `ok=False`: it is that neither
    the verifier nor `acquire_gate_capacity` was reached at all.
    """
    _, child, _ = tree
    verifier, capacity = spies
    _, started_at = foreign_claim(session, child, workspace, pid=LIVE_OTHER_PID)

    result = land_ticket(session, child, workspace)

    assert result.ok is False
    assert result.detail == d1_refusal(LIVE_OTHER_PID, started_at)
    assert verifier.call_count == 0, "the refused landing built a land verifier"
    assert capacity.call_count == 0, "the refused landing queued for host capacity"


def test_a_refused_landing_moves_no_ref_and_records_no_sha(session, workspace, tree, repo):
    """AC1. Refused means nothing happened, not "happened and reported ok=False".

    A guard that returns the refusal after the merge passes the string tests and
    leaves the target moved, which is the one state nothing downstream checks.
    """
    _, child, target = tree
    before = git(repo, "rev-parse", f"refs/heads/{target}").stdout.strip()
    foreign_claim(session, child, workspace, pid=LIVE_OTHER_PID)

    result = land_ticket(session, child, workspace)

    assert result.ok is False
    assert git(repo, "rev-parse", f"refs/heads/{target}").stdout.strip() == before
    assert result.landed_sha == ""


def test_the_refusal_names_the_holder_and_the_instant_to_seconds(session, workspace, tree):
    """AC1/AC6. The two facts, at the resolution D1 fixes.

    Asserted as one whole string rather than `str(pid) in detail`: a detail that
    merely mentions the pid passes a containment check while saying nothing a
    person can act on, and microsecond `started_at` is a different answer to
    "since when" than the seconds D1 asks for.
    """
    _, child, _ = tree
    _, started_at = foreign_claim(session, child, workspace, pid=LIVE_OTHER_PID)

    result = land_ticket(session, child, workspace)

    assert result.detail == d1_refusal(LIVE_OTHER_PID, started_at)
    assert started_at.isoformat(timespec="seconds") in result.detail
    assert str(started_at.microsecond) not in result.detail.split("started ")[1]


def test_a_refused_take_writes_nothing_to_the_holders_row(session, workspace, tree):
    """AC1. A refusal that stamps the row first reports zero seconds every time.

    The refusal's whole value is how long the holder has held it, so a take that
    touches `started_at` before refusing destroys the one fact it is reporting.
    """
    _, child, _ = tree
    _, started_at = foreign_claim(session, child, workspace, pid=LIVE_OTHER_PID, label="cli")

    assert land_ticket(session, child, workspace).ok is False

    [row] = claim_rows(session)
    assert row.started_at == started_at
    assert row.holder_pid == LIVE_OTHER_PID
    assert row.holder_label == "cli"


def test_the_claim_is_dropped_when_the_landing_ends_so_the_next_one_runs(
    session, workspace, tree, spies
):
    """AC1's other half: a lock nothing releases is a wedge, not a lock.

    A take that never drops passes every refusal test above and stops the ticket
    from ever landing again — and because the server's pid outlives the landing,
    the row it leaves is never stale enough to steal.
    """
    _, child, _ = tree
    verifier, _ = spies

    first = land_ticket(session, child, workspace)
    second = land_ticket(session, child, workspace)

    assert first.ok, first.detail
    assert second.ok, second.detail
    assert claim_rows(session) == [], "the claim outlived the landing that took it"
    assert verifier.call_count == 2, "the re-land was refused by its own predecessor's row"


def test_a_landing_that_raises_still_drops_its_claim(session, workspace, tree):
    """AC1. The same wedge reached by the path that does not return normally."""
    _, child, _ = tree

    with mock.patch.object(
        land_ticket_module, "land_verifier", side_effect=RuntimeError("verifier died")
    ):
        with pytest.raises(RuntimeError, match="verifier died"):
            land_ticket(session, child, workspace)

    assert claim_rows(session) == []


# --- AC2: the row refuses, across processes ------------------------------------------------


def test_a_claim_written_by_another_process_refuses_a_landing_here(session, workspace, tree):
    """AC2. Committed on one session, refused on another: the table is the lock.

    An in-process map alone answers only for the server. The 2026-12-25 pair was
    a background `uv run` and a `loregarden-cli.sh mcp call`, two processes with
    no memory in common, so a guard built on `_HELD_HERE` alone would have
    refused neither.
    """
    _, child, _ = tree
    _, started_at = foreign_claim(session, child, workspace, pid=LIVE_OTHER_PID)

    with Session(session.get_bind()) as other_process:
        reread = other_process.get(child.__class__, child.id)
        result = land_ticket(other_process, reread, workspace)

    assert result.ok is False
    assert result.detail == d1_refusal(LIVE_OTHER_PID, started_at)


def test_the_claim_row_outlives_no_landing_it_guards(session, workspace, tree):
    """AC2. The cross-process record is written, not only remembered.

    A registry that refuses correctly from memory and never writes the row
    passes AC1 entirely and answers nothing for the other process.
    """
    _, child, _ = tree
    seen: list[int] = []
    # Bound BEFORE the patch: reading it off the module inside the side effect
    # would find the mock and recurse until the interpreter gives up.
    real_verifier = land_ticket_module.land_verifier

    def read_the_row(*args, **kwargs):
        with Session(session.get_bind()) as watcher:
            row = watcher.get(TicketLandingClaim, child.id)
            seen.append(row.holder_pid if row is not None else -1)
        return real_verifier(*args, **kwargs)

    with mock.patch.object(land_ticket_module, "land_verifier", side_effect=read_the_row):
        assert land_ticket(session, child, workspace).ok

    assert seen == [os.getpid()], "no other process could read this landing's claim"


# --- AC3: a dead holder is taken over, and the takeover is logged --------------------------


def test_a_claim_whose_process_is_gone_is_taken_over_and_logged(
    session, workspace, tree, spies, caplog
):
    """AC3. A crash mid-landing must not wedge a ticket's landings for good.

    A lock nothing can break is strictly worse than the state it guards: the
    2026-12-25 host had nine dead publish cuts behind it, and a landing claim
    that refused a dead pid's row would add the ticket itself to that list.
    """
    _, child, _ = tree
    verifier, _ = spies
    _, started_at = foreign_claim(session, child, workspace, pid=DEAD_PID)

    with caplog.at_level(logging.WARNING):
        result = land_ticket(session, child, workspace)

    assert result.ok, result.detail
    assert verifier.call_count == 1, "the stolen claim landed nothing"
    assert d3_takeover(child.id, DEAD_PID, started_at) in [r.getMessage() for r in caplog.records]
    stolen = [r for r in caplog.records if str(DEAD_PID) in r.getMessage()]
    assert all(r.levelno == logging.WARNING for r in stolen), [r.levelname for r in stolen]


def test_a_takeover_is_absent_from_the_landing_payload(session, workspace, tree, caplog):
    """AC3/AC6. The takeover is a log line, never a key a reader has to handle.

    `payload()` is shared with the `TICKET_LANDED` event, so a `landing_held`
    key present on a successful landing changes that event's shape for every
    consumer to say nothing.
    """
    _, child, _ = tree
    foreign_claim(session, child, workspace, pid=DEAD_PID)

    with caplog.at_level(logging.WARNING):
        result = land_ticket(session, child, workspace)

    assert result.ok, result.detail
    assert "landing_held" not in result.payload()
    assert result.landing_held is None


def test_a_claim_whose_pid_is_alive_is_never_taken_over(session, workspace, tree):
    """AC3's boundary: liveness must actually be consulted.

    A take that reads the row's AGE instead — or steals unconditionally — passes
    the takeover test above and reopens the entire defect.
    """
    _, child, _ = tree
    foreign_claim(session, child, workspace, pid=LIVE_OTHER_PID)

    assert land_ticket(session, child, workspace).ok is False

    [row] = claim_rows(session)
    assert row.holder_pid == LIVE_OTHER_PID, "the live holder's row was replaced"


# --- AC4: only the launcher died -----------------------------------------------------------


def test_a_retry_whose_launcher_died_reports_the_landing_still_in_progress(
    session, workspace, tree, spies
):
    """AC4. The 2026-12-25 retry exactly: the wrapper reported code 144, the child ran on.

    D4 is deliberate — the same D1 sentence, because nothing the operator can do
    differs between "the landing is running" and "the landing is running and its
    launcher is gone". The pid on the row is what answers both, and it is alive.
    """
    _, child, _ = tree
    verifier, capacity = spies
    _, started_at = foreign_claim(
        session, child, workspace, pid=LIVE_OTHER_PID, label="land_ticket · launcher gone"
    )

    result = land_ticket(session, child, workspace)

    assert result.detail == d1_refusal(LIVE_OTHER_PID, started_at)
    assert verifier.call_count == 0 and capacity.call_count == 0


def test_the_holder_label_never_changes_the_refusal(session, workspace, tree):
    """AC4/AC6/D4. One wording for both cases, and the label is not part of it.

    `holder_label` is the legibility affordance on the row; the pid and
    `started_at` are the contract. A refusal that folds the label into its
    sentence gives the launcher-died retry a different string from an ordinary
    one whenever the labels differ — the second wording D4 decided against — and
    makes the refusal unparseable by anything that matched the first.
    """
    _, child, _ = tree
    _, started_at = foreign_claim(
        session, child, workspace, pid=LIVE_OTHER_PID, label="land_ticket · launcher gone"
    )

    result = land_ticket(session, child, workspace)

    assert result.detail == d1_refusal(LIVE_OTHER_PID, started_at)
    assert "launcher gone" not in result.detail


# --- AC5: different tickets do not block each other ------------------------------------------


def test_another_tickets_landing_in_the_same_tree_is_not_blocked(
    session, workspace, repo, tree, spies
):
    """AC5. The key is the ticket, not the tree.

    Keyed on `root_id` — the publish claim's key, and the obvious thing to copy —
    one child's landing would lock out every sibling's, serialising a whole
    milestone behind whichever child landed first. Two children of ONE root, so
    a per-root key fails this and a per-ticket key passes.
    """
    ms, held_child, _ = tree
    verifier, _ = spies
    sibling = make_tree_ticket(session, workspace, "ms-c2", parent=ms)
    git(repo, "branch", sibling.branch, "main")
    commit_on(repo, sibling.branch, "c2.txt", "sibling work\n")
    foreign_claim(session, held_child, workspace, pid=LIVE_OTHER_PID)

    result = land_ticket(session, sibling, workspace)

    assert result.ok, result.detail
    assert verifier.call_count == 1, "a sibling's claim blocked this landing"
    assert {row.ticket_id for row in claim_rows(session)} == {held_child.id}


# --- AC6: the unknown-holder arm ------------------------------------------------------------


def test_a_claim_taken_and_dropped_under_every_read_names_no_pid(session, workspace, tree):
    """AC6/D2. The arm that must NOT invent a holder.

    Driven through the public take: `pid_alive` replaces the row it was asked
    about, so every steal loses the row it read and the take runs out of reads
    with nothing it can name. D2 names no pid on purpose — `HOLDER_UNKNOWN` is 0,
    and "pid 0" would send a person looking for a process POSIX never gives out.
    """
    _, child, _ = tree
    foreign_claim(session, child, workspace, pid=LIVE_OTHER_PID)

    def replace_the_row(_pid: int, *args, **kwargs) -> bool:
        """The holder drops its claim and another landing takes one, under each read.

        False, so the read's verdict is "this holder is gone, steal the row it
        read" — and the row it read is the one this side effect has just
        replaced, so the delete matches nothing, the take answers `ROW_CHANGED`
        and reads again. Two reads later there is nothing it can name. Returning
        True instead would name the live pid and render D1, which is the right
        answer to a different question.
        """
        with Session(session.get_bind()) as churn:
            row = churn.get(TicketLandingClaim, child.id)
            if row is not None:
                churn.delete(row)
                churn.commit()
            churn.add(
                TicketLandingClaim(
                    ticket_id=child.id, workspace_id=workspace.id, holder_pid=LIVE_OTHER_PID
                )
            )
            churn.commit()
        return False

    with mock.patch.object(process_claims, "pid_alive", side_effect=replace_the_row):
        result = land_ticket(session, child, workspace)

    assert result.ok is False
    assert result.detail == D2_REFUSAL
    assert str(process_claims.HOLDER_UNKNOWN) not in result.detail


def test_the_publish_refusal_still_reads_as_a_publish(session, workspace, tree):
    """AC6's guard on the extraction: the publish's OWN wording is unchanged.

    One parameterized registry renders both refusals, so a single `what` noun —
    or a shared consequence clause — would quietly reword the publish claim's
    refusal into the landing's ("queued for nothing and started no tests" for a
    step that cuts a commit). Byte-for-byte, from the published text.
    """
    ms, _, _ = tree
    with Session(session.get_bind()) as writer:
        writer.add(
            TreePublishClaim(root_id=ms.id, workspace_id=workspace.id, server_pid=LIVE_OTHER_PID)
        )
        writer.commit()
    session.expire_all()
    row = session.get(TreePublishClaim, ms.id)

    refused = write_claim(session, ms.id, workspace.id)

    assert refused is not None
    assert refused.detail == (
        f"a publish of this tree is already running under pid {LIVE_OTHER_PID}, started "
        f"{row.started_at.isoformat(timespec='seconds')}; this landing cut nothing"
    )


# --- AC8: two registries, one root, one process ----------------------------------------------


def test_a_roots_landing_claim_and_its_publish_claim_answer_only_for_themselves(
    session, workspace, tree
):
    """AC8. For a root, `ticket.id` and `root_id` are the SAME STRING.

    Module-level held/taking maps would have the root's landing mark itself as
    holding the tree's PUBLISH: the landing's exit then clears the marker the
    publish's `drop_claim` and `record_cut` test ownership with, so the publish
    row is never deleted and the tree can never publish again —
    lg-findings-triage-3591 re-created inside the fix for this ticket. Per
    instance, or this is a worse bug than the one it closes.
    """
    ms, _, _ = tree

    with holding_the_landing(session, ms, workspace) as held:
        assert held is None, "the root's own landing claim was refused"
        assert write_claim(session, ms.id, workspace.id) is None, "the publish take was refused"
        assert landing_claims.held_here(ms.id) is True
        assert tree_publish_claims_module.held_here(ms.id) is True

    assert landing_claims.held_here(ms.id) is False
    assert session.get(TicketLandingClaim, ms.id) is None
    assert tree_publish_claims_module.held_here(ms.id) is True, (
        "dropping the landing claim forgot the publish this process is still running"
    )
    assert session.get(TreePublishClaim, ms.id) is not None

    drop_claim(session, ms.id)
    session.expire_all()
    assert session.get(TreePublishClaim, ms.id) is None, "the publish row outlived its publish"


def test_the_other_order_leaves_the_landing_claim_alone(session, workspace, tree):
    """AC8, the other way round: a shared map is wrong in both directions.

    Taking the publish first and dropping it inside the landing's hold must not
    forget the landing, whose claim is what refuses the second land-verify.
    """
    ms, _, _ = tree
    assert write_claim(session, ms.id, workspace.id) is None

    with holding_the_landing(session, ms, workspace) as held:
        assert held is None
        drop_claim(session, ms.id)
        session.expire_all()
        assert session.get(TreePublishClaim, ms.id) is None
        assert landing_claims.held_here(ms.id) is True, (
            "dropping the publish claim forgot the landing that is still running"
        )
        assert session.get(TicketLandingClaim, ms.id) is not None


def test_clear_process_state_resets_the_landing_registry_too(session, workspace, tree):
    """Trap 4. A helper that resets one registry lets these suites pollute each other.

    Not a test of the helper for its own sake: every fixture in this file leans
    on it, so a `clear_process_state` that leaves `_HELD_HERE` set makes the
    NEXT test's take look re-entrant and its drop a no-op — an intermittent red
    in whichever file happens to run after this one.
    """
    ms, _, _ = tree
    with holding_the_landing(session, ms, workspace) as held:
        assert held is None
        assert landing_claims.held_here(ms.id) is True

        clear_process_state()

        assert landing_claims.held_here(ms.id) is False


# --- risk 4: the take runs on the caller's session, and that was measured ---------------------


def test_taking_the_claim_does_not_stall_on_the_callers_write_lock(session, workspace, tree, spies):
    """Risk 4 of the spec, settled the other way round, on a measurement.

    The spec's preference was that the take must not commit the caller's pending
    work, with "a session of the claim's own" as the fallback. Both arms were
    run. The fallback LOSES: `land_ticket` is handed the session a stage is
    using, and the read above the take (`canary_refusal`) autoflushes whatever is
    pending on it, so the caller holds SQLite's one write lock before the take
    runs. A second connection then waits out the 30 s busy timeout and fails the
    landing with `OperationalError: database is locked` — measured at 30.5 s on
    this fixture — and the drop in the `finally` waits again.

    So the take is on the CALLER's session, which is also what the publish claim
    has always done on this same path (spec assumption A4). What that admits is
    narrow and is stated rather than hidden: a landing that fails between the
    take and its own first commit leaves the caller's pending work committed.
    Neither real caller has pending work there — `ticket_ops_tools._land_ticket`
    and `landing._land_unless_blocked` both only read before calling — and this
    test is what fails if the fallback is ever reinstated.
    """
    _, child, _ = tree
    verifier, _ = spies
    # Dirty AND flushed: the state the caller's session is really in by the time
    # the take runs, since `canary_refusal`'s select flushes it.
    child.title = "a title nobody committed"
    session.add(child)
    session.flush()

    result = land_ticket(session, child, workspace)

    assert result.ok, result.detail
    assert verifier.call_count == 1, "the take stalled out on the caller's own write lock"
    assert claim_rows(session) == []
