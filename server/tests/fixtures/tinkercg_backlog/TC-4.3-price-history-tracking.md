# Price History Tracking

## Context

Track price changes per batch over time. Each submission event that changes the batch volume should snapshot the current pricing for audit and display purposes.

## Scope

- BatchPriceSnapshot model (batch_id, volume_at_snapshot, unit_price, total_batch_value, snapshot_at, triggered_by_entry_id)
- Snapshot created on every volume change
- Queryable price history for batch detail page pricing curve
- Retention policy for historical data

## Acceptance Criteria

- BatchPriceSnapshot model created with all fields
- Snapshot created on every BatchEntry creation or removal
- Snapshot includes volume at time of change and resulting unit price
- Price history queryable by batch_id, ordered by snapshot_at
- API endpoint to retrieve price history for a batch
- Data supports rendering pricing curve chart on batch detail page

## Agent Execution Prompt

You are implementing "Price History Tracking" for TinkerCG. Goal: create a price history audit trail for batches. Model: BatchPriceSnapshot in `server/loremaker/tinkercg_batches/models.py` with fields: `batch` (FK to Batch), `volume_at_snapshot` (PositiveIntegerField — total cards in batch at this point), `unit_price` (DecimalField), `total_batch_value` (DecimalField), `triggered_by_entry` (FK to BatchEntry, nullable — the entry that caused this snapshot), `snapshot_at` (DateTimeField, auto_now_add). Create a snapshot in the price recalculation flow (TC-4.2) after each volume change. Add API endpoint: GET `/api/tinkercg/batches/{id}/price-history/` returning ordered snapshots. This data powers the pricing curve chart on the batch detail page.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-4.2 (real-time price recalculation)

## Definition of Done

- BatchPriceSnapshot model exists
- Snapshots created on every volume change
- Price history API endpoint functional
- Data sufficient for pricing curve chart rendering
- Ticket moved to 02_complete.
