# Card Library Page UI

## Context

Build the card library page where creators browse, search, and manage all their cards. This is the primary card management interface outside of the builder.

## Scope

- Grid and list view toggle for card display
- Search by card title
- Filter by game system, template type, card status
- Card thumbnail previews in grid view
- Card metadata display in list view
- Actions: edit (→ builder), duplicate, delete
- Pagination or infinite scroll

## Acceptance Criteria

- Card library page accessible at `/library` route
- Grid view shows card thumbnails with title overlay
- List view shows card metadata (title, game system, template, status, dates)
- View toggle persists in user preferences
- Search filters cards by title (debounced)
- Filter dropdowns for game system, template, status
- Edit action navigates to card builder
- Duplicate action creates card copy
- Delete action with confirmation dialog
- Pagination or infinite scroll for large libraries

## Agent Execution Prompt

You are implementing the "Card Library Page UI" for TinkerCG. Goal: build the card library page at `/library`. Layout: toolbar with search, filters, and view toggle; main area with grid or list view. Grid view: card thumbnail previews in responsive grid (4 cols desktop, 2 tablet, 1 mobile) with title overlay and status badge. List view: table with columns for title, game system, template, status, created date, with sortable headers. Toolbar: search input (debounced 300ms), filter dropdowns (game system, template, status), grid/list toggle. Card actions: edit (→ `/builder/:id`), duplicate (clone via API), delete (confirmation dialog). Use venus Liquid Glass components. Connect to Card CRUD API with pagination. Follow existing loremaker page patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- venus Sprint 2 (component library)
- TC-1.5 (Card CRUD API)

## Definition of Done

- Card library page renders with grid and list views
- Search and filters functional
- Card actions (edit, duplicate, delete) working
- Pagination functional
- Responsive layout
- Ticket moved to 02_complete.
