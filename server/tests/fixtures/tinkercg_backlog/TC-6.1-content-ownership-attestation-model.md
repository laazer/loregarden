# Content Ownership Attestation Model

## Context

Define the model for content ownership attestation. Creators must attest that card content (art, text, design) is original or properly licensed before cards can enter batch printing.

## Scope

- ContentAttestation model fields: creator_id (FK to adam user), card_id (FK to Card), attestation_type (enum: original_content, licensed_content, public_domain, fair_use), attested_at
- One attestation per card per creator
- Attestation required before batch submission
- Attestation audit trail

## Acceptance Criteria

- ContentAttestation model created in `tinkercg_moderation` with all fields
- FK to adam user and Card models
- attestation_type enum with at least: original_content, licensed_content, public_domain
- Unique constraint on (creator_id, card_id)
- attested_at timestamp
- Migration generated and applied
- Admin registration

## Agent Execution Prompt

You are implementing the "Content Ownership Attestation Model" for TinkerCG. Goal: create the ContentAttestation model in `server/loremaker/tinkercg_moderation/models.py`. Fields: `creator` (FK to adam user, on_delete=CASCADE), `card` (FK to Card, on_delete=CASCADE, related_name='attestations'), `attestation_type` (CharField with choices: original_content, licensed_content, public_domain, fair_use), `attested_at` (DateTimeField, auto_now_add). Add unique_together on (creator, card). This model records the creator's assertion about content ownership/licensing rights. The attestation is checked during batch submission (TC-3.4) — cards without attestation cannot enter batches. Register in admin. Follow existing loremaker model patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-1.1 (Card model)
- adam Sprint 3 (extended user profile)

## Definition of Done

- ContentAttestation model exists with all fields
- Unique constraint enforced
- Migration created and applies cleanly
- Admin registration complete
- Ticket moved to 02_complete.
