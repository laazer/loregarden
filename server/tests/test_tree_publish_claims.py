"""A tree publish a restart interrupts is published again, and says so.

2026-12-18 00:08:33Z: a follow-main reload ended the server process while
`lg-carry-product-817`'s publish was in land verification (lease
`gates land-verify 06958ce91093`, ended `pid_gone`). Nothing logged the publish
ending, and nothing published the tree again: the publish lived only in an
in-memory set, and the pending card from the 23:52Z push failure stood for the
same tip, so the unpublished-trees sweep read the tree as in front of a person.
PR #1478 stayed on its old head until someone ran `loregarden_land_ticket` by hand.

A publish now records itself in `tree_publish_claims` while it runs; the reload
watcher counts the row (`test_follow_main.py`), and the boot publishes every tree
whose row a dead process left.
"""

from __future__ import annotations

import logging
import os
import threading
from unittest import mock

import pytest
from loregarden import main
from loregarden.models.domain import (
    TreePublishClaim,
    WorkItemType,
)
from loregarden.services import tree_publish_claims, tree_publish_scheduler
from loregarden.services.git import git_automation
from loregarden.services.publish_tree import PublishOutcome
from loregarden.services.self_improve_restart import evaluate_reload_readiness
from loregarden.services.tree_publish_claims import claims_here, write_claim
from loregarden.services.tree_publish_scheduler import (
    resume_interrupted_publishes,
    run_tree_publish,
)
from loregarden.services.unpublished_trees import publish_trees, violations
from sqlmodel import Session, select
from tests.tree_publish_helpers import (
    clear_process_state,
    fake_gh,
    landed_tree,
    make_workspace,
    pending_publish_cards,
    refuse_publish_pushes,
    repo_with_remote,
)
from tests.worktree_helpers import git, make_tree_ticket

#: A pid no process of this test run has: the server that was running the publish.
DEAD_PID = 2**22 + 17


@pytest.fixture(autouse=True)
def _fresh_process_state():
    clear_process_state()
    yield
    clear_process_state()


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(scope="module", autouse=True)
def _repo_template_built(tmp_path_factory):
    """Build the `repo_with_remote` template before any test's own setup wants it.

    `repo_templates.from_template` builds on first use and copies after, so
    whichever test ran first carried the one-off build — 0.9 of the 0.95 seconds
    this module spends in function-scoped setup altogether — and crossed the
    per-test ceiling for a cost none of the others pay. A once-per-process build
    belongs in a scope no single test is charged for (`tests/slow_test_ceiling.py`).
    """
    repo_with_remote(tmp_path_factory.mktemp("repo-template"))


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return repo_with_remote(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    return make_workspace(session, repo, "publish-claims")


def _claims(session) -> list[TreePublishClaim]:
    session.expire_all()
    return list(session.exec(select(TreePublishClaim)).all())


def claimable_tree(session, workspace):
    """A root whose tree can be claimed, without landing anything on it.

    The claim row is keyed on the root's id and touches no git at all, so a test
    whose subject is the row — who holds it, who may steal it, what the drop
    leaves behind — needs a root and nothing else. `landed_tree` runs a real
    `land_ticket` (about 1.4s of git per test, and more on a loaded runner),
    which is the right premise only for the tests below that actually publish.
    """
    return make_tree_ticket(session, workspace, "ms", kind=WorkItemType.MILESTONE)


def _left_by_a_dead_server(session, root, workspace) -> None:
    session.add(TreePublishClaim(root_id=root.id, workspace_id=workspace.id, server_pid=DEAD_PID))
    session.commit()


def test_a_publish_holds_its_claim_while_it_runs_and_drops_it_after(session, workspace):
    """The row is taken and dropped by `publish_and_settle`, not by the thread around it.

    It moved there when the row became the landing lock: the two synchronous
    publishing paths never come through this thread, and a lock only the
    scheduler takes is not a lock (lg-milestone-that-3350). So the observation
    is from inside the publish, which is where the row now lives.
    """
    ms = claimable_tree(session, workspace)
    seen: list[list[tuple[str, int]]] = []

    def publishing(session_arg, root, workspace_arg):
        with Session(tree_publish_scheduler.engine) as inner:
            seen.append([(claim.root_id, claim.server_pid) for claim in claims_here(inner)])
        return PublishOutcome(ok=True, branch="", skipped=True)

    with mock.patch.object(tree_publish_scheduler, "publish_tree", side_effect=publishing):
        run_tree_publish(ms.id, workspace.id)

    assert seen == [[(ms.id, os.getpid())]]
    assert _claims(session) == []


def test_a_publish_that_raises_still_drops_its_claim(session, workspace):
    ms = claimable_tree(session, workspace)

    with mock.patch.object(
        tree_publish_scheduler, "publish_tree", side_effect=RuntimeError("thread died")
    ):
        with pytest.raises(RuntimeError, match="thread died"):
            tree_publish_scheduler.publish_and_settle(session, ms, workspace)

    assert _claims(session) == []


def test_a_running_publish_blocks_the_reload_by_name(session, workspace):
    ms = claimable_tree(session, workspace)
    write_claim(session, ms.id, workspace.id)

    readiness = evaluate_reload_readiness(session, workspace_slug=workspace.slug)

    assert "tree_publishes" in readiness["blockers"]
    assert [p["external_id"] for p in readiness["tree_publishes"]] == [ms.external_id]


def test_a_claim_another_process_left_does_not_hold_this_ones_reload(session, workspace):
    """Only the process running a publish can be killed mid-publish by its own reload."""
    ms = claimable_tree(session, workspace)
    _left_by_a_dead_server(session, ms, workspace)

    readiness = evaluate_reload_readiness(session, workspace_slug=workspace.slug)

    assert "tree_publishes" not in readiness["blockers"]


@pytest.mark.slow(
    reason="it runs two real tree publishes end to end through git and a bare remote — the "
    "first refused by the remote so a card is filed for the tip, the second the boot's resume "
    "of the same tip — and 817's shape IS the sequence, so neither publish can be faked and "
    "the two cannot be split without losing the question"
)
def test_an_interrupted_publish_the_sweep_cannot_see_is_published_again_at_boot(
    session, workspace, repo, caplog
):
    """817's shape: a card filed for this tip, then the retry cut short by a reload."""
    ms, _, branch = landed_tree(session, workspace, repo)
    hook = refuse_publish_pushes(repo)
    with mock.patch.object(git_automation, "_gh", side_effect=fake_gh()):
        assert publish_trees(session, violations(session)) == 1
    assert len(pending_publish_cards(session, ms)) == 1
    hook.unlink()
    # The retry of the same tip was running when the process ended.
    _left_by_a_dead_server(session, ms, workspace)
    clear_process_state()  # a new process: no in-memory card tip, nothing in flight
    assert violations(session) == [], "the card stands for the tip, so the sweep stays off it"

    with (
        caplog.at_level(logging.WARNING, logger=tree_publish_scheduler.__name__),
        mock.patch.object(git_automation, "_gh", side_effect=fake_gh()),
    ):
        assert resume_interrupted_publishes(session) == 1

    session.refresh(ms)
    assert ms.landed_sha == git(repo, "rev-parse", branch).stdout.strip()
    assert pending_publish_cards(session, ms) == []
    assert _claims(session) == []
    [line] = [r for r in caplog.records if "interrupted by a restart" in r.getMessage()]
    assert line.levelno == logging.WARNING
    assert ms.external_id in line.getMessage()
    assert str(DEAD_PID) in line.getMessage()


def test_boot_resumes_interrupted_publishes_before_the_reconcile_pass(session):
    """The sweep in the reconcile pass would see the resumed publish in flight and leave it."""
    order: list[str] = []
    with (
        mock.patch.object(
            main, "resume_interrupted_publishes", side_effect=lambda s: order.append("resume")
        ),
        mock.patch.object(
            main, "reconcile_once", side_effect=lambda s, **_: order.append("reconcile")
        ),
        mock.patch.object(
            main,
            "resume_interrupted_orchestrations",
            side_effect=lambda s: order.append("orchestrations"),
        ),
    ):
        main._recover_previous_boot(session)  # noqa: SLF001

    assert order == ["resume", "reconcile", "orchestrations"]


def test_a_stop_with_a_publish_running_says_the_next_boot_resumes_it(session, workspace, caplog):
    ms = claimable_tree(session, workspace)
    write_claim(session, ms.id, workspace.id)

    with caplog.at_level(logging.WARNING, logger=main.__name__):
        main._note_publishes_cut_short()  # noqa: SLF001

    [line] = [r for r in caplog.records if "tree publish" in r.getMessage()]
    assert ms.id in line.getMessage()
    assert "next boot" in line.getMessage()


def test_a_claim_stolen_from_a_dead_server_is_gone_for_every_session(session, workspace):
    ms = claimable_tree(session, workspace)
    _left_by_a_dead_server(session, ms, workspace)

    assert tree_publish_claims._holder_or_steal(session, ms.id) is None

    with Session(session.get_bind()) as other:
        assert other.get(TreePublishClaim, ms.id) is None


def test_a_claim_this_process_left_behind_is_stolen_rather_than_refusing_every_landing(
    session, workspace, caplog
):
    """2026-12-25: nine `lg-carry-product-817` landings in a row cut nothing.

    Each was refused `ok=True, skipped=True` naming "pid 17754, started
    14:11:16" — which was uvicorn, this server itself, hours older than the
    time on the row. The publish that took the row had ended without dropping
    it (`_release_the_tree`'s rollback arm, or a failure between the take and
    the drop), and `pid_alive` on the *server's* pid can only ever say yes, so
    the tree was wedged for the life of the process. Inside this process the
    question is answerable, so it is asked.
    """
    ms = claimable_tree(session, workspace)
    session.add(TreePublishClaim(root_id=ms.id, workspace_id=workspace.id, server_pid=os.getpid()))
    session.commit()
    assert not tree_publish_claims.held_here(ms.id), "no publish of this tree runs here"

    with caplog.at_level(logging.WARNING, logger=tree_publish_claims.__name__):
        assert write_claim(session, ms.id, workspace.id) is None, "the stale row is not a holder"

    [line] = [r for r in caplog.records if "outlived its publish" in r.getMessage()]
    assert str(os.getpid()) in line.getMessage()
    assert tree_publish_claims.held_here(ms.id), "the retake is this process's claim now"


def test_a_publish_running_here_still_refuses_a_second_landing_of_the_same_tree(session, workspace):
    """The steal above must not reopen the race the lock exists for (lg-milestone-that-3350)."""
    ms = claimable_tree(session, workspace)
    assert write_claim(session, ms.id, workspace.id) is None
    claim = session.get(TreePublishClaim, ms.id)
    assert claim is not None

    held = write_claim(session, ms.id, workspace.id)

    assert held is not None
    assert held.pid == os.getpid()
    assert "already running under pid" in held.detail
    assert claim.started_at.isoformat(timespec="seconds") in held.detail, held.detail


def test_a_drop_the_database_refuses_still_frees_the_tree_for_the_next_landing(session, workspace):
    """The row may survive the drop; the refusal must not."""
    ms = claimable_tree(session, workspace)
    assert write_claim(session, ms.id, workspace.id) is None

    with mock.patch.object(session, "delete", side_effect=RuntimeError("database is locked")):
        with pytest.raises(RuntimeError, match="database is locked"):
            tree_publish_claims.drop_claim(session, ms.id)

    assert not tree_publish_claims.held_here(ms.id)
    assert write_claim(session, ms.id, workspace.id) is None, "the surviving row is stealable"


def test_a_drop_commit_failure_still_frees_the_tree_for_the_next_landing(session, workspace):
    """AC3. A commit failure must clear the marker even when the row survives."""
    ms = claimable_tree(session, workspace)
    assert write_claim(session, ms.id, workspace.id) is None

    def rollback_then_fail():
        session.rollback()
        raise RuntimeError("database is locked")

    with mock.patch.object(session, "commit", side_effect=rollback_then_fail):
        with pytest.raises(RuntimeError, match="database is locked"):
            tree_publish_claims.drop_claim(session, ms.id)

    assert not tree_publish_claims.held_here(ms.id)
    assert write_claim(session, ms.id, workspace.id) is None, "the surviving row is stealable"


def test_a_claim_a_finished_publish_left_does_not_hold_this_process_reload(session, workspace):
    """The row's pid is this server's, so only the in-process record can tell it is stale."""
    ms = claimable_tree(session, workspace)
    session.add(TreePublishClaim(root_id=ms.id, workspace_id=workspace.id, server_pid=os.getpid()))
    session.commit()

    assert claims_here(session) == []
    readiness = evaluate_reload_readiness(session, workspace_slug=workspace.slug)
    assert "tree_publishes" not in readiness["blockers"]


def test_a_second_landing_during_the_take_is_refused_rather_than_handed_the_tree(
    session, workspace
):
    """AC2. The take commits the row before it records the root as held here.

    Two landings of one ticket run on threads of one server process — 2026-12-15
    is exactly that (lg-milestone-that-3350) — and between `_insert_claim`'s
    commit and its `_remember_held` the row is visible naming this pid with
    nothing in the held set. The second landing reads that as the stale row this
    ticket teaches it to steal, deletes the winner's claim, inserts its own, and
    is handed a tree the winner is publishing. Both publishes then cut.
    """
    ms = claimable_tree(session, workspace)
    bind = session.get_bind()
    row_committed = threading.Event()
    second_done = threading.Event()
    remember = tree_publish_claims._remember_held  # noqa: SLF001
    second: list[tree_publish_claims.ClaimHeld | None] = []

    def remember_after_the_second_landing(root_id):
        row_committed.set()
        second_done.wait(5)
        remember(root_id)

    def second_landing():
        row_committed.wait(5)
        with Session(bind) as own:
            second.append(write_claim(own, ms.id, workspace.id))
        second_done.set()

    thread = threading.Thread(target=second_landing)
    thread.start()
    with mock.patch.object(
        tree_publish_claims, "_remember_held", side_effect=remember_after_the_second_landing
    ):
        assert write_claim(session, ms.id, workspace.id) is None, "the first landing took the tree"
    thread.join()

    assert second[0] is not None, "the second landing was handed a tree already being published"
    assert second[0].pid == os.getpid()


def test_a_take_that_dies_mid_write_does_not_wedge_the_tree_it_never_took(session, workspace):
    """The take's window must outlive neither the take nor a failure inside it.

    `_taking` is the drop's `finally` wearing the opposite mask: a marker the
    take sets before it writes and a failure between the two never clears would
    make every later landing of the tree read a row naming this pid as live,
    which is the wedge this ticket exists to close — reached from the take
    instead of the drop.
    """
    ms = claimable_tree(session, workspace)

    with mock.patch.object(session, "commit", side_effect=RuntimeError("database is locked")):
        with pytest.raises(RuntimeError, match="database is locked"):
            write_claim(session, ms.id, workspace.id)

    # What `_take_the_tree` does with the session afterwards (`_usable`): the
    # add the failed commit left pending would otherwise flush under the next one.
    session.rollback()
    # The take wrote no row, so the leak is only visible against one: the row a
    # publish of this tree left behind is still stale, and still stealable.
    session.add(TreePublishClaim(root_id=ms.id, workspace_id=workspace.id, server_pid=os.getpid()))
    session.commit()

    assert write_claim(session, ms.id, workspace.id) is None, "the dead take claims nothing"


def test_a_losing_take_leaving_does_not_clear_the_winning_take_s_window(session, workspace):
    """The window is counted, not flagged: every racing landing is in it for one root.

    All but one leave by losing the insert, so a flag would have each loser's
    exit discard the winner's marker on the way out — one actor clearing
    another's record of its own work, which is this ticket's defect in a third
    place. The nesting here is what two racing takes do to the process-wide
    record; 8 landings raced for real published 3 times under a flag.
    """
    ms = claimable_tree(session, workspace)

    with tree_publish_claims._taking(ms.id):  # noqa: SLF001 — the winner, mid-take
        with tree_publish_claims._taking(ms.id):  # noqa: SLF001 — a loser, about to give up
            pass
        session.add(
            TreePublishClaim(root_id=ms.id, workspace_id=workspace.id, server_pid=os.getpid())
        )
        session.commit()

        held = write_claim(session, ms.id, workspace.id)

    assert held is not None, "the loser's exit handed away the tree the winner is taking"
    assert held.pid == os.getpid()


def test_a_steal_never_deletes_a_row_it_did_not_read(session, workspace):
    """The steal deletes by key, so a landing can steal a claim that is already someone else's.

    `_holder_or_steal` reads the row, decides it is stale, and then deletes the
    primary key — not the row it read. Between those two a second landing of the
    same tree steals the same stale row, takes the tree and starts publishing;
    the first landing's delete then removes the *winner's* row, its insert
    succeeds, and both landings are told they hold the tree. That is the
    2026-12-15 double publish this lock exists to prevent
    (lg-milestone-that-3350), reached through the same-process steal instead of
    through two processes.

    A stale same-process row is not an exotic premise here: it is the state this
    ticket exists to repair, so every wedged tree's next landings race in it. At
    16 threads it published between 4 and 13 times in about half of the runs.
    """
    ms = claimable_tree(session, workspace)
    session.add(TreePublishClaim(root_id=ms.id, workspace_id=workspace.id, server_pid=os.getpid()))
    session.commit()

    bind = session.get_bind()
    row_read = threading.Event()
    winner_took_it = threading.Event()
    second: list[tree_publish_claims.ClaimHeld | None] = []
    real_ours = tree_publish_claims._ours  # noqa: SLF001

    def hold_between_the_read_and_the_delete(root_id):
        ours = real_ours(root_id)
        if not row_read.is_set():
            row_read.set()
            winner_took_it.wait(5)
        return ours

    def the_winning_landing():
        row_read.wait(5)
        with Session(bind) as own:
            second.append(write_claim(own, ms.id, workspace.id))
        winner_took_it.set()

    thread = threading.Thread(target=the_winning_landing)
    thread.start()
    with mock.patch.object(
        tree_publish_claims, "_ours", side_effect=hold_between_the_read_and_the_delete
    ):
        late = write_claim(session, ms.id, workspace.id)
    thread.join()

    assert second[0] is None, "the winning landing did not take the stale tree"
    assert late is not None, "both landings were handed a tree one of them is publishing"
    assert late.pid == os.getpid()


def _on_another_landing(call) -> None:
    """Run ``call`` as a landing that took nothing, and surface what it raised.

    A landing is the thread a publish runs on (`tree_publish_scheduler` starts
    one per tree, and `publish_and_settle` takes and drops the claim inside one
    try/finally), so a different thread is the honest stand-in for the other
    landing of the same tree: the one whose release must touch nothing.
    """
    raised: list[BaseException] = []

    def run() -> None:
        try:
            call()
        except BaseException as exc:  # noqa: BLE001 — re-raised on the calling thread below
            raised.append(exc)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(5)
    assert not thread.is_alive(), "the other landing never finished"
    if raised:
        raise raised[0]


def _a_drop_by_a_landing_that_took_nothing(session, workspace) -> str:
    """Site 1: the pid on a live landing's row IS this pid, so the pid test passes.

    `_take_the_tree`'s unlocked arm publishes when the ledger cannot be written,
    having taken nothing, and `publish_and_settle`'s finally runs the release
    anyway (lg-findings-triage-3591).
    """
    root = claimable_tree(session, workspace)
    assert write_claim(session, root.id, workspace.id) is None, "this landing took the tree"
    bind = session.get_bind()

    def drop_it() -> None:
        with Session(bind) as own:
            tree_publish_claims.drop_claim(own, root.id)

    _on_another_landing(drop_it)
    return root.id


def _a_record_cut_by_a_landing_that_took_nothing(session, workspace) -> str:
    """Site 2: a rewrite rather than a removal, and the same pid-for-landing test."""
    root = claimable_tree(session, workspace)
    assert write_claim(session, root.id, workspace.id) is None, "this landing took the tree"
    bind = session.get_bind()

    def stamp_it() -> None:
        with Session(bind) as own:
            tree_publish_claims.record_cut(own, root.id, leased="0" * 40, cut="1" * 40)

    _on_another_landing(stamp_it)
    return root.id


def _an_interleaved_steal(session, workspace, *, by_a_dead_server: bool) -> str:
    """Sites 3 and 4: a steal whose row is replaced between the read and the delete.

    One stale row, two landings. The other landing is held at the point its arm
    decides — `_ours` for the same-process arm, `pid_alive` for the dead-pid one
    — while this landing steals the same row and takes the tree for real. Its
    delete must then find the row it read gone rather than remove the winner's.
    """
    root = claimable_tree(session, workspace)
    if by_a_dead_server:
        _left_by_a_dead_server(session, root, workspace)
    else:
        session.add(
            TreePublishClaim(root_id=root.id, workspace_id=workspace.id, server_pid=os.getpid())
        )
        session.commit()
    hook = "pid_alive" if by_a_dead_server else "_ours"
    real = getattr(tree_publish_claims, hook)
    main_thread, bind = threading.current_thread(), session.get_bind()
    read_the_row, row_replaced = threading.Event(), threading.Event()
    late: list[tree_publish_claims.ClaimHeld | None] = []

    def hold_the_other_landing(argument):
        answer = real(argument)
        if threading.current_thread() is not main_thread and not row_replaced.is_set():
            read_the_row.set()
            row_replaced.wait(5)
        return answer

    def steal_it() -> None:
        with Session(bind) as own:
            late.append(write_claim(own, root.id, workspace.id))

    with mock.patch.object(tree_publish_claims, hook, side_effect=hold_the_other_landing):
        thread = threading.Thread(target=steal_it)
        thread.start()
        assert read_the_row.wait(5), "the other landing never read the row"
        assert write_claim(session, root.id, workspace.id) is None, "this landing took the tree"
        row_replaced.set()
        thread.join(5)
        assert not thread.is_alive(), "the other landing never finished"
    assert late[0] is not None, "the stale row's stealer was handed a live publish"
    return root.id


def _claim_untouched(session, workspace, root_id: str, site: str) -> None:
    """The row, this process's held-root marker and the next take's answer, unchanged."""
    session.expire_all()
    row = session.get(TreePublishClaim, root_id)
    assert row is not None, f"{site} removed a claim it did not take"
    assert row.server_pid == os.getpid(), f"{site} replaced the row it did not take"
    assert row.leased_publish_sha is None, f"{site} rewrote a row it did not take"
    assert row.cut_sha == "", f"{site} rewrote a row it did not take"
    assert tree_publish_claims.held_here(root_id), f"{site} cleared another landing's marker"
    with Session(session.get_bind()) as other:
        held = write_claim(other, root_id, workspace.id)
    assert held is not None, f"{site} handed the tree to the next landing"
    assert held.pid == os.getpid(), f"{site} named the wrong holder"


def test_no_site_releases_or_rewrites_a_claim_the_caller_did_not_take(session, workspace):
    """AC4. Every site that removes or rewrites a row, against a caller that took none.

    Ownership is established at the take. `os.getpid()` answers "which process",
    never "which landing" — the pid on a live landing's row IS this pid — and
    the `root_id` primary key answers "which tree", never "which row I read".
    Both stand in for a per-landing question at four sites, so the sites are
    enumerated in one test: one nobody listed fails it too. Census in the spec
    artifact (59985bf1).

    For each, a landing that took nothing reaches the site, and the row it did
    not take, this process's held-root marker and the next `write_claim`'s
    answer must all come back unchanged. The steal arms are reached under the
    interleaving that makes them wrong, because by key alone their delete cannot
    tell the row it read from the row that replaced it.
    """
    sites = (
        ("drop_claim", _a_drop_by_a_landing_that_took_nothing(session, workspace)),
        ("record_cut", _a_record_cut_by_a_landing_that_took_nothing(session, workspace)),
        (
            "the same-process steal",
            _an_interleaved_steal(session, workspace, by_a_dead_server=False),
        ),
        ("the dead-pid steal", _an_interleaved_steal(session, workspace, by_a_dead_server=True)),
    )

    for site, root_id in sites:
        _claim_untouched(session, workspace, root_id, site)
