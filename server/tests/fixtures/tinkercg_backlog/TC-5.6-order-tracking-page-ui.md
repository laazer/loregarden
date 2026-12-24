# Order Tracking Page UI

## Context

Build the order tracking page where creators monitor the status of their print orders, view tracking links, and confirm delivery.

## Scope

- Order list view (all creator's orders with status)
- Order detail with status timeline
- Tracking links (click to carrier tracking page)
- Delivery confirmation action
- Order status badges and progress indicators

## Acceptance Criteria

- Order tracking page accessible at `/orders` route
- Order list shows all creator's orders with status badge, batch name, submission date
- Order detail shows: status timeline (visual), tracking number with link, estimated dates
- Status timeline shows completed steps with dates and upcoming steps grayed out
- Tracking number links to carrier's tracking page (opens in new tab)
- Delivery confirmation button (when status is shipping)
- Real-time status updates via polling or WebSocket

## Agent Execution Prompt

You are implementing the "Order Tracking Page UI" for TinkerCG. Goal: build the order tracking page at `/orders`. Layout: order list + detail view (master-detail or separate pages). Order list: table/cards with batch name, status badge (color-coded), submission date, estimated completion, tracking number. Order detail: header with order info, status timeline (horizontal stepper showing: submitted → accepted → in_production → quality_check → shipping → delivered, completed steps filled, current step highlighted, future steps grayed), tracking section (tracking number, carrier link button opening in new tab), dates section (submitted, estimated completion, shipped, delivered). Delivery confirmation: button visible when status is "shipping", triggers confirmation API call. Poll for status updates every 30s on detail page. Use venus Liquid Glass components.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- venus Sprint 3 (advanced components)
- TC-5.5 (order tracking API)

## Definition of Done

- Order list and detail pages render correctly
- Status timeline displays accurately
- Tracking links functional
- Delivery confirmation working
- Status polling functional
- Ticket moved to 02_complete.
