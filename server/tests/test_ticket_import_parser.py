from loregarden.services.tickets.ticket_import import (
    parse_import_file,
    should_show_import_preview,
)


def test_parse_markdown_ticket():
    content = """# TICKET: 42-sample
Title: Sample ticket
Work item type: bug
Priority: 2

---

## Description
Hello world

---

## Acceptance Criteria
- One
- Two
"""
    batch = parse_import_file("sample.md", content)
    assert not batch.errors
    assert len(batch.tickets) == 1
    ticket = batch.tickets[0]
    assert ticket.title == "Sample ticket"
    assert ticket.external_id == "42-sample"
    assert ticket.work_item_type.value == "bug"
    assert ticket.priority == 2
    assert ticket.description == "Hello world"
    assert ticket.acceptance_criteria == ["One", "Two"]


def test_parse_markdown_ticket_falls_back_to_h1_heading_when_title_line_missing():
    """Ticket 85: many hand-written/exported markdown tickets use a plain
    `# Heading` for the title instead of the `Title:` key-value line. Smart
    import should derive the title from that heading rather than rejecting
    the whole file.
    """
    content = """# Sample ticket from another tool

## Description
Hello world

## Acceptance Criteria
- One
- Two
"""
    batch = parse_import_file("sample.md", content)
    assert not batch.errors
    assert len(batch.tickets) == 1
    ticket = batch.tickets[0]
    assert ticket.title == "Sample ticket from another tool"
    assert ticket.description == "Hello world"
    assert ticket.acceptance_criteria == ["One", "Two"]


def test_parse_markdown_ticket_prefers_explicit_title_line_over_heading():
    content = """# Heading text
Title: Explicit title wins

## Description
Hello world
"""
    batch = parse_import_file("sample.md", content)
    assert not batch.errors
    assert batch.tickets[0].title == "Explicit title wins"


def test_parse_markdown_ticket_without_title_line_or_heading_still_errors():
    content = """Work item type: bug

## Description
No title anywhere in this file.
"""
    batch = parse_import_file("sample.md", content)
    assert not batch.tickets
    assert len(batch.errors) == 1
    assert "Title" in batch.errors[0]


def test_parse_json_wrapper():
    content = '{"tickets":[{"title":"Wrapped","work_item_type":"milestone"}]}'
    batch = parse_import_file("wrapped.json", content)
    assert not batch.errors
    assert batch.tickets[0].title == "Wrapped"
    assert batch.tickets[0].work_item_type.value == "milestone"


def test_should_show_preview_rules():
    assert should_show_import_preview(total=0, formats=["md"]) is False
    assert should_show_import_preview(total=1, formats=["json"]) is True
    assert should_show_import_preview(total=2, formats=["md"]) is True
    assert should_show_import_preview(total=2, formats=["json"]) is False
    assert should_show_import_preview(total=2, formats=["json", "yaml"]) is False


# ---------------------------------------------------------------------------
# R1 — `## Dependencies` is read into structured refs
# ---------------------------------------------------------------------------


def _deps(content: str, name: str = "TC-9.9-thing.md"):
    batch = parse_import_file(name, content)
    assert not batch.errors, batch.errors
    return batch.tickets[0].depends_on


def test_dependency_bullets_parse_into_ref_and_label_in_source_order():
    """R1. One entry per bullet, source order preserved, ref verbatim.

    Order is asserted against a deliberately NON-alphabetical source: a reader
    that sorted, or that used a dict keyed by ref, would still pass a list
    whose refs happened to be ascending.
    """
    content = """# Thing

## Dependencies

- TC-5.3 (manufacturer integration)
- TC-1.2 (CardTemplate model)
- TC-3.7 (batch auto-lock trigger)
"""
    assert [(d.ref, d.label) for d in _deps(content)] == [
        ("TC-5.3", "manufacturer integration"),
        ("TC-1.2", "CardTemplate model"),
        ("TC-3.7", "batch auto-lock trigger"),
    ]


def test_dependency_ref_is_stored_verbatim_not_normalised():
    """R1 + R6/X2. `TC-1.2` is kept exactly as written.

    Kills a reader that upper- or lower-cases the ref on the way in: the
    resolver is what must be case-insensitive, and a parser that normalises
    here makes `source_relative_path → ref` in `unresolved_refs` report a
    spelling no source file contains.
    """
    assert [d.ref for d in _deps("# T\n\n## Dependencies\n\n- TC-1.2 (x)\n")] == ["TC-1.2"]


def test_dependency_ref_keeps_internal_spaces():
    """R1. 42 of the corpus's 82 lines name a multi-word marker.

    An id-shaped regex over the ref (`[A-Za-z]+-\\d+`) would drop every one of
    them, and the import would silently report 40 lines instead of 82.
    """
    content = """# Thing

## Dependencies

- adam Sprint 1 (user model for creator_id FK)
- Loremaker common (shared utilities)
- Redis (infrastructure)
"""
    assert [(d.ref, d.label) for d in _deps(content)] == [
        ("adam Sprint 1", "user model for creator_id FK"),
        ("Loremaker common", "shared utilities"),
        ("Redis", "infrastructure"),
    ]


def test_dependency_bullet_without_a_parenthetical_has_an_empty_label():
    """R1. No parenthetical → `label=""`, never the ref repeated as its label."""
    assert [(d.ref, d.label) for d in _deps("# T\n\n## Dependencies\n\n- TC-1.2\n")] == [
        ("TC-1.2", "")
    ]


def test_dependency_ref_splits_on_the_first_space_paren_only():
    """R1. The ref is the bullet text up to the FIRST ` (`.

    A label that itself contains a parenthetical must not be split twice, and
    a `(` with no leading space (`TC-1.2(x)`) is part of the ref, not a label
    boundary — otherwise the split rule has two spellings.
    """
    content = """# T

## Dependencies

- TC-1.2 (model (JSONB) fields)
- adam Sprint 1(no space)
"""
    assert [(d.ref, d.label) for d in _deps(content)] == [
        ("TC-1.2", "model (JSONB) fields"),
        ("adam Sprint 1(no space)", ""),
    ]


def test_a_none_only_dependencies_section_parses_to_no_refs():
    """R1. Seven of the 56 corpus files hold a bare `None` under the heading.

    Kills a reader that takes every non-blank line rather than the bullets:
    that one yields a ref called `None`, which classifies as
    `outside_workspace` and reports 83 dependency lines where there are 82.
    """
    assert _deps("# Thing\n\n## Dependencies\n\nNone\n") == []


def test_a_none_bullet_is_not_a_ref_either():
    """R1. `- None` is the same declaration written as a bullet."""
    assert _deps("# Thing\n\n## Dependencies\n\n- None\n") == []


def test_an_absent_dependencies_section_parses_to_no_refs():
    """R1. No section at all is the same answer as `None`, never a parse error."""
    assert _deps("# Thing\n\n## Acceptance Criteria\n\n- One\n") == []


def test_dependency_bullets_accept_the_star_spelling_like_acceptance_criteria():
    """R1. Bullet stripping follows `_normalize_acceptance_criteria`.

    A second stripping rule here is the drift the inherited learnings name: the
    two sections would disagree about `* ` in the same file.
    """
    assert [d.ref for d in _deps("# T\n\n## Dependencies\n\n* TC-1.2 (x)\n")] == ["TC-1.2"]


def test_dependencies_section_stops_at_the_next_heading():
    """R1. A later section's bullets are not dependency refs."""
    content = """# Thing

## Dependencies

- TC-1.2 (model)

## Definition of Done

- Migration applies cleanly
"""
    assert [d.ref for d in _deps(content)] == ["TC-1.2"]


# ---------------------------------------------------------------------------
# R2 — markdown reproduces the real shape, per field
# ---------------------------------------------------------------------------


def _one(content: str, name: str):
    batch = parse_import_file(name, content)
    assert not batch.errors, batch.errors
    return batch.tickets[0]


CORPUS_SHAPED = """# Card Model

## Context

Define the core Card model.

## Scope

- Card model fields

## Acceptance Criteria

- Card model created
- Migration generated

## Dependencies

- adam Sprint 1 (user model for creator_id FK)

## Definition of Done

- Model passes check
"""


def test_external_id_comes_from_the_filename_stems_leading_id_token():
    """R2. 0 of 56 corpus files carry `# TICKET:`; the id is in the filename."""
    assert _one(CORPUS_SHAPED, "TC-1.1-card-model.md").external_id == "TC-1.1"


def test_filename_id_token_takes_every_dotted_segment():
    """R2. `TC-1.2.3` is one token, not `TC-1` with a stray tail.

    Kills a `^[A-Za-z]+-\\d+` regex that stops at the first dot: `TC-1.2` and
    `TC-1.3` would both import as `TC-1` and collide.
    """
    assert _one(CORPUS_SHAPED, "TC-1.2.3-deep-thing.md").external_id == "TC-1.2.3"


def test_filename_id_token_must_be_followed_by_a_dash_or_end_the_stem():
    """R2. The token rule is anchored, so a stem that merely starts with
    letters-and-digits is not mined for an id."""
    assert _one(CORPUS_SHAPED, "TC-1.1.md").external_id == "TC-1.1"
    assert _one(CORPUS_SHAPED, "notes2024-draft.md").external_id == ""


def test_a_stem_with_no_id_token_still_imports_with_no_external_id():
    """R2 + no-regression. `sample.md` keeps today's `""`, so two `ticket.md`
    files under different directories cannot newly collide on an invented id."""
    assert _one(CORPUS_SHAPED, "sample.md").external_id == ""
    assert _one(CORPUS_SHAPED, "ticket.md").external_id == ""


def test_an_explicit_ticket_line_still_beats_the_filename():
    """R2. `# TICKET: <id>` wins, so no existing md import changes behaviour."""
    content = "# TICKET: 42-sample\nTitle: Sample ticket\n\n## Description\nHi\n"
    assert _one(content, "TC-1.1-card-model.md").external_id == "42-sample"


def test_description_falls_back_to_the_whole_body_below_the_h1():
    """R2. With no `## Description`, the body below the H1 is kept verbatim.

    This is what preserves Context, Scope, the three prompts, the DoD *and the
    dependency lines* — the criterion's "keeps all 42 dependency lines verbatim
    in the stored descriptions" is satisfied by nothing else.
    """
    description = _one(CORPUS_SHAPED, "TC-1.1-card-model.md").description
    assert "## Context" in description
    assert "Define the core Card model." in description
    assert "- adam Sprint 1 (user model for creator_id FK)" in description
    assert "## Definition of Done" in description
    assert not description.startswith("# Card Model")


def test_an_explicit_description_section_still_wins_over_the_body_fallback():
    """R2. The fallback applies only where there is no source for the field."""
    content = "# Heading\n\n## Context\n\nIgnored.\n\n## Description\n\nJust this.\n"
    assert _one(content, "sample.md").description == "Just this."


def test_a_body_that_is_only_an_h1_leaves_the_description_empty():
    """R2. No body below the H1 → `""`, not the title repeated as its own body."""
    assert _one("# Card Model\n", "TC-1.1-card-model.md").description == ""


def test_priority_type_and_milestone_keep_their_existing_defaults():
    """R2. An accepted, stated loss: no corpus file names any of them."""
    item = _one(CORPUS_SHAPED, "TC-1.1-card-model.md")
    assert (item.priority, item.work_item_type.value, item.milestone) == (3, "task", "")


def test_acceptance_criteria_parsing_is_unchanged_by_the_body_fallback():
    """R2. The one section whose heading already matched keeps its own answer,
    rather than being swallowed into the new whole-body description."""
    assert _one(CORPUS_SHAPED, "TC-1.1-card-model.md").acceptance_criteria == [
        "Card model created",
        "Migration generated",
    ]


# ---------------------------------------------------------------------------
# R3 — structured formats name dependencies the same way
# ---------------------------------------------------------------------------


def test_json_depends_on_strings_become_refs_with_empty_labels():
    """R3. A bare string carries no label, and must not borrow the ref as one."""
    content = '{"title":"J","depends_on":["TC-1.2","adam Sprint 1"]}'
    batch = parse_import_file("t.json", content)
    assert not batch.errors, batch.errors
    assert [(d.ref, d.label) for d in batch.tickets[0].depends_on] == [
        ("TC-1.2", ""),
        ("adam Sprint 1", ""),
    ]


def test_json_depends_on_objects_are_taken_as_given():
    """R3. `{ref, label}` keeps both halves."""
    content = '{"title":"J","depends_on":[{"ref":"TC-1.2","label":"CardTemplate model"}]}'
    item = parse_import_file("t.json", content).tickets[0]
    assert [(d.ref, d.label) for d in item.depends_on] == [("TC-1.2", "CardTemplate model")]


def test_every_accepted_depends_on_spelling_lands_in_one_field():
    """R3. `depends_on` / `dependsOn` / `depends_on_external_ids` are one field.

    Asserted per spelling rather than on a merged batch: a reader that handled
    only the first spelling would pass a test that fed it all three at once.
    """
    for spelling in ("depends_on", "dependsOn", "depends_on_external_ids"):
        content = f'{{"title":"J","{spelling}":["TC-1.2"]}}'
        item = parse_import_file("t.json", content).tickets[0]
        assert [d.ref for d in item.depends_on] == ["TC-1.2"], spelling


def test_yaml_depends_on_is_read_the_same_way_as_json():
    """R3. One coercion, not a per-format copy of it."""
    content = "title: Y\ndepends_on:\n  - ref: TC-1.2\n    label: model\n"
    item = parse_import_file("t.yaml", content).tickets[0]
    assert [(d.ref, d.label) for d in item.depends_on] == [("TC-1.2", "model")]


def test_a_structured_item_with_no_depends_on_key_has_no_refs():
    """R3. Absent is `[]`, never `None` — the field is a list everywhere."""
    assert parse_import_file("t.json", '{"title":"J"}').tickets[0].depends_on == []
