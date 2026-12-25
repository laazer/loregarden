"""Instruction-file chain resolution, persistence, and disclosure."""

from __future__ import annotations

from loregarden.services.instruction_chain.disclose import (
    DISCLOSURE_PREFIX,
    format_instruction_chain,
)
from loregarden.services.instruction_chain.reach import HARNESS_REACH, HarnessReachRow
from loregarden.services.instruction_chain.record import (
    record_instruction_chain,
    recorded_instruction_chain,
)
from loregarden.services.instruction_chain.resolve import (
    AgentContextInfo,
    InstructionChain,
    InstructionFileEntry,
    make_git_tracker,
    resolve_instruction_chain,
)

__all__ = [
    "AgentContextInfo",
    "DISCLOSURE_PREFIX",
    "HARNESS_REACH",
    "HarnessReachRow",
    "InstructionChain",
    "InstructionFileEntry",
    "format_instruction_chain",
    "make_git_tracker",
    "record_instruction_chain",
    "recorded_instruction_chain",
    "resolve_instruction_chain",
]
