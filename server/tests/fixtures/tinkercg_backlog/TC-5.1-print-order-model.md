# PrintOrder Model

## Context

Define the PrintOrder model representing a manufacturing order submitted to a print provider. Each locked batch generates one or more print orders.

## Scope

- PrintOrder model fields: batch_id (FK to Batch), manufacturer_id, external_order_id, status (enum), submitted_at, estimated_completion, tracking_number, shipped_at, delivered_at
- Status enum: submitted, accepted, in_production, quality_check, shipping, delivered, rejected, failed
- Relationship: one batch can have one or more print orders (e.g., split across manufacturers)
- Admin registration

## Acceptance Criteria

- PrintOrder model created in `tinkercg_orders` with all specified fields
- FK to Batch model
- manufacturer_id as CharField (references external manufacturer identifier)
- external_order_id as CharField (manufacturer's order reference)
- Status enum with all eight states
- Date fields for lifecycle tracking
- tracking_number as CharField (nullable)
- Migration generated and applied
- Admin registration with status filtering

## Agent Execution Prompt

You are implementing the "PrintOrder Model" for TinkerCG. Goal: create the PrintOrder model in `server/loremaker/tinkercg_orders/models.py`. Fields: `batch` (FK to Batch, on_delete=PROTECT, related_name='print_orders'), `manufacturer_id` (CharField, max 100 — external manufacturer identifier), `external_order_id` (CharField, max 200, nullable — manufacturer's order reference), `status` (CharField with choices from PrintOrderStatus enum: submitted/accepted/in_production/quality_check/shipping/delivered/rejected/failed, default=submitted), `submitted_at` (DateTimeField, auto_now_add), `estimated_completion` (DateTimeField, nullable), `tracking_number` (CharField, max 200, nullable), `shipped_at` (DateTimeField, nullable), `delivered_at` (DateTimeField, nullable), `created_at` (auto_now_add), `updated_at` (auto_now). Indexes on batch, status. Register in admin. Follow existing loremaker model patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-3.1 (Batch model)

## Definition of Done

- PrintOrder model exists with all specified fields
- Status enum with all states defined
- Migration created and applies cleanly
- Admin registration complete
- Ticket moved to 02_complete.
