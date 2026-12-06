"""What a memory read or write raises, named rather than generic.

These live apart from `services/memory_store.py` because they are the module's
vocabulary of failure and nothing else: `api/memory.py`, `api/operation_routes.py`,
`services/memory_curation.py` and `agents/inherited_wisdom.py` all catch or map
them without needing the stores themselves, and each one exists because an
unnamed exception at the same place sent somebody at the wrong system.
"""

from __future__ import annotations

from loregarden.mcp.shaped_errors import StoreUnconfigured
from loregarden.models.domain.enums import MemoryStoreKind


class MemoryStoreReadError(Exception):
    """A store read failed, labelled with the store that failed it.

    Raised at the read itself rather than derived by a caller: by the time an
    exception has crossed `recall_related`, "the vault would not open" and "the
    graph would not open" look identical, and a briefing that cannot name the
    failing store sends an operator at the wrong system.
    """

    def __init__(self, store: MemoryStoreKind) -> None:
        super().__init__(f"{store.value} read failed")
        self.store = store


class MemoryNodeNotFoundError(LookupError):
    """No graph node has this id in this workspace's shard."""


class MemoryGraphNotConfiguredError(StoreUnconfigured):
    """This installation has no memory graph for the workspace: a setup state,
    not a bad request.

    Named so `operation_routes` can answer it 409 rather than the generic 400
    a bare `ValueError` gets; a `StoreUnconfigured` so the same raise reaches
    an agent over MCP as a shaped reply with a remedy instead of `isError`.
    Still a `ValueError` through that base, as it was before it had a name.
    """


class MemoryWriteNotAppliedError(RuntimeError):
    """A write returned but the row read back does not carry it.

    Raised rather than returning the unchanged row: a 200 describing a flag
    that was never set is the failure an operator can least afford to miss.
    """
