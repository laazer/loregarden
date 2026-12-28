"""One failed leg degrades; every failed leg raises (lg-code-knowledge-1146, criteria 1, 2, 4).

`agent_search` guards nothing today: `service.obsidian.count_notes`,
`vault_notes_for_terms`, `graph.node_type_counts` and `graph.search_terms` are
called bare, so ONE broken leg takes down the reply including the leg that
answered. The criteria turn that into three outcomes — answered, answered from
a degraded path, nothing there — and the pair that matters is in ONE function:

    test_one_broken_leg_degrades_and_both_broken_raises

Criterion 2 is explicit that the degraded arm alone is not enough: a guard
without the throw converts a loud total failure into a field nobody reads,
which is the exact failure class this ticket exists to remove. The two arms are
therefore asserted in one function so neither can be shipped without the other.

**Both breakages are real, not mocked.** The graph leg is broken by a file that
is not a SQLite database at the per-workspace graph path — `is_file()` is true
of it, so readiness samples READ and the read itself raises
`sqlite3.DatabaseError`. The vault leg is broken by a dangling `.md` symlink
inside the vault, which `_iter_note_paths` must `stat()` to sort by mtime, so
it raises `FileNotFoundError`. Neither replaces a method: the real path runs
and fails the way the real path fails.

The typed reason is asserted STRUCTURALLY — an `Enum` member that is not a
`MemoryStoreState` — because the spec names no vocabulary for it. See the
test-design artifact's spec gaps: the field name `failures` is fixed by
criterion 3, the enum's own name is the implementer's to pick, and the tests
must not invent one they would then be the only reader of.
"""

from __future__ import annotations

import json
import sqlite3
from enum import Enum
from pathlib import Path
from unittest.mock import patch

import pytest
from loregarden.models.domain.enums import MemoryStoreKind, MemoryStoreState
from loregarden.services.memory_errors import MemoryStoreReadError
from loregarden.services.memory_service import AgentMemoryService
from loregarden.services.memory_store import ObsidianMemoryStore
from tests.mcp_helpers import call_mcp

#: One token that appears in both legs' fixture content and nowhere else, so a
#: hit is attributable and `select_terms` cannot drop it as too common.
TERM = "widdershins"

SLUG = "loregarden"


# --------------------------------------------------------------------------
# Fixtures. Every store, healthy and broken, is built here: a setup failure in
# a test body is indistinguishable from the red this stage hands over.
# --------------------------------------------------------------------------


def _seed_vault(vault: Path) -> None:
    """A blog_post note the vault leg will match. `blog_post` and `checkpoint`
    are the only note types `SEARCH_OBSIDIAN_KINDS` lets through."""
    store = ObsidianMemoryStore(vault)
    store.upsert_note(
        title=f"A {TERM} post",
        body=f"the {TERM} way round",
        workspace_slug=SLUG,
        note_type="blog_post",
    )


def _seed_graph(service: AgentMemoryService) -> None:
    service.require_graph(SLUG).upsert_node(
        title=f"A {TERM} memory",
        body=f"turning {TERM}",
        workspace_slug=SLUG,
        node_type="memory",
    )


def _break_graph(graph_base: Path) -> None:
    """A file that is not a database where the per-workspace graph belongs.

    `sample_readiness` stats the path, so this leg samples READ and the read
    raises — the one state `test_memory_search_breakers.py` already names as
    the one a resilient implementation turns into "read, and empty"."""
    target = graph_base.parent / SLUG / graph_base.name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"this is not a SQLite database" * 64)


def _break_vault(vault: Path) -> None:
    """A dangling `.md` symlink in the scope the vault leg walks.

    `_iter_note_paths` sorts by `p.stat().st_mtime`, which raises
    `FileNotFoundError` on a link with no target, so `count_notes` — the FIRST
    vault call `agent_search` makes — fails before any note is read."""
    blogposts = vault / "Loregarden" / "BlogPosts" / SLUG
    blogposts.mkdir(parents=True, exist_ok=True)
    (blogposts / "gone.md").symlink_to(blogposts / "no-such-note.md")


@pytest.fixture(name="vault")
def vault_fixture(tmp_path) -> Path:
    vault = tmp_path / "vault"
    vault.mkdir()
    _seed_vault(vault)
    return vault


@pytest.fixture(name="graph_base")
def graph_base_fixture(tmp_path) -> Path:
    base = tmp_path / "Loregarden" / "memory.db"
    base.parent.mkdir(parents=True)
    return base


@pytest.fixture(name="make_service")
def make_service_fixture(vault, graph_base):
    """A service over the real vault and the real graph, breakable per leg.

    Each call builds a fresh service over the SAME two paths, so the healthy
    reply and the degraded reply are comparable hit-for-hit — which is why the
    graph is seeded AT MOST ONCE. `upsert_node` with no id mints a new node,
    so re-seeding on a second call would hand the degraded reply a different
    row id from the baseline and fail a hit-for-hit comparison on the fixture
    rather than on the behaviour."""
    seeded = False

    def make(*, break_graph: bool = False, break_vault: bool = False) -> AgentMemoryService:
        nonlocal seeded
        service = AgentMemoryService(
            obsidian=ObsidianMemoryStore(vault), graph_sqlite_base=graph_base
        )
        if break_graph:
            _break_graph(graph_base)
        elif not seeded:
            _seed_graph(service)
            seeded = True
        if break_vault:
            _break_vault(vault)
        return service

    return make


@pytest.fixture(name="healthy")
def healthy_fixture(make_service) -> dict:
    """The reply both degraded arms are compared against."""
    return make_service().search(TERM, workspace_slugs=[SLUG])


# --------------------------------------------------------------------------
# Criteria 1 + 2 — the non-negotiable pair, in one function.
# --------------------------------------------------------------------------


def _failures(basis) -> dict:
    """`basis.failures`, or a failure naming the field criterion 3 adds."""
    assert hasattr(basis, "failures"), (
        "RetrievalBasis has no `failures` map; criterion 3 adds it as a frozen "
        "mapping from MemoryStoreKind to a closed typed reason"
    )
    return dict(basis.failures)


def _assert_typed_reason(reason) -> None:
    """The reason is a closed vocabulary, and is not the leg STATE again.

    Criterion 4's words: "'errored' is not 'why', so the typed reason sits
    beside the state". A `MemoryStoreState` in this slot, or a bare string,
    is the shape that passes a presence check while carrying nothing new."""
    assert isinstance(reason, Enum), f"the reason must be a closed enum member, got {reason!r}"
    assert not isinstance(reason, MemoryStoreState), (
        "the failure reason must not be the leg state restated: ERRORED says "
        "THAT it failed and the reason must say WHY"
    )
    assert str(reason.value).strip(), "the reason's wire value must not be blank"


def test_one_broken_leg_degrades_and_both_broken_raises(make_service, healthy):
    """Criteria 1 AND 2, deliberately in one function.

    Arm A: the graph is unreadable. The vault's hits come back UNCHANGED from
    the healthy case, the graph leg is ERRORED, and `failures` carries a typed
    reason for it.

    Arm B: both legs are unreadable. The call RAISES `MemoryStoreReadError`
    labelled with a store, rather than returning a reply with zero hits.

    Splitting these is what criterion 2 forbids: arm A alone ships the guard
    without the throw, which is a silent-failure machine wearing a basis field.
    """
    assert healthy["obsidian"], "fixture: the healthy vault leg must match the term"
    assert healthy["graph"], "fixture: the healthy graph leg must match the term"

    # --- arm A: one leg down is a DEGRADED ANSWER -------------------------
    degraded = make_service(break_graph=True).search(TERM, workspace_slugs=[SLUG])
    assert degraded["obsidian"] == healthy["obsidian"], (
        "the surviving leg's hits must be unchanged from the healthy case, not "
        "re-ranked or re-capped because its neighbour died"
    )
    assert degraded["graph"] == []
    basis = degraded["basis"]
    assert basis.legs[MemoryStoreKind.GRAPH.value] is MemoryStoreState.ERRORED
    failures = _failures(basis)
    assert MemoryStoreKind.GRAPH in failures, (
        "the failed leg must be named in the failures map by its MemoryStoreKind"
    )
    _assert_typed_reason(failures[MemoryStoreKind.GRAPH])
    assert MemoryStoreKind.VAULT not in failures, "a healthy leg records no failure"

    # --- arm B: EVERY leg down RAISES -------------------------------------
    with pytest.raises(MemoryStoreReadError) as caught:
        make_service(break_graph=True, break_vault=True).search(TERM, workspace_slugs=[SLUG])
    assert isinstance(caught.value.store, MemoryStoreKind), (
        "MemoryStoreReadError labels itself with the failing store "
        "(services/memory_errors.py); an unlabelled raise sends an operator at "
        "the wrong system"
    )
    assert str(caught.value).strip()


def test_a_broken_vault_leg_degrades_too_and_not_only_the_graph_leg(make_service, healthy):
    """Mutation killed: a guard around ONE leg.

    The smallest change that passes the arm-A assertion above is a `try` round
    the graph calls alone. The vault leg is the one that reads a synced
    filesystem, so it is the likelier of the two to fail in production.
    """
    degraded = make_service(break_vault=True).search(TERM, workspace_slugs=[SLUG])
    assert degraded["graph"] == healthy["graph"]
    assert degraded["obsidian"] == []
    basis = degraded["basis"]
    assert basis.legs[MemoryStoreKind.VAULT.value] is MemoryStoreState.ERRORED
    assert MemoryStoreKind.VAULT in _failures(basis)


def test_a_degraded_reply_is_not_reported_as_a_clean_zero_hit_emptiness(make_service):
    """Mutation killed: the failure recorded, and the emptiness left lying.

    With the graph broken and a query no vault note matches, both hit lists are
    empty. `search_emptiness` would call that NO_OVERLAP — "we looked and found
    nothing" — on an answer where one leg never looked at all. A reply may not
    claim a clean miss while `failures` is non-empty.
    """
    answer = make_service(break_graph=True).search("unrelatedquery", workspace_slugs=[SLUG])
    basis = answer["basis"]
    assert _failures(basis), "fixture: the graph leg must have failed"
    assert basis.partial is True
    assert basis.emptiness.value != "no_overlap", (
        "an answer with a failed leg has not established that nothing overlaps"
    )


def test_the_surviving_leg_keeps_its_own_counts_rather_than_inheriting_zero(make_service, healthy):
    """Mutation killed: zeroing the whole basis when a leg dies.

    `corpus_total`, `scanned` and `not_examined` are checked against each other
    at construction, so the cheap way to make a degraded basis construct is to
    pass zeros. That reports the surviving leg's corpus as empty, which fires
    the basis's own "zero corpus carries no information" note against an answer
    that DID match.
    """
    degraded = make_service(break_graph=True).search(TERM, workspace_slugs=[SLUG])
    assert degraded["basis"].corpus_total > 0
    assert degraded["basis"].scanned > 0


def test_a_healthy_search_records_no_failures_and_is_not_partial(healthy):
    """The other half of every assertion above: no false positive.

    A `failures` map that is non-empty on a healthy reply, or a `partial` that
    is always true, would pass every test in this module that only looks for
    presence.
    """
    assert _failures(healthy["basis"]) == {}
    assert healthy["basis"].partial is False


# --------------------------------------------------------------------------
# Criterion 5 — the two literal names. Spelled out, never parametrized:
# the name IS the specification, and a human greps for it.
# --------------------------------------------------------------------------


def test_database_outage_is_not_an_empty_memory_search(make_service):
    """Criterion 5, memory half. Paired with the prior-work test of the same
    shape in `test_database_outage_is_not_an_empty_prior_work_list`
    (tests/test_prior_work_outage.py).

    Both memory stores are unreadable. The one answer this may not give is
    `{"obsidian": [], "graph": []}` with a basis that reads as a clean miss:
    that is an outage rendered as "nothing has been recorded about this".
    """
    service = make_service(break_graph=True, break_vault=True)
    with pytest.raises(MemoryStoreReadError) as caught:
        service.search(TERM, workspace_slugs=[SLUG])
    assert caught.value.store in set(MemoryStoreKind)
    assert "read failed" in str(caught.value)


def test_the_memory_outage_mechanism_really_breaks_the_store(graph_base, vault):
    """Criterion 5's own trap, pinned: the mechanism must actually fail.

    Risk 5 of the spec — "a closed Session raises something the assertion does
    not match and the test passes for the wrong reason". Here the two breakages
    are exercised directly, so the outage test above cannot be green because
    nothing was broken.
    """
    _break_graph(graph_base)
    _break_vault(vault)
    service = AgentMemoryService(obsidian=ObsidianMemoryStore(vault), graph_sqlite_base=graph_base)
    with pytest.raises(sqlite3.DatabaseError):
        service.require_graph(SLUG).node_type_counts(SLUG)
    with pytest.raises(OSError):
        service.obsidian.count_notes(workspace_slug=SLUG)


# --------------------------------------------------------------------------
# Criterion 4 — the MCP reply carries the reason, not just the state.
# --------------------------------------------------------------------------


def _envelope(client, service) -> dict:
    with patch.object(AgentMemoryService, "from_settings", return_value=service):
        response = call_mcp(
            client,
            "loregarden_search_memory",
            {"query": TERM, "workspace_slug": SLUG, "limit": 5},
        )
    return response


def test_the_mcp_reply_carries_the_typed_reason_beside_the_leg_state(client, make_service):
    """Criterion 4. A degraded search is a RESULT, not an `isError`.

    The entry goes in `envelope_partial`, the one place the shared shape lives,
    so prior_work's envelope gets it too — hence `basis.failures` on the basis
    dict rather than a second spelling invented in `memory_tools`.
    """
    response = _envelope(client, make_service(break_graph=True))
    assert "isError" not in response["result"], (
        "a search that answered from one leg is a degraded ANSWER; marking the "
        "whole reply an error is the total failure this ticket removes"
    )
    answer = json.loads(response["result"]["content"][0]["text"])

    assert answer["obsidian"], "the surviving leg's hits must reach the agent"
    assert answer["partial"].get(MemoryStoreKind.GRAPH.value) == MemoryStoreState.ERRORED.value, (
        "`partial` names the failed leg by its MemoryStoreState, as "
        "`_search_envelope` already does for a non-READ leg"
    )
    failures = answer["basis"].get("failures")
    assert failures, "`basis.failures` must reach the wire with the typed reason"
    assert MemoryStoreKind.GRAPH.value in failures
    reason = failures[MemoryStoreKind.GRAPH.value]
    assert isinstance(reason, str) and reason.strip(), (
        "the reason crosses the wire as its enum VALUE; `as_dict()` is json.dumps'd with no encoder"
    )
    assert reason != MemoryStoreState.ERRORED.value, "'errored' is not 'why'"


def test_a_healthy_mcp_reply_carries_no_failures_key_at_all(client, make_service):
    """Criterion 3's presence-is-the-signal rule, observed at the boundary.

    `as_dict()` emits `failures` only when non-empty, so a consumer reads the
    field's PRESENCE. An always-present `"failures": {}` makes every reply look
    like it was checked for degradation by a reader that only tests truthiness
    of the key.
    """
    answer = json.loads(_envelope(client, make_service())["result"]["content"][0]["text"])
    assert "failures" not in answer["basis"]
