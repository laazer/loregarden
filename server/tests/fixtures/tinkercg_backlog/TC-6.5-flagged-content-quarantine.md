# Flagged Content Quarantine

## Context

Implement quarantine logic that blocks flagged cards from batch submission until the flag is cleared. This prevents potentially infringing content from reaching manufacturing.

## Scope

- Cards with upheld flags blocked from batch submission
- Cards with pending flags blocked from batch submission (precautionary)
- Quarantine status reflected in card status or separate flag
- Quarantine lifted when all flags dismissed
- Existing batch entries handled if card flagged after submission

## Acceptance Criteria

- Batch submission API rejects cards with pending or upheld flags
- Clear error message explaining quarantine reason
- Card library UI shows quarantine badge on flagged cards
- Quarantine automatically lifted when all flags on a card are dismissed
- If a card in an active batch entry is flagged: entry remains but card marked for review
- Creator notified when their card is flagged/quarantined
- Creator notified when quarantine is lifted

## Agent Execution Prompt

You are implementing "Flagged Content Quarantine" for TinkerCG. Goal: prevent flagged cards from entering batch printing. Implementation: (1) Batch submission validation (extend TC-3.4): check for any ContentFlags with status pending or upheld on the card, reject submission with 400 and message "Card is quarantined due to content flag. Resolve flags before submitting."; (2) Card queryset helper: `Card.objects.quarantined()` — cards with pending/upheld flags; (3) Card library UI: show quarantine badge (warning icon + "Under Review" text) on flagged cards, disable "Submit to Batch" action; (4) Auto-lift: when all flags on a card are dismissed (via moderation queue), remove quarantine state; (5) Notifications: notify creator when card flagged (email + in-app), notify when quarantine lifted; (6) Edge case: if card flagged after batch entry but before lock, flag the entry for moderator review but don't auto-remove from batch. Follow existing loremaker notification patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-6.1 (ContentAttestation model)
- TC-3.4 (batch submission API)

## Definition of Done

- Batch submission blocks quarantined cards
- Quarantine badge shown in card library
- Auto-lift on flag dismissal
- Creator notifications sent
- Post-submission flagging handled
- Ticket moved to 02_complete.
