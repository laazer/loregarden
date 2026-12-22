# Rights Confirmation Flow

## Context

Implement the flow requiring creators to confirm content ownership before submitting cards to batch printing. This protects the platform from copyright liability.

## Scope

- Rights confirmation dialog in batch submission flow
- Creator selects attestation type (original, licensed, public domain)
- Creates ContentAttestation record on confirmation
- Blocks batch submission if no attestation exists
- Re-attestation required if card content changes after previous attestation

## Acceptance Criteria

- Rights confirmation step in batch submission flow (before price preview)
- Dialog explains content ownership requirements clearly
- Creator selects attestation type from dropdown
- ContentAttestation created on confirmation
- Batch submission API rejects cards without attestation (400 error)
- Previous attestation invalidated if card_data changes (updated_at > attested_at)
- Re-attestation flow for modified cards

## Agent Execution Prompt

You are implementing the "Rights Confirmation Flow" for TinkerCG. Goal: add a content ownership confirmation step to the batch submission flow. Frontend: insert a rights confirmation dialog between card selection and price preview in the "Join Batch" flow (TC-3.5). Dialog shows: content ownership explanation text, attestation type selector (original_content, licensed_content, public_domain, fair_use), legal acknowledgment checkbox, confirm button. On confirm: POST to `/api/tinkercg/moderation/attestations/` creating ContentAttestation. Backend: (1) Attestation CRUD endpoint at `/api/tinkercg/moderation/attestations/`; (2) Batch submission validation (TC-3.4): check ContentAttestation exists for card, reject if missing; (3) Attestation invalidation: if card.updated_at > attestation.attested_at, require re-attestation. Follow existing loremaker dialog and validation patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-6.1 (ContentAttestation model)

## Definition of Done

- Rights confirmation dialog in submission flow
- ContentAttestation created on confirmation
- Batch submission rejects un-attested cards
- Re-attestation required for modified cards
- Ticket moved to 02_complete.
