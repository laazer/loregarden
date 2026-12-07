"""A per-workspace, per-checkout map of where every symbol is defined.

Deterministic and LLM-free: Python through the stdlib `ast`, TypeScript and
TSX through a line-anchored regex. Free to build and free to keep current,
which is what makes everything downstream of it cheap.

    build_symbol_map(session, workspace_id, repo_root)                -> BuildReport
    refresh_symbol_map(session, workspace_id, repo_root, tree=None)   -> RefreshReport
    refresh_at_run_entry(session, workspace_id, repo_root, tree=None) -> RefreshReport
    definitions_for(session, workspace_id, repo_root, name)           -> MapRead[list[SymbolLocation]]
    outline_for(session, workspace_id, repo_root, path)               -> MapRead[list[SymbolLocation]]
    suggest_names(session, workspace_id, repo_root, name, limit=5)    -> MapRead[list[str]]
    unparsed_files(session, workspace_id, repo_root)                  -> MapRead[list[UnparsedFile]]
    map_status(session, workspace_id, repo_root)                      -> MapStatus
    resolve_anchors(session, workspace_id, repo_root, names)          -> list[SymbolAnchor]
    claim_verdicts(session, workspace_id, repo_root, claims)          -> {claim_id: ClaimGrounding}

`repo_root` is explicit on every one of them and the package never reads a
workspace's recorded path. One derivation at the top of the request: a
second one in a helper is where a correct-looking answer gets reported,
because the identity would come from where the caller stands and the line
numbers from somewhere else.

Every reader returns a `MapRead` carrying a `MapStatus` beside its rows, so
"there is no map", "the map describes another commit", "a peer is writing it
right now" and "the map has nothing for this" never collapse into one empty
list — and the answer names how far behind it is rather than only that it is
stale. `MapStatus` is those freshness values plus a `ParseCoverage`
(lg-code-knowledge-1335), so a read also ships the parse completeness of the
set it just searched: `definitions_for('foo')` used to return `[]` under
`Freshness.MATCHES` while N files in scope had failed to parse, which is an
honest-looking NOT FOUND over an index that is missing a file. `unparsed_files`
is the enumeration behind that count, so no consumer walks `SymbolMapFile`
itself — a walk can list the rows but cannot report what the index is missing.
Note the two numbers are different facts: `coverage.files_in_scope` describes
what the index DOES hold, `files_behind` what it does not describe at all.

The map IS built in production now (lg-code-knowledge-284):
`refresh_at_run_entry` runs from `CliAgentExecutor.execute`, once the run's
tree is settled. There is still no hook and no scheduler entry; the primary
checkout's own trigger is a later ticket.
"""

from __future__ import annotations

from loregarden.services.symbol_map.freshness import (
    MapStatus,  # noqa: F401 - the verdict value every reader carries
    map_status,
)
from loregarden.services.symbol_map.grounding import (
    ClaimGrounding,  # noqa: F401 - the read paths' value type
    GroundingCheck,  # noqa: F401 - one anchor's verdict, named by consumers
    SymbolAnchor,  # noqa: F401 - the anchor record, named by consumers
    SymbolAnchorError,  # noqa: F401 - the write-time refusals' base
    SymbolMapUnavailableError,  # noqa: F401 - raised through this surface
    UnfingerprintableSymbolError,  # noqa: F401 - raised through this surface
    UnknownSymbolAnchorError,  # noqa: F401 - raised through this surface
    claim_verdicts,
    resolve_anchors,
)
from loregarden.services.symbol_map.refresh import (
    RefreshFailure,  # noqa: F401 - the closed reason a declined refresh reports
    RefreshReport,  # noqa: F401 - the refresh's return type, named by consumers
    refresh_at_run_entry,
    refresh_symbol_map,
)
from loregarden.services.symbol_map.store import (
    BuildReport,  # noqa: F401 - the build's return type, named by consumers
    InterpreterTooOldError,  # noqa: F401 - raised through this surface
    MapRead,  # noqa: F401 - every reader's return type
    SymbolLocation,  # noqa: F401 - the row value readers hand back
    build_symbol_map,
    definitions_for,
    outline_for,
    suggest_names,
    unparsed_files,
)
from loregarden.services.symbol_map.values import (
    ParseCoverage,  # noqa: F401 - the coverage value every MapStatus carries
    UnparsedFile,  # noqa: F401 - the defect row `unparsed_files` hands back
)

#: Exactly the ten functions. Consumers import from here and nothing
#: deeper. 368 added the two that have callers outside the package — the
#: write-time half and the read paths' entry point; `verdicts_for` is called
#: by `claim_verdicts` and by nothing else. 1335 added `unparsed_files`, the
#: enumeration behind the coverage count every read now carries.
__all__ = [
    "build_symbol_map",
    "claim_verdicts",
    "definitions_for",
    "map_status",
    "outline_for",
    "refresh_at_run_entry",
    "refresh_symbol_map",
    "resolve_anchors",
    "suggest_names",
    "unparsed_files",
]
