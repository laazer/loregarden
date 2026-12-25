"""Persistence helpers for AgentRun.instruction_chain_json."""

from __future__ import annotations

from loregarden.models.domain import AgentRun
from loregarden.services.instruction_chain.resolve import InstructionChain
from sqlmodel import Session


def record_instruction_chain(session: Session, run: AgentRun, chain: InstructionChain) -> None:
    """Serialize and attach the resolved instruction chain onto `run`."""
    run.instruction_chain_json = chain.model_dump_json()
    session.add(run)


def recorded_instruction_chain(run: AgentRun) -> InstructionChain | None:
    """Read back the persisted chain, or None when no record was stored ('')."""
    raw = run.instruction_chain_json or ""
    if not raw.strip():
        return None
    return InstructionChain.model_validate_json(raw)
