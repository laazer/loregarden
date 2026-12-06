"""A workspace's provider fallback chain and its live unavailability marks.

Its own router rather than more of `workspaces`: the chain is read and written
whole, beside the runtime settings, and the clear acts on a mark rather than a
setting. Every route runs an operation (`fallback_chain_operations`), the same
one the MCP tools call.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from loregarden.api.operation_inputs import OperationBody
from loregarden.api.operation_routes import refusal, run_rest_operation
from loregarden.db.session import get_session
from loregarden.services.operations import OperationId
from loregarden.services.operations.fallback_chain_operations import NoLiveMark
from sqlmodel import Session

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


class FallbackChainBody(
    OperationBody, operation=OperationId.FALLBACK_CHAIN_SET, supplied={"workspace_slug"}
):
    """The whole ordered chain."""


@router.get("/{slug}/fallback-chain")
def get_fallback_chain(slug: str, session: Session = Depends(get_session)) -> dict:
    """The chain, each entry's installed and sign-in state, and the live marks."""
    return run_rest_operation(session, OperationId.FALLBACK_CHAIN, {"workspace_slug": slug})


@router.put("/{slug}/fallback-chain")
def put_fallback_chain(
    slug: str, body: FallbackChainBody, session: Session = Depends(get_session)
) -> dict:
    """Replace the chain whole. A 422 names a malformed entry, a 400 a pin the provider refuses."""
    return run_rest_operation(
        session, OperationId.FALLBACK_CHAIN_SET, {"workspace_slug": slug, **body.model_dump()}
    )


@router.delete("/{slug}/provider-unavailability/{adapter}")
def delete_provider_unavailability(
    slug: str, adapter: str, session: Session = Depends(get_session)
) -> dict:
    """Clear a live mark. A 404 when there is none, as after a second click."""
    return run_rest_operation(
        session,
        OperationId.PROVIDER_UNAVAILABILITY_CLEAR,
        {"workspace_slug": slug, "adapter": adapter},
        refusals={NoLiveMark: refusal(404)},
    )
