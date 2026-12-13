# Batch Detail Page UI

## Context

Build the batch detail page showing comprehensive information about a specific batch including entries, volume visualization, dynamic pricing curve, and status timeline.

## Scope

- Batch metadata and status display
- Entries list (all cards submitted to this batch)
- Volume visualization (fill level graphic)
- Dynamic pricing curve chart (price per unit vs batch volume)
- Status timeline (visual history of state transitions)
- Creator's own entries highlighted

## Acceptance Criteria

- Batch detail page accessible at `/batches/:batchId` route
- Displays batch metadata (name, category, dates, current status)
- Entries list shows all submitted cards with quantity and price
- Creator's own entries visually distinguished
- Volume visualization shows current fill vs threshold vs cap
- Pricing curve chart shows how price changes with volume
- Status timeline shows completed and upcoming state transitions
- Actions: join batch (if open/filling), withdraw entry (if pre-lock)

## Agent Execution Prompt

You are implementing the "Batch Detail Page UI" for TinkerCG. Goal: build the batch detail page at `/batches/:batchId`. Sections: (1) Header — batch name, category, status badge, dates; (2) Volume visualization — graphical fill meter with threshold and cap markers; (3) Pricing curve — line chart showing unit price vs volume (price decreases as volume increases), current position marked; (4) Entries list — table of submitted cards with card thumbnail, creator name, quantity, unit price, total price; creator's own entries highlighted; (5) Status timeline — horizontal timeline showing completed transitions (with dates) and upcoming states (grayed out). Actions: "Join Batch" if batch is open/filling, "Withdraw" on own entries if batch is pre-lock. Use a charting library for the pricing curve (check existing project dependencies). Use venus Liquid Glass components.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- venus Sprint 3 (advanced components)
- TC-3.4 (Batch submission API)
- abacus Sprint 5 (pricing curve data)

## Definition of Done

- Batch detail page renders all sections
- Volume visualization accurate
- Pricing curve chart functional
- Entries list displays correctly with creator highlighting
- Status timeline shows transition history
- Actions functional (join, withdraw)
- Ticket moved to 02_complete.
