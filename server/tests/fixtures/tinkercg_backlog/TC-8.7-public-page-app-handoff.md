# Public Page to App Handoff

## Context

Implement the transition from public marketing pages (built with muse) to the authenticated TinkerCG app experience via hermes onboarding. The "Get Started" CTAs on public pages should flow into hermes's user onboarding.

## Scope

- CTA buttons on public pages link to hermes onboarding flow
- UTM parameter preservation through handoff
- Onboarding context passing (which page/CTA triggered signup)
- Post-onboarding redirect to appropriate app page
- Seamless visual transition from muse pages to app

## Acceptance Criteria

- "Get Started" buttons on all public pages navigate to hermes onboarding
- UTM parameters from marketing campaigns preserved through signup
- Onboarding knows which CTA triggered it (via query params or referrer)
- After onboarding completion, user redirected to appropriate page (builder, batches, etc.)
- Visual transition feels smooth (consistent branding from muse pages to app)
- Deep links work: "Create Similar" from gallery → onboarding → builder with template

## Agent Execution Prompt

You are implementing "Public Page to App Handoff" for TinkerCG, connecting muse-built public pages to the app via hermes onboarding. Goal: seamless transition from marketing to authenticated experience. Implementation: (1) CTA links: all "Get Started" / "Create a Card" / "Sign Up" buttons on muse pages link to hermes onboarding URL with query params: `?source=tinkercg&page={page_name}&cta={cta_id}&redirect={target_app_page}`; (2) UTM preservation: append existing UTM params to hermes URL; (3) Hermes integration: hermes receives source and redirect params, shows TinkerCG-branded onboarding flow, redirects to target app page after completion; (4) Deep link support: gallery "Create Similar" → hermes with `redirect=/builder/new?template={template_id}`; (5) Visual continuity: ensure hermes onboarding uses TinkerCG theme (TC-7.3) for brand consistency. Follow muse's link/CTA patterns and hermes's onboarding integration docs.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- hermes Sprint 1 (onboarding system)
- muse Sprint 10 (page builder platform)

## Definition of Done

- CTA buttons navigate to hermes onboarding
- UTM and source params preserved
- Post-onboarding redirect working
- Deep links functional
- Visual transition smooth
- Ticket moved to 02_complete.
