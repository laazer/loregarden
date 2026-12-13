"""Recall fans out over an initiative's workspaces (lg-carry-product-829,
R2/R3, AC05-AC07 and AC09-AC11).

A lesson recorded while building one workspace is invisible to an agent in
another workspace of the same initiative. This suite pins the pull path's
answer: `loregarden_search_memory` -> `AgentMemoryService.search` ->
`agent_search`, scoped to `workspace_slugs` with the caller's own slug first.

Four things it is deliberately strict about, because each fails while
returning a plausible, non-empty, correctly-shaped reply:

* **the graph leg only** (C1/AC11). The vault leg carries `blog_post` and
  `checkpoint`, which `memory_authority` settles is not the durable shared
  knowledge the criterion names, and widening it would scan up to 500 notes
  per workspace off iCloud-synced storage;
* **readiness before construction, per slug** (C2/AC06). Constructing a
  `MemoryGraphStore` mkdirs and schemas its path, so a fan-out that samples
  once and then loops creates an empty `memory.db` in every initiative
  workspace that has none — "silently absent" written down as "read, and
  empty", this layer's own named failure class;
* **the cap applies to the merged set** (AC07). Capping per slug lets the
  order of the slug list decide which hits survive, which no reader can see
  from the reply;
* **a foreign hit says so** (AC10). Grading is the caller's checkout's job
  (AC12, `test_mcp_memory_grounding.py`); labelling is this file's.

The scope here is always derived or passed explicitly. Nothing in this suite
asserts that a particular live initiative spans particular workspaces — that
is data, not behaviour.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from loregarden.mcp.tools import TOOL_DEFINITIONS, execute_tool, normalize_tool_arguments
from loregarden.models.domain import InitiativeMember, Ticket, WorkItemType
from loregarden.models.domain.enums import MemoryStoreKind, MemoryStoreState
from loregarden.services.memory_agent_search import agent_search
from loregarden.services.memory_service import AgentMemoryService
from loregarden.services.memory_store import ObsidianMemoryStore
from loregarden.testing.factories import make_agent_run, make_ticket, make_workspace
from sqlmodel import Session, select

TERM = "shardcast"


# --------------------------------------------------------------------------
# Service-level fixtures: a graph base with per-workspace files beneath it
# --------------------------------------------------------------------------


@pytest.fixture(name="graph_base")
def graph_base_fixture(tmp_path) -> Path:
    base = tmp_path / "Loregarden" / "memory.db"
    base.parent.mkdir(parents=True)
    return base


@pytest.fixture(name="service")
def service_fixture(graph_base) -> AgentMemoryService:
    return AgentMemoryService(obsidian=None, graph_sqlite_base=graph_base)


def _graph_path(graph_base: Path, slug: str) -> Path:
    return graph_base.parent / slug / graph_base.name


def _learning(service: AgentMemoryService, slug: str, title: str, **kw) -> dict:
    return service.require_graph(slug).upsert_node(
        title=title, workspace_slug=slug, node_type="learning", **kw
    )


def _ids(answer: dict) -> list[str]:
    return [hit["id"] for hit in answer["graph"]]


# ==========================================================================
# AC07 — the signature, one graph leg per slug, merged, filtered, then capped
# ==========================================================================


def test_search_takes_a_list_of_slugs_and_returns_hits_from_every_one(service):
    """AC07's shape. The caller's own slug is first in the list, and both
    workspaces' learnings come back from one call."""
    mine = _learning(service, "alpha", f"A {TERM} lesson from alpha")
    theirs = _learning(service, "beta", f"A {TERM} lesson from beta")

    answer = service.search(TERM, workspace_slugs=["alpha", "beta"])

    assert set(_ids(answer)) == {mine["id"], theirs["id"]}


def test_agent_search_takes_the_same_list(service):
    """AC07 names `agent_search` as well as the service passthrough, and the
    push path (lg-carry-product-3288) binds the lower one."""
    _learning(service, "alpha", f"A {TERM} lesson from alpha")
    _learning(service, "beta", f"A {TERM} lesson from beta")

    answer = agent_search(service, TERM, workspace_slugs=["alpha", "beta"])

    assert len(answer["graph"]) == 2


def test_a_single_slug_scope_answers_exactly_as_one_workspace_always_did(service):
    """The collapse case named in Risks: a single-workspace initiative, and
    every caller that derives no scope at all. Today's reply plus one field."""
    mine = _learning(service, "alpha", f"A {TERM} lesson from alpha")
    _learning(service, "beta", f"A {TERM} lesson nobody asked for")

    answer = service.search(TERM, workspace_slugs=["alpha"])

    assert _ids(answer) == [mine["id"]]
    assert answer["workspace_slug"] == "alpha"


def test_the_cap_applies_to_the_merged_set_and_not_to_each_slug(service):
    """AC07's load-bearing half, pinned on the REDUCTION rather than on the
    reply length alone.

    Four matching learnings in each of two workspaces, `limit=3`. A reply of
    three is also what a single-workspace search gives, so the length by
    itself cannot tell a merged cap from a narrow one. The reduction can: it
    reports what the cap dropped, and a merged cap dropped five of eight.
    """
    for index in range(4):
        _learning(service, "alpha", f"A {TERM} lesson alpha {index}")
        _learning(service, "beta", f"A {TERM} lesson beta {index}")

    answer = service.search(TERM, workspace_slugs=["alpha", "beta"], limit=3)
    reduction = answer["basis"].reductions["graph"]

    assert len(answer["graph"]) == 3
    assert (reduction.total, reduction.emitted, reduction.truncated) == (8, 3, 5), (
        "the cap is recorded against the MERGED matched set, not one workspace's"
    )


def test_reversing_the_slug_order_does_not_change_which_hits_survive_the_cap(service):
    """BREAKER for AC07: a per-slug cap is invisible at any single limit — the
    reply is full either way. What it changes is WHICH hits survive, so the
    assertion is on the surviving ids under both orders.

    The two workspaces hold equally-matching rows, so a cap that ran per slug
    would answer alpha's rows first in one order and beta's in the other.
    """
    for index in range(4):
        _learning(service, "alpha", f"A {TERM} lesson alpha {index}")
        _learning(service, "beta", f"A {TERM} lesson beta {index}")

    forward = set(_ids(service.search(TERM, workspace_slugs=["alpha", "beta"], limit=4)))
    reverse = set(_ids(service.search(TERM, workspace_slugs=["beta", "alpha"], limit=4)))

    assert forward == reverse, "slug order has no say in which hits survive the cap"


def test_the_kind_filter_runs_over_the_merged_set(service):
    """AC07's order: merge, then filter to SEARCH_GRAPH_KINDS, then cap.

    A foreign node of an unsearchable kind must not occupy a slot. With
    `limit=2` and a non-searchable row ranked among the matches, a filter that
    ran after the cap answers one hit and reports two.
    """
    service.require_graph("beta").upsert_node(
        title=f"A {TERM} blog post", workspace_slug="beta", node_type="blog_post"
    )
    kept = [
        _learning(service, "alpha", f"A {TERM} lesson alpha 1")["id"],
        _learning(service, "beta", f"A {TERM} lesson beta 1")["id"],
    ]

    answer = service.search(TERM, workspace_slugs=["alpha", "beta"], limit=2)

    assert set(_ids(answer)) == set(kept)
    assert all(hit["node_type"] == "learning" for hit in answer["graph"])


def test_a_discredited_foreign_learning_is_not_recalled(service):
    """The visibility predicate still runs per slug. A row retracted in its own
    workspace must not come back through a neighbour's search."""
    graph = service.require_graph("beta")
    node = graph.upsert_node(
        title=f"A {TERM} lesson that was withdrawn", workspace_slug="beta", node_type="learning"
    )
    with graph.connection() as conn:
        conn.execute("UPDATE memory_nodes SET discredited = 1 WHERE id = ?", (node["id"],))
        conn.commit()

    answer = service.search(TERM, workspace_slugs=["alpha", "beta"])

    assert node["id"] not in _ids(answer)


def test_an_empty_scope_list_is_refused_rather_than_read_as_every_tenant(service):
    """BREAKER: `workspace_slugs=[]` must not fall through to a slug-less
    query. An empty slug resolves to the shared BASE graph file, which
    `graph_rows_for_terms` filters by workspace only when the slug is
    non-empty — so `[]` read as "no scope" is every tenant's rows at once.
    """
    _learning(service, "alpha", f"A {TERM} lesson from alpha")

    with pytest.raises(ValueError):
        service.search(TERM, workspace_slugs=[])


def test_a_duplicated_slug_in_the_scope_is_searched_once(service):
    """BREAKER: the derivation dedupes, but `search` is also called by the MCP
    handler and by tests. A slug listed twice must not double every hit, which
    would be read downstream as two independent corroborating lessons."""
    node = _learning(service, "alpha", f"A {TERM} lesson from alpha")

    answer = service.search(TERM, workspace_slugs=["alpha", "alpha"])

    assert _ids(answer) == [node["id"]]


# ==========================================================================
# AC06 — readiness per slug, before the store for that slug is constructed
# ==========================================================================


def test_searching_a_scope_with_a_graphless_workspace_creates_no_graph_file(service, graph_base):
    """AC06, and Risk 2. Only `alpha` has ever been written to; `beta` and
    `gamma` have no file. After the search they still have none.

    Checked on the filesystem rather than through the service: constructing a
    store to ask whether one exists is the defect.
    """
    _learning(service, "alpha", f"A {TERM} lesson from alpha")

    service.search(TERM, workspace_slugs=["alpha", "beta", "gamma"])

    assert not _graph_path(graph_base, "beta").exists()
    assert not _graph_path(graph_base, "gamma").exists()
    assert not _graph_path(graph_base, "beta").parent.exists(), "not even the directory"


def test_a_graphless_workspace_in_scope_does_not_suppress_the_workspaces_that_have_one(
    service, graph_base
):
    """BREAKER for AC06: refusing the whole search because one slug is
    unconfigured is the other wrong answer, and it reads to an agent exactly
    like "nothing is known"."""
    node = _learning(service, "alpha", f"A {TERM} lesson from alpha")

    answer = service.search(TERM, workspace_slugs=["alpha", "beta"])

    assert _ids(answer) == [node["id"]]
    assert not _graph_path(graph_base, "beta").exists()


def test_a_scope_whose_own_workspace_is_graphless_still_reads_the_others(service, graph_base):
    """BREAKER for AC06: readiness sampled only for the FIRST slug and reused
    for the rest passes every test above. Here the caller's own workspace has
    no store and a neighbour does, so a shared sample answers `[]` and creates
    nothing — indistinguishable from a healthy empty scope."""
    node = _learning(service, "beta", f"A {TERM} lesson from beta")

    answer = service.search(TERM, workspace_slugs=["alpha", "beta"])

    assert _ids(answer) == [node["id"]]
    assert not _graph_path(graph_base, "alpha").exists()


def test_a_scope_where_no_workspace_has_a_graph_creates_nothing_and_says_so(service, graph_base):
    """AC06 with nothing configured anywhere: no file, and the graph leg is
    not reported READ. `[]` under READ is a healthy store with nothing to
    say, which is a different claim."""
    answer = service.search(TERM, workspace_slugs=["alpha", "beta"])

    assert answer["graph"] == []
    assert answer["basis"].legs[MemoryStoreKind.GRAPH.value] is not MemoryStoreState.READ
    assert list(graph_base.parent.iterdir()) == []


# ==========================================================================
# AC10 — the reply says what scope it searched, and where each hit came from
# ==========================================================================


def test_the_reply_carries_both_the_scope_and_the_callers_own_workspace(service):
    """AC10. `workspace_slug` stays the caller's own workspace — existing
    readers mean "mine" by it — and `workspace_slugs` is the scope searched."""
    _learning(service, "alpha", f"A {TERM} lesson from alpha")

    answer = service.search(TERM, workspace_slugs=["alpha", "beta"])

    assert answer["workspace_slug"] == "alpha"
    assert answer["workspace_slugs"] == ["alpha", "beta"]


def test_every_graph_hit_names_the_workspace_it_came_from(service):
    """AC10's labelling half. A foreign lesson with no workspace on it is a
    claim about a repository the reader cannot see, presented as one about
    theirs."""
    _learning(service, "alpha", f"A {TERM} lesson from alpha")
    _learning(service, "beta", f"A {TERM} lesson from beta")

    answer = service.search(TERM, workspace_slugs=["alpha", "beta"])

    assert {hit["workspace_slug"] for hit in answer["graph"]} == {"alpha", "beta"}
    assert all(hit["workspace_slug"] for hit in answer["graph"])


def test_the_scope_field_names_every_slug_searched_not_only_the_ones_that_hit(service):
    """BREAKER for AC10: a `workspace_slugs` derived from the hits is right
    whenever every workspace answered and wrong exactly when the reader needs
    it — "beta knows nothing" against "beta was never read"."""
    _learning(service, "alpha", f"A {TERM} lesson from alpha")
    service.require_graph("beta")  # a real, empty store

    answer = service.search(TERM, workspace_slugs=["alpha", "beta"])

    assert answer["workspace_slugs"] == ["alpha", "beta"]


# ==========================================================================
# AC11 — the vault leg stays scoped to the caller's own workspace
# ==========================================================================


@pytest.fixture(name="vault_service")
def vault_service_fixture(tmp_path, graph_base) -> AgentMemoryService:
    vault = tmp_path / "vault"
    vault.mkdir()
    return AgentMemoryService(obsidian=ObsidianMemoryStore(vault), graph_sqlite_base=graph_base)


def test_a_blog_post_in_another_workspace_of_the_scope_is_not_returned(vault_service):
    """AC11 and C1. `memory_authority` settles that the vault leg carries only
    blog_post|checkpoint, and another workspace's blog post is not the durable
    shared knowledge the criterion names. Widening it would also scan up to
    500 notes per workspace off iCloud-synced storage."""
    vault_service.upsert_blog_post(
        ticket_id="t-1", workspace_slug="beta", title=f"A {TERM} post", body="Beta wrote this."
    )

    answer = vault_service.search(TERM, workspace_slugs=["alpha", "beta"])

    assert answer["obsidian"] == []


def test_a_checkpoint_in_another_workspace_of_the_scope_is_not_returned(vault_service):
    """AC11's other kind. Another workspace's per-run checkpoint log is
    explicitly out of scope."""
    vault_service.append_checkpoint(
        ticket_id="t-1", workspace_slug="beta", run_id="run_x", entry=f"### A {TERM} note"
    )

    answer = vault_service.search(TERM, workspace_slugs=["alpha", "beta"])

    assert answer["obsidian"] == []


def test_the_callers_own_vault_notes_are_still_returned(vault_service):
    """AC11's companion: narrowing the vault leg to one workspace must not
    narrow it to none. Without this, "the vault returns nothing" passes the
    two tests above for the wrong reason."""
    vault_service.upsert_blog_post(
        ticket_id="t-1", workspace_slug="alpha", title=f"A {TERM} post", body="Alpha wrote this."
    )

    answer = vault_service.search(TERM, workspace_slugs=["alpha", "beta"])

    assert [note["workspace_slug"] for note in answer["obsidian"]] == ["alpha"]


def test_the_vault_leg_reads_one_workspaces_notes_and_not_the_scopes(vault_service):
    """BREAKER for AC11: `obsidian == []` cannot tell "the foreign note was
    read and then filtered out" from "it was never read". The second is what
    C1 asks for — the cost is the SCAN, not the hit, and the vault has no
    predicate to narrow with, so matching means reading the file.

    Measured through the basis, which already reports what each leg read:
    `corpus_total` and `scanned` must count one workspace's notes, not the
    scope's. Three notes in beta against one in alpha, so a widened leg is
    four rather than one and cannot be mistaken for a rounding difference.
    """
    for index in range(3):
        vault_service.upsert_blog_post(
            ticket_id="t-1",
            workspace_slug="beta",
            title=f"A {TERM} post {index}",
            body="Beta wrote this.",
        )
    vault_service.upsert_blog_post(
        ticket_id="t-1", workspace_slug="alpha", title=f"A {TERM} post", body="Alpha wrote this."
    )

    basis = vault_service.search(TERM, workspace_slugs=["alpha", "beta"])["basis"]

    assert basis.corpus_total == 1, "the vault corpus is the caller's workspace alone"
    assert basis.scanned == 1, "and only that workspace's notes were read"


# ==========================================================================
# AC05 / AC09 — end to end over MCP, where the scope is derived
# ==========================================================================


@pytest.fixture(name="world")
def world_fixture(isolated_db, tmp_path, monkeypatch):
    """Two workspaces, one initiative spanning them, and a run in each.

    The graph base and the vault are this test's own, so nothing reaches
    iCloud and no live workspace's memory is read.
    """
    monkeypatch.setattr(
        "loregarden.config.settings.memory_sqlite_url",
        f"sqlite:///{tmp_path / 'Loregarden' / 'memory.db'}",
    )
    vault = tmp_path / "vault"
    vault.mkdir()
    monkeypatch.setattr("loregarden.config.settings.obsidian_vault_dir", str(vault))
    (tmp_path / "Loregarden").mkdir(exist_ok=True)

    with Session(isolated_db) as session:
        alpha = make_workspace(session, slug="alpha")
        beta = make_workspace(session, slug="beta")
        initiative = make_ticket(
            session,
            workspace_id=None,
            external_id="init-shared",
            title="Shared",
            work_item_type=WorkItemType.INITIATIVE,
        )
        alpha_ticket = make_ticket(
            session,
            workspace_id=alpha.id,
            external_id="alpha-1",
            parent_ticket_id=initiative.id,
        )
        beta_ticket = make_ticket(
            session,
            workspace_id=beta.id,
            external_id="beta-1",
            parent_ticket_id=initiative.id,
        )
        yield session, alpha, beta, alpha_ticket, beta_ticket


def _record_learning(session: Session, slug: str, ticket_id: str, text: str) -> None:
    execute_tool(
        session,
        "loregarden_append_learning",
        {"ticket_id": ticket_id, "workspace_slug": slug, "content": text},
    )


def _search(session: Session, slug: str, *, run_id: str = "", **extra) -> dict:
    return json.loads(
        execute_tool(
            session,
            "loregarden_search_memory",
            {"query": TERM, "workspace_slug": slug, **extra},
            run_id=run_id,
        )
    )


def test_a_learning_recorded_in_one_workspace_is_recalled_in_another_of_the_same_initiative(
    world,
):
    """AC05, the inherited criterion, end to end through the real tool."""
    session, _alpha, _beta, alpha_ticket, beta_ticket = world
    _record_learning(
        session, "alpha", alpha_ticket.external_id, f"The {TERM} runner needs a lease."
    )

    answer = _search(session, "beta", ticket_id=beta_ticket.external_id)

    assert [hit["workspace_slug"] for hit in answer["graph"]] == ["alpha"]
    assert TERM in answer["graph"][0]["body"]


def test_a_learning_in_a_workspace_sharing_no_initiative_is_not_recalled(world):
    """AC05's negative half, and the whole reason the scope is derived rather
    than "every workspace". `gamma` is registered and joins no initiative."""
    session, _alpha, _beta, alpha_ticket, beta_ticket = world
    gamma = make_workspace(session, slug="gamma")
    gamma_ticket = make_ticket(session, workspace_id=gamma.id, external_id="gamma-1")
    _record_learning(
        session, "alpha", alpha_ticket.external_id, f"The {TERM} runner needs a lease."
    )
    _record_learning(session, "gamma", gamma_ticket.external_id, f"The {TERM} cache is cold.")

    answer = _search(session, "beta", ticket_id=beta_ticket.external_id)

    slugs = {hit["workspace_slug"] for hit in answer["graph"]}
    assert "alpha" in slugs, "the shared initiative is recalled"
    assert "gamma" not in slugs, "an unrelated workspace is not"


def test_an_orchestrated_run_gets_initiative_scope_with_no_argument(world):
    """AC09. The handler already holds `run_id`, and `AgentRun.ticket_id`
    resolves the ticket — so a stage agent gets the widened scope with no
    prompt change and no extra argument.

    This is the half that makes the capability reach the agents it is for: an
    agent that has to pass its own ticket id will not.
    """
    session, _alpha, beta, alpha_ticket, beta_ticket = world
    _record_learning(
        session, "alpha", alpha_ticket.external_id, f"The {TERM} runner needs a lease."
    )
    run = make_agent_run(session, workspace_id=beta.id, ticket_id=beta_ticket.id, run_code="R-beta")

    answer = _search(session, "beta", run_id=run.id)

    assert [hit["workspace_slug"] for hit in answer["graph"]] == ["alpha"]
    assert set(answer["workspace_slugs"]) == {"alpha", "beta"}
    assert answer["workspace_slugs"][0] == "beta"


def test_an_explicit_ticket_id_wins_over_the_runs_own_ticket(world):
    """AC09's precedence. The argument exists for a caller asking about a
    ticket other than its run's, and an argument silently ignored is worse
    than one not offered."""
    session, alpha, _beta, alpha_ticket, beta_ticket = world
    lonely = make_ticket(session, workspace_id=alpha.id, external_id="alpha-lonely")
    _record_learning(
        session, "alpha", alpha_ticket.external_id, f"The {TERM} runner needs a lease."
    )
    run = make_agent_run(
        session, workspace_id=alpha.id, ticket_id=beta_ticket.id, run_code="R-alpha"
    )

    answer = _search(session, "alpha", run_id=run.id, ticket_id=lonely.external_id)

    assert answer["workspace_slugs"] == ["alpha"], "the argument decided the scope, not the run"


def test_with_neither_a_ticket_nor_a_resolvable_run_the_scope_is_the_callers_workspace(world):
    """AC09's floor: today's behaviour, plus the `workspace_slugs` field."""
    session, _alpha, _beta, alpha_ticket, _beta_ticket = world
    _record_learning(
        session, "alpha", alpha_ticket.external_id, f"The {TERM} runner needs a lease."
    )

    answer = _search(session, "beta")

    assert answer["workspace_slugs"] == ["beta"]
    assert answer["graph"] == []
    assert answer["workspace_slug"] == "beta"


def test_a_ticket_id_naming_no_ticket_falls_back_to_the_callers_workspace(world):
    """BREAKER for AC09: a typo'd ticket id must not widen the scope to
    everything, and must not raise an unshaped error either — "when neither
    resolves the scope is `[workspace_slug]`"."""
    session, _alpha, _beta, alpha_ticket, _beta_ticket = world
    _record_learning(
        session, "alpha", alpha_ticket.external_id, f"The {TERM} runner needs a lease."
    )

    answer = _search(session, "beta", ticket_id="no-such-ticket")

    assert answer["workspace_slugs"] == ["beta"]


def test_the_callers_own_slug_is_still_refused_when_it_names_no_workspace(world):
    """`_resolved_slug` keeps every refusal it has: whitespace, a typo and an
    omitted argument take the same route. Deriving a wider scope must not
    become a way around the one check the caller's own slug gets (C4)."""
    session, _alpha, _beta, _alpha_ticket, beta_ticket = world

    with pytest.raises(Exception) as raised:
        _search(session, "   ", ticket_id=beta_ticket.external_id)

    assert "   " in str(raised.value) or "workspace" in str(raised.value).lower()


def test_the_tool_schema_states_how_the_scope_is_derived(world):
    """AC09's last clause. An agent reads the schema, not this suite: if the
    description does not say the scope widens to the initiative, every agent
    keeps asking the narrow question it asked before."""
    [schema] = [tool for tool in TOOL_DEFINITIONS if tool["name"] == "loregarden_search_memory"]

    assert "ticket_id" in schema["inputSchema"]["properties"]
    assert "ticket_id" not in schema["inputSchema"].get("required", [])
    description = (schema["description"] + json.dumps(schema["inputSchema"])).lower()
    assert "initiative" in description


def test_the_ticket_id_argument_is_optional_in_the_normalizer(world):
    """A call that omits `ticket_id` must normalize without it rather than to
    an empty string that then resolves nothing and silently narrows."""
    normalized = normalize_tool_arguments(
        "loregarden_search_memory", {"query": TERM, "workspace_slug": "beta"}
    )

    assert normalized["query"] == TERM
    assert not normalized.get("ticket_id")


def test_recall_writes_nothing_and_fans_no_write_out(world, tmp_path):
    """C5, asserted where it would break: a fanned-out WRITE would put one
    lesson in N graph files under N ids. A search reads."""
    session, _alpha, _beta, alpha_ticket, beta_ticket = world
    _record_learning(
        session, "alpha", alpha_ticket.external_id, f"The {TERM} runner needs a lease."
    )

    _search(session, "beta", ticket_id=beta_ticket.external_id)

    rows = []
    for database in (tmp_path / "Loregarden").rglob("memory.db"):
        conn = sqlite3.connect(database)
        try:
            rows += list(conn.execute("SELECT workspace_slug, title FROM memory_nodes"))
        finally:
            conn.close()
    assert [slug for slug, _title in rows] == ["alpha"], f"one lesson, in one file: {rows}"


def test_membership_rather_than_parenting_also_widens_the_scope(world):
    """AC03 proved end to end: the ticket joins the initiative as a MEMBER,
    keeping its own parent. That is the route a feature under a milestone with
    landed work takes, and it must reach the same scope."""
    session, _alpha, beta, alpha_ticket, _beta_ticket = world
    initiative = session.exec(select(Ticket).where(Ticket.external_id == "init-shared")).one()
    tracked = make_ticket(session, workspace_id=beta.id, external_id="beta-tracked")
    session.add(InitiativeMember(initiative_id=initiative.id, ticket_id=tracked.id))
    session.commit()
    _record_learning(
        session, "alpha", alpha_ticket.external_id, f"The {TERM} runner needs a lease."
    )

    answer = _search(session, "beta", ticket_id=tracked.external_id)

    assert [hit["workspace_slug"] for hit in answer["graph"]] == ["alpha"]
