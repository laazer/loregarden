# Pricing Page

## Context

Build the public pricing page showing dynamic batch pricing with an interactive volume discount calculator using muse page builder. This page converts visitors by demonstrating the cost savings of batch printing.

## Scope

- Dynamic pricing preview (current batch prices)
- Volume discount calculator (interactive: adjust quantity, see price change)
- Material and size pricing comparison table
- Pricing transparency section (what's included in the price)
- Built using muse page builder components with dynamic data from abacus

## Acceptance Criteria

- Pricing page accessible at public URL
- Shows current active batch prices (live data from API)
- Interactive calculator: slider/input for quantity, dropdown for material/size, real-time price display
- Pricing comparison table: materials × sizes with per-unit prices
- "What's Included" section explaining price components
- No account required to view pricing (public endpoint)
- Built using muse page builder components
- Price data fetched from abacus cost breakdown API

## Agent Execution Prompt

You are implementing the "Pricing Page" for TinkerCG using the muse sub-project (page builder). Goal: create an interactive pricing page with live data. Use muse's page builder components with dynamic data integration. Sections: (1) Hero — "Transparent Pricing" with subline about volume discounts; (2) Live Batch Prices — cards showing current open batches with current per-unit price (data from batch API, public endpoint); (3) Interactive Calculator — muse-embedded React widget: quantity slider (1-500), material dropdown, size dropdown, real-time price display showing per-unit and total, savings vs solo printing; calculator uses abacus cost breakdown API (TC-4.5); (4) Pricing Table — matrix of materials × sizes with per-unit prices at different volume tiers (50, 200, 500); (5) What's Included — icons + text: design tools, print quality, packaging, tracking, no hidden fees. Muse integration: static content via muse CMS, dynamic widgets embedded as muse components.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- muse Sprint 10 (page builder platform)
- abacus Sprint 5 (cost breakdown API for calculator)

## Definition of Done

- Pricing page renders with all sections
- Interactive calculator functional with live pricing
- Pricing table accurate
- Built using muse page builder components
- Public access (no auth required for viewing)
- Ticket moved to 02_complete.
