# Pricing Preview Widget UI

## Context

Build a pricing preview widget that shows creators the current price, projected price at threshold, and savings percentage. This widget appears in the batch dashboard and submission flow to incentivize joining batches.

## Scope

- Current unit price display
- Projected price at batch threshold
- Savings percentage (current vs solo printing)
- Price animation on volume changes
- Compact widget format for embedding in batch cards and submission dialogs

## Acceptance Criteria

- Widget shows current unit price prominently
- Shows projected price at threshold (what price will be when batch fills)
- Shows savings percentage vs base price (solo printing cost)
- Price updates animate smoothly on real-time volume changes
- Widget usable in batch card (compact) and submission dialog (detailed) contexts
- Accessible (proper ARIA labels, contrast ratios)

## Agent Execution Prompt

You are implementing the "Pricing Preview Widget UI" for TinkerCG. Goal: build a reusable pricing widget component. Two variants: (1) Compact — for batch cards on dashboard, shows current price and savings badge; (2) Detailed — for submission dialog, shows current price, projected threshold price, savings percentage, and volume-to-next-tier indicator. Data: current_unit_price, threshold_unit_price (price when batch reaches threshold), base_unit_price (solo printing cost), savings_percentage ((base - current) / base * 100). Animation: smooth price transition on real-time updates using CSS transitions. Props: batchId (fetches pricing data), variant ('compact' | 'detailed'). Use venus Liquid Glass components. Green color coding for savings. Follow existing loremaker widget patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- venus Sprint 3 (advanced components)
- TC-4.2 (real-time price recalculation)

## Definition of Done

- Widget renders in both compact and detailed variants
- Current price, projected price, and savings displayed correctly
- Price animations smooth on updates
- Widget accessible
- Ticket moved to 02_complete.
