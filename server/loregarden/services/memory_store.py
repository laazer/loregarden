"""Agent memory — Obsidian markdown notes + optional SQLite graph in iCloud."""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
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
    MemoryNodeType,
    MemoryOriginKind,
    MemoryRelationType,
    RelationDirection,
)
from loregarden.services import term_overlap
from loregarden.services.memory_agent_search import (
    VaultScan,
    agent_search,
    graph_rows_for_terms,
    vault_notes_for_terms,
)
from loregarden.services.memory_errors import (
    MemoryGraphNotConfiguredError,
    MemoryNodeNotFoundError,
    MemoryStoreReadError,
    MemoryWriteNotAppliedError,
)
from loregarden.services.memory_export import export_node_to_vault
from loregarden.services.memory_graph_schema import (
    BASE_SCHEMA,
    decoded_anchors,
    ensure_anchor_column,
    ensure_node_columns,
    ensure_origin_columns,
)
from loregarden.services.memory_history import (
    ChangeAttribution,
    NodeContent,
    ensure_history_schema,
    list_versions,
    record_superseded,
)
from loregarden.services.memory_links import (
    LEGACY_LEARNING_TITLE_PREFIX,
    insert_relation,
    learning_title,
    lineage,
    neighbours_of,
    relations_among,
    relations_of,
    superseded_by,
)
from loregarden.services.memory_scope import (
    graph_path_for_workspace,
    require_bare_segment,
    sample_readiness,
)
from loregarden.services.memory_tag_repair import repair_split_json_tags
from loregarden.services.path_resolve import (
    is_evicted,
    is_under_icloud,
    resolve_icloud_root,
    sqlite_url_for_path,
)
from loregarden.services.sql_like import like_contains

# How many records `recall_related` may consider, per store, per prompt build.
# AC5 pins the Obsidian side at one pass over at most this many notes, and the
# graph side mirrors it so it cannot become the new cost centre. Cited by name
# in `list_nodes` and `recall_related`; there is no second literal.
RECALL_CANDIDATE_CAP = 500


#: Introduces each checkpoint entry inside a ticket+run log.
#:
#: Leading rather than trailing, which is what makes a log written across the
#: change readable: everything before the first marker is undelimited legacy
#: text and everything after one is exactly one entry. A terminator cannot say
#: that — the text before the first terminator is either a legacy prefix or the
#: first entry, with nothing to tell them apart.
#:
#: The boundary used to be a blank line, which is not a boundary: the checkpoint
#: protocol's own entry template is four fields, and an agent that writes them
#: with blank lines between — rather than the `\n`-joined form the template shows
#: — had its one checkpoint read back as four. Measured across the vault, 198 of
#: the 1662 entries the stage briefing injected were fragments of a split entry
#: carrying no information: a bare `### [id] Stage — label`, or `**Confidence:**
#: high` on its own. Each one also spent a slot of `_MAX_CHECKPOINTS`, evicting a
#: real prior decision, and was counted in `memory_briefings.checkpoints_injected`
#: as though continuity had worked.
#:
#: An HTML comment because the vault is read by humans in Obsidian, where it is
#: invisible: the marker must be something no author would write and no renderer
#: would show. `---` was the other candidate and is unusable — it is a thematic
#: break an entry may legitimately contain, and at the top of a file it is
#: frontmatter.
CHECKPOINT_ENTRY_DELIMITER = "<!-- checkpoint-entry -->"


def clean_aliases(aliases: list[str], title: str) -> list[str]:
    """Distinct, non-blank aliases that are not the title itself, in given order."""
    seen = {title.casefold()}
    kept: list[str] = []
    for alias in aliases:
        name = " ".join(alias.split())
        if name and name.casefold() not in seen:
            seen.add(name.casefold())
            kept.append(name)
    return kept


logger = logging.getLogger(__name__)


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def slugify(text: str, *, max_len: int = 80) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", text.strip().lower()).strip("-")
    if not slug:
        slug = "note"
    return slug[:max_len].rstrip("-")


def _format_frontmatter(fields: dict[str, Any]) -> str:
    lines = ["---"]
    for key, value in fields.items():
        if value is None or value == "":
            continue
        if isinstance(value, list):
            lines.append(f"{key}:")
            for item in value:
                lines.append(f"  - {item}")
        elif isinstance(value, bool):
            lines.append(f"{key}: {'true' if value else 'false'}")
        else:
            escaped = str(value).replace('"', '\\"')
            lines.append(f'{key}: "{escaped}"')
    lines.append("---")
    return "\n".join(lines)


@dataclass
class MemoryNote:
    id: str
    path: str
    title: str
    body: str
    tags: list[str]
    ticket_id: str
    workspace_slug: str
    note_type: str
    created_at: str
    updated_at: str
    discredited: bool = False


class ObsidianMemoryStore:
    """Write human-readable memory notes into an Obsidian vault (typically synced via iCloud)."""

    def __init__(self, vault_dir: Path) -> None:
        self.vault_dir = vault_dir.resolve()
        self._memory_subdir = settings.obsidian_memory_subdir
        self._learnings_subdir = settings.obsidian_learnings_subdir
        self._blogposts_subdir = settings.obsidian_blogposts_subdir
        self._checkpoints_subdir = settings.obsidian_checkpoints_subdir

    @classmethod
    def from_settings(cls) -> ObsidianMemoryStore | None:
        vault = resolved_obsidian_vault()
        if not vault:
            return None
        return cls(vault)

    def _workspace_segment(self, workspace_slug: str) -> str:
        return slugify(workspace_slug.strip()) if workspace_slug.strip() else ""

    def memory_dir(self, workspace_slug: str = "") -> Path:
        base = self.vault_dir / self._memory_subdir
        segment = self._workspace_segment(workspace_slug)
        return base / segment if segment else base

    def learnings_dir(self, workspace_slug: str = "") -> Path:
        base = self.vault_dir / self._learnings_subdir
        segment = self._workspace_segment(workspace_slug)
        return base / segment if segment else base

    def blogposts_dir(self, workspace_slug: str = "") -> Path:
        base = self.vault_dir / self._blogposts_subdir
        segment = self._workspace_segment(workspace_slug)
        return base / segment if segment else base

    def checkpoints_dir(self, workspace_slug: str = "") -> Path:
        base = self.vault_dir / self._checkpoints_subdir
        segment = self._workspace_segment(workspace_slug)
        return base / segment if segment else base

    def _dir_for_note_type(self, note_type: str, workspace_slug: str = "") -> Path:
        if note_type == "learning":
            return self.learnings_dir(workspace_slug)
        if note_type == "blog_post":
            return self.blogposts_dir(workspace_slug)
        return self.memory_dir(workspace_slug)

    def _note_path(
        self,
        *,
        note_type: str,
        note_id: str,
        title: str,
        workspace_slug: str = "",
    ) -> Path:
        base = self._dir_for_note_type(note_type, workspace_slug)
        filename = f"{slugify(title)}-{note_id[:8]}.md"
        return base / filename

    def upsert_note(
        self,
        *,
        note_id: str = "",
        title: str,
        body: str,
        tags: list[str] | None = None,
        ticket_id: str = "",
        workspace_slug: str = "",
        note_type: str = "memory",
        discredited: bool | None = None,
        derived: bool = False,
        aliases: list[str] | None = None,
        anchors: list[str] | None = None,
    ) -> MemoryNote:
        note_id = note_id.strip() or str(uuid4())
        tags = list(tags or [])
        now = _utcnow_iso()
        path = self._note_path(
            note_type=note_type,
            note_id=note_id,
            title=title,
            workspace_slug=workspace_slug,
        )
        path.parent.mkdir(parents=True, exist_ok=True)

        created_at = now
        existing_discredited = False
        if path.is_file():
            existing = self._read_note(path)
            if existing:
                created_at = existing.created_at or now
                existing_discredited = existing.discredited
        flag = existing_discredited if discredited is None else discredited

        frontmatter = _format_frontmatter(
            {
                "id": note_id,
                "type": note_type,
                "title": title,
                "tags": tags,
                # Obsidian resolves links through `aliases`, so an export
                # carrying them links the way the graph recalls.
                "aliases": list(aliases or []),
                # `<qualified_name>@<fingerprint>` (368), emitted only when
                # non-empty: an `anchors: []` on all 614 live notes is churn on
                # every export and a key that means nothing. `_format_frontmatter`
                # drops a None already, so it is unchanged — unlike
                # `aliases`, which emits a bare key on every note.
                "anchors": list(anchors or []) or None,
                "ticket_id": ticket_id,
                "workspace": workspace_slug,
                "created": created_at,
                "updated": now,
                "discredited": True if flag else None,
                "derived": True if derived else None,
            }
        )
        path.write_text(f"{frontmatter}\n\n# {title}\n\n{body.strip()}\n", encoding="utf-8")
        return MemoryNote(
            id=note_id,
            path=str(path.relative_to(self.vault_dir)),
            title=title,
            body=body,
            tags=tags,
            ticket_id=ticket_id,
            workspace_slug=workspace_slug,
            note_type=note_type,
            created_at=created_at,
            updated_at=now,
            discredited=flag,
        )

    def append_learning(
        self,
        *,
        ticket_id: str,
        workspace_slug: str,
        content: str,
        tags: list[str] | None = None,
    ) -> MemoryNote:
        title = f"{LEGACY_LEARNING_TITLE_PREFIX}{ticket_id}"
        merged_tags = ["learning", "loregarden", *(tags or [])]
        return self.upsert_note(
            title=title,
            body=content,
            tags=merged_tags,
            ticket_id=ticket_id,
            workspace_slug=workspace_slug,
            note_type="learning",
        )

    def upsert_blog_post(
        self,
        *,
        ticket_id: str,
        workspace_slug: str,
        title: str,
        body: str,
        tags: list[str] | None = None,
        note_id: str = "",
    ) -> MemoryNote:
        merged_tags = ["blog_post", "loregarden", *(tags or [])]
        return self.upsert_note(
            note_id=note_id,
            title=title,
            body=body,
            tags=merged_tags,
            ticket_id=ticket_id,
            workspace_slug=workspace_slug,
            note_type="blog_post",
        )

    def append_checkpoint(
        self,
        *,
        workspace_slug: str,
        ticket_id: str,
        run_id: str,
        entry: str,
    ) -> dict[str, str]:
        """Append one checkpoint entry to this ticket+run's log file, creating
        it (with a frontmatter header) on first write. Unlike upsert_note's
        one-file-per-call notes, multiple entries accumulate in one file across
        a run — matching the checkpoint protocol's <ticket-id>/<run-id>.md log.

        Each entry is introduced by `CHECKPOINT_ENTRY_DELIMITER`, so a
        multi-paragraph entry survives the read back as one entry.
        """
        if CHECKPOINT_ENTRY_DELIMITER in entry:
            # Loud rather than lenient, per `reject_truncated_call`: an entry
            # carrying the marker would split itself on read, and the halves
            # would look exactly like two checkpoints someone meant to write.
            raise ValueError(
                f"checkpoint entry contains {CHECKPOINT_ENTRY_DELIMITER!r}, which is "
                "reserved as the entry separator. Remove it and re-send the entry."
            )
        base = self.checkpoints_dir(workspace_slug)
        ticket_slug = slugify(ticket_id) if ticket_id.strip() else "ticket"
        run_slug = slugify(run_id) if run_id.strip() else "run"
        path = base / ticket_slug / f"{run_slug}.md"
        path.parent.mkdir(parents=True, exist_ok=True)

        if not path.is_file():
            header = _format_frontmatter(
                {
                    "type": "checkpoint",
                    "ticket_id": ticket_id,
                    "run_id": run_id,
                    "workspace": workspace_slug,
                    "created": _utcnow_iso(),
                }
            )
            path.write_text(
                f"{header}\n\n# Checkpoint log — {ticket_id} / {run_id}\n\n", encoding="utf-8"
            )

        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{CHECKPOINT_ENTRY_DELIMITER}\n\n{entry.strip()}\n\n")

        return {
            "path": str(path.relative_to(self.vault_dir)),
            "ticket_id": ticket_id,
            "run_id": run_id,
        }

    def list_notes(
        self,
        *,
        note_type: str = "",
        workspace_slug: str = "",
        limit: int = 50,
        include_checkpoints: bool = False,
    ) -> list[MemoryNote]:
        # Checkpoint-only filter: walk Checkpoints alone so a shared limit with
        # Memory/Learnings/BlogPosts cannot starve the root search needs.
        if include_checkpoints and note_type == "checkpoint":
            roots = self._checkpoint_roots(workspace_slug)
        elif note_type == "checkpoint":
            roots = []
        else:
            roots = self._standard_note_roots(
                workspace_slug, include_checkpoints=include_checkpoints
            )
        notes: list[MemoryNote] = []
        evicted = 0
        for path in self._iter_note_paths(roots):
            if is_evicted(path):
                # Reading it would block on iCloud; skipped, then warned below
                # and counted in the search basis by `count_evicted_notes`.
                evicted += 1
                continue
            note = self._read_note(path)
            if note and self._note_visible(
                note, note_type=note_type, workspace_slug=workspace_slug
            ):
                notes.append(note)
            if len(notes) >= limit:
                break
        if evicted:
            logger.warning(
                "Memory vault: skipped %d note(s) iCloud has evicted under %s; mark the "
                "vault folder Keep Downloaded in Finder to read them",
                evicted,
                self.vault_dir,
            )
        return notes

    def count_notes(self, *, workspace_slug: str = "", include_checkpoints: bool = True) -> int:
        """How many note files sit in the scope, without reading any of them.

        The corpus half of the vault's basis. `list_notes` reads every file it
        walks, so counting through it would make reporting the scope cost as
        much as searching it; the paths are the scope, and globbing them is
        cheap.
        """
        roots = self._standard_note_roots(workspace_slug, include_checkpoints=include_checkpoints)
        return sum(1 for _ in self._iter_note_paths(roots))

    def count_evicted_notes(self, *, workspace_slug: str = "") -> int:
        """How many of `count_notes`' files iCloud has evicted, which no scan reads."""
        roots = self._standard_note_roots(workspace_slug, include_checkpoints=True)
        return sum(1 for path in self._iter_note_paths(roots) if is_evicted(path))

    @staticmethod
    def _iter_note_paths(roots: list[Path]):
        for root in roots:
            if not root.is_dir():
                continue
            for path in sorted(root.rglob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
                if "_orphans" not in path.parts:
                    yield path

    @staticmethod
    def _note_visible(
        note: MemoryNote,
        *,
        note_type: str,  # py-org: allow-string — open filter; "" means any note type
        workspace_slug: str,
    ) -> bool:
        if note_type and note.note_type != note_type:
            return False
        if workspace_slug.strip() and note.workspace_slug != workspace_slug.strip():
            return False
        return not note.discredited

    def _standard_note_roots(self, workspace_slug: str, *, include_checkpoints: bool) -> list[Path]:
        if workspace_slug.strip():
            roots = [
                self.memory_dir(workspace_slug),
                self.learnings_dir(workspace_slug),
                self.blogposts_dir(workspace_slug),
            ]
            if include_checkpoints:
                roots.extend(self._checkpoint_roots(workspace_slug))
            return roots
        memory_root = self.vault_dir / self._memory_subdir
        learnings_root = self.vault_dir / self._learnings_subdir
        blogposts_root = self.vault_dir / self._blogposts_subdir
        roots = [p for p in (memory_root, learnings_root, blogposts_root) if p.is_dir()]
        if include_checkpoints:
            roots.extend(self._checkpoint_roots(""))
        return roots

    def _checkpoint_roots(self, workspace_slug: str) -> list[Path]:
        if workspace_slug.strip():
            return [self.checkpoints_dir(workspace_slug)]
        checkpoints_root = self.vault_dir / self._checkpoints_subdir
        return [checkpoints_root] if checkpoints_root.is_dir() else []

    def search(
        self,
        query: str,
        *,
        workspace_slug: str = "",
        limit: int = 20,
    ) -> list[MemoryNote]:
        needle = query.strip().lower()
        if not needle:
            return []

        def _matches(notes: list[MemoryNote]) -> list[MemoryNote]:
            found: list[MemoryNote] = []
            for note in notes:
                haystack = f"{note.title}\n{note.body}\n{' '.join(note.tags)}".lower()
                if needle in haystack:
                    found.append(note)
            return found

        # Two passes: default roots stay checkpoint-blind; checkpoints get their
        # own walk so a Memory-filled list_notes(limit=500) cannot starve them.
        non_checkpoint = _matches(self.list_notes(workspace_slug=workspace_slug, limit=500))
        checkpoints = _matches(
            self.list_notes(
                workspace_slug=workspace_slug,
                include_checkpoints=True,
                note_type="checkpoint",
                limit=500,
            )
        )
        hits = non_checkpoint[:limit]
        remaining = limit - len(hits)
        if remaining > 0:
            hits.extend(checkpoints[:remaining])
        return hits

    def search_terms(self, search_terms: set[str], *, workspace_slug: str = "") -> VaultScan:
        """Every note matching ANY term, and how many were read to find out.

        See `memory_agent_search.VaultScan`: separating the matched set from
        the emitted set is the caller's job, because only the caller knows the
        reply's cap.
        """
        return vault_notes_for_terms(self, search_terms, workspace_slug=workspace_slug)

    def _read_note(self, path: Path) -> MemoryNote | None:
        if not path.is_file():
            return None
        text = path.read_text(encoding="utf-8")
        fm_match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
        body = text
        fields: dict[str, str] = {}
        lists: dict[str, list[str]] = {}
        if fm_match:
            body = text[fm_match.end() :].strip()
            current = ""
            for line in fm_match.group(1).splitlines():
                stripped = line.strip()
                if stripped.startswith("- "):
                    # A list item belongs to the key above it. Collecting every
                    # item as a tag made an exported `aliases:` read back as tags.
                    lists.setdefault(current, []).append(stripped[2:].strip())
                    continue
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                current = key.strip()
                fields[current] = value.strip().strip('"')

        title_match = re.search(r"^#\s+(.+)$", body, re.MULTILINE)
        title = title_match.group(1).strip() if title_match else path.stem
        if title_match and title_match.start() == 0:
            # `upsert_note` writes the title back into the file as a leading
            # `# <title>` line, which is what this match just consumed. Leaving
            # it in `.body` would make the note disagree with the body its
            # writer passed — and with the graph copy of the same content,
            # which carries no such line. Only a match at position 0 is that
            # injected heading; a `#` heading further down is the author's.
            body = body[title_match.end() :].lstrip("\n")
        tags = lists.get("tags", [])

        return MemoryNote(
            id=fields.get("id", path.stem),
            path=str(path.relative_to(self.vault_dir)),
            title=title,
            body=body,
            tags=tags,
            ticket_id=fields.get("ticket_id", ""),
            workspace_slug=fields.get("workspace", ""),
            note_type=fields.get("type", "memory"),
            created_at=fields.get("created", ""),
            updated_at=fields.get("updated", ""),
            discredited=fields.get("discredited", "").strip().lower() == "true",
        )


class MemoryGraphStore:
    """Structured memory graph backed by SQLite (safe for iCloud when using DELETE journal)."""

    NODE_COLUMNS = (
        "id, title, body, tags_json, ticket_id, workspace_slug, "
        "node_type, created_at, updated_at, discredited, aliases_json, "
        "origin_kind, origin_ref, anchors_json"
    )
    VISIBLE_NODES = "COALESCE(discredited, 0) = 0"

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._icloud_root = resolve_icloud_root(settings.icloud_root)
        self._init_schema()

    @classmethod
    def from_settings(cls) -> MemoryGraphStore | None:
        path = resolved_memory_sqlite_path()
        if not path:
            return None
        return cls(path)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        if is_under_icloud(self.db_path, self._icloud_root):
            conn.execute("PRAGMA journal_mode=DELETE")
            conn.execute("PRAGMA synchronous=FULL")
        else:
            conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    def _init_schema(self) -> None:
        """Create the file if it is new, and bring an old one up to date.

        No migration ledger: the graph is a per-workspace SQLite file in a
        synced vault, so every column added after it shipped is applied here
        on open. See `services.memory_graph_schema`.
        """
        with self._connect() as conn:
            conn.executescript(BASE_SCHEMA)
            ensure_node_columns(conn)
            ensure_origin_columns(conn)
            ensure_anchor_column(conn)
            ensure_history_schema(conn)
            repair_split_json_tags(conn)

    def connection(self) -> sqlite3.Connection:
        """A configured connection, for the graph modules that read and write
        beside this class (`memory_links`, `memory_curation`)."""
        return self._connect()

    @staticmethod
    def node_row(row: sqlite3.Row) -> dict[str, Any]:
        """One `memory_nodes` row as a dict. Public because
        `memory_agent_search` maps rows for the agent's term search.

        An UNANCHORED node's dict is byte-identical to what it was before
        anchors existed — the key appears only when the column is non-NULL and
        decodes to a non-empty list, so no existing reader is touched (368).
        """
        anchors = decoded_anchors(row["anchors_json"])
        return {
            "id": row["id"],
            "title": row["title"],
            "body": row["body"],
            "tags": json.loads(row["tags_json"] or "[]"),
            "ticket_id": row["ticket_id"],
            "workspace_slug": row["workspace_slug"],
            "node_type": row["node_type"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "discredited": bool(row["discredited"]),
            "aliases": json.loads(row["aliases_json"] or "[]"),
            "origin_kind": row["origin_kind"],
            "origin_ref": row["origin_ref"],
            **({"anchors": anchors} if anchors else {}),
        }

    def upsert_node(
        self,
        *,
        node_id: str = "",
        title: str,
        body: str = "",
        tags: list[str] | None = None,
        ticket_id: str = "",
        workspace_slug: str = "",
        node_type: str = "memory",
        discredited: bool | None = None,
        attribution: ChangeAttribution | None = None,
        attributed_run: str | None = None,
        aliases: list[str] | None = None,
        origin_kind: MemoryOriginKind | None = None,
        origin_ref: str | None = None,
        anchors: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Create or replace a node, preserving the version an update replaces.

        `aliases`, `discredited` and `anchors` follow the same rule: None keeps
        what the node already has, a value replaces it. An unrelated retitle
        therefore cannot silently unground a claim. `anchors=[]` clears it back
        to NULL — `[]` is never stored, because "written ungrounded" and
        "grounded against nothing" must not become two spellings of one state.

        Origin is who produced the node, so it is set by the write that has
        one and kept by every later write that does not: an operator's retitle
        leaves an agent-written learning agent-written. `origin_kind` and
        `origin_ref` are kept or replaced together.

        The prior version is written to `memory_node_versions` inside the same
        transaction as the update, so an update cannot land without its history
        (see `services.memory_history`). A create writes no history row.
        """
        node_id = node_id.strip() or str(uuid4())
        now = _utcnow_iso()
        tags_json = json.dumps(tags or [])
        with self._connect() as conn:
            row = conn.execute(
                "SELECT title, body, tags_json, updated_at, created_at, discredited, aliases_json, "
                "origin_kind, origin_ref, anchors_json FROM memory_nodes WHERE id = ?",
                (node_id,),
            ).fetchone()
            created_at = row["created_at"] if row else now
            if origin_kind is None:
                origin = (row["origin_kind"], row["origin_ref"]) if row else (None, None)
            else:
                origin = (origin_kind.value, origin_ref)
            if aliases is None:
                aliases_json = row["aliases_json"] if row else "[]"
            else:
                aliases_json = json.dumps(clean_aliases(aliases, title))
            if anchors is None:
                anchors_json = row["anchors_json"] if row else None
            else:
                anchors_json = json.dumps(anchors) if anchors else None
            if discredited is None:
                flag = int(row["discredited"]) if row else 0
            else:
                flag = 1 if discredited else 0
            if row:
                record_superseded(
                    conn,
                    node_id=node_id,
                    prior=row,
                    incoming=NodeContent(
                        title=title,
                        body=body,
                        tags_json=tags_json,
                        discredited=bool(flag),
                        aliases_json=aliases_json,
                    ),
                    superseded_at=now,
                    # A caller knowing the whole story passes `attribution`; one
                    # knowing only its run passes `attributed_run`.
                    attribution=attribution or ChangeAttribution(writer=attributed_run),
                )
            conn.execute(
                """
                INSERT INTO memory_nodes (
                    id, title, body, tags_json, ticket_id, workspace_slug,
                    node_type, created_at, updated_at, discredited, aliases_json,
                    origin_kind, origin_ref, anchors_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    title = excluded.title,
                    body = excluded.body,
                    tags_json = excluded.tags_json,
                    ticket_id = excluded.ticket_id,
                    workspace_slug = excluded.workspace_slug,
                    node_type = excluded.node_type,
                    updated_at = excluded.updated_at,
                    discredited = excluded.discredited,
                    aliases_json = excluded.aliases_json,
                    origin_kind = excluded.origin_kind,
                    origin_ref = excluded.origin_ref,
                    anchors_json = excluded.anchors_json
                """,
                (
                    node_id,
                    title,
                    body,
                    tags_json,
                    ticket_id,
                    workspace_slug,
                    node_type,
                    created_at,
                    now,
                    flag,
                    aliases_json,
                    *origin,
                    anchors_json,
                ),
            )
        return {
            "id": node_id,
            "title": title,
            "body": body,
            "tags": tags or [],
            "ticket_id": ticket_id,
            "workspace_slug": workspace_slug,
            "node_type": node_type,
            "created_at": created_at,
            "updated_at": now,
            "discredited": bool(flag),
            "aliases": json.loads(aliases_json),
            "origin_kind": origin[0],
            "origin_ref": origin[1],
            **({"anchors": json.loads(anchors_json)} if anchors_json else {}),
            "sqlite_path": str(self.db_path),
        }

    def create_relation(
        self,
        *,
        source_id: str,
        target_id: str,
        relation_type: MemoryRelationType = MemoryRelationType.RELATED,
    ) -> dict[str, Any]:
        """Write a typed edge (see `memory_links.insert_relation` for the rules)."""
        with self._connect() as conn:
            return insert_relation(
                conn,
                source_id=source_id,
                target_id=target_id,
                relation_type=relation_type,
                created_at=_utcnow_iso(),
            )

    def get_node(self, node_id: str) -> dict[str, Any] | None:
        """One node by id, discredited or not — None only when it does not exist.

        An operator read: the discredit control acts on exactly the rows
        `VISIBLE_NODES` hides, so this must not filter them.
        """
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT {self.NODE_COLUMNS} FROM memory_nodes WHERE id = ?", (node_id,)
            ).fetchone()
        return self.node_row(row) if row else None

    def related_nodes(self, node_ids: list[str], *, workspace_slug: str) -> list[dict[str, Any]]:
        """Every visible node one `memory_relations` edge away, in both directions.

        A reader only (179): `memory_relations` is the sole edge store, and
        this writes nothing. `workspace_slug` is required rather than
        defaulted — see `memory_links.neighbours_of`, which holds the query
        and the reason the tenant predicate is on both ends of every edge.
        """
        with self._connect() as conn:
            rows = neighbours_of(conn, node_ids, workspace_slug=workspace_slug)
        return [{**dict(row), "direction": RelationDirection(row["direction"])} for row in rows]

    def node_versions(self, node_id: str) -> list[dict[str, Any]]:
        """The retained superseded versions of a node, oldest first."""
        with self._connect() as conn:
            return list_versions(conn, node_id)

    def list_nodes(
        self,
        *,
        workspace_slug: str = "",
        limit: int = RECALL_CANDIDATE_CAP,
        include_discredited: bool = False,
        node_type: MemoryNodeType | None = None,
    ) -> list[dict[str, Any]]:
        """Nodes in the workspace, newest first — enumeration, not matching.

        `search()` is the other reader of this table, and it is a
        `LIKE '%query%'` match. Ranking its output would rank whatever survived
        a whole-phrase substring test, i.e. almost always nothing, so recall
        needs a surface that filters on nothing except the discredited flag.
        The default is `RECALL_CANDIDATE_CAP`, mirroring the Obsidian side so
        the graph cannot become the new cost centre.

        `include_discredited` is for the operator surface only, which has to
        show the rows it can restore. Every agent read path takes the default.
        """
        slug = workspace_slug.strip()
        clauses = ["workspace_slug = ?"] if slug else []
        params: list[Any] = [slug] if slug else []
        if not include_discredited:
            clauses.append(self.VISIBLE_NODES)
        if node_type is not None:
            clauses.append("node_type = ?")
            params.append(node_type.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT {self.NODE_COLUMNS}
                FROM memory_nodes
                {where}
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
        return [self.node_row(row) for row in rows]

    def search(
        self,
        query: str,
        *,
        workspace_slug: str = "",
        limit: int = 20,
        node_type: MemoryNodeType | None = None,
        include_discredited: bool = False,
    ) -> list[dict[str, Any]]:
        """Visible nodes whose title, body, tags or aliases contain `query`.

        `include_discredited` is for the operator surfaces only; every agent
        read path takes the default.
        """
        if query.strip() == "":
            return []
        # Caller text, read as a wildcard expression without this: an agent
        # searching for `memory_store` matched `memoryXstore`, and the data
        # side (`tags_json`, `aliases_json`) is metacharacter-dense too.
        needle = like_contains(query.strip())
        slug = workspace_slug.strip()
        clauses = ["workspace_slug = ?"] if slug else []
        params: list[Any] = [slug] if slug else []
        if not include_discredited:
            clauses.append(self.VISIBLE_NODES)
        clauses.append(
            "(title LIKE ? ESCAPE ? OR body LIKE ? ESCAPE ? "
            "OR tags_json LIKE ? ESCAPE ? OR aliases_json LIKE ? ESCAPE ?)"
        )
        params.extend([needle.pattern, needle.escape] * 4)
        if node_type is not None:
            clauses.append("node_type = ?")
            params.append(node_type.value)
        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT {self.NODE_COLUMNS}
                FROM memory_nodes
                WHERE {" AND ".join(clauses)}
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (*params, limit),
            ).fetchall()
        return [self.node_row(row) for row in rows]

    def search_terms(
        self,
        search_terms: set[str],
        *,
        workspace_slug: str = "",
        node_type: MemoryNodeType | None = None,
        include_discredited: bool = False,
    ) -> list[dict[str, Any]]:
        """EVERY visible node matching ANY term, best-matching first.

        No `limit`: the caller caps the reply and records what it dropped, so
        a cap becomes a `Reduction` that can name rows rather than rows nobody
        read. `search` beside it stays a whole-phrase substring match, which
        is what the operator Memory browser calls.
        """
        return graph_rows_for_terms(
            self,
            search_terms,
            workspace_slug=workspace_slug,
            node_type=node_type,
            include_discredited=include_discredited,
        )

    def list_relations(self, node_ids: list[str]) -> list[dict[str, Any]]:
        """Edges whose source and target are both in `node_ids` (766).

        Both ends, deliberately: an edge to a node the caller did not load is
        an edge it cannot draw, and dropping it later in a client would be a
        second, invisible filter. See `memory_links.relations_among`.
        """
        with self._connect() as conn:
            return relations_among(conn, node_ids)

    def node_type_counts(self, workspace_slug: str) -> dict[str, int]:
        """Visible nodes per `node_type` in the workspace."""
        slug = workspace_slug.strip()
        where = f"WHERE {self.VISIBLE_NODES}" + (" AND workspace_slug = ?" if slug else "")
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT node_type, COUNT(*) FROM memory_nodes {where} GROUP BY node_type",
                (slug,) if slug else (),
            ).fetchall()
        return {row[0]: row[1] for row in rows}

    def sqlite_url(self) -> str:
        return sqlite_url_for_path(self.db_path)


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
        workspace_slug: str = "",
        limit: int = 20,
    ) -> dict[str, Any]:
        """Hits from both legs, with the basis for however many there are.

        The orchestration lives in `services/memory_agent_search.py`: the
        reduction of the agent's question, the search of each leg on the
        resulting tokens, and the cap that becomes a reportable `Reduction`
        are one subject, and it is this ticket's subject.
        """
        return agent_search(self, query, workspace_slug=workspace_slug, limit=limit)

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
        workspace_slug: str = "",
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """GRAPH-only durable knowledge whose wording overlaps ``query_text``.

        Cutover R5 — candidates come from SQLite alone. Blog posts and vault
        memory/learning exports are never recall inputs; hand-edits cannot
        change ranking. ``search()`` above stays a kind-filtered substring match
        for deliberate agent queries.
        """
        wanted = term_overlap.terms(query_text)
        if not wanted:
            # No terms, no hits — and crucially no graph file opened.
            return []

        candidates: list[dict[str, Any]] = []
        try:
            candidates += self._graph_candidates(workspace_slug)
        except Exception as exc:
            raise MemoryStoreReadError(MemoryStoreKind.GRAPH) from exc

        deduped: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for row in term_overlap.rank_by_overlap(wanted, candidates):
            key = self._content_key(row["title"], row["body"])
            if key in seen:
                continue
            seen.add(key)
            deduped.append(row)
        return self._superseded_last(deduped, workspace_slug)[:limit]

    def _superseded_last(
        self, rows: list[dict[str, Any]], workspace_slug: str
    ) -> list[dict[str, Any]]:
        """Label superseded rows with their successors and move them after the rest.

        Stable, so relevance order holds within each group. A superseded
        learning is still recalled — it is history, not an error — but it
        should not take a slot its replacement could have had.
        """
        graph = self.graph_for_workspace(workspace_slug)
        if not graph or not rows:
            return rows
        try:
            with graph.connection() as conn:
                successors = superseded_by(conn, [row["id"] for row in rows])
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
