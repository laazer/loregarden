"""Asking the shared UI library what it provides, as an operation.

One behaviour, one function: `services/block_catalog_lookup.look_up_blocks`
already owns the no-match / could-not-look contract, so this module only shapes
its answer for a caller. It is an operation rather than a handler in
`tool_registry` because every new MCP tool in this control plane is one — the
args model is the schema an agent is given, so the tool cannot advertise a
field the handler then drops.

Declared READ, and it is one: the lookup opens files and touches no row. The
reply is plain dicts rather than the frozen dataclasses the service returns —
`RetrievalBasis` carries `MappingProxyType` fields, and asking a generic
serialiser to guess at those is how an envelope starts disagreeing with the
`as_dict()` beside it.
"""

from __future__ import annotations

from typing import Any

from loregarden.services.block_catalog_lookup import look_up_blocks
from loregarden.services.operations.spec import (
    Caller,
    Effect,
    Operation,
    OperationId,
    Transport,
)
from pydantic import BaseModel, ConfigDict
from sqlmodel import Session


class BlockCatalogQuery(BaseModel):
    """What an agent asks the shared library; unknown keys are refused."""

    model_config = ConfigDict(extra="forbid", use_attribute_docstrings=True)

    query: str = ""
    """Capability words to narrow on, e.g. 'confirm dialog' or 'data grid'.
    Matching is by whole word against each entry's declared or derived
    capabilities, so 'page numbers' does not match 'numbered list'. Omit it to
    get the whole inventory."""


def _read(session: Session, request: BlockCatalogQuery, _caller: Caller) -> dict[str, Any]:
    """`{entries, basis}` — and `basis` is the half that makes an empty list readable.

    The reason the read failed travels INSIDE `basis`, beside the counts and the
    leg state it explains. Returned at the top level it would be one more field
    a caller can ignore while still reading `entries == []` as "no such block".
    """
    answer = look_up_blocks(session, query=request.query)
    return {
        "entries": [entry.as_dict() for entry in answer["entries"]],
        "basis": answer["basis"].as_dict() | {"reason": answer["reason"]},
    }


BLOCK_CATALOG_OPERATIONS = (
    Operation(
        id=OperationId.BLOCK_CATALOG_READ,
        effect=Effect.READ,
        args=BlockCatalogQuery,
        handler=_read,
        unavailable_on={
            Transport.REST: (
                "an agent's question at decision time, with no user-visible surface to serve: "
                "the inventory is the library's own tree, and a person reads it there"
            ),
        },
    ),
)
