"""Copy-on-write history for graph nodes: what an update replaces is kept."""

from __future__ import annotations

import ast
import inspect
import json
import sqlite3
from pathlib import Path

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)

import loregarden
import pytest
from loregarden.models.domain import AgentRun, RunStatus, WorkItemType
from loregarden.services.memory_errors import MemoryNodeNotFoundError
from loregarden.services.memory_history import HISTORY_KEEP_PER_NODE, ChangeAttribution
from loregarden.services.memory_service import AgentMemoryService
from loregarden.services.memory_store import MemoryGraphStore
from loregarden.services.operations.memory_discredit import MEMORY_DISCREDIT, _writer
from loregarden.services.operations.spec import Caller, Transport
from loregarden.services.tickets.ticket_service import TicketService
from sqlmodel import Session, select
from tests.memory_helpers import frozen_clock


@pytest.fixture
def graph(tmp_path) -> MemoryGraphStore:
    return MemoryGraphStore(tmp_path / "memory.sqlite")


def _write(graph: MemoryGraphStore, body: str, **kwargs) -> dict:
    return graph.upsert_node(node_id="n1", title="Lesson", body=body, **kwargs)


def test_a_create_writes_no_history(graph):
    _write(graph, "first")

    assert graph.node_versions("n1") == []


def test_an_update_preserves_the_prior_version_before_overwriting(graph):
    with frozen_clock("2026-01-01T00:00:00+00:00", "2026-01-02T00:00:00+00:00"):
        _write(graph, "first", tags=["a"])
        _write(graph, "second", tags=["b"])

    (prior,) = graph.node_versions("n1")
    assert prior["version"] == 1
    assert prior["body"] == "first"
    assert prior["tags_json"] == '["a"]'
    assert prior["became_current_at"] == "2026-01-01T00:00:00+00:00"
    assert prior["superseded_at"] == "2026-01-02T00:00:00+00:00"
    assert graph.get_node("n1")["body"] == "second"


def test_repeated_updates_are_queryable_in_order(graph):
    for body in ("v1", "v2", "v3", "v4"):
        _write(graph, body)

    versions = graph.node_versions("n1")
    assert [v["version"] for v in versions] == [1, 2, 3]
    assert [v["body"] for v in versions] == ["v1", "v2", "v3"]


def test_an_identical_rewrite_supersedes_nothing(graph):
    _write(graph, "same")
    _write(graph, "same")

    assert graph.node_versions("n1") == []


def test_growth_is_bounded_and_version_numbers_are_never_reused(graph):
    total = HISTORY_KEEP_PER_NODE + 7
    for index in range(total + 1):
        _write(graph, f"v{index}")

    versions = graph.node_versions("n1")
    assert len(versions) == HISTORY_KEEP_PER_NODE
    # Oldest pruned, newest kept, and numbering continues past the prune.
    assert versions[0]["version"] == total - HISTORY_KEEP_PER_NODE + 1
    assert versions[-1]["version"] == total
    assert versions[-1]["body"] == f"v{total - 1}"


def test_prune_is_per_node(graph):
    for index in range(HISTORY_KEEP_PER_NODE + 3):
        _write(graph, f"v{index}")
    graph.upsert_node(node_id="n2", title="Other", body="a")
    graph.upsert_node(node_id="n2", title="Other", body="b")

    assert len(graph.node_versions("n2")) == 1
    assert len(graph.node_versions("n1")) == HISTORY_KEEP_PER_NODE


def test_unknown_attribution_is_null_not_an_empty_string(graph):
    _write(graph, "first")
    _write(graph, "second")

    with sqlite3.connect(graph.db_path) as conn:
        row = conn.execute("SELECT superseded_by, change_note FROM memory_node_versions").fetchone()
    assert row == (None, None)


def test_attribution_is_recorded_when_the_writer_gives_it(graph):
    _write(graph, "first")
    _write(graph, "first", discredited=True, attribution=ChangeAttribution("op", "wrong"))

    (prior,) = graph.node_versions("n1")
    assert prior["discredited"] is False
    assert (prior["superseded_by"], prior["change_note"]) == ("op", "wrong")


def test_live_reads_see_only_the_live_body(graph):
    _write(graph, "old wording about sqlite journals")
    _write(graph, "new wording")

    assert [n["body"] for n in graph.list_nodes()] == ["new wording"]
    assert graph.search("old wording") == []


def test_set_discredited_records_the_reason_and_restores(tmp_path):
    service = AgentMemoryService(graph_sqlite_base=tmp_path / "memory.sqlite")
    node = service.upsert_memory(title="Lesson", body="b", workspace_slug="ws")["graph"]

    marked = service.set_discredited(
        node_id=node["id"], workspace_slug="ws", discredited=True, reason="bad", writer="op"
    )
    assert marked["discredited"] is True
    assert marked["versions"][-1]["change_note"] == "bad"
    assert service.list_graph_nodes(workspace_slug="ws", limit=10, include_discredited=False) == []

    restored = service.set_discredited(
        node_id=node["id"], workspace_slug="ws", discredited=False, reason="ok", writer="op"
    )
    assert restored["discredited"] is False
    assert [v["discredited"] for v in restored["versions"]] == [False, True]


def test_set_discredited_on_a_missing_node_raises_not_found(tmp_path):
    service = AgentMemoryService(graph_sqlite_base=tmp_path / "memory.sqlite")
    with pytest.raises(MemoryNodeNotFoundError):
        service.set_discredited(
            node_id="nope", workspace_slug="ws", discredited=True, reason="r", writer="op"
        )


# ---------------------------------------------------------------------------
# AC1 — the storage shape, settled rather than changed
# ---------------------------------------------------------------------------


def test_the_shard_carries_no_confidence_or_trust_column(graph):
    """AC1: `learning_applications` in the control plane stays the only confidence
    record. A confidence column added to the shard would be a second answer, and
    one the vault export and every other workspace could not read."""
    _write(graph, "first")

    with sqlite3.connect(graph.db_path) as conn:
        node_columns = {row[1] for row in conn.execute("PRAGMA table_info(memory_nodes)")}
        version_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(memory_node_versions)")
        }

    offending = {c for c in node_columns | version_columns if "confidence" in c or "trust" in c}
    assert offending == set()
    assert "superseded_by" in version_columns


def test_the_version_row_is_written_inside_the_update_transaction(graph):
    """AC1: an update cannot land without its history, and history cannot land
    without its update. The version row and the `ON CONFLICT DO UPDATE` share one
    transaction, so a node update that fails rolls the version row back with it
    rather than leaving a version claiming it was replaced by nothing.

    The failure is made real with a trigger that refuses the node update: it
    fires after `record_superseded` has already inserted, which is the only
    ordering where the two could come apart.
    """
    _write(graph, "first")
    with sqlite3.connect(graph.db_path) as conn:
        conn.execute(
            "CREATE TRIGGER refuse_node_update BEFORE UPDATE ON memory_nodes "
            "BEGIN SELECT RAISE(ABORT, 'no space left on device'); END"
        )

    with pytest.raises(sqlite3.DatabaseError):
        _write(graph, "second")

    with sqlite3.connect(graph.db_path) as conn:
        conn.execute("DROP TRIGGER refuse_node_update")

    # Neither half landed.
    assert graph.get_node("n1")["body"] == "first"
    assert graph.node_versions("n1") == []


# ---------------------------------------------------------------------------
# AC2 / AC3 — who a superseded version names as its writer
# ---------------------------------------------------------------------------

WS = "attribution-ws"
#: A uuid4 shaped like a run id that names no `agent_runs` row.
UNKNOWN_RUN = "11111111-2222-3333-4444-555555555555"


@pytest.fixture
def run(db_session: Session) -> AgentRun:
    """A real `agent_runs` row, with a `run_code` deliberately unlike its id.

    The two being different is what the negative assertions below rest on: a fix
    that records the code the agent CLI prints, rather than the primary key
    `memory_node_versions.superseded_by` has to carry, is indistinguishable from
    a correct one when the test lets them be the same string.
    """
    ticket = TicketService(db_session).create_ticket(
        workspace_slug="loregarden", title="attribution", work_item_type=WorkItemType.MILESTONE
    )
    row = AgentRun(
        run_code="run_cfb833",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="test_designer",
        stage_key="test-design",
        status=RunStatus.RUNNING,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


@pytest.fixture
def other_run(db_session: Session) -> AgentRun:
    """A second real run, so an attribution can be shown to follow the call."""
    ticket = TicketService(db_session).create_ticket(
        workspace_slug="loregarden", title="attribution-two", work_item_type=WorkItemType.MILESTONE
    )
    row = AgentRun(
        run_code="run_a90d12",
        ticket_id=ticket.id,
        workspace_id=ticket.workspace_id,
        agent_id="test_breaker",
        stage_key="test-break",
        status=RunStatus.RUNNING,
    )
    db_session.add(row)
    db_session.commit()
    db_session.refresh(row)
    return row


def _mcp_upsert(
    client,
    *,
    node_id: str,
    title: str = "Lesson",
    body: str,
    run_id: str | None,
    orchestrated: bool = True,
) -> dict:
    """`loregarden_upsert_memory` as a supervised agent run makes the call."""
    headers: dict[str, str] = {}
    if orchestrated:
        headers["X-Loregarden-Orchestrated"] = "1"
    if run_id is not None:
        headers["X-Loregarden-Run"] = run_id
    response = client.post(
        "/mcp",
        headers=headers,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "loregarden_upsert_memory",
                "arguments": {
                    "node_id": node_id,
                    "title": title,
                    "body": body,
                    "workspace_slug": WS,
                },
            },
        },
    )
    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert not result.get("isError"), result
    return json.loads(result["content"][0]["text"])["graph"]


def _versions(node_id: str) -> list[dict]:
    return AgentMemoryService.from_settings().require_graph(WS).node_versions(node_id)


def test_mcp_upsert_records_the_run_as_the_writer(client, run):
    """AC2 positive arm: an orchestrated upsert naming a real run stores that
    run's `agent_runs.id` on the version it replaced."""
    node = _mcp_upsert(client, node_id="", body="first", run_id=run.id)
    _mcp_upsert(client, node_id=node["id"], body="second", run_id=run.id)

    (version,) = _versions(node["id"])
    assert version["body"] == "first"
    assert version["superseded_by"] == run.id
    # Not the code the agent CLI prints, and not any other spelling of the run.
    assert version["superseded_by"] != run.run_code
    assert version["superseded_by"] != run.agent_id


def test_mcp_upsert_with_an_unknown_run_records_no_writer(client, run):
    """AC2 negative arm, and the one that catches a fix storing whatever the
    transport was handed: a `run_id` naming no row is not a writer.

    Four ways the call can fail to name a run, each stored as NULL rather than as
    the string that arrived. NULL is "nobody said"; the id itself would read as
    "this run did it" and send the operator to a run log that does not exist.
    """
    first = _mcp_upsert(client, node_id="", body="a", run_id=run.id)

    for index, (label, kwargs) in enumerate(
        [
            ("an unknown run", {"run_id": UNKNOWN_RUN}),
            ("an empty run id", {"run_id": ""}),
            ("no run header at all", {"run_id": None}),
            # Not orchestrated: the transport cannot tell an operator's terminal
            # from an agent, so the run id it carries is not trusted either.
            ("an unsupervised caller", {"run_id": run.id, "orchestrated": False}),
        ]
    ):
        _mcp_upsert(client, node_id=first["id"], body=f"body {index}", **kwargs)
        assert _versions(first["id"])[-1]["superseded_by"] is None, label


def test_an_unknown_run_is_not_recorded_even_when_a_real_run_wrote_earlier(client, run):
    """The writer is read from the call that made the change, never carried over
    from the node's own history. A per-node cache would pass the two tests above
    and still mis-attribute this."""
    node = _mcp_upsert(client, node_id="", body="a", run_id=run.id)
    _mcp_upsert(client, node_id=node["id"], body="b", run_id=run.id)
    _mcp_upsert(client, node_id=node["id"], body="c", run_id=UNKNOWN_RUN)

    assert [v["superseded_by"] for v in _versions(node["id"])] == [run.id, None]


def test_upsert_memory_carries_attribution_and_append_learning_does_not(client):
    """AC2 / AC4(a): the parameter exists exactly where a supersession can happen.

    `upsert_memory` forwards a `node_id`, so it can replace a version and needs
    to say who did. `append_learning` always creates, so an attribution parameter
    there would be a value nothing could ever read.
    """
    assert "attribution" in inspect.signature(AgentMemoryService.upsert_memory).parameters
    assert "attribution" not in inspect.signature(AgentMemoryService.append_learning).parameters


def test_append_learning_writes_no_version_row(client):
    """AC4(a): an append always creates, so it supersedes nothing — even when the
    content, title, tags and ticket are identical to a learning already stored.

    `upsert_node` is called with no `node_id` and mints a fresh uuid4, so the
    prior-row SELECT never hits. If this ever starts writing a version row, the
    node ids below stopped being distinct and two learnings became one.
    """
    memory = AgentMemoryService.from_settings()
    first = memory.append_learning(
        ticket_id="t", workspace_slug=WS, content="A lesson.", title="Same title"
    )["graph"]
    second = memory.append_learning(
        ticket_id="t", workspace_slug=WS, content="A lesson.", title="Same title"
    )["graph"]

    assert first["id"] != second["id"]
    assert _versions(first["id"]) == []
    assert _versions(second["id"]) == []


def test_tag_repair_on_shard_open_supersedes_nothing(client):
    """AC4(b): the single stated exception to AC1's invariant, pinned as behaviour.

    `repair_split_json_tags` runs on every shard open and rewrites `tags_json` in
    place without a version row, because re-encoding a value nobody changed is
    not a supersession: a row for it would claim an edit that never happened, and
    would claim one on every open. The comment AC4(b) asks for states the reason;
    this asserts the behaviour the comment is about, so a later change cannot
    quietly make the repair a writer.
    """
    memory = AgentMemoryService.from_settings()
    node = memory.upsert_memory(title="Split", body="b", tags=["a", "b"], workspace_slug=WS)[
        "graph"
    ]
    graph = memory.require_graph(WS)
    with sqlite3.connect(graph.db_path) as conn:
        conn.execute(
            "UPDATE memory_nodes SET tags_json = ? WHERE id = ?",
            (json.dumps(['["one', 'two"]']), node["id"]),
        )

    repaired = MemoryGraphStore(graph.db_path)

    assert repaired.get_node(node["id"])["tags"] == ["one,two"]
    assert repaired.node_versions(node["id"]) == []


# ---------------------------------------------------------------------------
# AC3 — the writer vocabulary is closed
# ---------------------------------------------------------------------------

#: Every module that may construct a `ChangeAttribution` or hand a `writer=` to a
#: memory write, relative to the package root.
_WRITER_MODULES = (
    "services/memory_store.py",
    "services/memory_service.py",
    "services/memory_curation.py",
    "services/memory_history.py",
    "services/memory_tag_repair.py",
    "services/operations/memory_discredit.py",
    "api/memory.py",
)

#: The production sites AC3 enumerates, as (module, enclosing function). Frozen
#: on purpose: a new writer has to be added here, which is the point at which
#: somebody has to say which of the three values it yields. `writer=` elsewhere
#: in the tree (`land_ticket`, `publish_tree`, `integration_branch_moves`) names
#: a branch move, not a memory version, and is not in scope.
_EXPECTED_WRITER_SITES = {
    ("services/memory_store.py", "upsert_node"),
    ("services/memory_service.py", "set_discredited"),
    ("services/memory_curation.py", "retitle"),
    ("services/memory_curation.py", "merge"),
    ("services/operations/memory_discredit.py", "_discredit"),
    ("api/memory.py", "retitle_memory_node"),
    ("api/memory.py", "merge_memory_nodes"),
}


def _writer_sites() -> set[tuple[str, str]]:
    """Every (module, function) that constructs a `ChangeAttribution` or passes
    a `writer=` keyword, found in the source rather than listed by hand."""
    root = Path(inspect.getfile(loregarden)).parent
    found: set[tuple[str, str]] = set()
    for relative in _WRITER_MODULES:
        tree = ast.parse((root / relative).read_text())
        for node in ast.walk(tree):
            if not isinstance(node, _FUNCTION_NODES):
                continue
            for inner in ast.walk(node):
                if not isinstance(inner, ast.Call):
                    continue
                constructs = (
                    isinstance(inner.func, ast.Name) and inner.func.id == "ChangeAttribution"
                )
                names_a_writer = any(kw.arg == "writer" for kw in inner.keywords)
                if constructs or names_a_writer:
                    found.add((relative, node.name))
    return found


def test_the_writer_sites_are_the_ones_the_criterion_enumerates():
    """A new memory writer fails this until it is listed — and listing it is when
    somebody has to decide which of the three values it yields.

    `record_superseded` and `_merge_in_shard` only forward an attribution they
    were handed, so they are not sites; the test below covers them by exercising
    every caller instead.
    """
    assert _writer_sites() == _EXPECTED_WRITER_SITES


def test_the_discredit_operation_writes_operator_on_every_transport_it_offers():
    """AC3: `_writer` collapses to a constant because `Transport` is closed and
    two of its three values are refused before the handler runs.

    Enumerated over the enum rather than over one call, so adding a transport —
    or dropping an `unavailable_on` entry — fails here instead of silently
    reintroducing a writer that is not an operator and not a run.
    """
    (operation,) = MEMORY_DISCREDIT
    reachable = [t for t in Transport if t not in operation.unavailable_on]

    assert reachable == [Transport.REST]
    for transport in Transport:
        assert _writer(Caller(transport=transport)) == "operator"


def test_writer_vocabulary_is_closed_across_every_writer(client, run, db_session):
    """AC3: drive every enumerated production writer, then read back every writer
    value the shard holds. Each is an `agent_runs.id`, the literal "operator", or
    NULL — nothing else, on any path.

    Written as an enumeration rather than one assertion per path because the
    failure this guards against is a *new or changed* path recording a fourth
    kind of value, which a single-path test cannot see.
    """
    memory = AgentMemoryService.from_settings()

    # memory_store.upsert_node, with no attribution at all.
    plain = memory.upsert_memory(title="Plain", body="one", workspace_slug=WS)["graph"]
    memory.upsert_memory(node_id=plain["id"], title="Plain", body="two", workspace_slug=WS)
    # memory_store.upsert_node, as a supervised MCP run.
    agent_written = _mcp_upsert(client, node_id="", body="one", run_id=run.id)
    _mcp_upsert(client, node_id=agent_written["id"], body="two", run_id=run.id)
    # memory_discredit -> memory_service.set_discredited.
    discredited = memory.upsert_memory(title="Wrong", body="b", workspace_slug=WS)["graph"]
    assert (
        client.put(
            f"/api/memory/nodes/{discredited['id']}/discredited",
            json={"workspace_slug": WS, "discredited": True, "reason": "wrong"},
        ).status_code
        == 200
    )
    # api/memory -> memory_curation.retitle.
    renamed = memory.upsert_memory(title="Old name", body="b", workspace_slug=WS)["graph"]
    assert (
        client.put(
            f"/api/memory/nodes/{renamed['id']}/title",
            json={"workspace_slug": WS, "title": "New name", "reason": "clearer"},
        ).status_code
        == 200
    )
    # api/memory -> memory_curation.merge.
    survivor = memory.upsert_memory(title="Survivor", body="keep", workspace_slug=WS)["graph"]
    absorbed = memory.upsert_memory(title="Absorbed", body="fold in", workspace_slug=WS)["graph"]
    assert (
        client.post(
            f"/api/memory/nodes/{survivor['id']}/merge",
            json={"workspace_slug": WS, "absorbed_id": absorbed["id"], "reason": "same claim"},
        ).status_code
        == 200
    )

    graph = memory.require_graph(WS)
    with sqlite3.connect(graph.db_path) as conn:
        conn.row_factory = sqlite3.Row
        stored = [
            row["superseded_by"]
            for row in conn.execute("SELECT superseded_by FROM memory_node_versions")
        ]

    # Every enumerated writer ran: a vocabulary test over an empty table is green
    # and proves nothing.
    assert len(stored) >= 6
    run_ids = set(db_session.exec(select(AgentRun.id)).all())
    for value in stored:
        assert value is None or value == "operator" or value in run_ids, value
    # And all three kinds really occurred, so none of the three branches is
    # passing by never being taken.
    assert {None, "operator", run.id} <= set(stored)


# ---------------------------------------------------------------------------
# AC1 — an attribution is not itself a reason to write a version row
# ---------------------------------------------------------------------------


def test_a_create_with_an_attribution_writes_no_version_row(graph):
    """AC1: a create replaces nothing, even when the caller says who it is.

    Once `upsert_memory` starts forwarding an attribution, every create carries
    one too. An implementation that keys the version row off "an attribution
    arrived" rather than off "a prior row existed" writes a version claiming the
    node was replaced by its own creation.
    """
    _write(graph, "first", attribution=ChangeAttribution(writer=UNKNOWN_RUN, note="made it"))

    assert graph.node_versions("n1") == []


def test_a_no_change_upsert_with_an_attribution_writes_no_version_row(graph):
    """AC1: rewriting identical content supersedes no information, and naming a
    writer does not change that.

    `record_superseded` returns early on `before == incoming`. The cheapest way
    to thread an attribution through is to write the row before that comparison,
    which breaks only here: every re-save of an unchanged learning would then
    spend a slot of the node's twenty on a change nobody made.
    """
    _write(graph, "same")
    _write(graph, "same", attribution=ChangeAttribution(writer="operator", note="re-saved"))

    assert graph.node_versions("n1") == []


# ---------------------------------------------------------------------------
# AC2 — a value that merely looks like a run is not a run
# ---------------------------------------------------------------------------


def test_a_value_that_merely_looks_like_a_run_is_not_a_writer(client, run):
    """AC2: "never the `run_code`, never a fabricated id", enumerated.

    Each of these arrives on the same header a real run id arrives on, and each
    names no `agent_runs` row. The `run_code` case is the one the criterion
    calls out and the one an implementation threading the raw header through —
    rather than the id `_write_origin` validated — gets wrong: `run_cfb833` is
    what the agent CLI prints, so it is the plausible value to reach for, and it
    resolves to no run log on the surface that renders it.
    """
    node = _mcp_upsert(client, node_id="", body="start", run_id=run.id)

    look_alikes = {
        "the run code the CLI prints": run.run_code,
        "the id in another case": run.id.upper(),
        "the id with the whitespace a shell leaves": f"  {run.id}  ",
        "the ticket the run is working on": run.ticket_id,
        "the agent that ran it": run.agent_id,
    }
    for index, (label, value) in enumerate(look_alikes.items()):
        assert value != run.id, label
        _mcp_upsert(client, node_id=node["id"], body=f"body {index}", run_id=value)
        assert _versions(node["id"])[-1]["superseded_by"] is None, label


def test_the_writer_recorded_is_the_run_that_made_that_change(client, run, other_run):
    """AC2: attribution is per write, not per process.

    Two runs writing two nodes alternately. A writer held in a module-level
    variable, or resolved once per request and reused, passes every
    single-run test above and still stamps both nodes with whichever run
    happened to be last.
    """
    first = _mcp_upsert(client, node_id="", body="a0", run_id=run.id)
    second = _mcp_upsert(client, node_id="", body="b0", run_id=other_run.id)
    _mcp_upsert(client, node_id=first["id"], body="a1", run_id=other_run.id)
    _mcp_upsert(client, node_id=second["id"], body="b1", run_id=run.id)

    assert [v["superseded_by"] for v in _versions(first["id"])] == [other_run.id]
    assert [v["superseded_by"] for v in _versions(second["id"])] == [run.id]


# ---------------------------------------------------------------------------
# AC3 — the enumeration cannot be escaped by writing in a new place
# ---------------------------------------------------------------------------


def test_no_module_outside_the_enumerated_set_constructs_an_attribution():
    """AC3: the frozen site list above reads only the modules it already names,
    and only inside function bodies, so a `ChangeAttribution` built in a new
    module — or at module scope in an old one — would be a fourth kind of writer
    that the enumeration never sees.

    Scanned over the whole package, and over constructions rather than `writer=`
    keywords, because `writer=` elsewhere in the tree names a branch move
    (`land_ticket`, `publish_tree`) and not a memory version.
    """
    root = Path(inspect.getfile(loregarden)).parent
    found: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            constructs = (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "ChangeAttribution"
            )
            if constructs:
                found.add(path.relative_to(root).as_posix())

    assert found == {
        "services/memory_store.py",
        "services/memory_service.py",
        "services/memory_curation.py",
    }
    assert found <= set(_WRITER_MODULES)
