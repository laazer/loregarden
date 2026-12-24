# Responsive Layout Validation

## Context

Validate all public TinkerCG pages (built with muse) for responsive layout across desktop, tablet, and mobile breakpoints. Ensure consistent experience across devices.

## Scope

- Desktop validation (1920px, 1440px, 1280px)
- Tablet validation (1024px, 768px)
- Mobile validation (428px, 375px, 320px)
- All public pages: landing, how-it-works, pricing, gallery
- Touch-friendly interactions on mobile
- Image optimization for mobile bandwidth

## Acceptance Criteria

- All public pages render correctly at all breakpoints
- No horizontal scrolling at any breakpoint
- Text readable without zooming on mobile
- Touch targets minimum 44x44px on mobile
- Images scale appropriately (no overflow, no distortion)
- Navigation adapts to mobile (hamburger menu or equivalent)
- Interactive elements (calculator, gallery) functional on touch devices
- Validated using muse's responsive preview tools

## Agent Execution Prompt

You are implementing "Responsive Layout Validation" for TinkerCG's muse-built public pages. Goal: ensure all public pages render correctly across desktop, tablet, and mobile. Process: (1) Audit each public page (landing, how-it-works, pricing, gallery) at breakpoints: 1920px, 1440px, 1280px (desktop), 1024px, 768px (tablet), 428px, 375px, 320px (mobile); (2) Fix layout issues: horizontal overflow, text truncation, image distortion, overlapping elements; (3) Verify touch interactions: all interactive elements have minimum 44x44px touch targets, swipe gestures where appropriate; (4) Mobile navigation: ensure hamburger menu or equivalent mobile nav pattern; (5) Performance: images serve appropriate sizes via srcset/picture elements, lazy loading on all image-heavy sections. Use muse's responsive utilities and breakpoint system. Create a validation checklist documenting each page × breakpoint result.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- muse Sprint 10 (page builder with responsive support)

## Definition of Done

- All public pages validated at all breakpoints
- No layout issues
- Touch-friendly on mobile
- Validation checklist completed
- Ticket moved to 02_complete.
