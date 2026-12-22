# CollectionCard Model

## Context

Define the through model linking cards to collections with ordering support. This enables drag-and-drop reordering of cards within a collection.

## Scope

- CollectionCard model fields: collection_id (FK to Collection), card_id (FK to Card), position/sort_order (integer)
- Unique constraint on (collection_id, card_id) to prevent duplicates
- Ordering by position within a collection
- Bulk reorder support

## Acceptance Criteria

- CollectionCard model created with collection_id, card_id, position fields
- Unique together constraint on (collection_id, card_id)
- Default ordering by position
- Position field allows gaps for efficient reordering
- Migration generated and applied

## Agent Execution Prompt

You are implementing the "CollectionCard Model" for TinkerCG. Goal: create the CollectionCard through model in `server/loremaker/tinkercg_cards/models.py`. Fields: `collection` (FK to Collection, on_delete=CASCADE, related_name='collection_cards'), `card` (FK to Card, on_delete=CASCADE, related_name='card_collections'), `position` (PositiveIntegerField, default=0). Add unique_together constraint on (collection, card). Set default ordering to ['position']. This is the explicit through model for the Collection-Card M2M relationship. Follow existing loremaker model patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-2.1 (Collection model)
- TC-1.1 (Card model)

## Definition of Done

- CollectionCard model exists with all specified fields
- Unique constraint enforced
- Ordering by position works correctly
- Migration created and applies cleanly
- Ticket moved to 02_complete.
