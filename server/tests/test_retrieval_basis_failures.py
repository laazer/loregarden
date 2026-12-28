"""`RetrievalBasis.failures`, and a `partial` nobody can assert by hand
(lg-code-knowledge-1146, criterion 3).

Provable with no `Session`, like the rest of `test_retrieval_basis.py`: this
module is pure policy, and the import-purity test next door
(`test_the_module_imports_only_the_domain_enums`) is what keeps it so — the
failures map reuses `MemoryStoreKind`, which is already in the one package
this module may import.

The whole point of the criterion is the word DERIVED. A `partial: bool = False`
constructor argument would pass a test that sets it and reads it back, and
would let a producer report a complete answer over a failures map with two
entries in it — one field disagreeing with the other, which is the class of
defect `RetrievalBasis` was written against in the first place.
"""

from __future__ import annotations

import json

import pytest
from loregarden.models.domain.enums import MemoryStoreKind, MemoryStoreState
from loregarden.services.retrieval_basis import RetrievalBasis

#: A reason value the tests pass through. The enum it belongs to is the
#: implementer's to name (see the test-design artifact's spec gaps); these
#: tests therefore only ever require that a reason be a closed member, and
#: reuse one the producer itself defines through `_a_reason()`.
_LEGS = {MemoryStoreKind.GRAPH.value: MemoryStoreState.ERRORED}


def _basis(**kw) -> RetrievalBasis:
    fields = {
        "corpus_total": 4,
        "scanned": 4,
        "not_examined": 0,
        "legs": dict(_LEGS),
    }
    fields.update(kw)
    return RetrievalBasis(**fields)


def _a_reason():
    """One member of whatever closed vocabulary the implementer chose.

    Read off the type annotation rather than imported by name, so these tests
    do not become the only reader of a name they invented. A `failures` field
    whose value type is not an enum fails here, which is the point.
    """
    from enum import Enum

    import loregarden.services.retrieval_basis as module

    candidates = [
        obj
        for obj in vars(module).values()
        if isinstance(obj, type) and issubclass(obj, Enum) and obj is not MemoryStoreState
    ]
    for enum_type in candidates:
        members = list(enum_type)
        if members:
            return members[0]
    pytest.fail(
        "no closed failure-reason vocabulary is reachable from retrieval_basis; "
        "criterion 3 requires `failures` to map MemoryStoreKind to a closed "
        "typed reason, so the enum must be importable from the module that "
        "declares the field"
    )


# --- the default, and the derivation ---------------------------------------


def test_failures_defaults_to_empty_and_partial_is_false():
    basis = _basis()
    assert dict(basis.failures) == {}
    assert basis.partial is False


def test_one_failure_makes_the_answer_partial():
    basis = _basis(failures={MemoryStoreKind.GRAPH: _a_reason()})
    assert basis.partial is True


def test_partial_is_not_a_constructor_argument():
    """The criterion's load-bearing refusal.

    `partial` cannot be *set*, so it cannot be set wrong. A dataclass gains the
    keyword the moment somebody adds the field, so this is the test that stops
    the derived property quietly becoming a second stored fact.
    """
    with pytest.raises(TypeError):
        _basis(partial=True)


def test_partial_cannot_be_assigned_after_construction():
    """Mutation killed: a property with a setter, or a plain attribute.

    `object.__setattr__` is already used inside `__post_init__`, so a frozen
    dataclass is not by itself proof that a caller cannot write this one.
    """
    basis = _basis(failures={MemoryStoreKind.GRAPH: _a_reason()})
    with pytest.raises((AttributeError, TypeError)):
        basis.partial = False  # type: ignore[misc]


def test_partial_tracks_the_map_rather_than_being_sampled_once():
    """Derived means derived FROM the map, for every map.

    A `partial` computed from something adjacent — a non-READ leg state, say —
    agrees with `bool(failures)` on the two cases above and disagrees here: a
    leg can be UNCONFIGURED, which is not a failure to read.
    """
    unconfigured = _basis(legs={MemoryStoreKind.GRAPH.value: MemoryStoreState.UNCONFIGURED})
    assert unconfigured.partial is False, (
        "an unconfigured store is not a degraded read; nothing failed"
    )


# --- the closed key set -----------------------------------------------------


@pytest.mark.parametrize(
    "key",
    ["graph", "", "GRAPH", "obsidian"],
    ids=["value-not-member", "empty", "upper", "not-a-store-at-all"],
)
def test_a_key_outside_memory_store_kind_is_refused(key):
    """`MemoryStoreKind` mixes in `str`, so `"graph"` compares EQUAL to the
    member. The existing `legs` check already refuses a bare string by TYPE for
    exactly this reason, and `failures` has to refuse it the same way or a
    second spelling of the store vocabulary slips through an equality check.
    """
    with pytest.raises((TypeError, ValueError)):
        _basis(failures={key: _a_reason()})


def test_the_failures_map_is_frozen_against_a_later_writer():
    """`legs`, `dropped_terms` and `reductions` are each wrapped in a
    `MappingProxyType` in `__post_init__`. A plain dict here is a producer that
    can add a leg after the derivation everything downstream read.
    """
    basis = _basis(failures={MemoryStoreKind.GRAPH: _a_reason()})
    with pytest.raises(TypeError):
        basis.failures[MemoryStoreKind.VAULT] = _a_reason()  # type: ignore[index]


# --- the wire shape ---------------------------------------------------------


def test_as_dict_omits_failures_when_there_are_none():
    """Presence IS the signal, in the criterion's own words. An always-present
    `"failures": {}` is a key every reply carries and no reader can branch on
    without also knowing to test its truthiness."""
    assert "failures" not in _basis().as_dict()


def test_as_dict_emits_the_reason_as_a_plain_json_string():
    """`as_dict()` is `json.dumps`'d with no encoder, and the `legs` entry
    beside it already emits `state.value`. A reason emitted as the enum member
    survives `json.dumps` only because these enums mix in `str` — which is the
    kind of accident that breaks the day the vocabulary stops being a StrEnum.
    """
    reason = _a_reason()
    emitted = _basis(failures={MemoryStoreKind.GRAPH: reason}).as_dict()
    assert emitted["failures"] == {MemoryStoreKind.GRAPH.value: reason.value}
    round_tripped = json.loads(json.dumps(emitted))
    assert round_tripped["failures"] == emitted["failures"]
    assert type(next(iter(round_tripped["failures"]))) is str
    assert type(next(iter(round_tripped["failures"].values()))) is str
