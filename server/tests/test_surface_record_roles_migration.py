"""The surface record's rules reach a LIVE agent, and the sentinel is new text.

R12 of lg-carry-product-2709. Role bodies are DB-authoritative
(`studio_agents.role_body`), so editing `agent_context/agents/**` changes nothing
for an existing install until a migration copies the new text in. A hold whose
agent has never been told about it is learned by being sent back, once per
ticket, which costs the same as the defect.

**The trap this module exists for.** `refresh_role_from_seed` is marker-gated: it
touches only a body MISSING the marker. The `ui-design-decision` marker the last
round used — ``` `state_copy`, one entry per state, all five ``` — is already in
every live row, so a migration reusing it refreshes NOTHING and passes a test
that only checks the marker is in the seed file. The sentinel has to be drawn
from the text this ticket adds, which is why
`test_each_marker_is_text_the_previous_rounds_markers_are_not` asserts the
sentinels are different from the ones already satisfied rather than merely
present.

**Contract this module pins for the implementer**, because a migration module's
name, id and constants are all reachable from here and nowhere else:

- module `loregarden.db.versions.surface_record_roles`
- `MIGRATION_ID = "20261206_surface_record_roles"`, spelled again in the
  `@migration(...)` decorator (the shared-database guard parses source literals)
- `after="20261206_provider_fallback_chain"`
- `ROLES: dict[str, RoleRefresh]` keyed by slug, one entry per role, the shape
  every `refresh_role_from_seed` caller exports
- function `m_surface_record_roles(conn)`

The id sequence and the fork commutation are covered by
`test_migration_ids.py` and `test_migration_forks_commute.py`, which enumerate
the real registry — nothing here duplicates them.
"""

from __future__ import annotations

import inspect

import pytest
from loregarden.agents.registry import AGENTS
from loregarden.db.versions import REGISTRY, visual_lane_records_its_result
from loregarden.db.versions import surface_record_roles as roles_migration
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.role_refresh_helpers import seed_body, strip_role_marker

MIGRATION_ID = "20261206_surface_record_roles"
AFTER = "20261206_provider_fallback_chain"

UI_DESIGN = "ui-design-decision"
VISUAL_QA = "visual_qa"

#: The heading the mode section must come BEFORE. R12 says "before its existing
#: 'What the surface is for — decide this first' heading", and the reason is the
#: survey's: the same instruction inverts across modes, so an output that reads
#: the three decisions before naming the mode has already decided them wrongly.
EXISTING_HEADING = "## What the surface is for — decide this first"

FOUR_MODES = ("persuade", "operate", "read", "experience")


def _agent(session: Session, slug: str) -> StudioAgent:
    return session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()


def _refreshes() -> tuple[tuple[str, str, str], ...]:
    refreshes = getattr(roles_migration, "ROLES", None)
    assert refreshes is not None, (
        "R12's migration declares ROLES as slug -> RoleRefresh per role, "
        "as `ui_roles_modal_and_hierarchy` does — the tests read the markers from it "
        "rather than restating them, so the sentinel cannot drift from the prompt."
    )
    return tuple((slug, row.role_file, row.marker) for slug, row in refreshes.items())


#: The previous round's table, read through the module so this test is that
#: migration's behavioural pair as well as R12's.
LAST_ROUND_MARKERS = visual_lane_records_its_result.ROLES


def _seed(role_file: str) -> str:
    """Kept as `_seed` because the behavioural map in
    `tests/test_migration_seed_dir.py` calls `module._seed`; the setting it
    resolves under now lives in one place."""
    return seed_body(role_file)


def _marker_for(slug: str) -> tuple[str, str]:
    """(role file, marker) for `slug`, or fail saying the role was not refreshed."""
    for entry_slug, role_file, marker in _refreshes():
        if entry_slug == slug:
            return role_file, marker
    pytest.fail(f"{slug!r} is not in ROLES; R12 refreshes BOTH roles")


# ---- the migration is where R12 says it is ------------------------------------------


def test_the_migration_is_registered_after_the_provider_fallback_chain():
    """R12 names the `after` explicitly, and it is not cosmetic: a dangling or
    wrong link is a `MigrationChainError` on every fresh database."""
    registered = {item.id: item for item in REGISTRY.registered()}

    assert MIGRATION_ID in registered, sorted(registered)
    assert registered[MIGRATION_ID].after == AFTER


def test_the_migration_id_is_spelled_twice_in_its_own_source():
    """R12: "`MIGRATION_ID` spelled twice".

    The shared-database guard reads ids from `origin/main` by PARSING SOURCE, so
    an id built from the constant at the decorator call site is an id the guard
    cannot see — and a worktree build then migrates the live database with a
    migration main does not ship, which is how 0138 locked every main build out
    of writing for two weeks.
    """
    source = inspect.getsource(roles_migration)

    assert roles_migration.MIGRATION_ID == MIGRATION_ID
    assert source.count(f'"{MIGRATION_ID}"') >= 2, (
        "the id must be a string LITERAL at the @migration(...) call site as well as in "
        "MIGRATION_ID; the shared-database guard parses source and never imports."
    )


def test_both_roles_are_refreshed_and_no_other():
    """R12 refreshes exactly the two roles whose rules changed. A third slug
    here is a role body rewritten by a migration that nothing asked for."""
    assert {slug for slug, _, _ in _refreshes()} == {UI_DESIGN, VISUAL_QA}


def test_each_refresh_names_the_registered_role_file_and_a_marker_the_seed_carries():
    """One assertion per entry, inside one test, for the collection reason above.

    `refresh_role_from_seed` logs a warning and writes NOTHING when the seed
    lacks the marker — a silent no-op that looks exactly like a successful
    migration, so the seed carrying its own sentinel is the thing to assert.
    """
    for slug, role_file, marker in _refreshes():
        assert AGENTS[slug]["role_file"] == role_file, slug
        assert marker in _seed(role_file), f"{slug}: the seed does not carry {marker!r}"


def test_each_marker_is_text_the_previous_rounds_markers_are_not():
    """THE test this module exists for, and the one the spec stage flagged.

    `visual_lane_records_its_result` keyed `ui-design-decision` on
    ``` `state_copy`, one entry per state, all five ``` and `visual_qa` on
    `loregarden_record_visual_qa_result`. Both are present in every live row
    already, so reusing either gates the refresh on a condition that is already
    met: the migration runs, writes nothing, logs nothing, and the rule reaches
    no agent. Every test above would still pass.
    """
    for slug, _role_file, marker in _refreshes():
        already_satisfied = LAST_ROUND_MARKERS[slug].marker
        assert marker != already_satisfied, (
            f"{slug}: {marker!r} is the marker a previous migration already satisfied. "
            "Draw the sentinel from the text THIS ticket adds, or the refresh is a no-op."
        )


def test_each_marker_is_text_this_change_added_rather_than_text_the_file_reused():
    """The same claim as the test above, measured in a way that can hold.

    **This test was written in the red phase as
    `test_each_marker_is_absent_from_the_role_body_as_it_stands_today`, seeding
    the agents and failing if the marker was in the seeded body.** That form
    cannot pass once the rules are written: `seed_builtin_agents` reads the
    CURRENT tree, so the body it writes IS the new text, and every valid marker
    is in it by construction. It measured the prompt's absence, not the marker's
    newness, and it was green only while there was nothing to refresh.

    The claim it was reaching for is in its own docstring: a marker must not be
    "a phrase the file happened to use elsewhere", because such a marker is
    already in every live row and gates the refresh on a satisfied condition.
    That is measurable without a live row: the sentinel occurs exactly ONCE in
    its own seed and in no other refreshed seed, and (next test) it is not one
    of the markers a previous migration already satisfied. A marker the file
    used before this change would appear twice — once where it already was, once
    where the new section repeats it.
    """
    seeds = {role_file: _seed(role_file) for _slug, role_file, _marker in _refreshes()}
    for slug, role_file, marker in _refreshes():
        assert seeds[role_file].count(marker) == 1, (
            f"{slug}: {marker!r} occurs {seeds[role_file].count(marker)} times in {role_file}. "
            "A sentinel the file already used is satisfied in every live row, so the refresh "
            "writes nothing. Pick one from the new section."
        )
        for other_file, other_seed in seeds.items():
            if other_file != role_file:
                assert marker not in other_seed, f"{slug}: {marker!r} is also in {other_file}"


# ---- it writes, once, and respects a person's edit ----------------------------------


def test_unedited_roles_are_refreshed_once(isolated_db):
    """The suite applies every migration twice; a second version bump is a defect."""
    with Session(isolated_db) as session:
        before = {
            slug: strip_role_marker(session, slug, marker) for slug, _, marker in _refreshes()
        }

    with isolated_db.begin() as conn:
        roles_migration.m_surface_record_roles(conn)
        roles_migration.m_surface_record_roles(conn)

    with Session(isolated_db) as session:
        for slug, _role_file, marker in _refreshes():
            agent = _agent(session, slug)
            assert marker in agent.role_body, slug
            assert agent.version == before[slug] + 1, slug


def test_a_hand_edited_role_is_reported_rather_than_overwritten(isolated_db, caplog):
    """R12: "reports a hand-edited row rather than overwriting it".

    Both halves. The edited row keeps its text — an operator's rewording is not
    this migration's to discard — and the WARNING is what tells somebody the
    stage will run without the change until they merge it by hand. A silent skip
    leaves a role permanently behind with nothing saying so.
    """
    ui_file, ui_marker = _marker_for(UI_DESIGN)
    _visual_file, visual_marker = _marker_for(VISUAL_QA)
    with Session(isolated_db) as session:
        strip_role_marker(session, UI_DESIGN, ui_marker, edited_by="jacob")
        strip_role_marker(session, VISUAL_QA, visual_marker)

    with caplog.at_level("WARNING"), isolated_db.begin() as conn:
        roles_migration.m_surface_record_roles(conn)

    with Session(isolated_db) as session:
        assert ui_marker not in _agent(session, UI_DESIGN).role_body
        assert visual_marker in _agent(session, VISUAL_QA).role_body, (
            "one hand-edited role must not stop the other refreshing"
        )
    assert "jacob" in caplog.text, caplog.text
    assert UI_DESIGN in caplog.text, caplog.text
    assert ui_file  # the seed the operator is being asked to merge, named in the test


def test_a_database_with_no_agent_tables_is_a_no_op(isolated_db):
    """Every migration guards its own changes; this one runs on a database that
    predates `studio_agents` and must not raise there."""
    with isolated_db.begin() as conn:
        conn.exec_driver_sql("DROP TABLE IF EXISTS studio_agent_versions")
        conn.exec_driver_sql("DROP TABLE IF EXISTS studio_agents")
    with isolated_db.begin() as conn:
        roles_migration.m_surface_record_roles(conn)


# ---- what the two seeds must actually say -------------------------------------------


def test_the_mode_section_comes_before_the_existing_three_decisions():
    """R12's ordering requirement, asserted by POSITION.

    "Before" is the whole of it: the survey's finding is that the same
    instruction inverts across modes ("quieter" on an operator surface means
    less colour and less motion, not a more restrained palette), so an output
    that decides the question, the action and the real data before naming the
    mode has already answered them in the wrong mode's terms.
    """
    _role_file, marker = _marker_for(UI_DESIGN)
    body = _seed(AGENTS[UI_DESIGN]["role_file"])

    assert EXISTING_HEADING in body, "the heading R12 positions the new section against"
    assert body.index(marker) < body.index(EXISTING_HEADING), (
        "the mode section must come before 'What the surface is for'"
    )


def test_the_ui_design_seed_states_the_four_word_closed_set():
    """All four words, so a seed that names only `operate` — the mode every
    loregarden surface is — fails. An agent told about one mode of four cannot
    name any other, and R4 then sends every output back."""
    body = _seed(AGENTS[UI_DESIGN]["role_file"]).lower()

    for mode in FOUR_MODES:
        assert mode in body, mode


def test_the_ui_design_seed_states_the_operate_restraint_and_what_it_does_not_lend():
    """R12 names both halves, and the second is the one a prompt drops.

    "type, palette, density, one signature move" without "never the layout, the
    navigation model or the controls" is permission with no limit, and the limit
    is the restraint.
    """
    body = _seed(AGENTS[UI_DESIGN]["role_file"]).lower()

    for lends in ("type", "palette", "density", "signature move"):
        assert lends in body, lends
    for never in ("layout", "navigation", "controls"):
        assert never in body, never
    assert "never" in body


def test_the_ui_design_seed_states_the_inversion_and_the_authority_bound():
    """R12: "that the same verb inverts across modes" and "the authority bound
    as a required answer"."""
    body = _seed(AGENTS[UI_DESIGN]["role_file"]).lower()

    assert "quieter" in body, "the inversion the survey measured, in its own word"
    assert "scoped_adaptation" in body
    assert "changes_global_system" in body


def test_the_visual_qa_seed_tells_the_lane_to_amend_the_record_rather_than_report_beside_it():
    """R12's second role. The lane's habit is a report of its own; the rule is
    that the as-built block goes ON the design record, through the one writer."""
    body = _seed(AGENTS[VISUAL_QA]["role_file"]).lower()

    assert "amend" in body
    assert "built_surface" in body


def test_the_visual_qa_seed_carries_the_buildability_test():
    """R12: "and to apply the buildability test".

    The surveyed words are the check a reviewer can actually apply: "a comp an
    engineer could not build from the platform's standard components is a
    picture of the tool, not the tool".
    """
    body = _seed(AGENTS[VISUAL_QA]["role_file"]).lower()

    assert "standard component" in body
