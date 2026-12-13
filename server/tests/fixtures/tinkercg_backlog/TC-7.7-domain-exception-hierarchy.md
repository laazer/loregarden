# Domain Exception Hierarchy

## Context

Define a structured exception hierarchy for TinkerCG domain errors. This ensures consistent error handling and API error responses across all TinkerCG modules.

## Scope

- Base TinkerCGError exception
- Domain-specific exceptions: CardError, BatchError, OrderError, ModerationError, PricingError
- Sub-exceptions per domain (e.g., CardNotFound, BatchCapacityExceeded, InvalidStateTransition)
- DRF exception handler integration (automatic error response formatting)
- Error codes for client-side handling

## Acceptance Criteria

- Exception hierarchy defined with base class and domain branches
- Each exception includes: error_code, message, http_status
- DRF custom exception handler maps exceptions to structured JSON responses
- Error response format: `{error_code, message, details, request_id}`
- All TinkerCG views use domain exceptions instead of raw HTTP responses
- Exception catalog documented

## Agent Execution Prompt

You are implementing "Domain Exception Hierarchy" for TinkerCG. Goal: create a structured exception system for consistent error handling. Hierarchy: `TinkerCGError` (base) → `CardError`, `BatchError`, `OrderError`, `ModerationError`, `PricingError`. Sub-exceptions: CardError → CardNotFound, CardValidationError, CardQuarantined; BatchError → BatchNotFound, BatchCapacityExceeded, BatchNotSubmittable, InvalidBatchTransition; OrderError → OrderNotFound, ManufacturerError, PrintFileGenerationError; ModerationError → AttestationRequired, ContentFlagged; PricingError → PricingCalculationError, PricingModelNotFound. Each exception: `error_code` (string like "CARD_NOT_FOUND"), `message` (human-readable), `http_status` (int). DRF integration: custom exception handler in `exception_handler.py` that catches TinkerCGError subclasses and returns `{error_code, message, details, request_id}`. Place in `server/loremaker/tinkercg_cards/exceptions/` or a shared TinkerCG location.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

None

## Definition of Done

- Exception hierarchy defined
- DRF exception handler integrated
- Error response format consistent
- All exceptions have error_code, message, http_status
- Ticket moved to 02_complete.
