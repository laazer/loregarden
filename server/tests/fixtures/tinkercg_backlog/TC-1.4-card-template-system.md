# Card Template System

## Context

Build the template system that provides starter templates for common card types. Templates combine card block types into pre-configured layouts that creators can use as starting points.

## Scope

- Six starter templates: creature, spell, item, location, character, event
- Each template defines: block arrangement, default field values, layout constraints
- Template selection UI component
- Template preview thumbnails
- Template cloning to create new cards

## Acceptance Criteria

- Six starter templates created and stored as CardTemplate records
- Each template uses appropriate card block types from TC-1.3
- Templates have preview images
- Template selection component renders all available templates
- Selecting a template creates a new Card pre-populated with template defaults
- Templates are extensible (creators can modify after selection)

## Agent Execution Prompt

You are implementing the "Card Template System" for TinkerCG. Goal: create six starter CardTemplate records and a template selection system. Templates: (1) Creature — name, type, art, stats grid (power/toughness/health), rules text, flavor text, cost indicators; (2) Spell — name, type, art, rules text, flavor text, cost indicators; (3) Item — name, type, art, stats grid (durability/charges), rules text, cost indicators; (4) Location — name, type, art (landscape), rules text, flavor text; (5) Character — name, type, art (portrait), stats grid, rules text, flavor text; (6) Event — name, type, art, rules text, flavor text. Create seed data or fixtures for these templates. Build a template selection component that shows previews and creates a new Card from the selected template's defaults. Follow existing xeditor template patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-1.2 (CardTemplate model)
- xeditor Sprint 2 (template rendering)

## Definition of Done

- Six starter templates created with appropriate block arrangements
- Template selection component functional
- New cards created from templates with correct defaults
- Templates extensible after selection
- Ticket moved to 02_complete.
