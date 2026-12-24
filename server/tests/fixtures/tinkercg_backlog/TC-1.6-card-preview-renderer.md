# Card Preview Renderer

## Context

Build the card preview rendering system that shows a live preview as users edit and generates print-ready exports. This is critical for both the editing experience and the print fulfillment pipeline.

## Scope

- Live preview rendering: real-time card visualization as user edits block content
- Preview updates on every card_data change
- Print-ready export as PNG (high DPI for digital sharing)
- Print-ready export as PDF (CMYK color space, bleed margins, crop marks)
- Preview thumbnail generation for card library views

## Acceptance Criteria

- Live preview renders card using current block data in real-time
- Preview updates within 200ms of card_data change
- PNG export at 300 DPI minimum
- PDF export with proper print specifications (bleed, crop marks, color space)
- Thumbnail generation for library grid views
- Preview handles all seven block types correctly

## Agent Execution Prompt

You are implementing the "Card Preview Renderer" for TinkerCG. Goal: build a rendering system that produces live previews and print-ready exports of cards. Components: (1) LivePreviewRenderer — React component that renders card blocks in real-time as the user edits, updating within 200ms of changes; (2) PNGExporter — generates high-DPI (300+) PNG from card data for digital sharing; (3) PDFExporter — generates print-ready PDF with bleed margins, crop marks, and CMYK color space conversion; (4) ThumbnailGenerator — creates smaller preview images for library grid views. The renderer must handle all seven card block types (name, type, stats grid, rules text, flavor text, art, cost indicators). Check xeditor's existing rendering pipeline for integration patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-1.3 (card block types)
- xeditor Sprint 2 (rendering pipeline)

## Definition of Done

- Live preview renders all block types correctly
- PNG export at 300+ DPI
- PDF export with print specifications
- Thumbnail generation working
- Performance: preview updates < 200ms
- Ticket moved to 02_complete.
