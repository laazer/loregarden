# Order Tracking API

## Context

Build the API for tracking print order status, syncing updates from manufacturers, and providing tracking information to creators.

## Scope

- Order status sync from manufacturer (poll or webhook)
- Tracking number updates
- Delivery confirmation
- Creator-facing order status endpoint
- Batch-level order aggregation

## Acceptance Criteria

- Status sync endpoint/task that polls manufacturers for order updates
- Tracking number captured and stored when available
- Delivery confirmation triggers batch status update
- GET `/api/tinkercg/orders/` — list creator's orders with status
- GET `/api/tinkercg/orders/{id}/` — order detail with full tracking info
- GET `/api/tinkercg/batches/{id}/orders/` — all orders for a batch
- Status updates trigger FSM transitions on PrintOrder

## Agent Execution Prompt

You are implementing the "Order Tracking API" for TinkerCG. Goal: build order tracking with manufacturer status sync. Components: (1) Status sync — Celery periodic task that polls manufacturer APIs (via AbstractPrintProvider.get_status) for all active orders, updates PrintOrder status via FSM; (2) Tracking sync — when manufacturer provides tracking number, update PrintOrder.tracking_number and shipped_at; (3) Delivery confirmation — when manufacturer confirms delivery, update PrintOrder.delivered_at, trigger batch status check (if all orders delivered, transition batch to delivered). API endpoints: GET `/api/tinkercg/orders/` (creator's orders, paginated), GET `/api/tinkercg/orders/{id}/` (order detail with tracking), GET `/api/tinkercg/batches/{id}/orders/` (batch orders). Orders are creator-scoped — creators see orders containing their batch entries. Follow existing loremaker periodic task and API patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- TC-5.3 (manufacturer integration)

## Definition of Done

- Status sync task running periodically
- Tracking numbers captured
- Delivery confirmation triggers batch updates
- API endpoints functional and creator-scoped
- FSM transitions triggered correctly
- Ticket moved to 02_complete.
