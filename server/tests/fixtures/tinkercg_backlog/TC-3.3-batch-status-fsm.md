# BatchStatus FSM

## Context

Implement the finite state machine governing batch lifecycle transitions. The FSM enforces valid state changes and prevents illegal transitions.

## Scope

- State machine: open → filling → threshold_reached → locked → sent_to_print → printing → shipped → delivered
- Cancelled state: reachable from open, filling, threshold_reached (not after locked)
- Transition validation (reject invalid state changes)
- Transition hooks (trigger side effects on specific transitions)
- Transition logging for audit trail

## Acceptance Criteria

- BatchStatus FSM implemented with all valid transitions
- Invalid transitions raise explicit errors
- Cancelled only reachable from pre-lock states
- Each transition logged with timestamp and triggering user/system
- Transition hooks extensible for downstream integrations (e.g., terminus triggers)
- FSM tested with all valid and invalid transition paths

## Agent Execution Prompt

You are implementing the "BatchStatus FSM" for TinkerCG. Goal: implement a finite state machine for batch lifecycle management. States: open, filling, threshold_reached, locked, sent_to_print, printing, shipped, delivered, cancelled. Valid transitions: open→filling, filling→threshold_reached, threshold_reached→locked, locked→sent_to_print, sent_to_print→printing, printing→shipped, shipped→delivered. Cancellation: open→cancelled, filling→cancelled, threshold_reached→cancelled (NOT from locked or later). Implementation: add a `transition_to(new_status, triggered_by)` method on the Batch model that validates the transition, updates status, and logs the change. Create a BatchStatusTransition model for audit logging (batch_id, from_status, to_status, triggered_by, transitioned_at). Add hook points for transition events (signals or callback registry). Follow existing loremaker FSM patterns if any exist.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-3.1 (Batch model)

## Definition of Done

- FSM implemented with all valid transitions
- Invalid transitions raise errors
- Cancellation rules enforced
- Transition logging functional
- All transition paths tested (valid and invalid)
- Ticket moved to 02_complete.
