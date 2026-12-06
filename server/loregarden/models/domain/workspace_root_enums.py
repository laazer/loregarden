"""Why a workspace's filesystem root is the path it is.

Split out of `enums` rather than added to it: that module is 1438 lines against
`MAX_FILE_LINES = 1500` in `.lefthook/scripts/py_organization_check.py`, and the
gate runs on the whole staged file.

One producer decides a member — `services.workspace_paths
.resolve_workspace_root_with_reason` — and every consumer that branches on one
is exhaustive over the members, so a member added here fails type-checking at
each site that must handle it rather than falling through a catch-all. The
per-module `[[tool.mypy.overrides]]` block in `pyproject.toml` is what makes
that bite: the repo-wide `disable_error_code` list switches off `arg-type`, and
`assert_never` reports an unhandled member as `arg-type`.
"""

from __future__ import annotations

from enum import StrEnum


class WorkspaceRootReason(StrEnum):
    """Which rung of the root resolution a workspace landed on.

    The two fallbacks are separate members because they are separate operator
    states with separate recoveries, and a single "the root is unusable" told
    an operator both of them nothing.
    """

    #: `repo_path` records a path and the resolved root is a directory. This is
    #: also loregarden's own recorded "." — a relative path that resolves
    #: against the primary checkout is still a path (sibling
    #: lg-carry-product-823 decides whether that rung deserves its own member).
    ORDINARY = "ordinary"
    #: `repo_path` is empty or whitespace, so resolving it reaches loregarden's
    #: own checkout: the workspace reads as ready on somebody else's repository.
    EMPTY_REPO_PATH = "empty_repo_path"
    #: A path is recorded and the resolved root is not a directory — missing, or
    #: a regular file. Nothing live hits this rung today (measured read-only on
    #: the control-plane database 2026-12-06: 0 of 8 active workspaces).
    ROOT_NOT_A_DIRECTORY = "root_not_a_directory"
