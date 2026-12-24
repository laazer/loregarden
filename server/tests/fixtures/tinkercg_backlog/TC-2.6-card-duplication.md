# Card Duplication

## Context

Implement card cloning — allowing creators to duplicate an existing card as a new draft. This enables iterative design workflows where creators build variations from existing cards.

## Scope

- Clone card API endpoint (POST /api/tinkercg/cards/{id}/duplicate/)
- Copies all card_data, template_id, game_system
- Sets new title to "{original_title} (Copy)"
- Sets status to draft
- Sets creator_id to requesting user (enables future sharing scenarios)
- Does not copy preview_image_key (regenerated on first preview)

## Acceptance Criteria

- Duplicate endpoint at POST `/api/tinkercg/cards/{id}/duplicate/`
- Creates new Card with copied card_data, template_id, game_system
- New card title is "{original_title} (Copy)"
- New card status is always draft
- New card creator_id is the requesting user
- Returns the new card object
- Only card owner can duplicate their own cards

## Agent Execution Prompt

You are implementing "Card Duplication" for TinkerCG. Goal: add a duplicate action to the Card ViewSet. Endpoint: POST `/api/tinkercg/cards/{id}/duplicate/`. Implementation: retrieve the source card (must belong to requesting user), create a new Card copying `card_data`, `template_id`, `game_system`. Set `title` to `f"{source.title} (Copy)"`, `status` to `draft`, `creator_id` to `request.user`, `preview_image_key` to None. Return the serialized new card with 201 status. Use DRF `@action` decorator on the existing Card ViewSet. Add appropriate tests: successful duplicate, duplicate of non-existent card, duplicate of another user's card (403).

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-1.5 (Card CRUD API)

## Definition of Done

- Duplicate endpoint functional
- Card data copied correctly
- Title, status, creator set correctly
- Access control enforced
- API tests passing
- Ticket moved to 02_complete.
