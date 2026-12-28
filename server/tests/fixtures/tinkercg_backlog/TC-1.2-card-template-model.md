# Card Template Model

## Context

Define the CardTemplate model that provides reusable card layouts and field schemas. Templates are the starting point for card creation — they define what fields a card type has and how it's visually laid out.

## Scope

- CardTemplate model fields: name, description, layout_definition (JSONB), field_schema (JSONB), preview_image_key
- layout_definition: defines visual arrangement of card blocks (positions, sizes, styling)
- field_schema: defines editable fields (name, type, constraints, defaults)
- Timestamps (created_at, updated_at)
- Admin registration with JSONB preview

## Acceptance Criteria

- CardTemplate model created in `tinkercg_cards` with all specified fields
- JSONB fields for layout_definition and field_schema with sensible defaults
- Name field is unique
- Migration generated and applied
- Admin registration with list display and JSONB field preview

## Agent Execution Prompt

You are implementing the "Card Template Model" for TinkerCG. Goal: create the CardTemplate model in `server/loremaker/tinkercg_cards/models.py`. Fields: `name` (CharField, max 200, unique), `description` (TextField, blank=True), `layout_definition` (JSONField, default=dict — stores visual layout: block positions, sizes, styling rules), `field_schema` (JSONField, default=dict — stores field definitions: name, type, constraints, defaults), `preview_image_key` (CharField, max 500, nullable), `created_at` (auto_now_add), `updated_at` (auto_now). Register in admin with list_display showing name and timestamps. Follow existing loremaker model patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

None

## Definition of Done

- CardTemplate model exists with all specified fields
- Migration created and applies cleanly
- Admin registration complete
- Model passes `python manage.py check`
- Ticket moved to 02_complete.
