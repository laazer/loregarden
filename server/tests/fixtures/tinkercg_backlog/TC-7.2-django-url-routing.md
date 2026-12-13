# Django URL Routing Integration

## Context

Set up Django URL routing for all TinkerCG API endpoints. This integrates TinkerCG's four Django apps into the main loremaker URL configuration.

## Scope

- URL namespace registration for tinkercg_cards, tinkercg_batches, tinkercg_orders, tinkercg_moderation
- Base path: `/api/tinkercg/`
- Sub-paths: cards/, collections/, batches/, orders/, moderation/, pricing/
- Include in main loremaker urls.py
- API versioning consideration

## Acceptance Criteria

- All TinkerCG URLs accessible under `/api/tinkercg/`
- Namespaced: `tinkercg_cards:card-list`, `tinkercg_batches:batch-list`, etc.
- No conflicts with existing loremaker URL patterns
- URL patterns documented
- Reverse URL resolution works correctly

## Agent Execution Prompt

You are implementing "Django URL Routing Integration" for TinkerCG. Goal: register all TinkerCG API URLs in the loremaker URL configuration. URL structure: `/api/tinkercg/cards/` (from tinkercg_cards), `/api/tinkercg/collections/` (from tinkercg_cards), `/api/tinkercg/batches/` (from tinkercg_batches), `/api/tinkercg/orders/` (from tinkercg_orders), `/api/tinkercg/moderation/` (from tinkercg_moderation), `/api/tinkercg/pricing/` (from tinkercg_cards or a dedicated pricing module). In each app's `urls.py`: define `app_name` for namespacing, register DRF router with ViewSets. In main `server/loremaker/config/urls.py` (or equivalent): include all TinkerCG app URLs under `api/tinkercg/` path. Check existing loremaker URL patterns for convention (check stratos, xeditor URL registration).

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- adam Sprint 1 (authentication middleware for API routes)

## Definition of Done

- All TinkerCG URLs registered and accessible
- Namespacing correct
- No URL conflicts
- Reverse resolution works
- Ticket moved to 02_complete.
