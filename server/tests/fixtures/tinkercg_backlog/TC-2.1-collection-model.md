# Collection Model

## Context

Define the Collection model for organizing cards into named groups. Collections let creators curate sets of cards by game system, theme, or purpose (e.g., "My Dragon Deck", "NPC Portraits").

## Scope

- Collection model fields: creator_id (FK to adam user), name, description, game_system, is_public (boolean)
- Public collections are visible to other users; private collections are creator-only
- Timestamps (created_at, updated_at)
- Database indexes for common queries
- Admin registration

## Acceptance Criteria

- Collection model created in `tinkercg_cards` with all specified fields
- creator_id FK to adam user model
- is_public boolean defaults to false
- Indexes on creator_id, game_system, is_public
- Migration generated and applied
- Admin registration with list display

## Agent Execution Prompt

You are implementing the "Collection Model" for TinkerCG. Goal: create the Collection model in `server/loremaker/tinkercg_cards/models.py`. Fields: `creator_id` (FK to adam user model, on_delete=CASCADE), `name` (CharField, max 200), `description` (TextField, blank=True), `game_system` (CharField, max 100, blank=True), `is_public` (BooleanField, default=False), `created_at` (auto_now_add), `updated_at` (auto_now). Add db_indexes on creator_id, game_system, is_public. Register in admin with list_display and list_filter. Follow existing loremaker model patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- adam Sprint 1 (user model for creator_id FK)

## Definition of Done

- Collection model exists with all specified fields
- Migration created and applies cleanly
- Admin registration complete
- Ticket moved to 02_complete.
