# Moderation Queue API

## Context

Build the API for the moderation queue where moderators review flagged content and take action (approve or reject with reason).

## Scope

- List flagged content (filterable by status, reason, date)
- Review action: approve (dismiss flag) or reject (uphold flag with reason)
- Moderator-only access (adam moderator/admin role)
- Flag resolution updates card status if needed
- Moderation history per card

## Acceptance Criteria

- Moderation queue endpoint at GET `/api/tinkercg/moderation/queue/`
- List shows pending/reviewing flags with card details
- Filter by status, reason, date range
- Pagination and ordering (oldest first by default)
- Review action: POST `/api/tinkercg/moderation/flags/{id}/review/`
- Review body: action (approve/reject), reason text
- Approve: sets flag status to dismissed
- Reject: sets flag status to upheld, optionally updates card status
- Moderator/admin role required (403 for creators)
- Moderation history: GET `/api/tinkercg/moderation/cards/{id}/history/`

## Agent Execution Prompt

You are implementing the "Moderation Queue API" for TinkerCG. Goal: create moderation endpoints for reviewing flagged content. Endpoints: (1) GET `/api/tinkercg/moderation/queue/` — paginated list of ContentFlags, default filter status=pending, filterable by status/reason/date, ordered by created_at ASC (oldest first), includes card details (title, creator, preview); (2) POST `/api/tinkercg/moderation/flags/{id}/review/` — review action with body `{action: "approve"|"reject", reason: "text"}`, approve sets status=dismissed, reject sets status=upheld; (3) GET `/api/tinkercg/moderation/cards/{id}/history/` — all flags and resolutions for a card. Access control: all moderation endpoints require moderator or admin role from adam. On reject: optionally quarantine the card (set card status to flagged/quarantined). Follow existing loremaker admin API patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-6.3 (ContentFlag model)
- adam Sprint 9 (moderator role and permissions)

## Definition of Done

- Moderation queue endpoint functional with filtering
- Review action (approve/reject) working
- Moderator access control enforced
- Moderation history endpoint functional
- API tests passing
- Ticket moved to 02_complete.
