# Cost Breakdown API

## Context

Build an API that returns a detailed per-card cost breakdown showing how the final price is composed from base cost, material, finish, and shipping estimate.

## Scope

- Cost breakdown endpoint (GET /api/tinkercg/pricing/breakdown/)
- Per-card breakdown: base cost + material multiplier + finish multiplier + shipping estimate
- Accepts card parameters (type, material, size, quantity, batch context)
- Returns itemized cost components
- Supports "what-if" scenarios (calculate cost without submitting)

## Acceptance Criteria

- Cost breakdown endpoint at GET `/api/tinkercg/pricing/breakdown/`
- Accepts query params: card_type, material, size, quantity, batch_id (optional)
- Returns itemized breakdown: base_cost, material_cost, size_adjustment, volume_discount, shipping_estimate, total_per_unit, total
- With batch_id: uses current batch volume for tier calculation
- Without batch_id: uses quantity alone for tier calculation
- All component values are DecimalField precision

## Agent Execution Prompt

You are implementing the "Cost Breakdown API" for TinkerCG. Goal: create an endpoint that returns itemized cost breakdowns. Endpoint: GET `/api/tinkercg/pricing/breakdown/` with query params: `card_type` (required), `material` (required), `size` (required), `quantity` (required), `batch_id` (optional). Implementation: (1) Get base cost from abacus for card_type; (2) Apply material multiplier; (3) Apply size factor; (4) Calculate volume discount based on quantity (or batch volume if batch_id provided); (5) Estimate shipping (can be a flat rate or weight-based calculation); (6) Return JSON: `{base_cost, material_cost, size_adjustment, volume_discount, shipping_estimate, subtotal_per_unit, total_per_unit, total_for_quantity}`. This is a read-only endpoint — no authentication required for public pricing transparency, but rate-limited. Follow existing loremaker API patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-4.1 (TinkerCG pricing model)
- abacus Sprint 5 (advanced pricing queries)

## Definition of Done

- Cost breakdown endpoint functional
- All cost components returned with correct calculations
- Works with and without batch context
- Rate limiting applied
- API tests passing
- Ticket moved to 02_complete.
