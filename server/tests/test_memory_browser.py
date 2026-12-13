"""The knowledge browser's read API and node provenance (766)."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from unittest.mock import patch

import pytest
from loregarden.models.domain import (
    AgentRun,
    MemoryOriginKind,
    MemoryRelationType,
    RunStatus,
    WorkItemType,
)
from loregarden.services.memory_browser import MemoryNodeRecord, NodeVersion, node_record
from loregarden.services.memory_history import HISTORY_KEEP_PER_NODE, ChangeAttribution
from loregarden.services.memory_service import AgentMemoryService
from loregarden.services.tickets.ticket_service import TicketService
from sqlalchemy import event
from sqlmodel import Session
from tests.memory_helpers import frozen_clock

WS = "kb"


@pytest.fixture
def memory() -> AgentMemoryService:
    return AgentMemoryService.from_settings()


@pytest.fixture
def three_nodes(memory) -> dict[str, str]:
    """Three learnings, oldest first, with an edge from the newest to the oldest
    and one between the two newest."""
    ids = {}
    with frozen_clock(
        "2026-01-01T00:00:00+00:00", "2026-01-02T00:00:00+00:00", "2026-01-03T00:00:00+00:00"
    ):
        for name in ("old", "mid", "new"):
            ids[name] = memory.upsert_memory(
                title=f"{name} lesson", body=f"body of {name}", workspace_slug=WS
            )["graph"]["id"]
    memory.create_relation(source_id=ids["new"], target_id=ids["old"], workspace_slug=WS)
    memory.create_relation(
        source_id=ids["new"],
        target_id=ids["mid"],
        relation_type=MemoryRelationType.SUPPORTS,
        workspace_slug=WS,
    )
    return ids


def _graph(client, **params):
    response = client.get("/api/memory/graph", params={"workspace_slug": WS, **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_the_graph_lists_nodes_and_the_edges_between_them(client, three_nodes):
    graph = _graph(client)

    assert graph["configured"] is True
    assert graph["source"] == "list"
    assert {n["id"] for n in graph["nodes"]} == set(three_nodes.values())
    assert graph["counts"] == {"entities": 3, "links": 2}
    assert graph["type_counts"] == {"memory": 3}


def test_an_edge_to_a_node_outside_the_window_is_not_returned(client, three_nodes):
    # Nodes list newest first, so limit=2 drops "old" — and the edge to it.
    graph = _graph(client, limit=2)

    returned = {n["id"] for n in graph["nodes"]}
    assert three_nodes["old"] not in returned
    assert all(
        r["source_id"] in returned and r["target_id"] in returned for r in graph["relations"]
    )
    assert graph["counts"]["links"] == len(graph["relations"])
    assert graph["truncated"] is True


def test_a_query_searches_and_says_so(client, three_nodes):
    graph = _graph(client, q="body of mid")

    assert graph["source"] == "search"
    assert [n["id"] for n in graph["nodes"]] == [three_nodes["mid"]]
    assert graph["relations"] == []


def test_node_type_filters_the_window(client, memory, three_nodes):
    memory.append_learning(
        ticket_id="t", workspace_slug=WS, content="Learned a thing.", title="A learning"
    )
    graph = _graph(client, node_type="learning")

    assert [n["title"] for n in graph["nodes"]] == ["A learning"]
    assert graph["type_counts"] == {"memory": 3, "learning": 1}


def test_no_configured_graph_is_a_setup_state_not_an_empty_list(client):
    with patch("loregarden.services.memory_service.resolved_memory_sqlite_path", return_value=None):
        graph = _graph(client)

    assert (graph["configured"], graph["nodes"]) == (False, [])


def test_a_configured_but_unwritten_graph_is_empty_and_is_not_created(client, memory):
    path = memory.graph_path("never-written")
    graph = client.get("/api/memory/graph", params={"workspace_slug": "never-written"}).json()

    assert (graph["configured"], graph["nodes"]) == (True, [])
    assert path is not None and not path.exists()


def test_a_discredited_node_is_out_of_the_graph_but_readable_by_id(client, memory, three_nodes):
    memory.set_discredited(
        node_id=three_nodes["mid"], workspace_slug=WS, discredited=True, reason="r", writer="t"
    )

    assert three_nodes["mid"] not in {n["id"] for n in _graph(client)["nodes"]}
    record = client.get(f"/api/memory/nodes/{three_nodes['mid']}", params={"workspace_slug": WS})
    assert record.status_code == 200
    assert record.json()["discredited"] is True


def test_an_unknown_node_id_is_404(client, three_nodes):
    response = client.get("/api/memory/nodes/nope", params={"workspace_slug": WS})
    assert response.status_code == 404


def test_the_node_record_carries_neighbours_both_ways(client, three_nodes):
    record = client.get(
        f"/api/memory/nodes/{three_nodes['new']}", params={"workspace_slug": WS}
    ).json()

    edges = {(r["direction"], r["node_id"], r["relation_type"]) for r in record["relations"]}
    assert edges == {
        ("out", three_nodes["old"], "related"),
        ("out", three_nodes["mid"], "supports"),
    }
    assert record["ladder"] == {
        "clean_pass": 0,
        "passed_after_autofix": 0,
        "rerouted": 0,
        "blocked": 0,
    }


def test_the_discredit_response_is_the_full_record(client, three_nodes):
    """It returned the node without `relations`; the /memory page then crashed reading them."""
    response = client.put(
        f"/api/memory/nodes/{three_nodes['new']}/discredited",
        json={"workspace_slug": WS, "discredited": True, "reason": "wrong"},
    ).json()

    assert len(response["relations"]) == 2
    assert response["superseded_by"] == []


# ---------------------------------------------------------------------------
# Provenance
# ---------------------------------------------------------------------------


def test_a_node_with_no_recorded_origin_reads_back_as_null(client, three_nodes):
    record = client.get(
        f"/api/memory/nodes/{three_nodes['old']}", params={"workspace_slug": WS}
    ).json()
    assert (record["origin_kind"], record["origin_ref"]) == (None, None)
    node = next(n for n in _graph(client)["nodes"] if n["id"] == three_nodes["old"])
    assert (node["origin_kind"], node["origin_ref"]) == (None, None)


def test_origin_is_kept_by_later_writes_that_do_not_state_one(memory):
    graph = memory.require_graph(WS)
    node = graph.upsert_node(
        title="T",
        body="b",
        workspace_slug=WS,
        origin_kind=MemoryOriginKind.IMPORT,
        origin_ref="vault/old.md",
    )
    graph.upsert_node(node_id=node["id"], title="T2", body="b2", workspace_slug=WS)

    stored = graph.get_node(node["id"])
    assert (stored["origin_kind"], stored["origin_ref"]) == ("import", "vault/old.md")


def _mcp_append(client, *, orchestrated: bool) -> dict:
    headers = {"X-Loregarden-Orchestrated": "1"} if orchestrated else {}
    response = client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "loregarden_append_learning",
                "arguments": {"ticket_id": "t", "workspace_slug": WS, "content": "A lesson."},
            },
        },
    )
    result = response.json()["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])["graph"]


def test_an_orchestrated_agent_write_is_recorded_as_agent(client):
    node = _mcp_append(client, orchestrated=True)
    # No run header was sent, so the reference stays unknown.
    assert (node["origin_kind"], node["origin_ref"]) == ("agent", None)


def test_a_write_from_an_unidentified_caller_has_no_origin(client):
    node = _mcp_append(client, orchestrated=False)
    assert (node["origin_kind"], node["origin_ref"]) == (None, None)


def test_discredited_nodes_are_in_the_graph_only_when_asked_for(client, memory, three_nodes):
    memory.set_discredited(
        node_id=three_nodes["mid"], workspace_slug=WS, discredited=True, reason="r", writer="t"
    )

    included = _graph(client, include_discredited=True)
    searched = _graph(client, include_discredited=True, q="body of mid")

    mid = next(n for n in included["nodes"] if n["id"] == three_nodes["mid"])
    assert mid["discredited"] is True
    assert included["include_discredited"] is True
    assert included["counts"]["links"] == 2
    assert [n["id"] for n in searched["nodes"]] == [three_nodes["mid"]]


# ---------------------------------------------------------------------------
# Who changed a version (lg-verdict-outcome-138): AC5, AC6, AC7
# ---------------------------------------------------------------------------

#: A uuid4 shaped like a run id that names no `agent_runs` row.
GONE_RUN = "11111111-2222-3333-4444-555555555555"


def _run(session: Session, *, run_code: str, agent_id: str) -> AgentRun:
    ticket = TicketService(session).create_ticket(
        workspace_slug="loregarden", title=run_code, work_item_type=WorkItemType.MILESTONE
    )
    row = AgentRun(
        run_code=run_code,
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id=agent_id,
        stage_key="implement",
        status=RunStatus.RUNNING,
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def _node_with_writers(memory: AgentMemoryService, writers: Sequence[str | None]) -> str:
    """A node whose retained versions carry `writers`, oldest first.

    A version records the content it *held* stamped with the attribution of the
    write that replaced it, so writing N+1 bodies leaves N versions carrying the
    N attributions passed after the first write.
    """
    graph = memory.require_graph(WS)
    node_id = memory.upsert_memory(title="Lesson", body="v0", workspace_slug=WS)["graph"]["id"]
    for index, writer in enumerate(writers):
        graph.upsert_node(
            node_id=node_id,
            title="Lesson",
            body=f"v{index + 1}",
            workspace_slug=WS,
            attribution=ChangeAttribution(writer=writer),
        )
    return node_id


def _record(session: Session, memory: AgentMemoryService, node_id: str) -> MemoryNodeRecord:
    return node_record(session, memory.node_detail(node_id=node_id, workspace_slug=WS))


def test_a_versions_writer_fields_are_required_not_optional(client, memory, db_session):
    """AC5/AC8: `writer_label` and `writer_run_id` are part of the model, so a
    response missing one is a server error rather than a client rendering
    `undefined`. Required is the whole point — an optional field is what lets a
    dual render path and a client-side fallback to the raw id survive."""
    assert NodeVersion.model_fields["writer_label"].is_required()
    assert NodeVersion.model_fields["writer_run_id"].is_required()
    # The stored column keeps its field and its raw value: resolution is
    # presentation, not storage.
    assert "superseded_by" in NodeVersion.model_fields


def test_writer_label_resolves_each_stored_form(client, memory, db_session, caplog):
    """AC6: exactly three forms, matched in the order the criterion fixes.

    The literal is matched BEFORE any `agent_runs` lookup, which is why this
    asserts nothing was logged: `"operator"` is not a uuid, so a lookup-first
    implementation misses it, falls into AC7's degrade branch, and warns on every
    operator write — turning AC7's genuine signal into noise that is never read.
    """
    agent_run = _run(db_session, run_code="run_cfb833", agent_id="test_designer")
    # An `agent_id` is nullable in practice on older rows; the label is then the
    # run code alone rather than a leading separator with nothing before it.
    nameless = _run(db_session, run_code="run_bare01", agent_id="")
    node_id = _node_with_writers(memory, ["operator", None, agent_run.id, nameless.id])

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="loregarden"):
        record = _record(db_session, memory, node_id)

    assert [(v.writer_label, v.writer_run_id) for v in record.versions] == [
        ("an operator", None),
        ("an unrecorded writer", None),
        (f"test_designer · {agent_run.run_code}", agent_run.id),
        (nameless.run_code, nameless.id),
    ]
    assert [r.getMessage() for r in caplog.records] == []
    # The raw value is still there for anything that needs the id itself.
    assert [v.superseded_by for v in record.versions] == [
        "operator",
        None,
        agent_run.id,
        nameless.id,
    ]


def test_unknown_run_degrades_to_the_unrecorded_form(client, memory, db_session, caplog):
    """AC7: a writer naming a run that no longer exists is not a writer.

    The same contract as `mcp/memory_tools._write_origin`: a reference to a run
    that does not exist would send the operator looking for it. It must not
    raise, must not blank the section — the versions either side still resolve —
    and must not invent a label from the id it was handed.
    """
    agent_run = _run(db_session, run_code="run_live01", agent_id="verifier")
    node_id = _node_with_writers(memory, [agent_run.id, GONE_RUN, "operator"])

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="loregarden"):
        record = _record(db_session, memory, node_id)

    assert [(v.writer_label, v.writer_run_id) for v in record.versions] == [
        (f"verifier · {agent_run.run_code}", agent_run.id),
        ("an unrecorded writer", None),
        ("an operator", None),
    ]
    # Once, at warning level: the operator gets told the reference is dangling
    # without it being repeated per version or swallowed entirely.
    assert len(caplog.records) == 1
    assert caplog.records[0].levelno == logging.WARNING
    # Degraded in presentation only — the stored value is untouched, because
    # overwriting it would destroy the evidence that something referenced it.
    assert record.versions[1].superseded_by == GONE_RUN


def test_a_writer_that_is_neither_operator_nor_a_run_degrades_the_same_way(
    client, memory, db_session, caplog
):
    """AC6/AC7: there is no fourth form, including for values already in the wild.

    Rows written before this change hold free-text writers — the literal "agent"
    AC3 removes, and the short operator strings the earlier API passed. None of
    them names a run, so each reads as "nobody said" rather than being echoed to
    the screen as if it were an identity the operator could look up.
    """
    node_id = _node_with_writers(memory, ["agent", "op"])

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="loregarden"):
        record = _record(db_session, memory, node_id)

    assert [(v.writer_label, v.writer_run_id) for v in record.versions] == [
        ("an unrecorded writer", None),
        ("an unrecorded writer", None),
    ]
    assert all(r.levelno == logging.WARNING for r in caplog.records)


def test_every_version_is_resolved_without_a_query_per_version(client, memory, db_session):
    """AC5: one lookup for the node's runs, not one per version.

    The surface renders one version today, but the response carries up to
    `HISTORY_KEEP_PER_NODE`, and the obvious implementation — resolve inside the
    list comprehension — is indistinguishable from a correct one by label alone.
    Counting the statements is what separates them.
    """
    runs = [_run(db_session, run_code=f"run_n{i}", agent_id="planner") for i in range(4)]
    node_id = _node_with_writers(memory, [r.id for r in runs])

    statements: list[str] = []

    def record_statement(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", record_statement)
    try:
        record = _record(db_session, memory, node_id)
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)

    assert [v.writer_label for v in record.versions] == [f"planner · {r.run_code}" for r in runs]
    assert len([s for s in statements if "agent_runs" in s]) == 1


# ---------------------------------------------------------------------------
# The resolution at volume, repeated, and over values nobody meant to store
# ---------------------------------------------------------------------------


def test_a_full_history_of_mixed_writers_resolves_in_one_lookup(client, memory, db_session):
    """AC5 at the largest volume the response can carry.

    `HISTORY_KEEP_PER_NODE` is 20, so that is the ceiling on versions in one
    response, and the forms arrive interleaved rather than grouped. Counting the
    statements at four versions (above) leaves room for an implementation that
    batches per contiguous run of ids, or that falls back to a per-version
    lookup once a value it cannot classify appears in the middle.
    """
    live = [_run(db_session, run_code=f"run_v{i}", agent_id="implementer") for i in range(2)]
    cycle = [live[0].id, "operator", None, GONE_RUN, live[1].id]
    writers = (cycle * 4)[:HISTORY_KEEP_PER_NODE]
    node_id = _node_with_writers(memory, writers)

    statements: list[str] = []

    def record_statement(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", record_statement)
    try:
        record = _record(db_session, memory, node_id)
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)

    expected = {
        live[0].id: (f"implementer · {live[0].run_code}", live[0].id),
        live[1].id: (f"implementer · {live[1].run_code}", live[1].id),
        "operator": ("an operator", None),
        None: ("an unrecorded writer", None),
        GONE_RUN: ("an unrecorded writer", None),
    }
    assert len(record.versions) == HISTORY_KEEP_PER_NODE
    assert [(v.writer_label, v.writer_run_id) for v in record.versions] == [
        expected[w] for w in writers
    ]
    assert len([s for s in statements if "agent_runs" in s]) == 1


def test_a_node_no_run_ever_wrote_does_not_ask_who_the_runs_are(client, memory, db_session):
    """AC5/AC6: the literal and NULL are answered without the control plane.

    Every live node is in this state today, and the operator form is the one the
    page's own writes produce. A lookup issued anyway is the shape AC6 forbids —
    matching before looking — showing up as a query rather than as a label.
    """
    node_id = _node_with_writers(memory, ["operator", None, "operator"])

    statements: list[str] = []

    def record_statement(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", record_statement)
    try:
        record = _record(db_session, memory, node_id)
    finally:
        event.remove(engine, "before_cursor_execute", record_statement)

    assert [v.writer_label for v in record.versions] == [
        "an operator",
        "an unrecorded writer",
        "an operator",
    ]
    assert [s for s in statements if "agent_runs" in s] == []


def test_a_dangling_writer_is_reported_on_every_response_not_only_the_first(
    client, memory, db_session, caplog
):
    """AC7: the warning is about this response, not about this process.

    "Logs once" is the easiest thing in this change to over-satisfy: a module
    level set of ids already complained about makes the count assertion above
    pass and silences every later reader. The operator who opens the node
    tomorrow then gets no warning at all, which is the silent failure the
    degrade exists to avoid.
    """
    node_id = _node_with_writers(memory, [GONE_RUN])

    seen = []
    for _ in range(2):
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="loregarden"):
            record = _record(db_session, memory, node_id)
        assert [v.writer_label for v in record.versions] == ["an unrecorded writer"]
        seen.append([r for r in caplog.records if r.levelno == logging.WARNING])

    assert all(len(records) >= 1 for records in seen), seen


def test_writer_values_nobody_meant_to_store_degrade_without_raising(
    client, memory, db_session, caplog
):
    """AC6/AC7: there is no fourth form, and no input that gets a fifth.

    `superseded_by` is free text in the shard, so the resolution is a parser of
    untrusted strings. Each of these must reach the same "nobody said" answer:
    a raise blanks the whole detail response, and echoing the value puts it on
    the screen as if it were an identity. The cased literal is here because
    matching it with a `lower()` would be defensive normalization of a value
    this codebase writes itself.
    """
    hostile = {
        "a sql fragment": "' OR 1=1 --",
        "an empty string the column should never hold": "",
        "a very long value": "x" * 5000,
        "the literal in another case": "OPERATOR",
        "the literal with a space in it": "ope rator",
    }
    node_id = _node_with_writers(memory, list(hostile.values()))

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="loregarden"):
        record = _record(db_session, memory, node_id)

    assert [(v.writer_label, v.writer_run_id) for v in record.versions] == [
        ("an unrecorded writer", None)
    ] * len(hostile)
    # Whatever is logged is a warning: nothing here is a normal read.
    assert all(r.levelno >= logging.WARNING for r in caplog.records)
