"""Operator-facing disclosure formatter for instruction-file chain resolution."""

from __future__ import annotations

from loregarden.services.instruction_chain.resolve import InstructionChain

DISCLOSURE_PREFIX = "Instruction-file resolution (a correctness check, not a smoke test)"


def format_instruction_chain(chain: InstructionChain, *, adapter: str | None = None) -> str:
    """Format the resolved chain for both park summaries and run-log warnings."""
    if chain.error:
        return f"{DISCLOSURE_PREFIX}: FAIL — examined 0 directories: {chain.error}."

    examined = len(chain.examined_dirs)
    dir_word = "directory" if examined == 1 else "directories"
    controlled = sum(1 for f in chain.files if f.classification == "controlled")
    stray = sum(1 for f in chain.files if f.classification == "stray")
    uncontrolled = sum(1 for f in chain.files if f.classification == "uncontrolled")

    lines = [
        f"{DISCLOSURE_PREFIX}: {chain.verdict} — examined {examined} {dir_word}, "
        f"{controlled} controlled, {stray} stray, {uncontrolled} uncontrolled."
    ]

    for entry in chain.files:
        if adapter is not None and adapter not in entry.harnesses:
            continue
        if entry.classification == "stray":
            lines.append(f"  stray: {entry.path} ({entry.reason})")
        elif entry.classification == "uncontrolled":
            readers = ", ".join(entry.harnesses) if entry.harnesses else "none"
            lines.append(f"  uncontrolled: {entry.path} (readers: {readers}; {entry.reason})")

    if chain.agent_context is not None:
        lines.append(
            f"  agent_context: {chain.agent_context.source} "
            f"(differs_from_run_tree={chain.agent_context.differs_from_run_tree})"
        )

    return "\n".join(lines)
