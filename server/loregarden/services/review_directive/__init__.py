"""The per-lane review directive: what a reviewer is told before it looks.

Four modules, one surface:

- `catalog` — the declaration. Every gate's `covers` and `does_not_cover`, the
  severity table, the scope exclusions, the risk classes, the budget.
- `inventory` — the gates the repo actually runs, and two-way drift against the
  catalog. Read at pre-commit, never from a prompt build.
- `routing` — changed paths to risk classes and AGENTS.md rows.
- `render` — `review_directive_block`, the string a lane reads.
"""

from __future__ import annotations

from loregarden.services.review_directive.render import review_directive_block

__all__ = ["review_directive_block"]
