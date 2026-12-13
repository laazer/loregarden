"""What an agent's question does to the two memory stores.

Split out of `services/memory_store.py`, which had reached its size cap, and
cohesive on its own terms: the reduction of the question, the search of each
leg on the resulting tokens, and the cap that becomes a reportable
`Reduction` are one subject. `services/memory_scope.py` is its neighbour and
holds the other half — where the stores are and what state they were in.

**The agent entry point reduces; the operator entry point does not.** An
agent does not type a substring, it asks a question, and a question matched
whole essentially never hits: a node titled "Retrieval basis for memory
store" was invisible to "how does the memory store build its retrieval basis"
and found by "retrieval". `MemoryGraphStore.search` stays a whole-phrase
match for `services/memory_browser.py`, because an operator typing a
substring means a substring.

No discriminativeness ceiling runs here. There is no corpus count on this
path, so the basis reports `ceiling_applied=False` rather than a share nobody
measured — which is the honest answer, and a different claim from "no term
was too common".
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, NamedTuple

from loregarden.models.domain.enums import MemoryStoreKind, MemoryStoreState
from loregarden.models.domain.memory_enums import MemoryNodeType
from loregarden.services.memory_authority import SEARCH_GRAPH_KINDS, SEARCH_OBSIDIAN_KINDS
from loregarden.services.memory_scope import search_basis
from loregarden.services.retrieval_basis import Reduction, reduce_to
from loregarden.services.retrieval_ordering import make_ordering
from loregarden.services.sql_like import like_contains
from loregarden.services.term_overlap import select_terms

if TYPE_CHECKING:  # import cycle: these are this module's callers
    from loregarden.services.memory_service import AgentMemoryService
    from loregarden.services.memory_store import MemoryGraphStore, MemoryNote, ObsidianMemoryStore

#: How many vault notes one leg reads before it stops. The vault has no
#: predicate to narrow with — matching means reading the file — so this bound
#: stays, and whatever it leaves unread is reported as `not_examined` rather
#: than silently dropped. The graph leg needs no equivalent: its predicate
#: runs in SQL, so it reads matches rather than the scope.
VAULT_SCAN_CAP = 500


def terms_matched(node: dict[str, Any], search_terms: set[str]) -> int:
    """How many distinct query terms a node's searchable text carries.

    Distinct rather than total, so a node repeating one word does not outrank
    one touching four — the same rule `term_overlap.rank_by_overlap` uses.
    """
    haystack = " ".join(
        [
            node.get("title") or "",
            node.get("body") or "",
            " ".join(node.get("tags") or []),
            " ".join(node.get("aliases") or []),
        ]
    ).lower()
    return sum(1 for term in search_terms if term in haystack)


def graph_rows_for_terms(
    store: MemoryGraphStore,
    search_terms: set[str],
    *,
    workspace_slug: str = "",
    node_type: MemoryNodeType | None = None,
    include_discredited: bool = False,
) -> list[dict[str, Any]]:
    """Visible nodes matching ANY of `search_terms`, best-matching first.

    The agent entry point, beside `search`, which stays a whole-phrase
    substring match for the operator Memory browser — somebody typing a
    substring expects a substring. An agent does not type: it asks a
    question, and a question LIKE'd whole essentially never matches. One
    node titled "Retrieval basis for memory store" is invisible to "how
    does the memory store build its retrieval basis" and found by
    "retrieval", which is the regression this method exists to remove.

    Every term carries its own ESCAPE. The allowlist tokenizer has already
    removed every character able to reshape an expression, so this is the
    second line rather than the only one — but a term is still caller text
    and `_` is still a wildcard.

    Ranked by how many distinct terms a row matched, so a node answering
    four terms outranks one answering a single common word.

    **Every match is read; there is no SQL cap here.** There was one, and it
    made the reply lie: `LIMIT 500` with `ORDER BY updated_at DESC` returned
    the 500 most recent matches and ranked only those, while the basis went
    on reporting `scanned == corpus_total` and `not_examined == 0`. With 520
    matches, twenty were never read, never ranked, and named nowhere — the
    emitted set reported as the matched set, which is this ticket's own
    failure class. The caller caps the reply and records what it dropped, so
    the cap is a `Reduction` whose `omitted` can actually name rows.

    The predicate is already narrow — one workspace, visible rows, at least
    one term — so this reads matches rather than the table.
    """
    if not search_terms:
        return []
    slug = workspace_slug.strip()
    ordered = sorted(search_terms)
    clauses = ["workspace_slug = ?"] if slug else []
    params: list[Any] = [slug] if slug else []
    if not include_discredited:
        clauses.append(store.VISIBLE_NODES)

    matched = []
    for term in ordered:
        needle = like_contains(term)
        matched.append(
            "(title LIKE ? ESCAPE ? OR body LIKE ? ESCAPE ? "
            "OR tags_json LIKE ? ESCAPE ? OR aliases_json LIKE ? ESCAPE ?)"
        )
        params.extend([needle.pattern, needle.escape] * 4)
    clauses.append(f"({' OR '.join(matched)})")
    if node_type is not None:
        clauses.append("node_type = ?")
        params.append(node_type.value)

    with store.connection() as conn:
        rows = conn.execute(
            f"""
            SELECT {store.NODE_COLUMNS}
            FROM memory_nodes
            WHERE {" AND ".join(clauses)}
            ORDER BY updated_at DESC
            """,  # noqa: S608 - only bind-parameter marks are interpolated
            tuple(params),
        ).fetchall()
    scored = [store.node_row(row) for row in rows]
    for node in scored:
        count = terms_matched(node, search_terms)
        ordering = make_ordering(count)
        node["overlap"] = ordering
        node["ordering"] = ordering
    scored.sort(key=lambda node: node["ordering"].value, reverse=True)
    return scored


class VaultScan(NamedTuple):
    """What the vault leg matched, and how much of it was read to find out.

    Two fields because they answer two different questions, and collapsing
    them is how a leg reports its emitted set as its matched set: `matches`
    is everything that matched, `examined` is how many notes were read at
    all. The caller caps `matches` and records the difference.
    """

    matches: list[MemoryNote]
    examined: int


def vault_notes_for_terms(
    store: ObsidianMemoryStore,
    search_terms: set[str],
    *,
    workspace_slug: str = "",
    scan_cap: int = VAULT_SCAN_CAP,
) -> VaultScan:
    """Notes matching ANY of `search_terms`, for the agent entry point.

    The vault half of the same reduction the graph leg makes: an agent's
    question matches nothing as one contiguous substring, and reducing only
    one leg would make the two disagree about what was asked.

    Returns every match rather than the first `limit` of them. It used to
    truncate here and the caller recorded nothing, so a vault leg with 30
    matching blog posts answered five and reported no reduction at all —
    the graph leg's cap was made reportable and this identical one was not.
    """
    if not search_terms:
        return VaultScan(matches=[], examined=0)

    def _matches(notes: list[MemoryNote]) -> list[MemoryNote]:
        found: list[MemoryNote] = []
        for note in notes:
            haystack = f"{note.title}\n{note.body}\n{' '.join(note.tags)}".lower()
            if any(term in haystack for term in search_terms):
                found.append(note)
        return found

    # Two passes, as in `search`: default roots stay checkpoint-blind so a
    # Memory-filled scan cannot starve checkpoints.
    standard = store.list_notes(workspace_slug=workspace_slug, limit=scan_cap)
    checkpoints = store.list_notes(
        workspace_slug=workspace_slug,
        include_checkpoints=True,
        note_type="checkpoint",
        limit=scan_cap,
    )
    return VaultScan(
        matches=_matches(standard) + _matches(checkpoints),
        examined=len(standard) + len(checkpoints),
    )


def search_scope(workspace_slugs: list[str]) -> list[str]:
    """The slugs a fan-out will actually read: deduped, order kept, never empty.

    `[]` is REFUSED rather than read as "no scope". An empty slug resolves to
    the shared multi-tenant BASE graph file, which `graph_rows_for_terms`
    filters by workspace only when the slug is non-empty — so a scope of
    nothing, read as no scope, is every tenant's rows at once.

    Duplicates are removed because a slug listed twice would search one graph
    file twice, double-count its corpus in the basis, and hand the reader two
    copies of one lesson to read as two corroborating lessons.
    """
    if not workspace_slugs:
        raise ValueError(
            "workspace_slugs is empty; a search must name the scope it reads. "
            "An empty scope read as 'no scope' resolves to the shared base "
            "graph file, which holds every tenant's rows"
        )
    return list(dict.fromkeys(workspace_slugs))


def _merge_ordering(row: dict[str, Any]) -> tuple[int, str, str]:
    """Rank one matched row independently of which workspace it came from.

    The cap applies to the MERGED set (AC07), so the merge needs a total order
    that the slug list cannot influence: concatenating each slug's rows and
    slicing would let the order of `workspace_slugs` decide which equally-
    matching hits survive, and nothing in the reply would show it.
    """
    return (row["ordering"].value, row.get("updated_at") or "", row["id"])


def agent_search(
    service: AgentMemoryService,
    query: str,
    *,
    workspace_slugs: list[str],
    limit: int = 20,
) -> dict[str, Any]:
    """Both legs searched on the reduced question, with the basis for the size.

    Cutover R6 — vault hits are blog_post | checkpoint, graph hits are
    memory | learning.

    **The GRAPH leg fans out over `workspace_slugs`; the vault leg does not.**
    A lesson recorded in one workspace of an initiative is evidence for every
    other workspace of it (lg-carry-product-829), and `memory_authority`
    settles that the graph is the record for memory | learning. The vault leg
    carries only blog_post | checkpoint — not the durable shared knowledge the
    criterion names — so it stays scoped to the caller's own workspace, which
    is `workspace_slugs[0]`. That also keeps the fan-out from scanning up to
    `VAULT_SCAN_CAP` notes per workspace off iCloud-synced storage.

    `store_readiness` is sampled PER SLUG and before that slug's store is
    constructed. That ordering is the criterion, not an optimisation:
    constructing a `MemoryGraphStore` mkdirs and schemas its path, so a
    fan-out that sampled once and then looped would create an empty
    `memory.db` in every initiative workspace that has none — "silently
    absent" recorded as "read, and empty", which is this layer's own failure
    class. Sampling also asks `require_bare_segment` for every slug, so no
    second slug validator belongs here.

    Each leg reports what it MATCHED and what it EMITTED separately. Those are
    different sets whenever a cap binds, and reporting the second as the first
    is the defect this whole module exists to avoid one level down.
    """
    scope = search_scope(workspace_slugs)
    own = scope[0]
    # Every sample before every construction: see the docstring. This loop is
    # also where a slug that is not a bare path segment is refused, for each
    # slug rather than for the first.
    readiness_by_slug = {slug: service.store_readiness(workspace_slug=slug) for slug in scope}
    readiness = _scope_readiness(readiness_by_slug.values())
    selection = select_terms(query)
    obsidian_hits: list[dict[str, Any]] = []
    graph_hits: list[dict[str, Any]] = []
    reductions: dict[str, Reduction] = {}

    vault_corpus = vault_examined = vault_evicted = 0
    if service.obsidian:
        vault_corpus = service.obsidian.count_notes(workspace_slug=own)
        vault_evicted = service.obsidian.count_evicted_notes(workspace_slug=own)
        scan = vault_notes_for_terms(service.obsidian, selection.kept, workspace_slug=own)
        vault_examined = scan.examined
        matched_notes = [n for n in scan.matches if n.note_type in SEARCH_OBSIDIAN_KINDS]
        emitted_notes = matched_notes[:limit]
        obsidian_hits = [_vault_hit(note) for note in emitted_notes]
        reductions["obsidian"] = reduce_to(
            [note.id for note in matched_notes],
            [note.id for note in emitted_notes],
            reason=f"the reply carries at most {limit} vault hits",
            key=str,
        )

    graph_corpus = 0
    counts: dict[str, int] = {}
    matched_rows: list[dict[str, Any]] = []
    read_any_graph = False
    for slug in scope:
        if readiness_by_slug[slug][MemoryStoreKind.GRAPH] is not MemoryStoreState.READ:
            continue
        graph = service.graph_for_workspace(slug)
        if graph is None:
            continue
        read_any_graph = True
        for kind, count in graph.node_type_counts(slug).items():
            counts[kind] = counts.get(kind, 0) + count
            graph_corpus += count
        matched_rows += [
            {**row, "source": "sqlite"}
            for row in graph.search_terms(selection.kept, workspace_slug=slug)
        ]

    if read_any_graph:
        # Merge, THEN filter to the searchable kinds, THEN cap — in that
        # order. Capping first lets an unsearchable foreign node occupy a
        # slot; capping per slug lets the slug order decide which equally
        # matching hits survive.
        merged = sorted(matched_rows, key=_merge_ordering, reverse=True)
        searchable = [row for row in merged if row.get("node_type") in SEARCH_GRAPH_KINDS]
        graph_hits = searchable[:limit]
        reductions["graph"] = reduce_to(
            [row["id"] for row in searchable],
            [row["id"] for row in graph_hits],
            reason=f"the reply carries at most {limit} graph hits",
            key=str,
        )

    return {
        "query": query,
        "workspace_slug": own.strip() or None,
        "workspace_slugs": scope,
        "obsidian": obsidian_hits,
        "graph": graph_hits,
        "basis": search_basis(
            workspace_slugs=scope,
            readiness=readiness,
            selection=selection,
            node_type_counts=counts,
            # Both legs, because a reply holding vault hits beside a
            # graph-only corpus_total of 0 fires the basis's own
            # "zero corpus carries no information" note against an answer
            # that did match.
            corpus_total=graph_corpus + vault_corpus,
            scanned=graph_corpus + vault_examined,
            graph_hits=graph_hits,
            obsidian_hits=obsidian_hits,
            reductions=reductions,
            not_downloaded=vault_evicted,
        ),
    }


def _scope_readiness(
    samples: Iterable[dict[MemoryStoreKind, MemoryStoreState]],
) -> dict[MemoryStoreKind, MemoryStoreState]:
    """One readiness per leg for a scope of several workspaces: the UNION.

    A leg is READ when some workspace in the scope was read, because a basis
    reporting UNCONFIGURED beside hits that came out of a real store tells the
    agent nothing was read. The other direction matters just as much: a union
    that collapsed to "READ when the scope is non-empty" would report a store
    nobody has, and `[]` under READ is the different claim that a healthy
    store had nothing to say.
    """
    legs: dict[MemoryStoreKind, MemoryStoreState] = {}
    for sample in samples:
        for kind, state in sample.items():
            if legs.get(kind) is not MemoryStoreState.READ:
                legs[kind] = state
    return legs


def _vault_hit(note: MemoryNote) -> dict[str, Any]:
    return {
        "id": note.id,
        "title": note.title,
        "body": note.body,
        "tags": note.tags,
        "ticket_id": note.ticket_id,
        "workspace_slug": note.workspace_slug,
        "note_type": note.note_type,
        "path": note.path,
        "source": "obsidian",
    }
