# Collection Detail Page UI

## Context

Build the collection detail page showing all cards in a collection with drag-and-drop reordering and collection metadata editing.

## Scope

- Collection metadata display and editing (name, description, game system, visibility)
- Card grid showing all cards in the collection in order
- Drag-and-drop card reordering
- Add/remove cards from collection
- Collection sharing (public/private toggle)

## Acceptance Criteria

- Collection detail page accessible at `/collections/:collectionId` route
- Collection metadata editable inline (name, description, game system)
- Public/private toggle with confirmation
- Card grid displays cards in position order
- Drag-and-drop reordering persists to API
- Add card action (card picker dialog)
- Remove card action with confirmation
- Card click navigates to builder

## Agent Execution Prompt

You are implementing the "Collection Detail Page UI" for TinkerCG. Goal: build the collection detail page at `/collections/:collectionId`. Layout: header with collection metadata (editable name, description, game system, public/private toggle); main area with ordered card grid. Card grid: cards displayed in position order, drag-and-drop reordering using a DnD library (check existing project dependencies first), reorder persists via Collections API PATCH. Actions: add card (opens card picker dialog showing creator's cards not in this collection), remove card (confirmation), click card to open in builder. Metadata editing: inline edit for name/description, dropdown for game system, toggle for public/private with confirmation dialog. Use venus Liquid Glass components. Follow existing loremaker page patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- venus Sprint 2 (component library)
- TC-2.3 (Collections CRUD API)

## Definition of Done

- Collection detail page renders with metadata and card grid
- Drag-and-drop reordering functional and persisted
- Add/remove card actions working
- Metadata editing functional
- Public/private toggle working
- Ticket moved to 02_complete.
