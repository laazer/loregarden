# Batch Dashboard Page UI

## Context

Build the batch dashboard showing all open batches with their fill progress. This is the primary interface for creators to discover and join batch print runs.

## Scope

- List of open/filling batches
- Fill progress bars (current quantity vs threshold vs cap)
- Countdown timers to batch close dates
- "Join Batch" flow (select card → set quantity → confirm → submit)
- Batch status badges
- Filter by card type category

## Acceptance Criteria

- Batch dashboard accessible at `/batches` route
- Displays all open and filling batches
- Each batch card shows: name, card type category, fill progress bar, close date countdown
- Progress bar shows current quantity, threshold line, and max cap
- "Join Batch" button opens submission flow
- Submission flow: card picker → quantity input → price preview → confirm
- Filter by card_type_category
- Batches sorted by close date (soonest first)

## Agent Execution Prompt

You are implementing the "Batch Dashboard Page UI" for TinkerCG. Goal: build the batch dashboard at `/batches`. Layout: filter bar + batch card grid. Each batch card: name, card_type_category badge, progress bar (current/threshold/cap with visual threshold marker), close date countdown timer, status badge, "Join Batch" CTA button. Progress bar: filled portion shows current quantity, threshold marker at min_quantity_threshold, bar max at max_quantity_cap, color shifts as threshold approaches. Countdown: shows days/hours remaining until close_date. "Join Batch" flow: multi-step dialog — (1) select card from user's ready cards, (2) set quantity, (3) price preview (calls pricing API), (4) confirm submission. Filter bar: dropdown for card_type_category. Sort by close_date ascending. Use venus Liquid Glass components. Connect to Batch API endpoints.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- venus Sprint 3 (advanced components)
- TC-3.4 (Batch submission API)

## Definition of Done

- Batch dashboard renders with batch cards
- Progress bars display correctly
- Countdown timers functional
- "Join Batch" submission flow working end-to-end
- Filtering functional
- Ticket moved to 02_complete.
