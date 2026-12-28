# Example Gallery Page

## Context

Build a public gallery page showcasing completed card designs and community highlights using muse page builder. This page demonstrates what's possible with TinkerCG and inspires potential creators.

## Scope

- Gallery grid of example/featured card designs
- Category filtering (by game system, template type)
- Card detail modal (larger preview, card details)
- Community highlights (featured creators, popular designs)
- Built using muse page builder components with data from public collections

## Acceptance Criteria

- Gallery page accessible at public URL
- Responsive card grid with card preview images
- Filter by game system and template type
- Click card opens detail modal with larger preview and metadata
- Community highlights section with featured creators
- Card data sourced from public collections (TC-2.1 is_public=true)
- Built using muse page builder components
- Lazy loading for gallery images
- No account required to browse

## Agent Execution Prompt

You are implementing the "Example Gallery Page" for TinkerCG using the muse sub-project (page builder). Goal: create a public showcase gallery. Use muse's page builder components with dynamic data. Sections: (1) Hero — "Community Gallery" with brief intro about what creators are making; (2) Filter Bar — game system tags, template type filter, search (filterable grid); (3) Card Grid — responsive masonry or grid layout of card preview images from public collections, lazy-loaded, each card shows: preview image, title, creator name, game system badge; (4) Card Detail Modal — on click: larger preview, card title, creator, game system, template type, "Create Similar" CTA (→ builder with template); (5) Community Highlights — featured creator spotlights with avatar, name, card count, featured designs. Data source: public collections API (is_public=true cards from TC-2.1/TC-2.3). Muse integration: layout via muse, dynamic gallery widget embedded as muse component.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- muse Sprint 10 (page builder platform)
- TC-2.1 (Collection model with is_public)

## Definition of Done

- Gallery page renders with card grid
- Filtering functional
- Detail modal working
- Community highlights displayed
- Built using muse page builder components
- Lazy loading for images
- Public access
- Ticket moved to 02_complete.
