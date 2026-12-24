# Card Builder Page UI

## Context

Build the main card builder page — the primary creation experience in TinkerCG. This page combines the xeditor canvas, template selector, and live preview into a cohesive card design workflow.

## Scope

- xeditor canvas integration for block-based card editing
- Template selector panel (choose or switch templates)
- Live preview panel (real-time card visualization)
- Save/auto-save functionality
- Card metadata editing (title, game system)
- Export actions (PNG, PDF)
- Responsive layout (desktop primary, tablet secondary)

## Acceptance Criteria

- Card builder page accessible at `/builder/:cardId` route
- xeditor canvas renders card blocks and supports editing
- Template selector allows choosing initial template or switching
- Live preview panel updates in real-time as user edits
- Auto-save triggers on card_data changes (debounced)
- Manual save button available
- Export to PNG and PDF accessible from toolbar
- Page loads existing card data when editing
- Create new card flow from template selection

## Agent Execution Prompt

You are implementing the "Card Builder Page UI" for TinkerCG. Goal: build the main card creation/editing page. Layout: three-panel design — (1) left: template selector/card metadata panel; (2) center: xeditor canvas with card blocks; (3) right: live preview panel showing rendered card. Features: template selection creates new card or switches layout, xeditor canvas renders and edits all seven block types, live preview updates in real-time, auto-save (debounced 2s) on changes, manual save button, export actions (PNG/PDF) in toolbar, card metadata editing (title, game system). Route: `/builder/:cardId` for editing, `/builder/new` for creation. Use venus Liquid Glass components for UI chrome. Connect to Card CRUD API for persistence. Follow existing loremaker page component patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- venus Sprint 1 (Liquid Glass component library)
- xeditor Sprint 2 (canvas and block editing)
- TC-1.5 (Card CRUD API)

## Definition of Done

- Card builder page renders with three-panel layout
- xeditor canvas functional with all block types
- Template selection working
- Live preview updating in real-time
- Auto-save and manual save functional
- Export actions working
- Responsive layout for desktop and tablet
- Ticket moved to 02_complete.
