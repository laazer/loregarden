# PrintOrderStatus FSM

## Context

Implement the finite state machine governing print order lifecycle transitions. This FSM tracks the manufacturing process from submission through delivery.

## Scope

- State machine: submitted → accepted → in_production → quality_check → shipping → delivered
- Error states: rejected (from submitted/accepted), failed (from in_production/quality_check)
- Transition validation
- Transition hooks for notifications and status sync
- Transition logging for audit trail

## Acceptance Criteria

- PrintOrderStatus FSM with all valid transitions
- Invalid transitions raise explicit errors
- Rejected reachable from submitted, accepted
- Failed reachable from in_production, quality_check
- Each transition logged with timestamp
- Transition hooks for notification triggers
- FSM tested with all valid and invalid paths

## Agent Execution Prompt

You are implementing the "PrintOrderStatus FSM" for TinkerCG. Goal: implement a state machine for print order lifecycle. States: submitted, accepted, in_production, quality_check, shipping, delivered, rejected, failed. Valid transitions: submitted→accepted, accepted→in_production, in_production→quality_check, quality_check→shipping, shipping→delivered. Error transitions: submitted→rejected, accepted→rejected, in_production→failed, quality_check→failed. Implementation: add `transition_to(new_status, triggered_by)` method on PrintOrder model. Create PrintOrderStatusTransition model for audit (print_order_id, from_status, to_status, triggered_by, notes, transitioned_at). Hook points: on accepted → notify creators, on shipping → update tracking, on delivered → trigger batch status update, on rejected/failed → alert admin. Follow the same FSM pattern used in TC-3.3 (BatchStatus FSM).

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-5.1 (PrintOrder model)

## Definition of Done

- FSM implemented with all valid transitions
- Error states reachable from correct states only
- Transition logging functional
- Notification hooks defined
- All paths tested
- Ticket moved to 02_complete.
