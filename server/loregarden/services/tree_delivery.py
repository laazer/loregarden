"""Where a tree's landed work is on its way to the base, and the table it moves by.

A child lands on its tree's integration branch (`land_ticket`, through
`landing_state`); the tree publishes (`tree_publish_scheduler` →
`publish_tree`: a squash cut from the base's tip, pushed as
``publish/integration/<root>``, its PR admitted to the merge queue); the queue
merges it (`merge_queue_state`); and the base is read holding each landing
(`base_delivery` → `landing_state.deliver`), which is what the done ledger
settles on. Two of those legs had a table (`landing_state`,
`merge_queue_state`). The tree that joins them had none: each writer that left
a tree with nobody taking its work to the base was found one at a time, by
`landed_work_reaches_the_base` (9 re-entries in December).

A tree's state is read, never stored (`classify`): the integration tip, the
tip its root last published (`Ticket.landed_sha`), a publish in flight, a
publish card standing for that tip, and the merge-queue entry admitted for it.

==============  ============================================================
``settled``     no tip, or nothing owns it and the base holds it
``unpublished`` landed work the base lacks, and nothing taking it there
``publishing``  a publish of the tree is running
``held``        its publish failed and a retry or a repair turn is owed
                (`landing_holds`): the machine's, and no card. A retry that has
                failed too often is carded as well, and reads ``carded``
``carded``      a publish card stands for this tip: a person's
``published``   the tip is pushed and no queue entry is live for it (a PR
                waiting on a person, whom `tree_merge_sweep` tells, or its
                entry withdrawn), or every
                commit since the pushed tip only brought the base in
``queued``      the queue holds an entry for this tip
``stopped``     the queue stopped this tip's entry; a repair turn is owed, or
                its card is a person's
``merged``      the queue merged this tip
==============  ============================================================

**The table, and the writer behind each event**:

=====================  ======================  ==============================  =================================================
from                   event                   to                              writer
=====================  ======================  ==============================  =================================================
any                    ``landed``              ``publishing``                  `landed` (the landing starts its tree's publish)
any                    ``publish_started``     ``publishing``                  `schedule_tree_publish` (a move, reconcile, boot)
``publishing``         ``publish_pushed``      ``published``                   `publish_tree._cut_and_publish`, no merge step
``publishing``         ``publish_enqueued``    ``queued``                      the same, its PR admitted (`merge_queue.enqueue`)
``publishing``         ``publish_held``        ``settled``                     `publish_tree._settled_on_base`
``publishing``         ``repair_owed``         ``held``                        `settle_publish_failure`, the machine has a move
``publishing``/held    ``publish_failed``      ``carded``                      `report_publish_failure`, it has none
owned, no failure      ``publish_refreshed``   itself                          `publish_tree._refresh_description`
``queued``             ``queue_stopped``       ``stopped``                     `MergeQueueCycle._stop`, `_conflicted`
``queued``/``stopped`` ``queue_withdrawn``     ``published``                   `merge_queue.withdraw`, `withdraw_stopped_entries`
``stopped``/pub.       ``queue_retried``       ``queued``                      `merge_queue.retry`
``queued``             ``queue_merged``        ``merged``                      `MergeQueueCycle._confirm_merged`
``unpublished``        ``base_held``           ``settled``                     a merge by hand, read by `holder`
``carded``             ``base_held``           ``settled``                     `close_published_cards`
``held``               ``base_held``           ``settled``                     `landing_repairs` drops the hold
``carded``             ``card_dismissed``      ``unpublished``                 `ApprovalService.ignore`
=====================  ======================  ==============================  =================================================

``publish_started`` from a move: every writer of an integration branch goes
through `move_integration_branch`, and a move that leaves landed work the base
lacks starts the publish itself (`publish_after_move`), so refresh, repair and
the merge turn need not remember to. A landing's own moves are the exception:
the landing publishes once it has landed (``landed``). Only a creation or a
deletion starts nothing. `test_branch_movers_deliver` drives every writer.

"Owned" (`OWNED`) is every state but ``unpublished`` and ``publishing``. A
publish started on a tip already published or held pushes nothing and ends
where it began (``publish_refreshed``, the ``publishing`` interlude collapsed).
That covers a tip the queue already merged: `publish_tree._settled_on_base`
runs there too — every *re*-landing of an already-published root reaches it —
and writes the holdings, but the merged entry still names the tip, so the
reading stays ``merged``. ``publish_held`` is the hold on a tip no entry owns.

What the table refuses, and the writer that refuses it: closing a card while
the base lacks the work (`card_closed` has no edge;
`refuse_closing_unpublished`); any queue event on a merged tip
(`merge_queue_state`); a publish pushing a tip already published or held
(`publish_tree`'s skips). And it permits exactly one edge into
``unpublished``: a person dismissing the card, after which the reconcile's
`publish_trees` (``publish_started``) owns the tree. A tree read
``unpublished`` after any other event is a writer that broke the table, with
one exception the table has no event for: a tip written from outside
loregarden (a person's commit or `update-ref` on the branch, with no
`IntegrationBranchMove` row ending at it). That is expected, and the
reconcile publishes it (`hand_written_integration_tips_are_published`).

Live, read-only, 2026-12-18: 0 `tree_publish_claims`; of the 18 roots with an
integration landing and a queue entry, 17 have their newest entry ``merged``
and 1 ``withdrawn``; 692 entries merged, 237 failed, 28 withdrawn, 2 timed out.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from loregarden.models.domain import MergeQueueEntry, MergeQueueState, Ticket, Workspace
from loregarden.services.tree_publish_scheduler import schedule_tree_publish
from loregarden.services.tree_root import subtree_root
from sqlmodel import Session, col, select


class TreeDelivery(str, Enum):
    SETTLED = "settled"
    UNPUBLISHED = "unpublished"
    PUBLISHING = "publishing"
    HELD = "held"
    CARDED = "carded"
    PUBLISHED = "published"
    QUEUED = "queued"
    STOPPED = "stopped"
    MERGED = "merged"


class TreeEvent(str, Enum):
    LANDED = "landed"
    PUBLISH_STARTED = "publish_started"
    PUBLISH_PUSHED = "publish_pushed"
    PUBLISH_ENQUEUED = "publish_enqueued"
    PUBLISH_HELD = "publish_held"
    REPAIR_OWED = "repair_owed"
    PUBLISH_FAILED = "publish_failed"
    PUBLISH_REFRESHED = "publish_refreshed"
    QUEUE_STOPPED = "queue_stopped"
    QUEUE_WITHDRAWN = "queue_withdrawn"
    QUEUE_RETRIED = "queue_retried"
    QUEUE_MERGED = "queue_merged"
    BASE_HELD = "base_held"
    CARD_DISMISSED = "card_dismissed"
    CARD_CLOSED = "card_closed"


_T = TreeDelivery
_E = TreeEvent

#: The states a tip is owned in: something, or someone, is taking it to the base.
OWNED = frozenset({_T.SETTLED, _T.HELD, _T.CARDED, _T.PUBLISHED, _T.QUEUED, _T.STOPPED, _T.MERGED})

#: Every legal move. See the module docstring for the writer behind each.
TREE_DELIVERY: dict[tuple[TreeDelivery, TreeEvent], TreeDelivery] = {
    **{(state, _E.LANDED): _T.PUBLISHING for state in TreeDelivery},
    **{(state, _E.PUBLISH_STARTED): _T.PUBLISHING for state in TreeDelivery},
    **{(state, _E.PUBLISH_REFRESHED): state for state in OWNED - {_T.HELD, _T.CARDED}},
    (_T.PUBLISHING, _E.PUBLISH_PUSHED): _T.PUBLISHED,
    (_T.PUBLISHING, _E.PUBLISH_ENQUEUED): _T.QUEUED,
    (_T.PUBLISHING, _E.PUBLISH_HELD): _T.SETTLED,
    (_T.PUBLISHING, _E.REPAIR_OWED): _T.HELD,
    (_T.PUBLISHING, _E.PUBLISH_FAILED): _T.CARDED,
    (_T.HELD, _E.PUBLISH_FAILED): _T.CARDED,
    (_T.HELD, _E.BASE_HELD): _T.SETTLED,
    (_T.QUEUED, _E.QUEUE_STOPPED): _T.STOPPED,
    (_T.QUEUED, _E.QUEUE_WITHDRAWN): _T.PUBLISHED,
    (_T.STOPPED, _E.QUEUE_WITHDRAWN): _T.PUBLISHED,
    (_T.STOPPED, _E.QUEUE_RETRIED): _T.QUEUED,
    (_T.PUBLISHED, _E.QUEUE_RETRIED): _T.QUEUED,
    (_T.QUEUED, _E.QUEUE_MERGED): _T.MERGED,
    (_T.UNPUBLISHED, _E.BASE_HELD): _T.SETTLED,
    (_T.CARDED, _E.BASE_HELD): _T.SETTLED,
    (_T.CARDED, _E.CARD_DISMISSED): _T.UNPUBLISHED,
}


class IllegalTreeTransition(ValueError):
    """An event `TREE_DELIVERY` has no edge for, from where the tree is."""

    def __init__(self, current: TreeDelivery, event: TreeEvent) -> None:
        legal = sorted(e.value for (state, e) in TREE_DELIVERY if state is current)
        super().__init__(
            f"tree delivery {current.value} --{event.value}--> is not a legal transition; "
            f"legal from {current.value}: {', '.join(legal) or 'nothing'}"
        )


def next_state(current: TreeDelivery, event: TreeEvent) -> TreeDelivery:
    """Where ``event`` takes a tree in ``current``; raises `IllegalTreeTransition` otherwise."""
    try:
        return TREE_DELIVERY[(current, event)]
    except KeyError:
        raise IllegalTreeTransition(current, event) from None


@dataclass(frozen=True)
class TreeFacts:
    """What a tree's state is read from. ``base_holds`` is asked last: it reads git."""

    tip: str
    published_tip: str
    publishing: bool
    card_stands: bool
    entry: MergeQueueState | None
    base_holds: Callable[[], bool]
    #: Whether every commit since ``published_tip`` only brought the base in. Reads git.
    only_base_since_published: Callable[[], bool] = lambda: False
    #: Whether a retry or a repair turn is owed for a failed publish of this tip.
    repair_owed: bool = False


_ENTRY_STATE = {
    MergeQueueState.QUEUED: _T.QUEUED,
    MergeQueueState.STAGING: _T.QUEUED,
    MergeQueueState.TESTING: _T.QUEUED,
    MergeQueueState.MERGING: _T.QUEUED,
    MergeQueueState.MERGED: _T.MERGED,
    MergeQueueState.FAILED: _T.STOPPED,
    MergeQueueState.TIMED_OUT: _T.STOPPED,
}


def classify(facts: TreeFacts) -> TreeDelivery:
    """The tree's state. Raises what ``base_holds`` raises when git cannot tell."""
    if not facts.tip:
        return _T.SETTLED
    if facts.publishing:
        return _T.PUBLISHING
    if facts.card_stands:
        return _T.CARDED
    if facts.repair_owed:
        return _T.HELD
    if facts.entry in _ENTRY_STATE:
        return _ENTRY_STATE[facts.entry]
    if facts.published_tip == facts.tip:
        return _T.PUBLISHED
    if facts.published_tip and facts.only_base_since_published():
        return _T.PUBLISHED
    return _T.SETTLED if facts.base_holds() else _T.UNPUBLISHED


def entry_for(session: Session, branch: str, tip: str) -> MergeQueueState | None:
    """The state of the newest queue entry admitted for ``branch`` at ``tip``, if any."""
    entry = session.exec(
        select(MergeQueueEntry)
        .where(col(MergeQueueEntry.source_branch) == branch, col(MergeQueueEntry.head_sha) == tip)
        .order_by(col(MergeQueueEntry.enqueued_at).desc())
        .limit(1)
    ).first()
    return entry.state if entry is not None else None


def landed(session: Session, ticket: Ticket, workspace: Workspace) -> None:
    """The ``landed`` event's obligation: a new tip on a tree starts the tree's publish.

    Off the landing's thread, since pushing runs the pre-push suite (958).
    """
    schedule_tree_publish(subtree_root(session, ticket).id, workspace.id)
