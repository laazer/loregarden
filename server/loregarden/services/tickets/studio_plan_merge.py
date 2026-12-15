"""Merge one expansion turn into an existing Ticket Studio plan draft.

The TinkerCG reference plan rendered into the scope schema measures 505,018
characters against a ``SCOPE_REPLY_CAP`` of 200,000 (PLAN-SCOPE-LOSSLESS R1,
measured at plan time, not estimated). No single scope reply can carry it, so a
plan this size is built over successive turns: the operator expands one ref at a
time and each reply replaces only what sits under it.

"Under that ref" is the whole SUBTREE, and the ref itself survives. Both halves
are load-bearing. Replacing only the direct children orphans the grandchildren
onto a parent_ref that no longer exists, and `find_hierarchy_violations` then
rejects the whole draft; deleting the ref itself deletes the milestone the
operator just asked to expand, and every edge pointing at it dangles.

Everything outside that subtree comes through byte-identical — including an
incoming item that re-uses a ref already in use elsewhere, which is dropped
rather than allowed to overwrite. A merge that preserved title and type while
dropping `depends_on` would silently empty the plan's edges, which is the one
failure this module exists to make impossible.
"""

from __future__ import annotations

from loregarden.models.domain import TicketStudioDraftItem
from loregarden.services.draft_hierarchy import topo_sort_draft_items


def _descendant_refs(items: list[TicketStudioDraftItem], expand_ref: str) -> set[str]:
    """Every ref under ``expand_ref``, excluding the ref itself.

    Walks down by generation rather than up per item, so a parent_ref cycle
    elsewhere in the draft cannot hang the expansion.
    """
    children: dict[str, list[str]] = {}
    for item in items:
        if item.parent_ref:
            children.setdefault(item.parent_ref, []).append(item.ref)

    found: set[str] = set()
    queue = list(children.get(expand_ref, []))
    while queue:
        ref = queue.pop()
        if ref in found or ref == expand_ref:
            continue
        found.add(ref)
        queue.extend(children.get(ref, []))
    return found


def merge_expansion(
    existing: list[TicketStudioDraftItem],
    incoming: list[TicketStudioDraftItem],
    *,
    expand_ref: str,
) -> list[TicketStudioDraftItem]:
    """The draft after ``incoming`` replaces the subtree under ``expand_ref``.

    Raises ValueError when ``expand_ref`` names nothing in the draft: appending
    the items at the root instead would file a tinkercg feature under whichever
    milestone happened to be there, and nobody would be told.
    """
    known = {item.ref for item in existing}
    if expand_ref not in known:
        raise ValueError(
            f"Cannot expand '{expand_ref}': it is not a ref in this draft. "
            f"Known refs: {sorted(known)[:10]}"
        )

    replaced = _descendant_refs(existing, expand_ref)
    kept = [item for item in existing if item.ref not in replaced]
    kept_refs = {item.ref for item in kept}
    # A re-emitted ref outside the replaced subtree keeps its stored item: this is
    # what "leaving every other item byte-identical" means when the model repeats
    # itself, and the expanded ref is the commonest case of exactly that.
    fresh = [item for item in incoming if item.ref not in kept_refs]
    return topo_sort_draft_items([*kept, *fresh])
