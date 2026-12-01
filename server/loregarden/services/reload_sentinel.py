"""The file whose touch reloads loregarden's own dev server.

The dev-server supervisor (`loregarden.dev_supervisor`) does not watch Python
files, so touching this is the only reload trigger. It is loregarden's alone: in
any other workspace it reloads nothing, and lmkr-execution-leaves-13's repair
agent touched one in loremaker that the stage-end commit then landed (4e2b9410).
`own_tree_files` keeps it out of every workspace's commits.
"""

from __future__ import annotations

from pathlib import PurePosixPath

#: Relative to the repository root, as git spells it.
RELOAD_SENTINEL = PurePosixPath("server") / ".self-improve-restart"

#: The one workspace whose server the sentinel reloads.
SELF_IMPROVE_WORKSPACE = "loregarden"
