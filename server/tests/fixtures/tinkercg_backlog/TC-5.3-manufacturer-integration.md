# Manufacturer Integration via Terminus Connector

## Context

Build the manufacturer integration layer using terminus connectors. This abstracts print provider APIs behind a common interface, with credentials managed by gaia.

## Scope

- AbstractPrintProvider base class (submit_order, get_status, cancel_order)
- SandboxProvider for development/testing (simulates manufacturer responses)
- Specific manufacturer provider implementations (at least one real provider)
- Credential retrieval from gaia
- Terminus connector registration

## Acceptance Criteria

- AbstractPrintProvider defines interface: submit_order, get_status, cancel_order, get_tracking
- SandboxProvider implements full interface with configurable delays and responses
- At least one manufacturer provider skeleton (real API integration deferred to provider availability)
- Credentials retrieved from gaia's credential store
- Provider registered as terminus connector
- Provider selection configurable per batch or globally

## Agent Execution Prompt

You are implementing "Manufacturer Integration via Terminus Connector" for TinkerCG. Goal: create an abstraction layer for print manufacturers. Components: (1) AbstractPrintProvider — abstract base class with methods: `submit_order(batch, print_files) → external_order_id`, `get_status(external_order_id) → PrintOrderStatus`, `cancel_order(external_order_id) → bool`, `get_tracking(external_order_id) → tracking_info`; (2) SandboxProvider — test implementation that simulates manufacturer responses with configurable delays (e.g., auto-transition through states over time); (3) Provider registry that maps manufacturer_id to provider class. Credentials: use gaia's credential retrieval API to fetch manufacturer API keys/tokens. Register as a terminus connector following terminus's connector patterns. Place in `server/loremaker/tinkercg_orders/providers/`. Follow existing loremaker connector patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-5.1 (PrintOrder model)
- terminus Sprint 6 (connector framework)
- gaia Sprint 6 (credential management)

## Definition of Done

- AbstractPrintProvider interface defined
- SandboxProvider fully functional
- Provider registry working
- Gaia credential integration tested
- Terminus connector registered
- Ticket moved to 02_complete.
