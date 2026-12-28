# Card Model

## Context

Define the core Card model that represents a creator's custom card design. This is the central entity in TinkerCG — all other features (collections, batches, printing) reference cards.

## Scope

- Card model fields: creator_id (FK to adam user), title, game_system, template_id (FK to CardTemplate), card_data (JSONB), preview_image_key, status (enum: draft/ready/in_batch/printed/archived), created_at, updated_at
- Status enum definition and allowed transitions
- Database indexes for common queries (creator_id, game_system, template_id, status)
- Django admin registration

## Acceptance Criteria

- Card model created in `tinkercg_cards` with all specified fields
- Status enum with values: draft, ready, in_batch, printed, archived
- JSONB field for flexible card_data storage
- Foreign key to adam user model for creator_id
- Foreign key to CardTemplate for template_id (nullable for freeform cards)
- Appropriate indexes on creator_id, game_system, status
- Migration generated and applied
- Model registered in Django admin

## Agent Execution Prompt

You are implementing the "Card Model" for TinkerCG. Goal: create the Card model in `server/loremaker/tinkercg_cards/models.py`. Fields: `creator_id` (FK to adam user model), `title` (CharField, max 200), `game_system` (CharField, max 100), `template_id` (FK to CardTemplate, nullable), `card_data` (JSONField, default=dict), `preview_image_key` (CharField, max 500, nullable), `status` (CharField with choices from CardStatus enum: draft/ready/in_batch/printed/archived, default=draft), `created_at` (auto_now_add), `updated_at` (auto_now). Add db_indexes on creator_id, game_system, status. Register in admin. Generate migration. Follow existing loremaker model patterns (check stratos/xeditor models for reference).

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- adam Sprint 1 (user model for creator_id FK)

## Definition of Done

- Card model exists with all specified fields
- Migration created and applies cleanly
- Admin registration complete
- Model passes `python manage.py check`
- Ticket moved to 02_complete.
