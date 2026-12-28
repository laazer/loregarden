# Collections CRUD API

## Context

Build the REST API for collection management, including adding/removing/reordering cards within collections.

## Scope

- Collection CRUD (create, update, delete, list)
- Add card to collection (with position)
- Remove card from collection
- Reorder cards within collection (bulk position update)
- Creator-scoped access
- Public collection listing for discovery

## Acceptance Criteria

- Collection CRUD at `/api/tinkercg/collections/`
- Nested card management at `/api/tinkercg/collections/{id}/cards/`
- Add card: POST with card_id and optional position
- Remove card: DELETE with card_id
- Reorder: PATCH with ordered list of card_ids
- Creator-scoped: users only manage their own collections
- Public collections visible to all authenticated users via separate endpoint or filter
- Pagination on list endpoints

## Agent Execution Prompt

You are implementing the "Collections CRUD API" for TinkerCG. Goal: create DRF ViewSets for Collection and CollectionCard management. Endpoints: (1) `/api/tinkercg/collections/` — CRUD for collections, creator-scoped; (2) `/api/tinkercg/collections/{id}/cards/` — nested endpoints for card management within a collection. Card operations: POST to add card (body: card_id, position), DELETE to remove card, PATCH to reorder (body: ordered list of card_ids that updates positions). Add a filter parameter `is_public=true` on the list endpoint to allow browsing public collections. All write operations restricted to collection owner. Follow existing loremaker nested ViewSet patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-2.1 (Collection model)
- TC-2.2 (CollectionCard model)

## Definition of Done

- All CRUD endpoints functional
- Card add/remove/reorder working
- Creator-scoped access enforced
- Public collection browsing works
- API tests with positive and negative cases
- Ticket moved to 02_complete.
