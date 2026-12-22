"""Where the code a ticket names actually lives, computed rather than asserted.

The brief this package builds is injected into an implementer's prompt by
`agents/verified_locations_context.py`: definition `path:line` pins for each
symbol the ticket backticks, a symbol outline of each pinned file, the existing
test files that exercise each pinned symbol, and budgeted excerpts of the
pinned files windowed on the pinned line.

    build_brief(session, workspace_id, repo_root, …) -> Brief
    render(brief, block_chars=…)                     -> str
    failure(reason)                                  -> str

Two rules this package keeps, both enforced by its own suite:

- **Nothing here imports `loregarden.agents`.** The adapter depends on the
  computation, never the other way round.
- **The symbol map is read only through `services.symbol_map`'s own surface.**
  Reaching into `symbol_map.store` or `symbol_map.freshness` would get past the
  contract that makes every read carry its own freshness verdict, which is the
  switch this brief is built on.

It raises rather than degrading quietly. The adapter is the single place that
turns a failure into a block that says so — because a `""` here would be
indistinguishable from "nothing to pin", and that collapse is the defect the
whole milestone exists to stop.
"""

from __future__ import annotations

from loregarden.services.verified_locations.brief import (
    Brief,  # noqa: F401 - the computation's return type, named by the adapter
    Outline,  # noqa: F401 - part of `Brief`, named by the suite
    Pin,  # noqa: F401 - part of `Brief`, named by the suite
    SymbolReport,  # noqa: F401 - part of `Brief`, named by the suite
    build_brief,
)
from loregarden.services.verified_locations.git_seam import (
    GitGrepFailed,  # noqa: F401 - the seam's only raise, named by the adapter
)
from loregarden.services.verified_locations.render import (
    HINT_FRAMING,  # noqa: F401 - R7's literal, asserted by the suite
    failure,
    render,
)

__all__ = [
    "build_brief",
    "failure",
    "render",
]
