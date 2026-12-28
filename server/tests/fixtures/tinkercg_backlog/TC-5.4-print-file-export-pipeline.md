# Print File Export Pipeline

## Context

Build the pipeline that generates print-ready files from card data. These files must meet manufacturing specifications for DPI, bleed margins, color space, and imposition layout.

## Scope

- Generate print-ready files from card_data (high-resolution rasterization)
- Proper DPI (300+ for standard, 600 for premium)
- Bleed margins (standard 3mm bleed area)
- Color space conversion (RGB → CMYK)
- Imposition layout (multiple cards per print sheet, optimized for cutting)
- Validation against lexia print spec contracts

## Acceptance Criteria

- Print files generated at 300+ DPI
- Bleed margins added (3mm standard, configurable)
- Color space converted to CMYK
- Imposition layout generated (cards arranged on print sheets)
- Output validated against lexia spec contracts
- Files stored in S3 via storage abstraction
- Pipeline handles batch of 500+ cards within reasonable time
- Error handling for malformed card data

## Agent Execution Prompt

You are implementing the "Print File Export Pipeline" for TinkerCG. Goal: build a pipeline that converts card_data into manufacturer-ready print files. Pipeline stages: (1) Rasterize — render each card at print resolution (300 DPI standard, 600 DPI premium) using the card preview renderer (TC-1.6) at higher quality settings; (2) Bleed — add bleed margins (3mm default, configurable per manufacturer); (3) Color — convert RGB to CMYK color space; (4) Impose — arrange multiple cards on print sheets (optimize for standard sheet sizes, minimize waste); (5) Validate — check output against lexia print spec contracts (dimensions, DPI, color space, file format); (6) Store — upload print files to S3 via storage abstraction (TC-7.8). The pipeline should be orchestrated as a Celery task chain for batch processing. Error handling: skip malformed cards, log errors, continue with remaining cards. Place in `server/loremaker/tinkercg_orders/pipeline/`.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-1.6 (card preview renderer)
- lexia Sprint 6 (print spec contracts)

## Definition of Done

- Print files generated at correct DPI
- Bleed margins applied
- CMYK color space conversion working
- Imposition layout generated
- Validation against lexia specs passing
- Files stored in S3
- Pipeline handles 500+ cards
- Error handling tested
- Ticket moved to 02_complete.
