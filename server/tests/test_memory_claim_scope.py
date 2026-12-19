"""One spelling of the foreign-claim reason, shared by both recall paths.

lg-carry-product-3288, AC9-D2 and AC10. The pull path
(`mcp/memory_tools.py::_annotate_search`) already refuses to grade a foreign
anchored claim against this checkout and says why; the push path
(`agents/inherited_wisdom.py::_groundings`) now has to say the same thing.

Two spellings of one sentence is the defect this file exists to prevent: the
next reader cannot tell whether the difference means anything. So the
sentence moves to one shared home, both callers are migrated, and no
re-export wrapper is left behind at either old site — compatibility posture
`internal`.

The sentence's text must be BYTE-IDENTICAL across the move. It is prose a
reader acts on, not a key anything compares, so a one-character change breaks
the pull path silently; that is what AC10's four untouched suites are the
check on, and what `_THE_REASON` below is the check on here.
"""

from __future__ import annotations

import ast
from pathlib import Path

import loregarden
from loregarden.mcp import memory_tools
from loregarden.services import memory_agent_search
from loregarden.services.memory_claim_scope import foreign_claim_reason
from loregarden.services.memory_scope import scope_readiness

#: Byte-for-byte what `mcp/memory_tools.py::_foreign_claim_reason` returned
#: before the extraction, with the slug substituted. Pinned as a literal
#: rather than imported from the thing under test, which would assert nothing.
_THE_REASON = (
    "this claim belongs to workspace init-tinkercg-build-1, so its anchors name symbols in "
    "that workspace's checkout rather than this one; grading them here would assert a "
    "deletion nobody observed"
)

#: A clause of the sentence that appears in no docstring, used to count how
#: many copies of it exist. Deliberately a clause rather than the whole
#: sentence: a second copy with one word changed elsewhere is the failure, and
#: it would still carry this. The neighbouring prose in `memory_tools` and
#: `symbol_map_enums` says "asserting"/"asserts a deletion nobody observed",
#: which this does not match.
_CLAUSE = "grading them here would assert a deletion nobody observed"


def _production_sources() -> list[Path]:
    return list((Path(loregarden.__file__).parent).rglob("*.py"))


def _string_constants(path: Path) -> list[str]:
    """Every string literal in a module, implicit concatenation already joined.

    Read through the AST rather than with a substring search over the source:
    the sentence is written as adjacent literals across source lines, so a
    reflow of the same bytes would make a raw `in source` check lie in either
    direction. `ast` joins adjacent literals and walks into f-strings, so the
    clause is one constant however it is laid out.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        if isinstance(node.value, str)
    ]


def test_the_reason_sentence_is_unchanged_by_the_move():
    """AC9-D2 / AC10. The extraction may not improve the wording; a shorter
    reason for the briefing was considered and rejected (it is rendered
    nowhere — UNVERIFIABLE is silent — so length costs nothing and divergence
    costs a reader)."""
    assert foreign_claim_reason("init-tinkercg-build-1") == _THE_REASON


def test_the_reason_names_whichever_workspace_it_is_given():
    """A reader told only "unverifiable" cannot go and look. The slug is the
    whole point of the sentence."""
    assert "kb-other" in foreign_claim_reason("kb-other")
    assert "init-tinkercg-build-1" not in foreign_claim_reason("kb-other")


def test_exactly_one_copy_of_the_sentence_exists_in_the_tree():
    """AC9-D2's "no second copy". Counted over production sources rather
    than asserted of the two call sites, so a third path written later reds a
    test instead of quietly adding a third spelling."""
    carriers = sorted(
        path.name
        for path in _production_sources()
        if any(_CLAUSE in literal for literal in _string_constants(path))
    )

    assert carriers == ["memory_claim_scope.py"]


def test_no_re_export_wrapper_is_left_at_the_old_site():
    """AC9-D2's last clause, and the posture's own rule: break the interface
    and migrate every caller, rather than leaving a shim so one caller need
    not be touched. A wrapper is a second name for one function, which is the
    same reader problem one indirection further away."""
    assert not hasattr(memory_tools, "_foreign_claim_reason")
    assert not hasattr(memory_tools, "foreign_claim_reason")


def test_the_scope_readiness_union_moved_out_of_its_private_home():
    """AC10's other half. `_scope_readiness` is reached from a second module
    once the push path fans out; reaching through an underscore from another
    module is the quieter option and the wrong one, as
    `AgentMemoryService.graph_for_workspace`'s own docstring records."""
    assert not hasattr(memory_agent_search, "_scope_readiness")
    assert callable(scope_readiness)


def test_the_readiness_union_reports_read_when_any_workspace_in_scope_was_read():
    """The behaviour the move must preserve. A basis reporting UNCONFIGURED
    beside hits that came out of a real store tells the agent nothing was
    read; a union collapsing to "READ when the scope is non-empty" reports a
    store nobody has."""
    from loregarden.models.domain.enums import MemoryStoreKind, MemoryStoreState

    unconfigured = {MemoryStoreKind.GRAPH: MemoryStoreState.UNCONFIGURED}
    read = {MemoryStoreKind.GRAPH: MemoryStoreState.READ}

    assert scope_readiness([unconfigured, read])[MemoryStoreKind.GRAPH] is MemoryStoreState.READ
    assert (
        scope_readiness([unconfigured, unconfigured])[MemoryStoreKind.GRAPH]
        is MemoryStoreState.UNCONFIGURED
    )
