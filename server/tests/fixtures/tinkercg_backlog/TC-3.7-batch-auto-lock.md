# Batch Auto-Lock on Threshold

## Context

Implement automatic batch locking when the minimum quantity threshold is reached. This triggers the transition from threshold_reached to locked via a terminus workflow, initiating the print fulfillment pipeline.

## Scope

- Automatic transition from threshold_reached → locked
- Terminus workflow trigger on lock
- Lock prevents further submissions or withdrawals
- Notification to all batch participants on lock
- Configurable lock delay (optional grace period after threshold reached)

## Acceptance Criteria

- Batch automatically transitions to locked when conditions are met
- Terminus workflow triggered on lock transition
- No new submissions accepted after lock
- No withdrawals allowed after lock
- All batch participants notified of lock
- Lock transition logged in audit trail
- Optional grace period between threshold_reached and locked

## Agent Execution Prompt

You are implementing "Batch Auto-Lock on Threshold" for TinkerCG. Goal: automate the transition from threshold_reached to locked and trigger downstream print fulfillment. Implementation: (1) When batch transitions to threshold_reached (via FSM hook from TC-3.3), schedule a lock check — either immediate or after a configurable grace period; (2) On lock: transition batch to locked status, reject any pending submissions, trigger a terminus workflow that begins the print fulfillment pipeline; (3) Send notifications to all creators with entries in the batch. Use terminus workflow trigger patterns — check existing terminus integration for the API. The lock should be idempotent (safe to retry). Consider using a Celery task for the delayed lock if grace period is configured. Follow existing loremaker workflow integration patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-3.3 (BatchStatus FSM)
- terminus Sprint 4 (workflow engine)

## Definition of Done

- Auto-lock triggers on threshold reached
- Terminus workflow initiated on lock
- Submissions/withdrawals blocked post-lock
- Participant notifications sent
- Lock transition logged
- Integration tests passing
- Ticket moved to 02_complete.
