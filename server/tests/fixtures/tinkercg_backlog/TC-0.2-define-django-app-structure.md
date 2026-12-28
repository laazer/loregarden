# Define TinkerCG Django App Structure

## Context

Define the Django app layout for TinkerCG under `server/loremaker/`. Establishes the module boundaries and package structure before any models or APIs are built.

## Scope

- Define `tinkercg_cards` app (card models, templates, builder logic)
- Define `tinkercg_batches` app (batch queue, entries, state machine)
- Define `tinkercg_orders` app (print orders, manufacturer integration, tracking)
- Define `tinkercg_moderation` app (content ownership, flagging, moderation queue)
- App registration in Django settings
- URL namespace conventions
- Shared constants and enums location

## Acceptance Criteria

- Four Django apps created under `server/loremaker/`: `tinkercg_cards`, `tinkercg_batches`, `tinkercg_orders`, `tinkercg_moderation`
- Each app has standard Django structure (`models.py`, `views.py`, `urls.py`, `serializers.py`, `tests/`, `admin.py`, `apps.py`)
- Apps registered in Django settings
- URL namespaces defined and documented
- No circular dependencies between apps

## Agent Execution Prompt

You are implementing the "Define TinkerCG Django App Structure" task. Goal: create four Django apps under `server/loremaker/`: `tinkercg_cards`, `tinkercg_batches`, `tinkercg_orders`, `tinkercg_moderation`. Each app must have standard Django structure with `models.py`, `views.py`, `urls.py`, `serializers.py`, `tests/__init__.py`, `admin.py`, and `apps.py`. Register all apps in Django settings. Define URL namespaces following existing loremaker conventions. Place shared enums and constants in `tinkercg_cards/constants.py` (or a shared location if the project convention differs). Constraints: follow existing loremaker Django app patterns (check stratos, xeditor, dexter for reference). No model implementations yet — just the scaffold.

## Failure Handling Prompt

If blocked, the agent must ask: What dependency is missing? What assumption cannot be verified? What ambiguity prevents completion? Emit: "Blocked on: [dependency/assumption/ambiguity]. Need: [concrete unblock criteria]." Do not proceed with implementation until resolved.

## Clarification Prompt

If unclear, the agent must ask: What specific ambiguity exists? What decision needs to be made? What are the possible interpretations? Emit: "Clarification needed: [ambiguity]. Options: [interpretations]. Request: [decision or specification] from product/tech lead."

## Dependencies

None

## Definition of Done

- Four Django apps scaffolded with standard structure
- Apps registered in settings
- URL namespaces defined
- No circular dependencies
- Passes `python manage.py check`
- Ticket moved to 02_complete.
