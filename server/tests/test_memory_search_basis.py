"""`AgentMemoryService.search` ships its basis, and scope is enforced at the
join (AC2b, AC7b-d, AC11a, AC12).

Today `search` returns `{query, workspace_slug, obsidian[], graph[]}` and never
calls `store_readiness`. An unconfigured graph and a configured, empty graph
produce the same `[]`, so an agent reading an empty list cannot tell "there is
nothing to know" from "nobody wired the store up". `store_readiness` already
answers that from the path without opening the file — which matters, because
constructing a `MemoryGraphStore` CREATES one, and a wrong path would then read
back as a real store that happened to be empty.

The scope tests overturn the earlier reading that the per-workspace file is the
scope. `_graph_path_for_workspace` returns the shared BASE file for an empty
slug, so `memory_nodes` in that file carries rows for more than one
`workspace_slug`. There is a tenant column and it can collide.
"""

from __future__ import annotations

import json
import sqlite3

import pytest
from loregarden.models.domain.enums import MemoryStoreKind, MemoryStoreState
from loregarden.services.memory_store import AgentMemoryService, MemoryGraphStore
from loregarden.services.retrieval_basis import RetrievalBasis


@pytest.fixture(name="graph_base")
def graph_base_fixture(tmp_path):
    base = tmp_path / "Loregarden" / "memory.db"
    base.parent.mkdir(parents=True)
    return base


@pytest.fixture(name="service")
def service_fixture(graph_base):
    return AgentMemoryService(obsidian=None, graph_sqlite_base=graph_base)


def _node(service: AgentMemoryService, slug: str, title: str, **kw) -> dict:
    return service.require_graph(slug).upsert_node(
        title=title, workspace_slug=slug, node_type="memory", **kw
    )


# --- AC2(b) the basis beside obsidian and graph -----------------------------


def test_the_search_envelope_carries_a_retrieval_basis(service):
    _node(service, "ws", "A memory about retrieval")
    answer = service.search("retrieval", workspace_slug="ws")
    assert set(answer) >= {"query", "workspace_slug", "obsidian", "graph", "basis"}
    assert isinstance(answer["basis"], RetrievalBasis)


def test_an_unconfigured_leg_reports_unconfigured_and_not_read_and_empty(tmp_path):
    """The gap this criterion exists for.

    No graph has ever been written for this workspace, so the file does not
    exist. The hits are `[]` either way; only the leg state separates "the
    store said nothing" from "there was no store".
    """
    service = AgentMemoryService(obsidian=None, graph_sqlite_base=tmp_path / "nowhere" / "m.db")
    answer = service.search("retrieval", workspace_slug="ws")
    assert answer["graph"] == []
    assert answer["basis"].legs[MemoryStoreKind.GRAPH.value] is MemoryStoreState.UNCONFIGURED


def test_a_configured_and_empty_leg_reports_read(service):
    """Empty is a real answer when a real store gave it."""
    service.require_graph("ws")  # the store now exists and holds nothing
    answer = service.search("retrieval", workspace_slug="ws")
    assert answer["graph"] == []
    assert answer["basis"].legs[MemoryStoreKind.GRAPH.value] is MemoryStoreState.READ


def test_the_basis_is_built_without_opening_the_store(tmp_path):
    """`store_readiness` answers from the path. Constructing a graph creates it.

    If the basis were built by opening the store, this call would leave an
    empty SQLite file behind and the next read would report READ for a store
    that was never configured.
    """
    missing = tmp_path / "nowhere" / "m.db"
    service = AgentMemoryService(obsidian=None, graph_sqlite_base=missing)
    service.search("retrieval", workspace_slug="ws")
    assert not missing.exists()
    assert not (missing.parent / "ws" / missing.name).exists()


def test_the_leg_states_are_memory_store_state_members(service):
    _node(service, "ws", "A memory about retrieval")
    basis = service.search("retrieval", workspace_slug="ws")["basis"]
    assert basis.legs
    assert all(isinstance(state, MemoryStoreState) for state in basis.legs.values())


def test_the_memory_path_memoizes_nothing(service):
    """The pin for the cache key deferred onto lg-code-knowledge-284."""
    _node(service, "ws", "First memory about retrieval")
    assert len(service.search("retrieval", workspace_slug="ws")["graph"]) == 1
    _node(service, "ws", "Second memory about retrieval")
    assert len(service.search("retrieval", workspace_slug="ws")["graph"]) == 2


# --- AC11(a) partiality is one field carrying values, not key names ---------


def test_a_degraded_leg_appears_in_partial_as_key_to_value(client):
    """The producers already hold the answer; naming only the key discards it.

    Read through the MCP envelope, because that is where an agent meets it.
    """
    from tests.mcp_helpers import call_mcp

    response = call_mcp(
        client,
        "loregarden_search_memory",
        {"query": "retrieval", "workspace_slug": "loregarden"},
    )
    payload = json.loads(response["result"]["content"][0]["text"])
    partial = payload["partial"]
    assert isinstance(partial, dict)
    assert not isinstance(partial, list)
    assert all(isinstance(value, (str, int, float, bool, dict, list)) for value in partial.values())
    assert set(partial) <= {kind.value for kind in MemoryStoreKind} | {"terms", "truncated"}


def test_the_untouched_sentence_covers_the_queried_workspace_only(service):
    """Naming zero-hit areas in other workspaces would mean opening their
    SQLite files, which is the speculative work `store_readiness` avoids."""
    _node(service, "ws", "A memory about retrieval")
    _node(service, "other", "A memory about retrieval")
    sentence = service.search("retrieval", workspace_slug="ws")["basis"].untouched_sentence
    assert "other" not in sentence
    assert sentence == "" or "ws" in sentence


# --- AC7(c) the slug is resolved once, at the boundary ----------------------


def test_an_unresolvable_slug_is_refused_at_the_agent_entry_point(client):
    """Today `workspace_slug` is passed straight through, unresolved.

    It must resolve to a `Workspace` row once, at the boundary, and raise the
    typed unknown-slug condition when it does not — which reaches the agent as
    a shaped reply rather than an empty hit list.
    """
    from tests.mcp_helpers import call_mcp

    response = call_mcp(
        client,
        "loregarden_search_memory",
        {"query": "retrieval", "workspace_slug": "no-such-workspace"},
    )
    payload = json.loads(response["result"]["content"][0]["text"])
    assert "isError" not in response["result"]
    assert "no-such-workspace" in payload["error"]
    assert payload["remedy"].strip()


# --- AC7(d) the graph path rejects a slug that is not a bare segment --------


@pytest.mark.parametrize("slug", ["../other", "a/b", "/absolute", "..", "other/../ws"])
def test_a_slug_that_is_not_a_bare_path_segment_is_rejected(service, graph_base, slug):
    """Reject, never slugify.

    Slugifying would quietly relocate an existing workspace's graph file and
    make a live workspace's memory read as empty — a worse outcome than the
    traversal, because nothing would report it.
    """
    with pytest.raises(ValueError):
        service.graph_path(slug)


def test_rejection_does_not_relocate_or_create_anything(service, graph_base):
    before = sorted(p.name for p in graph_base.parent.rglob("*"))
    with pytest.raises(ValueError):
        service.graph_path("../other")
    assert sorted(p.name for p in graph_base.parent.rglob("*")) == before


def test_a_bare_slug_still_resolves_to_its_own_file(service, graph_base):
    assert service.graph_path("ws") == graph_base.parent / "ws" / graph_base.name


def test_an_empty_slug_still_resolves_to_the_shared_base_file(service, graph_base):
    """Unchanged on purpose: it is why the base file is multi-tenant, which is
    what the relation-join tests below are about."""
    assert service.graph_path("") == graph_base


# --- AC7(b) the relation joins carry workspace_slug on both sides -----------


def _base_store_with_two_tenants(graph_base) -> MemoryGraphStore:
    """Two workspaces' nodes in the shared BASE file, with one colliding id.

    This is reachable today: an empty slug resolves to the base file, and
    `MemoryGraphStore.search` filters `workspace_slug` only when the slug is
    non-empty.
    """
    store = MemoryGraphStore(graph_base)
    store.upsert_node(node_id="anchor", title="Anchor", workspace_slug="ws", node_type="memory")
    store.upsert_node(node_id="mine", title="Mine", workspace_slug="ws", node_type="memory")
    store.upsert_node(node_id="theirs", title="Theirs", workspace_slug="other", node_type="memory")
    store.create_relation(source_id="anchor", target_id="mine")
    store.create_relation(source_id="anchor", target_id="theirs")
    store.create_relation(source_id="theirs", target_id="anchor")
    return store


def test_an_outbound_relation_does_not_surface_another_workspaces_node(graph_base):
    store = _base_store_with_two_tenants(graph_base)
    titles = {
        row["title"]
        for row in store.related_nodes(["anchor"], workspace_slug="ws")
        if row["direction"].value == "out"
    }
    assert titles == {"Mine"}


def test_an_inbound_relation_does_not_surface_another_workspaces_node(graph_base):
    """Both sides, because the `in` leg is a separate SELECT with its own join."""
    store = _base_store_with_two_tenants(graph_base)
    neighbours = store.related_nodes(["anchor"], workspace_slug="ws")
    assert all(row["title"] != "Theirs" for row in neighbours)


def test_related_nodes_requires_the_workspace_it_is_scoped_to(graph_base):
    """An optional scope is an unscoped query on every caller that forgets it."""
    store = _base_store_with_two_tenants(graph_base)
    with pytest.raises(TypeError):
        store.related_nodes(["anchor"])


def test_a_relation_written_across_two_slugs_in_the_base_file_does_not_cross(graph_base):
    """The base file's multi-tenancy, written out at the SQL level.

    `memory_nodes.id` is a primary key, so two workspaces cannot literally
    share an id — the reachable form of the surveyed collision is an edge whose
    two ends sit in different `workspace_slug` values inside one file. Without
    the tenant column in the join condition, one workspace's relation surfaces
    the other's title.
    """
    store = MemoryGraphStore(graph_base)
    with sqlite3.connect(graph_base) as conn:
        conn.execute(
            "INSERT INTO memory_nodes "
            "(id, title, body, tags_json, ticket_id, workspace_slug, node_type, "
            " created_at, updated_at, discredited, aliases_json) "
            "VALUES ('shared', 'Theirs', '', '[]', '', 'other', 'memory', "
            "'2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', 0, '[]')"
        )
        conn.execute(
            "INSERT INTO memory_nodes "
            "(id, title, body, tags_json, ticket_id, workspace_slug, node_type, "
            " created_at, updated_at, discredited, aliases_json) "
            "VALUES ('anchor', 'Anchor', '', '[]', '', 'ws', 'memory', "
            "'2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00', 0, '[]')"
        )
        conn.execute(
            "INSERT INTO memory_relations (id, source_id, target_id, relation_type, created_at) "
            "VALUES ('rel-1', 'anchor', 'shared', 'related', '2026-01-01T00:00:00+00:00')"
        )

    assert store.related_nodes(["anchor"], workspace_slug="ws") == []


# --- AC12 legacy provenance reads unknown, never complete -------------------


def test_a_row_written_before_provenance_existed_reads_origin_kind_as_none(graph_base):
    """`_ensure_origin_columns` adds the columns `TEXT NULL` and names the
    forbidden inference in its own docstring. This is the pin that makes the
    criterion checkable rather than merely true today.

    The row is written into a schema that predates the columns, then read back
    through the migrating open — which is exactly the live upgrade path.
    """
    legacy = graph_base.parent / "legacy.db"
    with sqlite3.connect(legacy) as conn:
        conn.executescript(
            """
            CREATE TABLE memory_nodes (
                id TEXT PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
                tags_json TEXT NOT NULL DEFAULT '[]', ticket_id TEXT NOT NULL DEFAULT '',
                workspace_slug TEXT NOT NULL DEFAULT '', node_type TEXT NOT NULL DEFAULT 'memory',
                created_at TEXT NOT NULL, updated_at TEXT NOT NULL
            );
            CREATE TABLE memory_relations (
                id TEXT PRIMARY KEY, source_id TEXT NOT NULL, target_id TEXT NOT NULL,
                relation_type TEXT NOT NULL DEFAULT 'related', created_at TEXT NOT NULL
            );
            INSERT INTO memory_nodes (id, title, workspace_slug, created_at, updated_at)
            VALUES ('old', 'Written before provenance', 'ws',
                    '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00');
            """
        )

    rows = MemoryGraphStore(legacy).search("provenance", workspace_slug="ws")
    assert [row["id"] for row in rows] == ["old"]
    assert rows[0]["origin_kind"] is None
    assert rows[0]["origin_ref"] is None


def test_no_backfill_in_this_change_defaults_a_provenance_column(graph_base):
    """Adding a column, or a default, to satisfy the wording would be worse
    than nothing: a guess stored as a fact on every old row."""
    MemoryGraphStore(graph_base)
    with sqlite3.connect(graph_base) as conn:
        columns = {row[1]: row[4] for row in conn.execute("PRAGMA table_info(memory_nodes)")}
    assert columns["origin_kind"] is None
    assert columns["origin_ref"] is None
