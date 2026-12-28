"""The row type lives beside the function whose keywords it feeds, and cannot drift from it.

`RoleRefresh` exists so the twenty-two `refresh_role_from_seed` callers answer
"what does this migration refresh, and from where" in one shape, and so the
behavioural seed guard (`tests/test_migration_seed_dir.py`) can read a row
instead of normalising four container shapes and dropping the rows it cannot
parse. That drop is the live defect: `type_checks_at_the_boundary` exports a
table today and is still absent from the behavioural map, because its rows put
a frozenset where every other module puts the marker.

Nothing here touches a database or runs a migration: the row type is a value,
and its contract is its field names, their order, and the one default.
"""

from __future__ import annotations

import inspect

import pytest
from loregarden.db.migrations_role_refresh import RoleRefresh, refresh_role_from_seed

#: The triple, in order. Spelled here rather than derived, because this IS the
#: contract every caller and the guard read positionally and by name.
EXPECTED_FIELDS = ("role_file", "marker", "superseded_bodies")


def _keyword_parameters() -> dict[str, inspect.Parameter]:
    """`refresh_role_from_seed`'s keyword parameters, read from its signature.

    Read, never restated: a test that spelled the keywords again would pass
    after someone renamed one of them, which is the drift this guards.
    """
    return {
        name: parameter
        for name, parameter in inspect.signature(refresh_role_from_seed).parameters.items()
        if parameter.kind is inspect.Parameter.KEYWORD_ONLY
    }


def test_the_row_carries_exactly_the_triple_in_order():
    """AC1. Mutant: name the fields right and order them wrong.

    Callers build rows positionally (`RoleRefresh("agents/x.md", MARKER)`), so
    an order swap is a silent reversal of file and marker, not a type error.
    Tuple equality on `_fields` is what fails on it; a set comparison would not.
    """
    assert RoleRefresh._fields == EXPECTED_FIELDS


def test_the_row_is_a_namedtuple_and_not_merely_an_object_with_those_attributes():
    """AC1. Mutant: ship a dataclass or a plain class with the same attributes.

    The guard reads rows by attribute, so a dataclass would pass every other
    assertion here; the criterion says NamedTuple, and the callers' positional
    construction depends on it.
    """
    assert issubclass(RoleRefresh, tuple)
    row = RoleRefresh("agents/x.md", "## marker")
    assert row[0] == row.role_file
    assert row[1] == row.marker
    assert tuple(row) == ("agents/x.md", "## marker", frozenset())


def test_superseded_bodies_defaults_to_an_empty_frozenset_and_nothing_else_defaults():
    """AC1. Mutant: default it to `set()`, `()` or `None`.

    `frozenset() == set()` is TRUE, so an equality assertion alone passes a
    mutable default — which `refresh_role_from_seed` would then hash-test
    against, and which one caller could mutate for every other. The type is
    checked, not just the value.

    The other two fields must have NO default: a row missing its role file or
    its marker is a migration refreshing nothing, and should be a TypeError at
    import rather than a refresh that silently does not write.
    """
    row = RoleRefresh("agents/x.md", "## marker")

    assert row.superseded_bodies == frozenset()
    assert type(row.superseded_bodies) is frozenset, (
        f"the default is {type(row.superseded_bodies).__name__}, not frozenset; "
        "a set() default compares equal to frozenset() and would pass an equality check"
    )
    assert RoleRefresh._field_defaults == {"superseded_bodies": frozenset()}

    with pytest.raises(TypeError):
        RoleRefresh("agents/x.md")  # type: ignore[call-arg]


def test_every_field_is_a_keyword_of_the_function_the_row_feeds():
    """AC1. The two cannot drift: the field names are read off
    `refresh_role_from_seed`'s signature, not restated.

    Mutant: assert the reverse inclusion instead (every keyword is a field).
    That would hold for a row type that also carried `migration_id` and `slug`
    — which it must not: `slug` is the dict key and `migration_id` is the
    module's own constant, so putting either in the row makes two sources of
    truth. Both directions are asserted, and the non-field keywords are named.
    """
    keywords = _keyword_parameters()

    for field in RoleRefresh._fields:
        assert field in keywords, (
            f"{field!r} is not a keyword parameter of refresh_role_from_seed "
            f"(it takes {sorted(keywords)}), so a caller cannot pass the row through by name"
        )
    assert set(keywords) - set(RoleRefresh._fields) == {"migration_id", "slug"}, (
        "refresh_role_from_seed's keywords beyond the row are exactly the two the row "
        "deliberately does not carry: the slug is the table's key and migration_id is the "
        f"module's own constant. It now takes {sorted(keywords)}"
    )


def test_the_rows_optionality_matches_the_functions_optionality():
    """AC1. Mutant: give `marker` a default on the row.

    `refresh_role_from_seed` requires `marker` and defaults
    `superseded_bodies`; a row that defaulted `marker` could be built empty and
    passed straight in, and the refresh would then no-op on every body
    (`"" in body` is always true) without raising.
    """
    keywords = _keyword_parameters()
    row_defaults = RoleRefresh._field_defaults

    for field in RoleRefresh._fields:
        function_has_default = keywords[field].default is not inspect.Parameter.empty
        assert (field in row_defaults) == function_has_default, (
            f"{field!r} is optional on one of the two and required on the other: "
            f"row default={field in row_defaults}, function default={function_has_default}"
        )


def test_rows_with_the_same_values_are_equal_and_hashable():
    """Determinism, and what the guard relies on: the same table read twice
    yields the same rows, and a row can go in a set when a test dedupes them."""
    first = RoleRefresh("agents/x.md", "## marker", frozenset({"abc"}))
    second = RoleRefresh("agents/x.md", "## marker", frozenset({"abc"}))

    assert first == second
    assert len({first, second}) == 1
    assert first != RoleRefresh("agents/x.md", "## other", frozenset({"abc"}))
