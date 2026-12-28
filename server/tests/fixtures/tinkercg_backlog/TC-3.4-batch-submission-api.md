# Batch Submission API

## Context

Build the API for submitting cards to batches. This is a critical transactional endpoint that validates ownership, moderation status, and calculates pricing at current batch volume.

## Scope

- Submit card to batch endpoint (POST /api/tinkercg/batches/{id}/submit/)
- Validate card ownership (card belongs to requesting user)
- Validate card moderation status (card must be approved/not flagged)
- Calculate price at current batch volume using abacus pricing engine
- Create BatchEntry with price snapshot
- Update batch fill count and status if threshold reached

## Acceptance Criteria

- Submit endpoint at POST `/api/tinkercg/batches/{id}/submit/`
- Accepts card_id and quantity in request body
- Validates card ownership (403 if not owner)
- Validates card status is "ready" (400 if draft/flagged/archived)
- Validates card not already in this batch (409 conflict)
- Validates batch is in submittable state (open or filling)
- Calculates unit price via abacus at current batch volume
- Creates BatchEntry with price snapshot
- Transitions batch from open → filling on first entry
- Transitions batch to threshold_reached when min_quantity met
- Returns created BatchEntry with pricing details

## Agent Execution Prompt

You are implementing the "Batch Submission API" for TinkerCG. Goal: create the batch submission endpoint. Endpoint: POST `/api/tinkercg/batches/{id}/submit/` with body `{card_id, quantity}`. Validation chain: (1) batch exists and is in submittable state (open/filling); (2) card exists and belongs to request.user; (3) card status is "ready"; (4) card not already in this batch; (5) batch not at max_quantity_cap. Price calculation: call abacus pricing engine with current batch volume + new quantity to get unit_price. Create BatchEntry with calculated prices. State transitions: if first entry, transition batch open→filling; if total quantity >= min_quantity_threshold, transition to threshold_reached. Wrap in database transaction for atomicity. Return 201 with serialized BatchEntry. Follow existing loremaker transactional API patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-3.2 (BatchEntry model)
- TC-1.5 (Card CRUD API — for card validation)
- abacus Sprint 4 (pricing engine)

## Definition of Done

- Submit endpoint functional with all validations
- Price calculation integrated with abacus
- Batch state transitions trigger correctly
- Transaction atomicity verified
- API tests covering all validation scenarios
- Ticket moved to 02_complete.
