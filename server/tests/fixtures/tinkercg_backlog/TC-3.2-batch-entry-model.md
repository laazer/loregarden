# BatchEntry Model

## Context

Define the BatchEntry model representing a creator's submission of cards to a batch. Each entry links a card to a batch with quantity and pricing information.

## Scope

- BatchEntry model fields: batch_id (FK to Batch), card_id (FK to Card), creator_id (FK to adam user), quantity, unit_price_at_submission, total_price, submitted_at
- Unique constraint on (batch_id, card_id) to prevent duplicate submissions
- Price fields as DecimalField for financial accuracy
- Cascade rules for batch/card deletion

## Acceptance Criteria

- BatchEntry model created in `tinkercg_batches` with all specified fields
- FKs to Batch, Card, and adam user model
- Price fields as DecimalField (max_digits=10, decimal_places=2)
- Unique constraint on (batch_id, card_id)
- submitted_at as auto_now_add
- Migration generated and applied

## Agent Execution Prompt

You are implementing the "BatchEntry Model" for TinkerCG. Goal: create the BatchEntry model in `server/loremaker/tinkercg_batches/models.py`. Fields: `batch` (FK to Batch, on_delete=CASCADE, related_name='entries'), `card` (FK to Card, on_delete=PROTECT — don't delete cards with batch entries), `creator` (FK to adam user, on_delete=CASCADE), `quantity` (PositiveIntegerField), `unit_price_at_submission` (DecimalField, max_digits=10, decimal_places=2), `total_price` (DecimalField, max_digits=10, decimal_places=2), `submitted_at` (DateTimeField, auto_now_add). Add unique_together on (batch, card). Add indexes on batch, creator. Follow existing loremaker model patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-3.1 (Batch model)
- TC-1.1 (Card model)

## Definition of Done

- BatchEntry model exists with all specified fields
- Unique constraint enforced
- Migration created and applies cleanly
- Ticket moved to 02_complete.
