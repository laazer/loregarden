"""Every way a tree's work moves toward the base, checked against one table.

`services/tree_delivery.py` holds the table. This walks it: Hypothesis
(`RuleBasedStateMachine`) generates sequences of the real writers, against a
real database and a real repository with a bare `origin` (`gh` faked, the merge
queue's GitHub steps played by moving its rows through `merge_queue.transition`
and the base by pushing the tip's tree), and reads the tree's state after every
writer through the detector's own reader (`unpublished_trees.tree_state`).

Each step is one event. Its observed move must be an edge of
`TREE_DELIVERY`; an event with no edge must be refused by its writer, leaving
the tree where it was. A publish is two moves: into ``publishing`` when it
starts, and out on its outcome, both observed inside the run. After a merge,
the settle pass (`base_delivery.record_workspace`) must record every landing
the base now holds: the done ledger's settlement.

Writers a found sequence showed breaking the table are not in the walk; each is
pinned in `test_open_defect_repros.py` and named below, so a fix turns
its repro XPASS and it moves in here.
"""

from __future__ import annotations

import itertools
import subprocess
from collections import Counter
from contextlib import ExitStack, contextmanager
from unittest import mock

import pytest
from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    precondition,
    rule,
    run_state_machine_as_test,
)
from loregarden.models.domain import (
    Approval,
    LandingHold,
    MergeQueueEntry,
    MergeQueueState,
    Ticket,
)
from loregarden.services import (
    base_delivery,
    landing_holds,
    landing_repairs,
    merge_queue,
    tree_publish_scheduler,
)
from loregarden.services.git import git_automation
from loregarden.services.landing import land_before_done
from loregarden.services.landing_holds import failure_of
from loregarden.services.orchestration import ApprovalService
from loregarden.services.tree_delivery import (
    OWNED,
    TREE_DELIVERY,
    IllegalTreeTransition,
    TreeDelivery,
    TreeEvent,
    next_state,
)
from loregarden.services.unpublished_trees import publish_trees, tree_state, violations
from sqlmodel import Session, col, select
from tests.tree_publish_helpers import (
    clear_process_state,
    make_workspace,
    pending_publish_cards,
    refuse_publish_pushes,
    repo_with_remote,
    tree_with_child_branch,
)
from tests.worktree_helpers import commit_on, git, make_tree_ticket

_T = TreeDelivery
_E = TreeEvent

#: Left out of the walk, each pinned as a strict xfail in `test_open_defect_repros.py`:
#: `loregarden_land_ticket` on a child (lg-milestone-that-3436), and a re-landing that
#: reads ALREADY_LANDED after a landing died before its publish (lg-milestone-that-3437).

#: Every move any walk made, across examples: the coverage assertion's input.
SEEN: Counter[tuple[TreeDelivery, TreeEvent]] = Counter()
_WALKS = itertools.count()


def _numbered_gh():
    """`git_automation._gh`: lists no PR, and opens a new one, numbered, on each create."""
    numbers = itertools.count(100)

    def fake(args, cwd):
        if args[:2] == ["pr", "list"]:
            return subprocess.CompletedProcess(args, 0, stdout="\n", stderr="")
        url = f"https://github.com/example/repo/pull/{next(numbers)}"
        return subprocess.CompletedProcess(args, 0, stdout=f"{url}\n", stderr="")

    return fake


class TreeWalk(RuleBasedStateMachine):
    """One milestone tree in a fresh repository, moved by generated writer calls."""

    session: Session
    tmp_path = None

    def __init__(self) -> None:
        super().__init__()
        clear_process_state()
        walk = next(_WALKS)
        self.repo = repo_with_remote(self.tmp_path / f"walk{walk}")
        self.workspace = make_workspace(self.session, self.repo, f"tree-walk-{walk}")
        self.root, child, self.branch = tree_with_child_branch(
            self.session, self.workspace, self.repo, root_id=f"walk{walk}"
        )
        self.waiting = [child]
        self.children = 1
        self.moves: list[str] = []
        self._stack = ExitStack()
        self._stack.enter_context(
            mock.patch.object(git_automation, "_gh", side_effect=_numbered_gh())
        )
        publish = tree_publish_scheduler.run_tree_publish
        self._stack.enter_context(
            mock.patch.object(
                tree_publish_scheduler, "run_tree_publish", side_effect=self._observed(publish)
            )
        )
        self.publishes = 0
        self.state = self._read()
        assert self.state is _T.SETTLED, self.state

    def teardown(self) -> None:
        self._stack.close()

    # ---- reading and checking ------------------------------------------------

    def _read(self) -> TreeDelivery:
        self.session.expire_all()
        root = self.session.get(Ticket, self.root.id)
        return tree_state(self.session, self.workspace, root)

    def _move(self, event: TreeEvent, *, after: TreeDelivery | None = None) -> None:
        """Check ``self.state --event--> after`` (read now when not given) against the table."""
        now = self._read() if after is None else after
        self.moves.append(f"{self.state.value} --{event.value}--> {now.value}")
        try:
            expected = next_state(self.state, event)
        except IllegalTreeTransition as exc:
            raise AssertionError(f"{exc}; the writer moved it anyway: {self._trail()}") from exc
        assert now is expected, f"expected {expected.value}, read {now.value}: {self._trail()}"
        SEEN[(self.state, event)] += 1
        self.state = now

    def _refused(self, event: TreeEvent, write) -> None:
        """An event with no edge from here: its writer must refuse it and move nothing."""
        assert (self.state, event) not in TREE_DELIVERY
        with pytest.raises((ValueError, merge_queue.QueueRefusal)):
            write()
        self.session.rollback()
        assert self._read() is self.state, f"refused {event.value} still moved: {self._trail()}"
        SEEN[(self.state, event)] += 1

    def _trail(self) -> str:
        return "\n    " + "\n    ".join(self.moves)

    def _observed(self, publish):
        """`run_tree_publish`, with its two moves read where they happen."""

        def run(root_id: str, workspace_id: str) -> None:
            if root_id != self.root.id:  # an earlier walk's tree, in the same database
                publish(root_id, workspace_id)
                return
            self.publishes += 1
            started = self.state
            self._move(self._starting, after=self._read())
            outcomes = []
            crashing, self._crashing = self._crashing, False
            real = tree_publish_scheduler.publish_tree

            def capture(*args, **kwargs):
                if crashing:
                    raise FileNotFoundError(2, "generated crash")
                outcomes.append(real(*args, **kwargs))
                return outcomes[-1]

            with mock.patch.object(tree_publish_scheduler, "publish_tree", side_effect=capture):
                publish(root_id, workspace_id)
            if crashing:
                self._move(_E.REPAIR_OWED)
                return
            self._finish(started, outcomes[-1])

        return run

    _starting = _E.PUBLISH_STARTED
    _crashing = False

    def _finish(self, started: TreeDelivery, outcome) -> None:
        if not outcome.ok:
            self._move(_E.PUBLISH_FAILED)
        elif not outcome.skipped:
            self._move(_E.PUBLISH_ENQUEUED)
        elif "recorded on the base" in outcome.detail:
            if started is _T.MERGED:
                # The queue already took this tip to the base, so the hold writes
                # the holdings and leaves the merged reading standing: the
                # docstring's collapsed interlude, not a move to ``settled``.
                self.state = started
                self._move(_E.PUBLISH_REFRESHED)
            else:
                self._move(_E.PUBLISH_HELD)
        else:
            # Nothing new to publish: it ends where it began.
            self.state = started
            self._move(_E.PUBLISH_REFRESHED)

    def _entry(self) -> MergeQueueEntry | None:
        self.session.expire_all()
        tip = git(self.repo, "rev-parse", self.branch).stdout.strip()
        return self.session.exec(
            select(MergeQueueEntry)
            .where(col(MergeQueueEntry.source_branch) == self.branch)
            .where(col(MergeQueueEntry.head_sha) == tip)
            .order_by(col(MergeQueueEntry.enqueued_at).desc())
        ).first()

    def _walk_entry(self, *states: MergeQueueState, **fields: str) -> None:
        entry = self._entry()
        for state in states:
            assert merge_queue.transition(
                self.session, entry, entry.state, state=state, **fields
            ), f"{entry.state} -> {state} lost its compare-and-swap"

    def _card(self) -> Approval:
        return pending_publish_cards(self.session, self.root)[0]

    def _base_takes_the_tip(self) -> str:
        """What a merge on GitHub does: one commit on `origin`'s base with the tip's tree."""
        git(self.repo, "fetch", "-q", "origin", "main")
        tree = git(self.repo, "rev-parse", f"{self.branch}^{{tree}}").stdout.strip()
        parent = git(self.repo, "rev-parse", "origin/main").stdout.strip()
        merged = git(self.repo, "commit-tree", tree, "-p", parent, "-m", "squash").stdout.strip()
        git(self.repo, "push", "-q", "origin", f"{merged}:refs/heads/main")
        base_delivery._FETCHED.clear()
        return merged

    def _settles(self) -> None:
        """The settle pass records every landing the base now holds (the done ledger's)."""
        base_delivery.record_workspace(self.session, self.workspace)
        self.session.expire_all()
        unsettled = self.session.exec(
            select(Ticket.external_id).where(
                col(Ticket.landed_branch) == self.branch,
                col(Ticket.landed_sha) != "",
                col(Ticket.on_base_sha) == "",
            )
        ).all()
        assert not unsettled, f"the base holds the tip, {unsettled} unsettled: {self._trail()}"

    # ---- the events ------------------------------------------------------------

    @rule(refused=st.booleans())
    def land(self, refused: bool) -> None:
        """A child finishes: `land_before_done`, the workflow's landing; its publish's
        push may be refused."""
        if not self.waiting:
            self.children += 1
            child = make_tree_ticket(
                self.session,
                self.workspace,
                f"{self.root.external_id}-c{self.children}",
                parent=self.root,
            )
            git(self.repo, "branch", child.branch, self.branch)
            commit_on(self.repo, child.branch, f"c{self.children}.txt", "work\n")
            self.waiting.append(child)
        child = self.waiting.pop()
        publishes, self._starting = self.publishes, _E.LANDED
        try:
            with self._remote(refused):
                assert land_before_done(self.session, child, mock.Mock(), [], stage_key="done")
        finally:
            self._starting = _E.PUBLISH_STARTED
        if self.publishes == publishes:
            self._move(_E.LANDED)  # no publish started: read where the landing left it

    @rule(refused=st.booleans())
    def publish(self, refused: bool) -> None:
        """Something else starts the tree's publish: the reconcile, a refresh, the boot."""
        with self._remote(refused):
            tree_publish_scheduler.schedule_tree_publish(self.root.id, self.workspace.id)

    @precondition(lambda self: self.state in (_T.UNPUBLISHED, _T.HELD))
    @rule()
    def publish_crashes(self) -> None:
        """A publish that judged nothing: held for a retry (`landing_holds`), no card."""
        self._crashing = True
        tree_publish_scheduler.schedule_tree_publish(self.root.id, self.workspace.id)

    @precondition(lambda self: self.state is _T.HELD)
    @rule()
    def hold_runs_out_of_moves(self) -> None:
        held = self.session.get(LandingHold, self.root.id)
        landing_repairs.file_the_card(self.session, self.root, failure_of(held), "generated")
        landing_holds.release(self.session, self.root)
        self._move(_E.PUBLISH_FAILED)

    @contextmanager
    def _remote(self, refused: bool):
        """The bare origin, refusing every publish push while ``refused``."""
        hook = refuse_publish_pushes(self.repo) if refused else None
        try:
            yield
        finally:
            if hook is not None:
                hook.unlink()

    @precondition(lambda self: self.state is _T.QUEUED)
    @rule()
    def queue_stops(self) -> None:
        self._walk_entry(MergeQueueState.STAGING, MergeQueueState.FAILED)
        self._move(_E.QUEUE_STOPPED)

    @precondition(lambda self: self.state in (_T.QUEUED, _T.STOPPED))
    @rule()
    def queue_withdrawn(self) -> None:
        merge_queue.withdraw(self.session, self._entry().id, reason="generated")
        self._move(_E.QUEUE_WITHDRAWN)

    @precondition(lambda self: self.state in (_T.STOPPED, _T.PUBLISHED))
    @rule()
    def queue_retried(self) -> None:
        entry = self._entry()
        if entry is None:  # published with no entry: a push the chain did not queue
            return
        merge_queue.retry(self.session, entry.id)
        self._move(_E.QUEUE_RETRIED)

    @precondition(lambda self: self.state is _T.QUEUED)
    @rule()
    def queue_merges(self) -> None:
        merged = self._base_takes_the_tip()
        self._walk_entry(MergeQueueState.STAGING, MergeQueueState.TESTING, MergeQueueState.MERGING)
        self._walk_entry(MergeQueueState.MERGED, merge_commit=merged)
        self._move(_E.QUEUE_MERGED)
        self._settles()

    @precondition(lambda self: self.state is _T.MERGED)
    @rule()
    def merged_tip_is_not_requeued(self) -> None:
        self._refused(_E.QUEUE_RETRIED, lambda: merge_queue.retry(self.session, self._entry().id))

    @precondition(lambda self: self.state is _T.CARDED)
    @rule()
    def card_closed_by_a_person(self) -> None:
        card = self._card()
        self._refused(
            _E.CARD_CLOSED,
            lambda: ApprovalService(self.session).resolve(card.id, approved=True),
        )

    @precondition(lambda self: self.state is _T.CARDED)
    @rule()
    def card_dismissed(self) -> None:
        ApprovalService(self.session).ignore(self._card().id, reason="generated")
        self._move(_E.CARD_DISMISSED)

    @precondition(lambda self: self.state in (_T.UNPUBLISHED, _T.HELD, _T.CARDED))
    @rule()
    def merged_by_hand(self) -> None:
        """A person merges the work on GitHub; the reconcile pass notices."""
        self._base_takes_the_tip()
        tree_publish_scheduler.close_published_cards(self.session)
        landing_repairs.settle_landing_holds(self.session)
        self._move(_E.BASE_HELD)
        self._settles()

    @rule()
    def reconcile(self) -> None:
        """The `landed_work_reaches_the_base` repair: publish a tree nothing owns."""
        mine = [found for found in violations(self.session) if found.subject_id == self.root.id]
        publish_trees(self.session, mine)
        if self.state is _T.UNPUBLISHED:
            raise AssertionError(f"the repair left the tree unpublished: {self._trail()}")


#: One fixed walk that makes every event the table names, so the generated ones
#: cannot pass vacuously. The chain always has the merge step, so a push the
#: queue does not take (`publish_pushed`) is `test_unpublished_trees`'s ENDINGS.
TOUR = [
    ("land", {"refused": True}),
    ("card_closed_by_a_person", {}),
    ("card_dismissed", {}),
    ("reconcile", {}),
    ("queue_stops", {}),
    ("queue_retried", {}),
    ("queue_withdrawn", {}),
    ("queue_retried", {}),
    ("queue_merges", {}),
    ("merged_tip_is_not_requeued", {}),
    ("publish", {"refused": False}),
    ("land", {"refused": True}),
    ("merged_by_hand", {}),
    ("publish", {"refused": False}),
    ("land", {"refused": True}),
    ("card_dismissed", {}),
    ("publish_crashes", {}),
    ("hold_runs_out_of_moves", {}),
    ("card_dismissed", {}),
    ("publish_crashes", {}),
    ("merged_by_hand", {}),
]


@pytest.mark.slow(
    reason="6 generated walks of up to 10 writer calls, each on a real repository with a "
    "bare origin: every landing and publish runs git for real (60-120 s measured 2026-12-18)"
)
@pytest.mark.timeout(600)
def test_every_writer_moves_a_tree_by_the_table(isolated_db, tmp_path) -> None:
    TreeWalk.session = Session(isolated_db)
    TreeWalk.tmp_path = tmp_path
    run_state_machine_as_test(
        TreeWalk,
        settings=settings(
            max_examples=6,
            stateful_step_count=10,
            derandomize=True,
            database=None,
            deadline=None,
            suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
        ),
    )


@pytest.mark.slow(reason="fourteen writer calls on a real repository with a bare origin")
def test_the_tour_makes_every_event(isolated_db, tmp_path) -> None:
    TreeWalk.session = Session(isolated_db)
    TreeWalk.tmp_path = tmp_path
    SEEN.clear()
    walk = TreeWalk()
    try:
        for name, arguments in TOUR:
            getattr(walk, name)(**arguments)
    finally:
        walk.teardown()
    unmade = set(TreeEvent) - {event for _, event in SEEN} - {_E.PUBLISH_PUSHED}
    assert not unmade, f"the tour never made {sorted(e.value for e in unmade)}: {walk._trail()}"


def test_the_one_way_into_unpublished_is_a_dismissed_card() -> None:
    """Every other event must leave the tree owned, or publishing."""
    into = {key for key, to in TREE_DELIVERY.items() if to is _T.UNPUBLISHED}
    assert into == {(_T.CARDED, _E.CARD_DISMISSED)}


def test_every_state_reaches_the_base() -> None:
    """No state is a dead end: from each, some path of legal events ends settled."""
    reaches = {_T.SETTLED}
    while True:
        more = {s for (s, _), to in TREE_DELIVERY.items() if to in reaches} - reaches
        if not more:
            break
        reaches |= more
    assert reaches == set(TreeDelivery)


def test_an_event_with_no_edge_is_refused() -> None:
    """The whole space: each (state, event) is the table's edge or a refusal naming it."""
    for state, event in itertools.product(TreeDelivery, TreeEvent):
        if (state, event) in TREE_DELIVERY:
            assert next_state(state, event) is TREE_DELIVERY[(state, event)]
            continue
        with pytest.raises(IllegalTreeTransition, match=f"{state.value} --{event.value}-->"):
            next_state(state, event)


def test_an_owned_state_is_one_something_is_taking_to_the_base() -> None:
    assert OWNED == set(TreeDelivery) - {_T.UNPUBLISHED, _T.PUBLISHING}
