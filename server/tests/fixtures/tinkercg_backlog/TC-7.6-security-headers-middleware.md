# Security Headers Middleware

## Context

Implement security headers middleware to protect TinkerCG from common web attacks. Adds Content Security Policy, X-Frame-Options, and other security-critical headers.

## Scope

- Content-Security-Policy header (restrict script/style/image sources)
- X-Frame-Options: DENY (prevent clickjacking)
- X-Content-Type-Options: nosniff
- Referrer-Policy: strict-origin-when-cross-origin
- Permissions-Policy (restrict browser features)
- Strict-Transport-Security (HSTS)

## Acceptance Criteria

- All security headers present on every response
- CSP configured for TinkerCG's needs (allow CDN assets, block inline scripts)
- X-Frame-Options prevents embedding
- All headers configurable via Django settings
- Headers pass Mozilla Observatory scan (B+ or better)
- No functional breakage from CSP rules

## Agent Execution Prompt

You are implementing "Security Headers Middleware" for TinkerCG. Goal: add security headers to all responses. Implementation: Django middleware that sets headers on every response. Headers: (1) Content-Security-Policy — `default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: https:; font-src 'self'; connect-src 'self'; frame-ancestors 'none'` (adjust for TinkerCG's CDN and API needs); (2) X-Frame-Options: DENY; (3) X-Content-Type-Options: nosniff; (4) Referrer-Policy: strict-origin-when-cross-origin; (5) Permissions-Policy: camera=(), microphone=(), geolocation=(); (6) Strict-Transport-Security: max-age=31536000; includeSubDomains (production only). Make headers configurable via Django settings dict. Place in `server/loremaker/common/middleware/` if shared. Check existing loremaker security patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

None

## Definition of Done

- All security headers present on responses
- CSP configured without functional breakage
- Headers configurable via settings
- Ticket moved to 02_complete.
