"""`initiative_workspace_slugs` — which workspaces an initiative's knowledge
spans (lg-carry-product-829, R1, AC01-AC04).

One pure read: the caller's own workspace first, then every other workspace
the initiatives covering that ticket reach. Recall fans out over this list; it
is not a memory concept and knows nothing about a memory store (C6).

Two readings the criteria settle, pinned here because both are cheap to get
wrong and neither raises when it is:

* coverage is derived from an initiative's **roots**, not its whole subtree
  (C3). `hierarchy_service` and `ticket_service` both refuse a non-initiative
  parent in a different workspace, so a covered ticket always shares its
  root's workspace. The subtree walk returns the same set for an order of
  magnitude more rows, and the push path (lg-carry-product-3288) runs this on
  every prompt build;
* membership is asked over the **whole parent chain**, not the ticket alone
  (R1/AC03). A feature whose milestone an initiative tracks is covered by that
  initiative, and asking only about the feature answers `[own]`.

The order is own-slug-first, not sorted. A sorted answer is right half the
time by accident, so `test_...own_workspace_is_first_even_when_it_sorts_last`
exists to kill it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
from loregarden.models.domain import InitiativeMember, Ticket, WorkItemType
from loregarden.services.initiative_coverage import initiative_workspace_slugs
from loregarden.testing.factories import make_ticket, make_workspace
from sqlalchemy import text
from sqlmodel import Session


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


def _workspace(session: Session, slug: str):
    return make_workspace(session, slug=slug)


def _initiative(session: Session, title: str) -> Ticket:
    return make_ticket(
        session,
        workspace_id=None,
        external_id=f"init-{title}",
        title=title,
        work_item_type=WorkItemType.INITIATIVE,
    )


def _ticket(
    session: Session,
    slug: str,
    name: str,
    *,
    parent: Ticket | None = None,
    kind: WorkItemType = WorkItemType.TASK,
) -> Ticket:
    return make_ticket(
        session,
        workspace_id=_workspace(session, slug).id,
        external_id=name,
        title=name,
        work_item_type=kind,
        parent_ticket_id=parent.id if parent else None,
    )


def _track(session: Session, initiative: Ticket, ticket: Ticket) -> None:
    """Membership written straight to the row.

    `initiative_membership.add_member` enforces rules this suite is not about
    (an already-covered ticket, a member inside a member's subtree), and the
    derivation must answer from the stored row whatever route put it there.
    """
    session.add(InitiativeMember(initiative_id=initiative.id, ticket_id=ticket.id))
    session.commit()


# ==========================================================================
# AC01 — own slug first, the initiative's other workspaces after, deduped
# ==========================================================================


def test_a_ticket_under_an_initiative_gets_every_workspace_that_initiative_reaches(session):
    """AC01. Two roots in two workspaces; a ticket under one of them sees both."""
    initiative = _initiative(session, "shared")
    alpha_root = _ticket(session, "alpha", "alpha-milestone", parent=initiative)
    _ticket(session, "beta", "beta-milestone", parent=initiative)
    leaf = _ticket(session, "alpha", "alpha-leaf", parent=alpha_root)

    slugs = initiative_workspace_slugs(session, leaf)

    assert slugs[0] == "alpha", "the caller's own workspace is first"
    assert set(slugs) == {"alpha", "beta"}
    assert len(slugs) == len(set(slugs)), "deduped"


def test_a_ticket_under_no_initiative_and_in_no_membership_gets_only_its_own_workspace(session):
    """AC01's floor, and today's behaviour: the scope collapses to `[own]`.

    Pinned as an exact list rather than a membership check, because an
    implementation that returned every registered workspace would satisfy a
    looser assertion and quietly widen every search in the control plane.
    """
    _workspace(session, "beta")  # registered, and no initiative joins the two
    lonely = _ticket(session, "alpha", "alpha-lonely")

    assert initiative_workspace_slugs(session, lonely) == ["alpha"]


def test_the_answer_is_stable_across_calls(session):
    """AC01 says "a stable order". Two calls on an unchanged database that
    disagree make the fan-out, its cap and its reply order nondeterministic."""
    initiative = _initiative(session, "shared")
    for slug in ("delta", "beta", "charlie", "alpha"):
        _ticket(session, slug, f"{slug}-milestone", parent=initiative)
    leaf = _ticket(session, "alpha", "alpha-leaf")
    _track(session, initiative, leaf)

    assert initiative_workspace_slugs(session, leaf) == initiative_workspace_slugs(session, leaf)


def test_own_workspace_is_first_even_when_it_sorts_last(session):
    """BREAKER for AC01's ordering: a `sorted()` implementation passes every
    other test in this file. The caller's own workspace is the one whose
    grounding verdicts are computable, so first is not cosmetic."""
    initiative = _initiative(session, "shared")
    _ticket(session, "alpha", "alpha-milestone", parent=initiative)
    zeta_root = _ticket(session, "zeta", "zeta-milestone", parent=initiative)
    leaf = _ticket(session, "zeta", "zeta-leaf", parent=zeta_root)

    assert initiative_workspace_slugs(session, leaf)[0] == "zeta"


def test_a_workspace_reached_by_several_roots_is_named_once(session):
    """BREAKER for "deduped": three roots, two of them in one workspace."""
    initiative = _initiative(session, "shared")
    _ticket(session, "beta", "beta-one", parent=initiative)
    _ticket(session, "beta", "beta-two", parent=initiative)
    leaf = _ticket(session, "alpha", "alpha-leaf", parent=initiative)

    slugs = initiative_workspace_slugs(session, leaf)

    assert slugs == ["alpha", "beta"]


def test_the_own_workspace_appearing_among_the_roots_is_not_repeated(session):
    """BREAKER: `[own, *derived]` concatenated without a dedupe returns
    `["alpha", "alpha", "beta"]`, and the fan-out then searches one graph file
    twice and double-counts its corpus in the basis."""
    initiative = _initiative(session, "shared")
    alpha_root = _ticket(session, "alpha", "alpha-milestone", parent=initiative)
    _ticket(session, "beta", "beta-milestone", parent=initiative)

    assert initiative_workspace_slugs(session, alpha_root) == ["alpha", "beta"]


def test_a_root_bound_to_no_workspace_contributes_no_empty_slug(session):
    """BREAKER: an initiative binds to no workspace (`workspace_id` is None).

    An empty slug is not "no workspace" downstream — `graph_path_for_workspace`
    reads it as the shared multi-tenant BASE file, so one `None` leaking into
    this list is a cross-tenant read reachable from a derivation.
    """
    initiative = _initiative(session, "shared")
    nested = _initiative(session, "nested")
    nested.parent_ticket_id = initiative.id
    session.add(nested)
    session.commit()
    leaf = _ticket(session, "alpha", "alpha-leaf", parent=initiative)

    slugs = initiative_workspace_slugs(session, leaf)

    assert all(slug for slug in slugs), f"no empty or falsy slug: {slugs!r}"
    assert None not in slugs


def test_the_initiative_is_the_nearest_initiative_ancestor_not_the_direct_parent(session):
    """AC01 through a chain: leaf -> feature -> milestone -> initiative."""
    initiative = _initiative(session, "shared")
    milestone = _ticket(
        session, "alpha", "alpha-milestone", parent=initiative, kind=WorkItemType.MILESTONE
    )
    feature = _ticket(
        session, "alpha", "alpha-feature", parent=milestone, kind=WorkItemType.FEATURE
    )
    _ticket(session, "beta", "beta-milestone", parent=initiative)
    leaf = _ticket(session, "alpha", "alpha-leaf", parent=feature)

    assert initiative_workspace_slugs(session, leaf) == ["alpha", "beta"]


# ==========================================================================
# AC02 — a ticket two initiatives cover gets the union
# ==========================================================================


def test_two_initiatives_covering_one_ticket_give_the_union_of_their_workspaces(session):
    """AC02. One initiative parents the ticket's tree; the other tracks it."""
    parenting = _initiative(session, "parenting")
    tracking = _initiative(session, "tracking")
    _ticket(session, "beta", "beta-milestone", parent=parenting)
    _ticket(session, "gamma", "gamma-milestone", parent=tracking)
    leaf = _ticket(session, "alpha", "alpha-leaf", parent=parenting)
    _track(session, tracking, leaf)

    slugs = initiative_workspace_slugs(session, leaf)

    assert slugs[0] == "alpha"
    assert set(slugs) == {"alpha", "beta", "gamma"}
    assert len(slugs) == len(set(slugs))


def test_the_union_is_a_union_and_not_the_first_initiative_found(session):
    """BREAKER for AC02: an implementation that stops at the nearest
    initiative ancestor returns `["alpha", "beta"]` here and passes every
    single-initiative test above. The tracked initiative's workspace is the
    one a reader would never see."""
    parenting = _initiative(session, "parenting")
    tracking = _initiative(session, "tracking")
    _ticket(session, "beta", "beta-milestone", parent=parenting)
    _ticket(session, "gamma", "gamma-milestone", parent=tracking)
    leaf = _ticket(session, "alpha", "alpha-leaf", parent=parenting)
    _track(session, tracking, leaf)

    assert "gamma" in initiative_workspace_slugs(session, leaf)


# ==========================================================================
# AC03 — membership held by an ANCESTOR, not only by the ticket
# ==========================================================================


def test_a_ticket_whose_parent_is_an_initiative_member_gets_that_initiatives_workspaces(session):
    """AC03, the exact sentence: the membership row names the parent."""
    initiative = _initiative(session, "shared")
    _ticket(session, "beta", "beta-milestone", parent=initiative)
    feature = _ticket(session, "alpha", "alpha-feature", kind=WorkItemType.FEATURE)
    leaf = _ticket(session, "alpha", "alpha-leaf", parent=feature)
    _track(session, initiative, feature)

    slugs = initiative_workspace_slugs(session, leaf)

    assert slugs[0] == "alpha"
    assert "beta" in slugs, "the membership is the parent's; the child is still covered"


def test_membership_held_by_a_grandparent_counts_too(session):
    """BREAKER for AC03: "ask the ticket and its parent" is the cheapest fix
    that passes the test above, and `initiative_coverage` brings a member's
    WHOLE subtree, not its children. R1 says the whole chain is asked once."""
    initiative = _initiative(session, "shared")
    _ticket(session, "beta", "beta-milestone", parent=initiative)
    milestone = _ticket(session, "alpha", "alpha-milestone", kind=WorkItemType.MILESTONE)
    feature = _ticket(
        session, "alpha", "alpha-feature", parent=milestone, kind=WorkItemType.FEATURE
    )
    leaf = _ticket(session, "alpha", "alpha-leaf", parent=feature)
    _track(session, initiative, milestone)

    assert "beta" in initiative_workspace_slugs(session, leaf)


def test_membership_held_by_the_ticket_itself_still_counts(session):
    """The case that works today, kept so widening the question does not
    narrow it: `initiatives_tracking` is asked over the chain INCLUDING the
    ticket, not over its ancestors alone."""
    initiative = _initiative(session, "shared")
    _ticket(session, "beta", "beta-milestone", parent=initiative)
    leaf = _ticket(session, "alpha", "alpha-leaf")
    _track(session, initiative, leaf)

    assert initiative_workspace_slugs(session, leaf) == ["alpha", "beta"]


def test_a_sibling_subtree_does_not_leak_through_the_chain(session):
    """BREAKER: walking the chain must ask about ANCESTORS, not descendants of
    an ancestor. A tracked sibling under the same parent is not this ticket's
    coverage, and an implementation that collected membership over a subtree
    would pull `gamma` in."""
    initiative = _initiative(session, "shared")
    _ticket(session, "gamma", "gamma-milestone", parent=initiative)
    parent = _ticket(session, "alpha", "alpha-parent", kind=WorkItemType.FEATURE)
    sibling = _ticket(session, "alpha", "alpha-sibling", parent=parent)
    leaf = _ticket(session, "alpha", "alpha-leaf", parent=parent)
    _track(session, initiative, sibling)

    assert initiative_workspace_slugs(session, leaf) == ["alpha"]


# ==========================================================================
# AC04 — a parent-chain cycle terminates
# ==========================================================================


def test_a_parent_chain_that_loops_terminates_and_returns(session):
    """AC04. `initiative_membership._ancestors` guards the same walk with a
    `seen` set; this one must too. The failure mode is a recursion that never
    returns, so the assertion is that a value comes back at all — a hang is
    the defect, and `pytest-timeout` is what reports it."""
    first = _ticket(session, "alpha", "alpha-first")
    second = _ticket(session, "alpha", "alpha-second", parent=first)
    first.parent_ticket_id = second.id
    session.add(first)
    session.commit()

    slugs = initiative_workspace_slugs(session, first)

    assert slugs[0] == "alpha", "it still answers for the workspace it can see"
    assert len(slugs) == len(set(slugs))


def test_a_ticket_pointing_at_itself_as_its_parent_terminates(session):
    """BREAKER for AC04: a `seen` set seeded AFTER the first hop misses the
    one-node loop, which is the shape a bad reparent actually writes."""
    only = _ticket(session, "alpha", "alpha-only")
    only.parent_ticket_id = only.id
    session.add(only)
    session.commit()

    assert initiative_workspace_slugs(session, only) == ["alpha"]


def test_a_cycle_above_an_initiative_still_reports_what_was_reachable(session):
    """BREAKER for AC04: terminating by throwing the whole answer away is not
    "returns". The initiative below the loop was already found, and dropping
    it turns a data defect into silently narrowed recall."""
    initiative = _initiative(session, "shared")
    _ticket(session, "beta", "beta-milestone", parent=initiative)
    leaf = _ticket(session, "alpha", "alpha-leaf")
    _track(session, initiative, leaf)
    loop_top = _ticket(session, "alpha", "alpha-loop", parent=leaf)
    leaf.parent_ticket_id = loop_top.id
    session.add(leaf)
    session.commit()

    assert set(initiative_workspace_slugs(session, leaf)) == {"alpha", "beta"}


def test_a_parent_id_naming_no_row_stops_without_raising(session):
    """A dangling `parent_ticket_id` is the other way the walk ends early.
    `_ancestors` breaks on it; so does this.

    The parent is deleted out from under the child rather than invented: the
    foreign key refuses an id that never existed, and the state this guards is
    the one a deleted row actually leaves behind.
    """
    gone = _ticket(session, "alpha", "alpha-gone")
    orphan = _ticket(session, "alpha", "alpha-orphan", parent=gone)
    session.execute(text("PRAGMA foreign_keys=OFF"))
    session.execute(text("DELETE FROM tickets WHERE id = :id"), {"id": gone.id})
    session.commit()
    session.expire_all()

    assert initiative_workspace_slugs(session, orphan) == ["alpha"]


# ==========================================================================
# C3 / C6 — the derivation's two standing constraints
# ==========================================================================


def _coverage_source() -> ast.Module:
    path = (
        Path(__file__).resolve().parents[1] / "loregarden" / "services" / "initiative_coverage.py"
    )
    return ast.parse(path.read_text(encoding="utf-8"))


def test_the_derivation_module_imports_nothing_from_the_memory_layer(session):
    """C6, asserted rather than asked of a reviewer.

    `initiative_coverage` answers "what does an initiative cover". The moment
    it imports a memory module there are two answers to that question, and the
    next reader has to find out which one their caller took. The constraint is
    only enforceable at the import, so it is checked there.
    """
    imported: set[str] = set()
    for node in ast.walk(_coverage_source()):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)

    offenders = sorted(name for name in imported if "memory" in name)
    assert offenders == [], f"the derivation must stay free of memory concepts: {offenders}"


def test_the_derivation_does_not_walk_the_covered_subtree(session):
    """C3, pinned where it can be read: `initiative_workspace_slugs` must not
    reach `initiative_coverage()` or `covered_ticket_ids()`.

    Both are correct and both are the expensive answer — 356 covered tickets
    against 56 roots on the largest live initiative, for an identical set of
    slugs — and the push path runs this derivation on every prompt build. The
    expensive version looks like the obvious one, so the cheap one is pinned.
    """
    [function] = [
        node
        for node in _coverage_source().body
        if isinstance(node, ast.FunctionDef) and node.name == "initiative_workspace_slugs"
    ]
    called = {
        node.func.id
        for node in ast.walk(function)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }

    assert "initiative_coverage" not in called
    assert "covered_ticket_ids" not in called
    assert "descendants_by_root" not in called
    assert ast.get_docstring(function), "C3's justification belongs in the docstring"
