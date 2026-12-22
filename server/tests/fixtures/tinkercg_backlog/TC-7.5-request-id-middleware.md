# Request ID Middleware

## Context

Implement request ID middleware for distributed tracing. Every API request gets a unique identifier that flows through logs, errors, and downstream service calls.

## Scope

- Generate UUID request ID for each incoming request
- Accept existing X-Request-ID header (from load balancer/proxy)
- Attach request ID to response headers
- Inject request ID into Django logging context
- Pass request ID to downstream service calls

## Acceptance Criteria

- Every request gets a unique X-Request-ID header in response
- If incoming request has X-Request-ID, reuse it (don't generate new)
- Request ID appears in all log entries for that request
- Request ID accessible in views/serializers via `request.id` or thread-local
- Request ID propagated to downstream HTTP calls (terminus, abacus, etc.)

## Agent Execution Prompt

You are implementing "Request ID Middleware" for TinkerCG. Goal: add request tracing via unique request IDs. Implementation: Django middleware that (1) checks for existing X-Request-ID header on incoming request, (2) generates UUID4 if not present, (3) attaches to request object as `request.request_id`, (4) sets in thread-local storage for logging access, (5) adds X-Request-ID to response headers. Logging integration: add a logging filter that injects request_id into log records, update logging format to include request_id. Downstream propagation: create a utility or requests session that auto-attaches X-Request-ID to outgoing HTTP calls. Place middleware in `server/loremaker/common/middleware/` if shared, or `server/loremaker/tinkercg_cards/middleware/` if TinkerCG-specific. Check existing loremaker middleware patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

None

## Definition of Done

- Request ID generated or reused per request
- Response header includes X-Request-ID
- Logging context includes request_id
- Downstream propagation utility exists
- Ticket moved to 02_complete.
