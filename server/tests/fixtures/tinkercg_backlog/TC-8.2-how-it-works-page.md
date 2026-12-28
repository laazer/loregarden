# How-It-Works Page

## Context

Build a detailed how-it-works page that visually explains the batch printing process using muse page builder. This is a key conversion page for potential users who need to understand the batch printing model.

## Scope

- Step-by-step batch printing flow with visuals
- Card creation process explanation
- Batch joining and pricing explanation
- Print and delivery timeline
- FAQ section
- Built using muse page builder components

## Acceptance Criteria

- How-it-works page accessible at public URL
- Visual step-by-step flow: Create → Submit → Batch Fills → Print → Deliver
- Each step has: illustration/animation, headline, description
- Pricing explanation: how volume discounts work, example calculations
- Timeline: typical batch cycle from open to delivery
- FAQ section with common questions and answers
- Built using muse page builder components
- Responsive layout

## Agent Execution Prompt

You are implementing the "How-It-Works Page" for TinkerCG using the muse sub-project (page builder). Goal: create a detailed explainer page for the batch printing process. Use muse's page builder components. Sections: (1) Hero — "How Batch Printing Works" with brief intro; (2) Step-by-step flow — five visual steps: Step 1 "Design Your Card" (card builder overview), Step 2 "Submit to a Batch" (choose batch, set quantity), Step 3 "Watch the Batch Fill" (volume grows, price drops), Step 4 "Printing Begins" (threshold reached, sent to manufacturer), Step 5 "Cards Delivered" (tracking, delivery); (3) Pricing Explained — visual showing price curve as batch fills, concrete example with numbers; (4) Timeline — typical lifecycle: batch open (week 1), filling (weeks 2-4), printing (weeks 5-6), delivery (week 7); (5) FAQ — expandable Q&A: "What if the batch doesn't fill?", "Can I withdraw?", "How is quality ensured?", etc. Use muse's content management for editability.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

- muse Sprint 10 (page builder platform)

## Definition of Done

- How-it-works page renders with all sections
- Built using muse page builder components
- Step-by-step flow visually clear
- FAQ functional
- Responsive layout
- Ticket moved to 02_complete.
