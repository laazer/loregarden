"""Which `(from_agent → to_agent)` handoffs a workflow template actually runs.

One answer, read by both sides of a handoff: the writer, deciding whether a pair
the workspace gate's frozen table does not know is still one this ticket's
template runs (`handoff_writer`), and the stage prompt, telling the finishing
agent which pair to write (`stage_context`). Before this module the writer
answered from each stage's single `agent_id`, and the prompt did not answer at
all: it said "use the frozen catalog for your pair" and named no pair.

That is how blob-sprite-studio-187 and -188 blocked at `plan`. Their template
runs `plan → ui-design → spec`; blobert's gate knows only `planner → spec`. The
planner, told to use the catalog, wrote the catalog's pair rather than the
template's, and was refused on that pair's legacy rules. A `planner →
ui-design-decision` handoff would have been stored on the template's authority,
but nothing told the agent that pair was its own.

A stage can dispatch more than one agent: a classify stage picks one of its
routes per ticket, a parallel stage fans out to its members, and a verify stage
with no agent runs the default verifier. Every one of them is a possible end of
a handoff, so a pair is confirmed when its two agents are candidates of two
consecutive stages. Agentless stages (human gates, terminal markers) are not in
the chain. A parallel stage is in it, and is also *transparent*: its members do
not write handoffs, so the stage before it may hand to its members or past them,
to the stage after.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from loregarden.models.domain import WorkflowStageDef
from loregarden.services.studio_routing import (
    DEFAULT_VERIFIER_AGENT,
    VERIFY_STAGE_TYPE,
    is_parallel_stage,
)
from loregarden.services.workflow_state import stage_agent_ids


@dataclass(frozen=True)
class HandoffTransition:
    """One stage boundary a handoff crosses, with every agent on each side."""

    from_stage: str
    from_agents: tuple[str, ...]
    to_stage: str
    to_agents: tuple[str, ...]

    def pairs(self) -> frozenset[tuple[str, str]]:
        return frozenset((a, b) for a in self.from_agents for b in self.to_agents)


def stage_candidate_agents(stage: WorkflowStageDef) -> tuple[str, ...]:
    """Every agent this stage can dispatch, the stage's own `agent_id` first."""
    candidates = [stage.agent_id] if stage.agent_id else []
    candidates.extend(stage_agent_ids(stage))
    if not candidates and stage.stage_type == VERIFY_STAGE_TYPE:
        candidates.append(DEFAULT_VERIFIER_AGENT)
    return tuple(dict.fromkeys(candidates))


def handoff_transitions(stages: Sequence[WorkflowStageDef]) -> list[HandoffTransition]:
    """Every boundary in template order between two stages that dispatch agents.

    From each stage, the next agent stage is a successor; while that successor
    is parallel, the stage after it is one too (see the module docstring).
    """
    chain = [
        (stage, agents)
        for stage in sorted(stages, key=lambda s: s.order)
        if (agents := stage_candidate_agents(stage))
    ]
    transitions: list[HandoffTransition] = []
    for i, (stage, agents) in enumerate(chain):
        for successor, successor_agents in chain[i + 1 :]:
            transitions.append(
                HandoffTransition(
                    from_stage=stage.key,
                    from_agents=agents,
                    to_stage=successor.key,
                    to_agents=successor_agents,
                )
            )
            if not is_parallel_stage(successor):
                break
    return transitions


def template_runs_pair(stages: Sequence[WorkflowStageDef], from_agent: str, to_agent: str) -> bool:
    """Whether this template hands from `from_agent` to `to_agent` at some boundary."""
    pair = (from_agent, to_agent)
    return any(pair in transition.pairs() for transition in handoff_transitions(stages))


def transitions_from(stages: Sequence[WorkflowStageDef], stage_key: str) -> list[HandoffTransition]:
    """The boundaries `stage_key`'s finishing agent hands across, nearest first."""
    return [t for t in handoff_transitions(stages) if t.from_stage == stage_key]


def handoff_pair_lines(
    stages: Sequence[WorkflowStageDef], stage_def: WorkflowStageDef, *, run_agent_id: str
) -> list[str]:
    """The stage prompt's statement of which handoff this run writes, or none.

    Named from the template so the agent never has to pick a pair out of the
    workspace gate's frozen catalog, which may list pairs this workflow does not
    run and miss the ones it does (blob-sprite-studio-187).
    """
    if is_parallel_stage(stage_def):
        return []  # A co-reviewer writes no handoff; `mcp_context` says so.
    transitions = transitions_from(stages, stage_def.key)
    if not transitions:
        return []
    own = stage_candidate_agents(stage_def)
    # A repair turn runs under its own id; the handoff is still the stage's.
    from_agents = (run_agent_id,) if run_agent_id in own else own
    lines = [
        "",
        "### Your handoff pair",
        f"This workflow runs `{stage_def.key}` → `{transitions[0].to_stage}` next. When you "
        "call `loregarden_write_handoff`, use exactly one of these `from_agent` → `to_agent` "
        "pairs:",
        "",
    ]
    for transition in transitions:
        lines.extend(
            f"- `{a}` → `{b}` (to stage `{transition.to_stage}`)"
            for a in from_agents
            for b in transition.to_agents
        )
    lines += [
        "",
        "If the workspace gate's frozen catalog has entries for your pair, use its `item_key`/"
        "`item` labels. If it has none, write your own keys with attestation evidence: the "
        "writer stores a pair this workflow runs even when the gate's pair table does not "
        "know it, and reports the table as stale. Do not swap in a pair the catalog knows "
        "and this workflow does not run.",
    ]
    return lines
