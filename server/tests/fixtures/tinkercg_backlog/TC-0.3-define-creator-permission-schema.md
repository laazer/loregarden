# Define Creator Permission Schema

## Context

Define the permission model for TinkerCG creators, including roles and content ownership rules. This integrates with adam's authentication and authorization system.

## Scope

- Creator role: can create/edit/delete own cards, submit to batches, manage own collections
- Moderator role: can review flagged content, approve/reject, view moderation queue
- Admin role: can manage batches, override moderation, access all creator content
- Content ownership model: cards belong to creators, ownership transfer rules, deletion cascading
- Permission integration points with adam's RBAC system

## Acceptance Criteria

- Three roles defined: creator, moderator, admin
- Permissions per role documented and implemented as adam permission objects
- Content ownership model defined (card → creator relationship, cascade rules)
- Permission checks integrated with adam's authorization middleware
- Role assignment API endpoint exists

## Agent Execution Prompt

You are implementing the "Define Creator Permission Schema" task for TinkerCG. Goal: define three roles (creator, moderator, admin) with specific permissions for TinkerCG resources. Creator: CRUD own cards, manage own collections, submit to batches. Moderator: review flagged content, approve/reject moderation queue items. Admin: manage batches, override moderation, access all content. Define the content ownership model: cards belong to creators via `creator_id`, collections belong to creators, batch entries belong to creators. Implement using adam's RBAC system — check adam's existing permission patterns for integration approach. Define cascade rules for deletion. Output: permission definitions registered with adam, documented in TinkerCG context.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- adam Sprint 1 (authentication and RBAC system)

## Definition of Done

- Three roles defined with specific permissions
- Content ownership model documented and implemented
- Permission checks integrated with adam middleware
- Role assignment tested
- Ticket moved to 02_complete.
