# Batch-to-Print Workflow

## Context

Implement the end-to-end terminus workflow that orchestrates the transition from a locked batch to a submitted print order. This is the critical automation path connecting batch management to manufacturing.

## Scope

- Terminus workflow: lock batch → generate print files → validate against lexia specs → submit to manufacturer → create PrintOrder → track
- Error handling at each stage with rollback/retry
- Workflow monitoring and alerting
- Manual intervention points for quality review

## Acceptance Criteria

- Terminus workflow triggers on batch lock (from TC-3.7)
- Workflow stages execute in sequence: generate files → validate → submit → track
- Each stage has error handling with retry logic
- Failed stages halt workflow and alert admin
- PrintOrder created on successful manufacturer submission
- Workflow status visible in batch detail page
- Manual quality review gate configurable (before manufacturer submission)
- Workflow idempotent (safe to retry from any failed stage)

## Agent Execution Prompt

You are implementing the "Batch-to-Print Workflow" for TinkerCG. Goal: create a terminus workflow that orchestrates the full batch-to-print pipeline. Workflow definition (terminus workflow DSL): Stage 1 — generate_print_files: invoke print file export pipeline (TC-5.4) for all cards in the batch; Stage 2 — validate_specs: validate generated files against lexia print spec contracts, reject batch if validation fails; Stage 3 — quality_review (optional, configurable): pause for manual review, admin approves or rejects; Stage 4 — submit_to_manufacturer: call AbstractPrintProvider.submit_order, create PrintOrder record; Stage 5 — track_order: initiate order tracking (TC-5.5). Error handling: each stage retries up to 3 times with exponential backoff; on final failure, halt workflow, set batch status to a recoverable error state, alert admin. Trigger: this workflow fires when batch transitions to locked (TC-3.7 hook). Follow terminus workflow patterns and DSL conventions.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-3.7 (batch auto-lock trigger)
- TC-5.3 (manufacturer integration)
- TC-5.4 (print file export pipeline)
- terminus Sprint 7 (advanced workflow orchestration)

## Definition of Done

- Terminus workflow defined and registered
- All stages execute in sequence
- Error handling with retry at each stage
- PrintOrder created on successful submission
- Workflow status trackable
- End-to-end integration test passing
- Ticket moved to 02_complete.
