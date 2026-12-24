# Landing Page Design and Content

## Context

Design and build the public-facing TinkerCG landing page using muse (the page builder sub-project). This is the primary marketing page for unauthenticated visitors.

## Scope

- Hero section with compelling headline and visual
- Value proposition blocks (batch printing saves money, easy card creation, quality printing)
- How-it-works visual explainer (3-step flow)
- Pricing teaser (show potential savings)
- Call to action (sign up / get started)
- Built using muse page builder components

## Acceptance Criteria

- Landing page accessible at public URL (unauthenticated)
- Hero with headline, subheadline, hero image/animation, CTA button
- Three value proposition blocks with icons and descriptions
- How-it-works section: Design → Batch → Print with visuals
- Pricing teaser showing example savings
- CTA section with sign-up/get-started button
- Page built using muse page builder components and templates
- Loads within 2 seconds on 3G connection

## Agent Execution Prompt

You are implementing the "Landing Page Design and Content" for TinkerCG using the muse sub-project (page builder). Goal: create the public marketing landing page. This page is built with muse — use muse's page builder components, templates, and rendering engine. Sections: (1) Hero — headline ("Custom Cards, Printed Together"), subheadline explaining batch printing value, hero image showcasing example cards, primary CTA "Get Started"; (2) Value Props — three cards: "Design Your Way" (card builder features), "Save Together" (batch pricing benefits), "Print Quality" (professional manufacturing); (3) How It Works — visual 3-step flow: Design your card → Join a batch → Get printed cards delivered; (4) Pricing Teaser — example showing solo price vs batch price with savings highlight; (5) CTA — "Ready to Create?" with sign-up button. Use muse's content management for text/images so marketing can update without deploys. Follow muse's page creation conventions.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- muse Sprint 10 (page builder platform)

## Definition of Done

- Landing page renders with all sections
- Built using muse page builder components
- CTAs functional
- Performance: < 2s load on 3G
- Ticket moved to 02_complete.
