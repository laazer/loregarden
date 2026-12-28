# TinkerCG React App Shell

## Context

Build the React application shell for TinkerCG including layout, routing, and navigation structure. This is the frontend foundation that all pages are built within.

## Scope

- App layout (header, sidebar/nav, main content area, footer)
- React Router configuration with all TinkerCG routes
- Routes: home (/), builder (/builder/:id), library (/library), batches (/batches), orders (/orders), settings (/settings), admin (/admin)
- Navigation component with active state
- Auth-gated routes (redirect to login if unauthenticated)
- Loading states and error boundaries

## Acceptance Criteria

- App shell renders with consistent layout across all routes
- All routes defined and navigable
- Navigation shows active route
- Unauthenticated users redirected to login
- Admin routes restricted to admin role
- Error boundary catches and displays React errors gracefully
- Loading skeleton shown during page transitions
- 404 page for unknown routes

## Agent Execution Prompt

You are implementing the "TinkerCG React App Shell" for TinkerCG. Goal: create the React application shell with layout and routing. Layout: persistent header (logo, nav links, user menu), optional sidebar (collapsible on mobile), main content area, footer. Routes (React Router v6): `/` (home/landing), `/builder/new` (new card), `/builder/:cardId` (edit card), `/library` (card library), `/collections` (collections list), `/collections/:collectionId` (collection detail), `/batches` (batch dashboard), `/batches/:batchId` (batch detail), `/orders` (order tracking), `/settings` (user settings), `/admin` (admin panel — role-gated). Auth: wrap routes in auth guard that checks adam authentication, redirect to login if unauthenticated. Error boundary: wrap main content in React error boundary with friendly error UI. Use venus Liquid Glass components for shell chrome. Place in `client/src/components/tinkercg/`. Follow existing loremaker app shell patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- venus Sprint 1 (Liquid Glass component library)

## Definition of Done

- App shell renders with layout
- All routes defined and navigable
- Navigation with active state
- Auth gating functional
- Error boundary and 404 page
- Ticket moved to 02_complete.
