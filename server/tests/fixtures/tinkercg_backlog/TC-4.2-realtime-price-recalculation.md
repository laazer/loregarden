# Real-Time Price Recalculation

## Context

Implement real-time price recalculation as batch volume changes. The core value proposition of batch printing is that per-unit price drops as more creators join — this must be reflected instantly.

## Scope

- Recalculate unit price when batch volume changes (new submission, withdrawal)
- Update all existing BatchEntry prices when volume changes tier
- Broadcast price updates to connected clients
- Handle concurrent submissions without price race conditions

## Acceptance Criteria

- Unit price recalculated on every batch volume change
- All existing entries updated when volume crosses a tier boundary
- Price updates atomic (no partial recalculation states)
- Connected clients receive price update notifications
- Concurrent submissions handled safely (database-level locking or serialization)
- Price history maintained (old prices preserved in history, current prices updated)

## Agent Execution Prompt

You are implementing "Real-Time Price Recalculation" for TinkerCG. Goal: recalculate and update prices whenever batch volume changes. Implementation: (1) On BatchEntry creation or deletion, calculate new total batch volume; (2) Call abacus pricing engine with new volume to get updated unit_price; (3) If the volume crossed a tier boundary, update unit_price_at_submission and total_price on ALL existing entries in the batch (use bulk_update for efficiency); (4) Update batch.price_per_unit_snapshot; (5) Record price change in history (TC-4.3); (6) Broadcast price update event for real-time UI updates. Concurrency: wrap in select_for_update on the batch to serialize concurrent submissions. Performance: use bulk operations for entry updates. Follow existing loremaker patterns for real-time event broadcasting.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-4.1 (TinkerCG pricing model)
- TC-3.2 (BatchEntry model)

## Definition of Done

- Price recalculation triggers on volume changes
- All entries updated on tier boundary crossings
- Concurrent access safe
- Price updates broadcast to clients
- Performance acceptable for batches with 500+ entries
- Ticket moved to 02_complete.
