"""Where the symbol map is stored (lg-code-knowledge-281).

Four relational tables, one row per symbol. Not a JSON blob per repository
the way the reference implementation writes it: lookup by name is the hot
path and `suggest_names` scans the name set, and a blob forces loading the
entire map to answer either.

Keyed per CHECKOUT, not per workspace. This database is copied into linked
checkouts and scratch directories, so a partition built in one travels into
every copy; the identity is derived from the filesystem
(`services.symbol_map.checkout_identity`) precisely so an inherited copy
reads as absent rather than current.

The rows are narrow on purpose — name, kind, file, line, parent, and 368's
scheme-prefixed `fingerprint`. No source text, no `end_line` (368 hashes an
unparsed node, which needs no extent), no edges (385).

**Symbols are stored once per CONTENT, not once per checkout.** Every ticket
worktree is seeded with its ancestor's map, so the same file at the same
commit was stored once per worktree: on 2026-12-08 the live database held
2,205,279 symbol rows of which 112,542 were distinct, 1.5 GB of a 5.2 GB file.
A checkout's file row now names a `SymbolMapContent` by key, and the symbols
hang off the content. The key is a hash of the extraction itself
(`services.symbol_map.content_key`), not of the source bytes, so two rows
share a content exactly when they would have stored the same symbols — an
extractor change mints new keys rather than reusing rows it no longer agrees
with.
"""

from __future__ import annotations

from datetime import datetime
from uuid import uuid4

from loregarden.models.domain.enums import str_enum_column, utcnow
from loregarden.models.domain.symbol_map_enums import (
    ExtractorTier,
    ParseStatus,
    SourceLanguage,
    SymbolKind,
)
from sqlalchemy import Index
from sqlmodel import Field, SQLModel


class SymbolMapPartition(SQLModel, table=True):
    """One checkout's map, stamped with the sha it was built from."""

    __tablename__ = "symbol_map_partitions"
    __table_args__ = (
        # One partition per (workspace, checkout). A unique INDEX rather than a
        # UniqueConstraint so the name the migration creates and the name the
        # models declare are the same string in both places (AC3).
        Index("uq_symbol_map_partition", "workspace_id", "checkout_identity", unique=True),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    workspace_id: str = Field(foreign_key="workspaces.id")
    #: 16 hex characters of sha256 over the checkout's resolved root.
    checkout_identity: str
    #: That resolved root, so the retirement invariant has a path to ask the
    #: filesystem about. On the partition and not on every file row: repeating
    #: an absolute path per file is the width this map is told to keep small.
    checkout_root: str
    #: The git sha this partition was built from. A reader trusts the line
    #: numbers only while this equals the working copy's HEAD.
    head_sha: str = ""
    built_at: datetime = Field(default_factory=utcnow)
    #: Stamped before a refresh writes its first row and cleared when it
    #: commits (lg-code-knowledge-284). Two jobs in one column: a reader
    #: entering mid-refresh is told `Freshness.BUILDING` rather than handed a
    #: half-written index as complete, and a refresh that dies leaves no stamp
    #: behind — a stamp nothing clears pins every later read at BUILDING
    #: forever while every test about a successful refresh still passes.
    refresh_started_at: datetime | None = Field(default=None)
    #: The schema generation of the derived rows this partition holds
    #: (lg-code-knowledge-1149). Compared with `==` against
    #: `services.derived_index_generation.SYMBOL_MAP_PARTITION_GENERATION` on
    #: every read; any difference means these rows were written under rules
    #: this build does not know, so they are not an index this build has.
    #: Defaults to `""`, which differs from every constant: a partition written
    #: before this column existed reads as unusable rather than being
    #: backfilled into a claim nobody checked.
    index_generation: str = ""


class SymbolMapContent(SQLModel, table=True):
    """One extraction result, shared by every checkout file that produced it.

    Immutable once written: a file whose extraction changes points at a
    different key, and a content no file row names is deleted in the same
    transaction that dropped its last reference (`store`).
    """

    __tablename__ = "symbol_map_contents"

    #: 64 hex characters of sha256 over the canonical extraction.
    id: str = Field(primary_key=True)
    # Through `str_enum_column` so the stored text is the member's VALUE,
    # the way every other enum column in this schema stores it: these are
    # read by 282, 283 and 304, so they are a wire format.
    language: SourceLanguage = Field(sa_column=str_enum_column(SourceLanguage))
    extractor_tier: ExtractorTier = Field(sa_column=str_enum_column(ExtractorTier))
    parse_status: ParseStatus = Field(sa_column=str_enum_column(ParseStatus))
    #: The exception's message when `parse_status` is PARSE_FAILED, else "".
    parse_error: str = ""


class SymbolMapFile(SQLModel, table=True):
    """One row per tracked path per partition, supported or not."""

    __tablename__ = "symbol_map_checkout_files"
    __table_args__ = (
        # Outline-by-path, and the one-generation-per-(partition, path) rule.
        Index("uq_symbol_map_checkout_file_path", "partition_id", "path", unique=True),
        # A name lookup's second hop (which of this partition's files hold the
        # content a matching symbol belongs to), and the reference check that
        # decides whether a content is still in use.
        Index("ix_symbol_map_checkout_file_content", "content_id", "partition_id"),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    partition_id: str = Field(foreign_key="symbol_map_partitions.id")
    #: Repo-relative, exactly as `git ls-files -z` emits it.
    path: str
    content_id: str = Field(foreign_key="symbol_map_contents.id")
    #: The partition's `head_sha` when this row was written. A column, never a
    #: key component: 284's per-file refresh updates this row in place, so no
    #: current-generation selection rule exists anywhere.
    indexed_sha: str = ""
    #: The `content_id` an EXPENSIVE semantic pass last read this row at, or
    #: NULL where none ever has (lg-code-knowledge-1149). The second of two
    #: independent watermarks over the one content hash: `content_id` is the
    #: free AST pass's, and this one moves only when the semantic pass moves
    #: it, so a cheap re-read cannot launder an expensive result as fresh.
    #: Nullable with NO default and no foreign key — see
    #: `services.symbol_map.contents.is_semantically_stale` for all three
    #: reasons. Nothing in this package writes it yet; its producer is
    #: lg-code-knowledge-285.
    semantic_content_id: str | None = Field(default=None)
    index_built_at: datetime = Field(default_factory=utcnow)


class SymbolMapSymbol(SQLModel, table=True):
    """One definition site within one content."""

    __tablename__ = "symbol_map_content_symbols"
    __table_args__ = (
        # Each leads with the searched column and ends with the content, so a
        # lookup seeks the name and joins to this partition's files by
        # `ix_symbol_map_checkout_file_content` without touching the table.
        Index("ix_symbol_map_content_symbol_name", "name", "content_id"),
        # 282/283 exact-key lookup by the qualified spelling.
        Index("ix_symbol_map_content_symbol_qname", "qualified_name", "content_id"),
        # 368's MOVED lookup: the search by content, for a qualified name that
        # missed because its file moved.
        Index("ix_symbol_map_content_symbol_fingerprint", "fingerprint", "content_id"),
        # Outline-by-path's second hop, and the partition-wide name scans.
        Index("ix_symbol_map_content_symbol_content", "content_id"),
    )

    id: str = Field(default_factory=lambda: str(uuid4()), primary_key=True)
    content_id: str = Field(foreign_key="symbol_map_contents.id")
    name: str
    #: `pkg.module.Class.method` for Python, `path/to/file.ts#name` for the
    #: regex tier. `#` occurs in neither a TS identifier nor a path.
    qualified_name: str
    kind: SymbolKind = Field(sa_column=str_enum_column(SymbolKind))
    #: 1-based, `ast.AST.lineno` semantics — the `def`/`class` line, never a
    #: decorator above it.
    #: **A line number is scoped to the partition's `head_sha` and to nothing
    #: else.** It is valid only read against that commit, it is unstable under
    #: a reformat and under a rename of the file it sits in, and it is NEVER
    #: the identity of the symbol: the `fingerprint` beside it
    #: (lg-code-knowledge-368) is. Anchor a claim on the fingerprint and use
    #: the line to go and look.
    line: int
    #: The enclosing class name for a Python method, "" otherwise.
    parent: str = ""
    #: `sym1:<32 hex>` over `ast.unparse(node)` (368). "" for the regex tier,
    #: which cannot bound a body — anchoring one of those is refused at write
    #: time rather than hashing a guessed span (D5). Still no `end_line`:
    #: `ast.unparse` needs no extent.
    fingerprint: str = ""


__all__ = ["SymbolMapContent", "SymbolMapFile", "SymbolMapPartition", "SymbolMapSymbol"]
