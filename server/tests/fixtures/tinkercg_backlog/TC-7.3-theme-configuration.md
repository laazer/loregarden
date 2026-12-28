# TinkerCG Theme Configuration

## Context

Configure the venus Liquid Glass theme for TinkerCG with a creative/maker aesthetic appropriate for a card design and printing platform.

## Scope

- TinkerCG-specific color palette (creative, vibrant, maker-focused)
- Typography selections for card-related content
- Component overrides for TinkerCG-specific styling
- Dark mode support
- Theme integration with venus Liquid Glass system

## Acceptance Criteria

- TinkerCG theme extends venus Liquid Glass base theme
- Custom color palette defined (primary, secondary, accent, semantic colors)
- Typography configured for headings, body, card content
- Component style overrides applied consistently
- Dark mode variant functional
- Theme applied globally to TinkerCG app shell
- Contrast ratios meet WCAG AA standards

## Agent Execution Prompt

You are implementing "TinkerCG Theme Configuration" for the venus Liquid Glass design system. Goal: create a TinkerCG-specific theme that extends the venus Liquid Glass base. Theme: creative/maker aesthetic — think craft workshop meets digital design tool. Color palette: warm primary (amber/copper tones), complementary secondary (deep indigo/slate), vibrant accent (teal/emerald for success/CTAs), semantic colors (error red, warning amber, success green, info blue). Typography: clean sans-serif for UI chrome, slightly more expressive font for card-related headings. Component overrides: card components with subtle texture/depth, buttons with tactile feel, progress bars with gradient fills. Dark mode: invert to dark slate backgrounds with warm accent highlights. Implementation: create theme configuration file extending venus's createLiquidGlassTheme. Apply via venus ThemeProvider in app shell. Place in `client/src/components/tinkercg/theme/`.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- venus Sprint 1 (Liquid Glass theme system)

## Definition of Done

- Theme configuration created
- Color palette, typography, component overrides defined
- Dark mode functional
- WCAG AA contrast compliance
- Theme applied to app shell
- Ticket moved to 02_complete.
