# Landing/Home Page

## Context

Build the TinkerCG home page that serves as the initial landing experience for authenticated users. Shows product pitch, call to action, and example cards.

## Scope

- Product pitch section (what TinkerCG does, value proposition)
- Call to action (create first card, browse batches)
- Example/featured cards showcase
- Recent activity feed (user's recent cards, active batches)
- Quick stats (cards created, batches joined, cards printed)

## Acceptance Criteria

- Home page renders at `/` route for authenticated users
- Product pitch section with clear value proposition
- CTA buttons: "Create a Card" → builder, "Join a Batch" → batches
- Example cards section showing featured/popular card designs
- Recent activity: last 5 cards edited, active batch entries
- Quick stats dashboard: total cards, active batch entries, printed cards
- Page loads within 2 seconds
- Responsive layout

## Agent Execution Prompt

You are implementing the "Landing/Home Page" for TinkerCG. Goal: build the home page at `/` for authenticated users. Sections: (1) Hero — product tagline ("Design. Print. Play."), brief value prop, CTA buttons ("Create a Card" → `/builder/new`, "Browse Batches" → `/batches`); (2) Quick Stats — card grid showing: total cards created, active batch entries, cards printed, total savings from batch pricing (fetch from summary API); (3) Recent Activity — cards: last 5 cards with thumbnails and edit dates; batches: active batch entries with status and progress; (4) Featured Cards — carousel or grid of example/popular card designs (can be seeded or from public collections); (5) How It Works — three-step visual: Design → Batch → Print. Use venus Liquid Glass components. Responsive: full-width sections on desktop, stacked on mobile. Connect to Card and Batch APIs for user data. Follow existing loremaker page patterns.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- venus Sprint 2 (component library)

## Definition of Done

- Home page renders with all sections
- CTAs navigate correctly
- Recent activity and stats display user data
- Featured cards showcase working
- Responsive layout
- Page loads within 2 seconds
- Ticket moved to 02_complete.
