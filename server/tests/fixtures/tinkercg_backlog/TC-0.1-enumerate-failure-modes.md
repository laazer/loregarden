# Enumerate TinkerCG Failure Modes

## Context

Catalog all known and plausible failure modes across TinkerCG's core domains so the platform can be designed defensively. This is foundational; no implementation should begin without it.

## Scope

- Card builder failure modes (template loading, field validation, preview rendering, save conflicts)
- Batch lifecycle failure modes (threshold logic, state transitions, concurrent submissions, price recalculation races)
- Pricing failure modes (stale snapshots, volume miscalculation, tier boundary edge cases)
- Print fulfillment failure modes (file generation, manufacturer API errors, tracking sync, delivery confirmation)
- Content ownership failure modes (attestation gaps, moderation race conditions, quarantine bypass)
- For each: description, impact, detection strategy, UI surfacing expectation, prevention mechanism

## Acceptance Criteria

- Failure modes documented per domain (card builder, batch lifecycle, pricing, print fulfillment, content ownership)
- Each failure includes: description, impact, detection strategy, UI surfacing expectation, prevention mechanism
- Cross-domain failure interactions identified (e.g., pricing failure during batch submission)
- Reviewed for completeness against real-world custom printing workflows

## Agent Execution Prompt

You are implementing the "Enumerate TinkerCG Failure Modes" task. Goal: produce a single document cataloging all known and plausible failure modes for card creation, batch printing, dynamic pricing, print fulfillment, and content moderation. For each failure mode include: description, impact, detection strategy, UI surfacing expectation, and prevention mechanism. Cover: card builder failures (template loading, validation, rendering), batch lifecycle failures (state machine violations, concurrent access), pricing failures (stale data, calculation errors), print fulfillment failures (file generation, manufacturer integration, tracking), and content ownership failures (attestation gaps, moderation bypasses). Constraints: follow existing project style; do not add implementation code. Output: one markdown file in the project's agent_context area.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

None

## Definition of Done

- Document exists and is committed
- All acceptance criteria satisfied and reviewable
- No open questions that block downstream tickets (TC-0.2, TC-1.x, TC-3.x)
- Ticket moved to 02_complete.
