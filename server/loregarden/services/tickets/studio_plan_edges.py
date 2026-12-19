"""Every edge violation in a Ticket Studio plan draft, reported at once.

Sibling of ``draft_hierarchy.find_hierarchy_violations`` and shaped like it:
pure, takes the draft items plus the plan's workspace slugs, and returns
human-readable violation strings — empty when the draft is clean.

A plan carries hundreds of edges over hundreds of items (the TinkerCG reference
is 236 over 139). Reporting the first fault and stopping means the operator
fixes one row, re-runs the commit, and meets the next one; at that scale the
loop never ends. So every check below runs over the whole draft, every offender
is named, and the offending ref appears in its own message — a violation nobody
can locate is not reportable.

The faults, from PLAN-COMMIT-RESUMABLE (a): an unknown ref, a self-edge, a
dependency cycle, a dependency on an own ancestor, and a workspace slug outside
the plan set. A duplicate ref is reported too: it makes every edge naming it
ambiguous, and no later resolver can say which of the two items was meant.

Relations are deliberately checked more loosely than dependencies. They carry no
ordering — ``ticket_relations.add_relation`` does no cycle check — so a relation
cycle is not a fault, and only the unknown-target and self-edge checks apply.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Iterator

from loregarden.models.domain import TicketStudioDraftItem, WorkItemType
from loregarden.services.tickets.ticket_discovery import looks_like_ticket_uuid

#: An edge target that is not a draft ref may still be a ticket that predates the
#: plan — 33 of the reference's 236 edges are. Shape only: this module is pure and
#: cannot ask the database, and `resolve_prerequisites` is the real answer at commit
#: time. The three-segment minimum is what separates `lg-carry-product-1` from a
#: draft ref the model mistyped (`cap-9`), which can never resolve.
_EXTERNAL_TICKET_ID = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+){2,}-\d+$")

#: Hierarchy is initiative → milestone → feature → capability → task, so a parent
#: walk longer than this means a parent_ref cycle rather than a deep draft.
_MAX_ANCESTOR_DEPTH = 32


def _edges(item: TicketStudioDraftItem) -> list[tuple[str, str]]:
    """(field name, target) for every non-blank edge on one item.

    Blanks are skipped rather than reported: `resolve_prerequisites` skips them
    too, and blocking a commit on a trailing newline in the picker's free-text
    field is a fault the operator cannot see.
    """
    return [
        (field, target)
        for field, targets in (("depends_on", item.depends_on), ("related_to", item.related_to))
        for target in targets
        if target.strip()
    ]


def _names_an_existing_ticket(target: str) -> bool:
    return looks_like_ticket_uuid(target) or bool(_EXTERNAL_TICKET_ID.match(target))


def _duplicate_ref_violations(items: list[TicketStudioDraftItem]) -> list[str]:
    counts = Counter(item.ref for item in items)
    return [
        f"{ref}: two draft items share this ref, so every edge naming it is ambiguous"
        for ref in dict.fromkeys(item.ref for item in items)
        if counts[ref] > 1
    ]


def _workspace_violations(
    item: TicketStudioDraftItem, known_workspace_slugs: Collection[str]
) -> list[str]:
    """An initiative binds to no workspace; everything else binds to one in the plan."""
    slug = item.workspace_slug
    if item.work_item_type == WorkItemType.INITIATIVE:
        if slug:
            return [
                f"{item.ref}: an initiative belongs to no workspace, but carries "
                f"workspace_slug '{slug}'"
            ]
        return []
    if not slug:
        # "" means the session's own workspace, which is always in the plan set.
        return []
    if slug not in known_workspace_slugs:
        return [
            f"{item.ref}: workspace_slug '{slug}' is not one of the workspaces in this plan "
            f"({sorted(known_workspace_slugs) or 'none set'})"
        ]
    return []


def _target_violations(item: TicketStudioDraftItem, known_refs: Collection[str]) -> list[str]:
    """Self-edges, and targets that name neither a draft ref nor an existing ticket."""
    violations: list[str] = []
    for field, target in _edges(item):
        value = target.strip()
        if value == item.ref:
            violations.append(f"{item.ref}: {field} names itself")
            continue
        if value in known_refs:
            continue
        if not _names_an_existing_ticket(value):
            violations.append(
                f"{item.ref}: {field} names '{value}', which is neither a draft ref nor "
                "an existing ticket id"
            )
    return violations


def _ancestor_refs(
    item: TicketStudioDraftItem, by_ref: dict[str, TicketStudioDraftItem]
) -> set[str]:
    found: set[str] = set()
    cursor = by_ref.get(item.parent_ref) if item.parent_ref else None
    while cursor is not None and cursor.ref not in found and len(found) < _MAX_ANCESTOR_DEPTH:
        found.add(cursor.ref)
        cursor = by_ref.get(cursor.parent_ref) if cursor.parent_ref else None
    return found


def _ancestor_wait_violations(
    items: list[TicketStudioDraftItem], by_ref: dict[str, TicketStudioDraftItem]
) -> list[str]:
    """A ticket cannot wait on an ancestor: a parent is done only when its children
    are, so that edge deadlocks both ends (`ticket_dependencies.ANCESTOR_WAIT_REFUSED`).

    Waiting on a DESCENDANT is legal and must not be reported here, which is why
    this walks up from the waiter rather than testing hierarchy kinship.
    """
    violations: list[str] = []
    for item in items:
        ancestors = _ancestor_refs(item, by_ref)
        violations.extend(
            f"{item.ref}: depends_on names '{target}', its own ancestor; a parent is done "
            "only when its children are, so the edge deadlocks both"
            for target in item.depends_on
            if target.strip() in ancestors
        )
    return violations


def _dependency_cycle_refs(
    items: list[TicketStudioDraftItem], known_refs: Collection[str]
) -> list[str]:
    """Refs caught in a depends_on cycle, in draft order.

    Iterative three-colour DFS: a 12-edge ring is one cycle and must report all
    twelve members, and recursion over a plan this deep is not worth the stack.
    """
    waits_for = {
        item.ref: [t.strip() for t in item.depends_on if t.strip() in known_refs] for item in items
    }
    on_stack: dict[str, bool] = {}
    settled: set[str] = set()
    cyclic: set[str] = set()

    for start in waits_for:
        if start in settled:
            continue
        stack: list[tuple[str, Iterator[str]]] = [(start, iter(waits_for[start]))]
        on_stack[start] = True
        while stack:
            ref, pending = stack[-1]
            nxt = next(pending, None)
            if nxt is None:
                stack.pop()
                on_stack.pop(ref, None)
                settled.add(ref)
                continue
            if on_stack.get(nxt):
                # The whole span from nxt up to ref is in the loop.
                members = [entry for entry, _ in stack]
                cyclic.update(members[members.index(nxt) :])
                continue
            if nxt in settled:
                continue
            stack.append((nxt, iter(waits_for.get(nxt, []))))
            on_stack[nxt] = True

    return [
        f"{item.ref}: its depends_on chain forms a cycle, and nothing in it could start"
        for item in items
        if item.ref in cyclic
    ]


def find_edge_violations(
    items: list[TicketStudioDraftItem],
    *,
    known_workspace_slugs: Collection[str],
) -> list[str]:
    """Every reason this draft's workspaces and edges cannot be committed.

    Pure and non-mutating: a validator that normalized a slug or deduplicated an
    edge list in place would turn "report and refuse" into a silent rewrite of
    what the operator approved.
    """
    if not items:
        return []

    by_ref: dict[str, TicketStudioDraftItem] = {}
    for item in items:
        by_ref.setdefault(item.ref, item)
    known_refs = frozenset(by_ref)
    slugs = frozenset(known_workspace_slugs)

    violations = _duplicate_ref_violations(items)
    for item in items:
        violations.extend(_workspace_violations(item, slugs))
        violations.extend(_target_violations(item, known_refs))
    violations.extend(_ancestor_wait_violations(items, by_ref))
    violations.extend(_dependency_cycle_refs(items, known_refs))
    return violations
