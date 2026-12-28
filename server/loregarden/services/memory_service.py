"""Agent memory's one surface: the vault and the graph composed per workspace.

`AgentMemoryService` is what callers use. It owns which stores a workspace
has, writes a record to each, and answers reads across both. The stores
themselves, `ObsidianMemoryStore` (markdown notes) and `MemoryGraphStore`
(the per-workspace SQLite graph), live in `memory_store`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import uuid4

from loregarden.config import (
    resolved_memory_sqlite_path,
    resolved_obsidian_vault,
    settings,
)
from loregarden.mcp.shaped_errors import StoreUnconfigured
from loregarden.models.domain.enums import (
    MemoryStoreKind,
    MemoryStoreState,
)
from loregarden.models.domain.memory_enums import (
    MemoryOriginKind,
    MemoryRelationType,
)
from loregarden.services import term_overlap
from loregarden.services.memory_agent_search import (
    agent_search,
    search_scope,
)
from loregarden.services.memory_errors import (
    MemoryGraphNotConfiguredError,
    MemoryNodeNotFoundError,
    MemoryStoreReadError,
    MemoryWriteNotAppliedError,
)
from loregarden.services.memory_export import export_node_to_vault
from loregarden.services.memory_history import (
    ChangeAttribution,
)
from loregarden.services.memory_links import (
    learning_title,
    lineage,
    relations_of,
    superseded_by,
)
from loregarden.services.memory_scope import (
    graph_path_for_workspace,
    require_bare_segment,
    sample_readiness,
)
from loregarden.services.memory_store import (
    RECALL_CANDIDATE_CAP,
    MemoryGraphStore,
    ObsidianMemoryStore,
)
from loregarden.services.path_resolve import (
    is_under_icloud,
    resolve_icloud_root,
    sqlite_url_for_path,
)


class AgentMemoryService:
    """Facade — writes to Obsidian and/or per-workspace memory SQLite when configured."""

    def __init__(
        self,
        obsidian: ObsidianMemoryStore | None = None,
        graph_sqlite_base: Path | None = None,
    ) -> None:
        self.obsidian = obsidian
        self._graph_sqlite_base = graph_sqlite_base

    @classmethod
    def from_settings(cls) -> AgentMemoryService:
        return cls(
            obsidian=ObsidianMemoryStore.from_settings(),
            graph_sqlite_base=resolved_memory_sqlite_path(),
        )

    def _graph_path_for_workspace(self, workspace_slug: str) -> Path | None:
        """Where this workspace's graph lives; see `memory_scope` for the rules."""
        return graph_path_for_workspace(
            self._graph_sqlite_base or resolved_memory_sqlite_path(), workspace_slug
        )

    def graph_path(self, workspace_slug: str) -> Path | None:
        """Where the workspace's graph lives, or None when none is configured.

        Answers without opening the file: constructing a `MemoryGraphStore`
        creates it, and a read must not.
        """
        return self._graph_path_for_workspace(workspace_slug)

    def graph_for_workspace(self, workspace_slug: str) -> MemoryGraphStore | None:
        """The workspace's graph store, or None when none is configured.

        Public because `memory_agent_search` needs it: reaching through an
        underscore from another module was the quieter option and the wrong
        one, as it was for `node_row`/`NODE_COLUMNS`/`VISIBLE_NODES`.
        """
        path = self._graph_path_for_workspace(workspace_slug)
        if not path:
            return None
        return MemoryGraphStore(path)

    def store_readiness(self, *, workspace_slug: str) -> dict[MemoryStoreKind, MemoryStoreState]:
        """What each store *is*, sampled from the path and a stat.

        MUST be called before any lookup runs: `MemoryGraphStore.__init__`
        creates the database it is pointed at, so a wrong or unset graph path
        would otherwise read back as a real store that happened to be empty.
        """
        return sample_readiness(
            vault_dir=self.obsidian.vault_dir if self.obsidian else None,
            graph_path=self._graph_path_for_workspace(workspace_slug),
        )

    def status(self, *, workspace_slug: str = "") -> dict[str, Any]:
        """Where this workspace's stores are, refusing a slug that is not one.

        The rule runs FIRST and independently of whether a graph base is
        configured, because the vault half rewrites rather than refuses:
        `ObsidianMemoryStore._workspace_segment` slugifies, so `'../../other'`
        reported the directory `other` and `'./loregarden'` reported a live
        workspace's own Memory, Learnings, BlogPosts and Checkpoints. Every
        one of those paths is inside the vault, so an assertion about escaping
        the vault passes while the agent is told it is reading a workspace it
        is not.
        """
        require_bare_segment(workspace_slug)
        obsidian_vault = resolved_obsidian_vault()
        memory_db = resolved_memory_sqlite_path(workspace_slug)
        slug = workspace_slug
        return {
            "enabled": self.obsidian is not None or memory_db is not None,
            "workspace_slug": slug or None,
            "obsidian_vault": str(obsidian_vault) if obsidian_vault else None,
            "obsidian_memory_dir": (
                str(self.obsidian.memory_dir(slug)) if self.obsidian and obsidian_vault else None
            ),
            "obsidian_learnings_dir": (
                str(self.obsidian.learnings_dir(slug)) if self.obsidian and obsidian_vault else None
            ),
            "obsidian_blogposts_dir": (
                str(self.obsidian.blogposts_dir(slug)) if self.obsidian and obsidian_vault else None
            ),
            "obsidian_checkpoints_dir": (
                str(self.obsidian.checkpoints_dir(slug))
                if self.obsidian and obsidian_vault
                else None
            ),
            "memory_sqlite_path": str(memory_db) if memory_db else None,
            "memory_sqlite_url": sqlite_url_for_path(memory_db) if memory_db else None,
            "memory_sqlite_in_icloud": (
                is_under_icloud(memory_db, resolve_icloud_root(settings.icloud_root))
                if memory_db
                else False
            ),
            "memory_graph_tables": ["memory_nodes", "memory_relations"] if memory_db else [],
            "memory_graph_node_types": ["memory", "learning"] if memory_db else [],
            "memory_graph_excludes": ["blog_post", "checkpoint"],
            "database_path": str(settings.database_url),
        }

    def append_learning(
        self,
        *,
        ticket_id: str,
        workspace_slug: str,
        content: str,
        tags: list[str] | None = None,
        title: str = "",
        # py-clone: allow - these keywords are the ones append_learning forwards to the
        # store's upsert_node, whose list they match; the service's learning writer
        # requires ticket, workspace and content and fixes node_type, so the two
        # signatures differ and a shared parameter object would change every caller.
        aliases: list[str] | None = None,
        origin_kind: MemoryOriginKind | None = None,
        origin_ref: str | None = None,
        anchors: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Record a learning under a real title (see `memory_links.learning_title`).

        `title_derived` in the result says when the title was taken from the
        content's first line because the caller sent none, so the writer can
        see what its learning will be called and correct it.
        """
        # Cutover R2 — GRAPH is the record; vault is a labelled export. Fail closed
        # without a graph: vault-only peer writes are not a valid path.
        graph = self.graph_for_workspace(workspace_slug)
        if not graph:
            raise StoreUnconfigured(
                "the memory graph. Durable learnings require "
                "LOREGARDEN_MEMORY_SQLITE_URL (or iCloud defaults); vault-only writes "
                "are not allowed"
            )
        name, derived = learning_title(title, content)
        result: dict[str, Any] = {
            "ticket_id": ticket_id,
            "workspace_slug": workspace_slug,
            "title_derived": derived,
        }
        node = graph.upsert_node(
            title=name,
            body=content,
            tags=["learning", "loregarden", *(tags or [])],
            ticket_id=ticket_id,
            workspace_slug=workspace_slug,
            node_type="learning",
            aliases=aliases or [],
            origin_kind=origin_kind,
            origin_ref=origin_ref,
            anchors=anchors,
        )
        result["graph"] = node
        if self.obsidian:
            exported = export_node_to_vault(self, node=node)
            if exported:
                result["obsidian"] = exported
        return result

    def upsert_memory(
        self,
        *,
        node_id: str = "",
        title: str,
        body: str = "",
        tags: list[str] | None = None,
        ticket_id: str = "",
        workspace_slug: str = "",
        discredited: bool | None = None,
        aliases: list[str] | None = None,
        origin_kind: MemoryOriginKind | None = None,
        origin_ref: str | None = None,
        anchors: list[dict[str, Any]] | None = None,
        attribution: str | None = None,
    ) -> dict[str, Any]:
        """Create or replace a memory node, naming the writer of the replacement.

        `attribution` is the `agent_runs.id` of the run making this write — a
        scalar, so the three values `ChangeAttribution.writer` may hold stay
        decided in this module. The MCP tool hands over the id
        `_write_origin` checked against the control plane, and None for an
        absent, unsupervised or unknown run. It names the write and not the
        node, so a create and a no-change upsert still write no version row.
        """
        graph = self.graph_for_workspace(workspace_slug)
        if not graph:
            raise StoreUnconfigured(
                "the memory graph. Durable memory requires "
                "LOREGARDEN_MEMORY_SQLITE_URL (or iCloud defaults); vault-only writes "
                "are not allowed"
            )
        node_id = node_id.strip() or str(uuid4())
        result: dict[str, Any] = {}
        node = graph.upsert_node(
            node_id=node_id,
            title=title,
            body=body,
            tags=tags,
            ticket_id=ticket_id,
            workspace_slug=workspace_slug,
            node_type="memory",
            discredited=discredited,
            aliases=aliases,
            origin_kind=origin_kind,
            origin_ref=origin_ref,
            anchors=anchors,
            attributed_run=attribution,
        )
        result["graph"] = node
        if self.obsidian:
            exported = export_node_to_vault(self, node=node)
            if exported:
                result["obsidian"] = exported
        return result

    def require_graph(self, workspace_slug: str) -> MemoryGraphStore:
        """The workspace's graph store, or AC3's typed condition when none is configured.

        `MemoryGraphNotConfiguredError` is a `StoreUnconfigured`, and so still a
        `ValueError`: the `api/` handlers that map one to a 400 are unaffected,
        `operation_routes` answers it 409 by name, and an agent reaching this
        over MCP gets a remedy instead of `isError`.
        """
        graph = self.graph_for_workspace(workspace_slug)
        if not graph:
            raise MemoryGraphNotConfiguredError("the memory graph")
        return graph

    def list_graph_nodes(
        self, *, workspace_slug: str, limit: int, include_discredited: bool
    ) -> list[dict[str, Any]]:
        """Operator listing of graph nodes. Agents use `recall_related`/`search`."""
        return self.require_graph(workspace_slug).list_nodes(
            workspace_slug=workspace_slug,
            limit=limit,
            include_discredited=include_discredited,
        )

    def node_detail(self, *, node_id: str, workspace_slug: str) -> dict[str, Any]:
        """One node, discredited or not, with its history, edges and successors."""
        graph = self.require_graph(workspace_slug)
        node = graph.get_node(node_id)
        if node is None:
            raise MemoryNodeNotFoundError(node_id)
        with graph.connection() as conn:
            edges = relations_of(conn, node_id)
            successors = superseded_by(conn, [node_id]).get(node_id, [])
        return {
            **node,
            "versions": graph.node_versions(node_id),
            "relations": edges,
            "superseded_by": successors,
        }

    def lineage(self, *, node_id: str, workspace_slug: str) -> list[dict[str, Any]]:
        """The supersession chain through a node, oldest first, each step with its
        own version history — what the position was, what replaced it, and the
        change notes recorded along the way (`memory_links.lineage`)."""
        graph = self.require_graph(workspace_slug)
        if graph.get_node(node_id) is None:
            raise MemoryNodeNotFoundError(node_id)
        with graph.connection() as conn:
            chain = lineage(conn, node_id)
        steps = []
        for step_id in chain:
            node = graph.get_node(step_id)
            if node is not None:
                steps.append({**node, "versions": graph.node_versions(step_id)})
        return steps

    def set_discredited(
        self,
        *,
        node_id: str,
        workspace_slug: str,
        discredited: bool,
        reason: str,
        writer: str,
    ) -> dict[str, Any]:
        """Mark a node wrong (or restore it), recording who and why.

        Goes through `upsert_node` like every other graph write, so the version
        it replaces — and the reason — land in `memory_node_versions`. The row
        is read back afterwards: a write that did not stick raises.
        """
        graph = self.require_graph(workspace_slug)
        node = graph.get_node(node_id)
        if node is None:
            raise MemoryNodeNotFoundError(node_id)
        graph.upsert_node(
            node_id=node_id,
            title=node["title"],
            body=node["body"],
            tags=node["tags"],
            ticket_id=node["ticket_id"],
            workspace_slug=node["workspace_slug"],
            node_type=node["node_type"],
            discredited=discredited,
            attribution=ChangeAttribution(writer=writer, note=reason),
        )
        stored = graph.get_node(node_id)
        if stored is None or stored["discredited"] is not discredited:
            raise MemoryWriteNotAppliedError(f"discredited={discredited} did not persist")
        if self.obsidian:
            export_node_to_vault(self, node=stored)
        return {**stored, "versions": graph.node_versions(node_id)}

    def upsert_blog_post(
        self,
        *,
        ticket_id: str,
        workspace_slug: str,
        title: str,
        body: str,
        tags: list[str] | None = None,
        note_id: str = "",
    ) -> dict[str, Any]:
        if not self.obsidian:
            raise ValueError(
                "No Obsidian vault configured. Set LOREGARDEN_OBSIDIAN_VAULT_DIR for blog post storage."
            )
        note = self.obsidian.upsert_blog_post(
            ticket_id=ticket_id,
            workspace_slug=workspace_slug,
            title=title,
            body=body,
            tags=tags,
            note_id=note_id,
        )
        return {
            "ticket_id": ticket_id,
            "workspace_slug": workspace_slug,
            "obsidian": {"id": note.id, "path": note.path, "updated_at": note.updated_at},
        }

    def append_checkpoint(
        self,
        *,
        ticket_id: str,
        workspace_slug: str,
        run_id: str,
        entry: str,
    ) -> dict[str, Any]:
        if not self.obsidian:
            raise ValueError(
                "No Obsidian vault configured. Set LOREGARDEN_OBSIDIAN_VAULT_DIR for checkpoint storage."
            )
        result = self.obsidian.append_checkpoint(
            workspace_slug=workspace_slug,
            ticket_id=ticket_id,
            run_id=run_id,
            entry=entry,
        )
        return {
            "ticket_id": ticket_id,
            "workspace_slug": workspace_slug,
            "run_id": run_id,
            "obsidian": {"path": result["path"]},
        }

    def create_relation(
        self,
        *,
        source_id: str,
        target_id: str,
        relation_type: MemoryRelationType = MemoryRelationType.RELATED,
        workspace_slug: str = "",
    ) -> dict[str, Any]:
        return self.require_graph(workspace_slug).create_relation(
            source_id=source_id, target_id=target_id, relation_type=relation_type
        )

    def search(
        self,
        query: str,
        *,
        workspace_slugs: list[str],
        limit: int = 20,
    ) -> dict[str, Any]:
        """Hits from both legs, with the basis for however many there are.

        `workspace_slugs` is the SCOPE, caller's own workspace first. The
        graph leg reads every slug in it (an initiative's knowledge is shared
        across its workspaces); the vault leg reads the first alone. See
        `agent_search`, where the orchestration lives: the reduction of the
        agent's question, the search of each leg on the resulting tokens, and
        the cap that becomes a reportable `Reduction` are one subject.
        """
        return agent_search(self, query, workspace_slugs=workspace_slugs, limit=limit)

    # How much of a body the dedupe key reads. Long enough that two notes
    # sharing an opening paragraph do not collide, short enough that the key
    # stays cheap for `RECALL_CANDIDATE_CAP` candidates.
    _KEYED_BODY_CHARS = 200

    @staticmethod
    def _content_key(title: str, body: str) -> tuple[str, str]:
        """Identify one piece of remembered content for recall ranking.

        Shared node_ids mean vault export and graph share an id after cutover,
        but content-key dedupe remains for any pre-cutover residue still in a
        candidate list.
        """
        return (
            (title or "").strip().casefold(),
            " ".join((body or "").split())[: AgentMemoryService._KEYED_BODY_CHARS].casefold(),
        )

    def recall_related(
        self,
        query_text: str,
        *,
        workspace_slugs: list[str],
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """GRAPH-only durable knowledge whose wording overlaps ``query_text``.

        Cutover R5 — candidates come from SQLite alone. Blog posts and vault
        memory/learning exports are never recall inputs; hand-edits cannot
        change ranking. ``search()`` above stays a kind-filtered substring match
        for deliberate agent queries.

        ``workspace_slugs`` is the SCOPE, the caller's own workspace FIRST
        (lg-carry-product-3288). A lesson recorded while building one workspace
        of an initiative is evidence about the work in every other workspace of
        it, and this is the path an agent cannot opt into: the briefing its
        prompt carries, not a tool it chose to call. `[]` is refused rather
        than read as "no scope" — an empty slug resolves to the shared
        multi-tenant base graph file.

        Three things key on `scope[0]` being the caller's own workspace: the
        tie-break below, the row-level label the briefing renders, and the
        grounding partition at `inherited_wisdom._groundings`. Every row
        therefore carries the `workspace_slug` it came out of.

        Readiness is sampled PER SLUG and before that slug's graph is
        constructed. The ordering is the requirement, not an optimisation:
        `MemoryGraphStore.__init__` mkdirs and schemas its path, so a fan-out
        that opened first would create an empty `memory.db` in every
        initiative workspace that has none (cf. lg-carry-product-1375).
        Sampling also asks `require_bare_segment` for every slug, which is why
        no second slug validator belongs here.
        """
        scope = search_scope(workspace_slugs)
        own = scope[0]
        wanted = term_overlap.terms(query_text)
        if not wanted:
            # No terms, no hits — and crucially no graph file opened.
            return []

        # Every sample before every construction; see the docstring.
        readiness = {slug: self.store_readiness(workspace_slug=slug) for slug in scope}
        candidates: list[dict[str, Any]] = []
        try:
            for slug in scope:
                if readiness[slug][MemoryStoreKind.GRAPH] is not MemoryStoreState.READ:
                    continue
                candidates += self._graph_candidates(slug)
        except Exception as exc:
            raise MemoryStoreReadError(MemoryStoreKind.GRAPH) from exc

        ranked = self._own_workspace_first(term_overlap.rank_by_overlap(wanted, candidates), own)
        deduped: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for row in ranked:
            key = self._content_key(row["title"], row["body"])
            if key in seen:
                continue
            seen.add(key)
            deduped.append(row)
        return self._superseded_last(deduped)[:limit]

    @staticmethod
    def _own_workspace_first(
        rows: list[dict[str, Any]], own_workspace_slug: str
    ) -> list[dict[str, Any]]:
        """Break a tie on overlap toward the reader's own workspace.

        A TIEBREAK, not a quota: the key leads with the overlap `rank_by_overlap`
        already scored, so rows of differing overlap are never reordered and the
        best-matching lesson in the corpus still leads however far away it was
        recorded. Stable, so `rank_by_overlap`'s recency order survives inside
        each workspace.

        Runs before the content-key dedupe, which is what makes a lesson
        present in two graphs under one content key survive as the reader's OWN
        copy. A `from workspace beta` label on code that is in fact in the
        reader's own tree is worse than no label, and the row they can open is
        the one worth keeping.
        """
        return sorted(
            rows,
            key=lambda row: (
                -row["overlap"].value,
                row.get("workspace_slug") != own_workspace_slug,
            ),
        )

    def _superseded_last(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Label superseded rows with their successors and move them after the rest.

        Stable, so relevance order holds within each group. A superseded
        learning is still recalled — it is history, not an error — but it
        should not take a slot its replacement could have had.

        Read PER SLUG, against each row's own graph. `memory_relations` and
        the supersede edges live in the same file as the node they describe,
        so one read over merged ids from a fanned-out scope finds no edge for a
        foreign row and labels it with nothing — which reads exactly like
        "nothing supersedes it". Only graphs rows already came out of are
        opened, so no file is created here either.
        """
        if not rows:
            return rows
        successors: dict[str, list[dict[str, Any]]] = {}
        for slug in dict.fromkeys(row.get("workspace_slug") or "" for row in rows):
            graph = self.graph_for_workspace(slug)
            if not graph:
                continue
            ids = [row["id"] for row in rows if (row.get("workspace_slug") or "") == slug]
            try:
                with graph.connection() as conn:
                    successors.update(superseded_by(conn, ids))
            except Exception as exc:
                raise MemoryStoreReadError(MemoryStoreKind.GRAPH) from exc
        labelled = [{**row, "superseded_by": successors.get(row["id"], [])} for row in rows]
        return sorted(labelled, key=lambda row: bool(row["superseded_by"]))

    def related_digest_rows(
        self, node_ids: list[str], *, workspace_slug: str = ""
    ) -> list[dict[str, Any]]:
        """`MemoryGraphStore.related_nodes` for the workspace's graph, read-labelled.

        No graph configured means no edges to read, which is `[]` — the same
        answer `recall_related` gives, since no hits could have come from it.
        """
        try:
            graph = self.graph_for_workspace(workspace_slug)
            return (
                graph.related_nodes(node_ids, workspace_slug=workspace_slug.strip())
                if graph
                else []
            )
        except Exception as exc:
            raise MemoryStoreReadError(MemoryStoreKind.GRAPH) from exc

    def _graph_candidates(self, workspace_slug: str) -> list[dict[str, Any]]:
        graph = self.graph_for_workspace(workspace_slug)
        if not graph:
            return []
        return [
            {
                "id": row["id"],
                "source": "sqlite",
                # The graph this row came OUT of. `node_row` carries it and
                # this map used to drop it; the tie-break above, the
                # briefing's label, the grounding partition and the per-slug
                # supersede read all need it, and a row with no provenance is
                # a claim about another repository presented as one about this
                # one.
                "workspace_slug": row["workspace_slug"],
                "title": row["title"],
                "body": row["body"],
                "tags": row["tags"],
                "aliases": row["aliases"],
                "updated_at": row["updated_at"],
                # Only when the node has them, so an unanchored candidate's
                # row is what it was. The briefing reads this to ask for a
                # verdict; nothing else does.
                **({"anchors": row["anchors"]} if row.get("anchors") else {}),
            }
            for row in graph.list_nodes(workspace_slug=workspace_slug, limit=RECALL_CANDIDATE_CAP)
        ]
