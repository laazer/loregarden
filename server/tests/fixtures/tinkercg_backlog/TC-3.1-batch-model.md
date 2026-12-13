# Batch Model

## Context

Define the Batch model representing a group print run. Batches aggregate cards from multiple creators to reach volume thresholds that unlock lower per-unit printing costs.

## Scope

- Batch model fields: name, card_type_category, min_quantity_threshold, max_quantity_cap, status (enum), price_per_unit_snapshot, open_date, close_date, estimated_print_date
- Status enum: open, filling, threshold_reached, locked, sent_to_print, printing, shipped, delivered, cancelled
- Database indexes for status and date queries
- Admin registration with status filtering

## Acceptance Criteria

- Batch model created in `tinkercg_batches` with all specified fields
- Status enum with all nine states defined
- Date fields for lifecycle tracking (open_date, close_date, estimated_print_date)
- price_per_unit_snapshot as DecimalField for price at batch creation
- min_quantity_threshold and max_quantity_cap as positive integers
- Indexes on status, open_date, close_date
- Migration generated and applied
- Admin with list display, list filter by status

## Agent Execution Prompt

You are implementing the "Batch Model" for TinkerCG. Goal: create the Batch model in `server/loremaker/tinkercg_batches/models.py`. Fields: `name` (CharField, max 200), `card_type_category` (CharField, max 100 — groups batches by card type), `min_quantity_threshold` (PositiveIntegerField — minimum cards to trigger printing), `max_quantity_cap` (PositiveIntegerField — maximum cards per batch), `status` (CharField with choices from BatchStatus enum: open/filling/threshold_reached/locked/sent_to_print/printing/shipped/delivered/cancelled, default=open), `price_per_unit_snapshot` (DecimalField, max_digits=10, decimal_places=2, nullable), `open_date` (DateTimeField), `close_date` (DateTimeField, nullable), `estimated_print_date` (DateTimeField, nullable), `created_at` (auto_now_add), `updated_at` (auto_now). Add indexes on status, open_date. Register in admin. Follow existing loremaker model patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

None

## Definition of Done

- Batch model exists with all specified fields
- Status enum with all states defined
- Migration created and applies cleanly
- Admin registration complete
- Ticket moved to 02_complete.
