# TinkerCG Pricing Model Definition

## Context

Define the pricing model for TinkerCG within the abacus cost engine. This establishes how card printing costs are calculated based on volume, materials, and card specifications.

## Scope

- Base cost definition per card type
- Volume tier definitions (price breakpoints at quantity thresholds)
- Material multipliers (standard cardstock, premium, foil, etc.)
- Card size factors (standard, oversized, mini)
- Integration with abacus pricing engine API

## Acceptance Criteria

- TinkerCG pricing model registered with abacus
- Base cost defined per card type category
- Volume tiers: at least 3 tiers with decreasing unit cost
- Material multipliers defined for each material type
- Card size factors defined
- Pricing model retrievable via abacus API
- Unit price calculable given (card_type, quantity, material, size)

## Agent Execution Prompt

You are implementing the "TinkerCG Pricing Model Definition" for abacus integration. Goal: define the pricing model that abacus uses to calculate card printing costs. Model components: (1) Base cost per card type category (e.g., standard card: $2.50, premium card: $4.00); (2) Volume tiers — price multipliers at quantity breakpoints (e.g., 1-50: 1.0x, 51-200: 0.85x, 201-500: 0.70x, 500+: 0.60x); (3) Material multipliers (standard cardstock: 1.0x, premium matte: 1.3x, glossy: 1.2x, foil/holographic: 2.0x); (4) Card size factors (standard 2.5"x3.5": 1.0x, oversized 3.5"x5": 1.5x, mini 1.75"x2.5": 0.8x). Register this model with abacus using its pricing model registration API. Check abacus's existing pricing model patterns for the correct integration approach. Prices are examples — the model structure matters more than exact values.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- abacus Sprint 4 (pricing engine API)

## Definition of Done

- Pricing model registered with abacus
- All components defined (base cost, volume tiers, material multipliers, size factors)
- Unit price calculation returns correct values for test inputs
- Ticket moved to 02_complete.
