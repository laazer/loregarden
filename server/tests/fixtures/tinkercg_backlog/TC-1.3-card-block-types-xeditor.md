# Card Block Types for xeditor

## Context

Define the custom xeditor block types needed for card creation. These blocks are the building elements creators use to compose cards in the visual editor.

## Scope

- Name block (card title display with typography options)
- Type/class block (card classification: creature, spell, item, etc.)
- Stats grid block (structured numeric fields for power/toughness/health/etc.)
- Rules text block (formatted game rules with keyword highlighting)
- Flavor text block (italic narrative text)
- Art placeholder block (image upload/placement area with aspect ratio constraints)
- Mana/cost indicators block (resource cost display with icon support)
- Block registration with xeditor's block system

## Acceptance Criteria

- Seven block types implemented and registered with xeditor
- Each block has: schema definition, default values, render component, edit component
- Blocks composable within card templates
- Block data serializable to/from card_data JSONB
- Visual rendering matches card game conventions

## Agent Execution Prompt

You are implementing "Card Block Types for xeditor" in TinkerCG. Goal: create seven custom xeditor block types for card composition. Blocks: (1) CardNameBlock — card title with typography; (2) CardTypeBlock — classification selector (creature/spell/item/location/character/event); (3) StatsGridBlock — structured numeric fields grid; (4) RulesTextBlock — formatted game rules text with keyword highlighting; (5) FlavorTextBlock — italic narrative text; (6) ArtPlaceholderBlock — image upload area with aspect ratio constraints; (7) CostIndicatorBlock — resource cost display with icon support. Register each with xeditor's block system. Each block needs: schema, defaults, render component, edit component. Check xeditor's existing block patterns for implementation reference. Ensure block data round-trips cleanly to card_data JSONB.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- xeditor Sprint 1 (block system API)

## Definition of Done

- Seven block types implemented and registered
- Each block has schema, defaults, render, and edit components
- Block data serializes to/from JSONB correctly
- Unit tests for each block type
- Ticket moved to 02_complete.
