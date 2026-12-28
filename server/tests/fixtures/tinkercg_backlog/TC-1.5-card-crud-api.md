# Card CRUD API

## Context

Build the REST API for card management. This is the primary interface for creating, reading, updating, and deleting cards.

## Scope

- Create card from template (POST /api/tinkercg/cards/ with template_id)
- Update card_data (PATCH /api/tinkercg/cards/{id}/)
- Get single card (GET /api/tinkercg/cards/{id}/)
- List cards with filters (GET /api/tinkercg/cards/?game_system=&template=&status=)
- Delete card (DELETE /api/tinkercg/cards/{id}/)
- Creator-scoped access (users only see/modify their own cards)
- Pagination and ordering

## Acceptance Criteria

- CRUD endpoints functional at `/api/tinkercg/cards/`
- Create accepts template_id and initializes card_data from template defaults
- List supports filtering by game_system, template_id, status
- List supports pagination and ordering by created_at, updated_at, title
- All endpoints enforce creator ownership (users can only access their own cards)
- Proper HTTP status codes (201, 200, 204, 404, 403)
- Input validation with meaningful error messages

## Agent Execution Prompt

You are implementing the "Card CRUD API" for TinkerCG. Goal: create a DRF ViewSet for Card at `/api/tinkercg/cards/`. Endpoints: (1) POST — create card, accept template_id to initialize from template defaults; (2) GET list — paginated list with filters for game_system, template_id, status, ordering by created_at/updated_at/title; (3) GET detail — single card by ID; (4) PATCH — update card_data and other mutable fields; (5) DELETE — soft or hard delete. All endpoints must be creator-scoped: filter queryset by request.user, return 404 for other users' cards. Use DRF serializers with proper validation. Follow existing loremaker API patterns (check stratos/xeditor ViewSets for reference). Register URLs under the tinkercg_cards namespace.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-1.1 (Card model)
- adam Sprint 1 (authentication middleware)

## Definition of Done

- All CRUD endpoints functional and tested
- Creator-scoped access enforced
- Filtering, pagination, ordering working
- API tests with positive and negative cases
- Ticket moved to 02_complete.
