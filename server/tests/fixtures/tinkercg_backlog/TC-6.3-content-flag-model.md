# Content Flag Model

## Context

Define the model for flagging card content that may violate community guidelines or copyright. Flags can be raised by users or automated systems.

## Scope

- ContentFlag model fields: card_id (FK to Card), flagged_by (FK to adam user), reason (enum), description, status (enum: pending, reviewing, upheld, dismissed), reviewed_by (FK to adam user, nullable), reviewed_at, created_at
- Reason enum: copyright_violation, inappropriate_content, offensive_material, spam, other
- Multiple flags per card allowed
- Flag resolution workflow

## Acceptance Criteria

- ContentFlag model created in `tinkercg_moderation` with all fields
- Reason enum with at least five values
- Status enum: pending, reviewing, upheld, dismissed
- Multiple flags per card supported
- reviewed_by and reviewed_at populated on resolution
- Migration generated and applied
- Admin registration with filtering

## Agent Execution Prompt

You are implementing the "Content Flag Model" for TinkerCG. Goal: create the ContentFlag model in `server/loremaker/tinkercg_moderation/models.py`. Fields: `card` (FK to Card, on_delete=CASCADE, related_name='flags'), `flagged_by` (FK to adam user, on_delete=CASCADE, related_name='content_flags_raised'), `reason` (CharField with choices: copyright_violation, inappropriate_content, offensive_material, spam, other), `description` (TextField, blank=True — additional details from reporter), `status` (CharField with choices: pending/reviewing/upheld/dismissed, default=pending), `reviewed_by` (FK to adam user, nullable, related_name='content_flags_reviewed'), `reviewed_at` (DateTimeField, nullable), `created_at` (auto_now_add). Indexes on card, status. Allow multiple flags per card (no unique constraint on card). Register in admin with list_filter on status and reason.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-1.1 (Card model)
- adam Sprint 9 (moderation role support)

## Definition of Done

- ContentFlag model exists with all fields
- Migration created and applies cleanly
- Admin registration with filtering
- Ticket moved to 02_complete.
