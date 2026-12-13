# Rate Limiting Middleware

## Context

Implement Redis-backed rate limiting middleware for TinkerCG API endpoints. Protects against abuse and ensures fair resource usage.

## Scope

- Redis-backed rate limiter (token bucket or sliding window)
- Configurable limits per endpoint group (read, write, submit, export)
- Per-user rate tracking
- Rate limit headers in responses (X-RateLimit-Limit, X-RateLimit-Remaining, X-RateLimit-Reset)
- 429 Too Many Requests response with retry-after

## Acceptance Criteria

- Rate limiting middleware active on all TinkerCG API endpoints
- Configurable rate tiers: read (100/min), write (30/min), submit (10/min), export (5/min)
- Per-user tracking via Redis
- Standard rate limit headers in all responses
- 429 response with Retry-After header when limit exceeded
- Rate limits configurable via Django settings
- Unauthenticated requests rate limited by IP with stricter limits

## Agent Execution Prompt

You are implementing "Rate Limiting Middleware" for TinkerCG. Goal: create Redis-backed rate limiting for API endpoints. Implementation: Django middleware or DRF throttle class that uses Redis for rate tracking. Algorithm: sliding window counter per user per endpoint group. Endpoint groups: 'read' (GET requests, 100/min), 'write' (POST/PATCH/DELETE, 30/min), 'submit' (batch submission, 10/min), 'export' (PNG/PDF export, 5/min). Map endpoints to groups via URL pattern matching or view decoration. Redis key pattern: `tinkercg:ratelimit:{user_id}:{group}:{window}`. Response headers: X-RateLimit-Limit, X-RateLimit-Remaining, X-RateLimit-Reset (Unix timestamp). On limit exceeded: return 429 with JSON body and Retry-After header. Configuration: rates defined in Django settings, overridable per environment. Check existing loremaker middleware for patterns. Place in `server/loremaker/tinkercg_cards/middleware/` or a shared location.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- Redis (infrastructure)

## Definition of Done

- Rate limiting active on TinkerCG endpoints
- Redis-backed per-user tracking
- Rate limit headers in responses
- 429 responses with Retry-After
- Configurable rates via settings
- Ticket moved to 02_complete.
