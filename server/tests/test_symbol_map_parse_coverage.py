"""The symbol map's read path ships its parse completeness with its rows.

Ticket lg-code-knowledge-1335, AC5 and AC6. The reference finding is sibling
asymmetry inside one repository: the per-file layer carries the partial-parse
flag (`extract.py` puts `ParseStatus` on every `FileExtraction`, `store.py`
persists it, `BuildReport` counts `parse_failures`) and the read layer does
not. So `definitions_for('foo')` returns `[]` under `Freshness.MATCHES` while
N files in scope failed to parse — a reassuring false, which is the
`ts_node_is_error` trap in the layer that reads rather than the layer that
writes.

Its own module rather than more of `test_symbol_map.py`: that file is at
2374 lines against the organization gate's 2500-line cap for tests, and two
open siblings (1146, 1149, 1334) are editing `store.py` and `freshness.py`.
Every repository comes from a fixture in `tests/symbol_map_repos.py`, for the
reason stated there — a broken setup inside a test body fails in the call
phase and is indistinguishable from a healthy failure.

Red until the implement stage: `ParseCoverage`, `UnparsedFile` and
`unparsed_files` do not exist, so this module is a collection error today.
"""

from __future__ import annotations

import ast
import functools
from pathlib import Path

import pytest
from loregarden.models.domain import Freshness, ParseStatus, SourceLanguage, Workspace
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.symbol_map import (
    ParseCoverage,
    UnparsedFile,
    build_symbol_map,
    definitions_for,
    map_status,
    outline_for,
    suggest_names,
    unparsed_files,
)
from loregarden.services.symbol_map import __all__ as PACKAGE_SURFACE
from loregarden.services.symbol_map.freshness import MapStatus
from sqlmodel import Session
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.symbol_map_repos import (  # noqa: F401 - fixtures resolved by name
    clean_repo_fixture,
    empty_tree_repo_fixture,
    one_failure_repo_fixture,
    other_workspace_fixture,
    session_fixture,
    workspace_fixture,
)

_SOURCE_ROOT = OWN_CHECKOUT_ROOT / "server" / "loregarden"
_PACKAGE = "services/symbol_map"


# --------------------------------------------------------------------------
# AC5 — `ParseCoverage` as a value: separate counts, checked arithmetic, and
# `None` on an arm where nothing was measured.
# --------------------------------------------------------------------------


def test_the_four_counts_are_four_fields():
    """AC5. `ParseStatus` already says "we do not read this kind" and "we could
    not read it" are different facts; one counter for both hides whichever is
    smaller, and a single `files_in_scope` would say the scope was examined.
    """
    coverage = ParseCoverage(files_in_scope=3, parsed=1, unsupported=1, parse_failed=1)

    assert (coverage.files_in_scope, coverage.parsed) == (3, 1)
    assert (coverage.unsupported, coverage.parse_failed) == (1, 1)


def test_it_is_frozen():
    """A value, not a mutable report a later layer can top up."""
    coverage = ParseCoverage(files_in_scope=1, parsed=1, unsupported=0, parse_failed=0)

    with pytest.raises((AttributeError, TypeError)):
        coverage.parse_failed = 7  # type: ignore[misc]


def test_arithmetic_that_cannot_be_true_is_refused_at_construction():
    """AC5. Checked the way `RetrievalBasis.__post_init__` does.

    The failure mode this is built against is its own: a coverage value that
    becomes a new confident lie. A total that does not equal its parts passes
    every renderer and every consumer.
    """
    with pytest.raises(ValueError):
        ParseCoverage(files_in_scope=10, parsed=1, unsupported=1, parse_failed=1)


@pytest.mark.parametrize(
    "counts",
    [
        {"files_in_scope": -1, "parsed": 0, "unsupported": 0, "parse_failed": 0},
        {"files_in_scope": 1, "parsed": -1, "unsupported": 1, "parse_failed": 1},
        {"files_in_scope": 0, "parsed": 1, "unsupported": -1, "parse_failed": 0},
        {"files_in_scope": 0, "parsed": 1, "unsupported": 0, "parse_failed": -1},
    ],
)
def test_a_negative_count_is_refused(counts: dict[str, int]):
    """Each of the four, separately.

    Written out rather than tested once: a guard that only checked
    `files_in_scope` would pass a single-case test, and the last two rows sum
    correctly — so the arithmetic check above cannot catch them.
    """
    with pytest.raises(ValueError):
        ParseCoverage(**counts)


def test_nothing_measured_is_every_count_none_rather_than_every_count_zero():
    """AC5. `None` — never 0 — on an arm where nothing was measured.

    0 says "we looked and there were none"; None says "nobody looked". This is
    the same distinction `RetrievalBasis.exported_into_store` makes.
    """
    coverage = ParseCoverage(files_in_scope=None, parsed=None, unsupported=None, parse_failed=None)

    assert coverage.files_in_scope is None
    assert coverage.parsed is None
    assert coverage.unsupported is None
    assert coverage.parse_failed is None


def test_a_half_measured_coverage_is_refused():
    """Kills the mutant that lets one field go None beside three numbers.

    The arithmetic cannot be checked across a None, so a mixed value is a
    total that nothing verified wearing the shape of one that was. A
    `files_in_scope` of 3 beside a `parse_failed` of None is read by every
    consumer as "3 files, no failures".
    """
    with pytest.raises(ValueError):
        ParseCoverage(files_in_scope=3, parsed=1, unsupported=1, parse_failed=None)
    with pytest.raises(ValueError):
        ParseCoverage(files_in_scope=None, parsed=1, unsupported=1, parse_failed=1)


def test_an_all_zero_coverage_is_legal_and_is_not_the_unmeasured_one():
    """A repository with a commit and no tracked files measured zero of each.

    `empty_tree_repo` is that shape and it is not exotic — it is every
    repository on its first day. It must be constructible and must not be
    equal to the arm where nobody looked.
    """
    measured = ParseCoverage(files_in_scope=0, parsed=0, unsupported=0, parse_failed=0)
    unmeasured = ParseCoverage(
        files_in_scope=None, parsed=None, unsupported=None, parse_failed=None
    )

    assert measured != unmeasured
    assert measured.parse_failed == 0
    assert unmeasured.parse_failed is None


# --------------------------------------------------------------------------
# AC3's pair, created by AC5: self-scoped vs container-scoped.
# --------------------------------------------------------------------------


def test_the_container_predicate_answers_about_the_scope_not_about_a_row():
    """AC3/AC5. "This scope contains a file that failed to parse".

    The reference trap is `ts_node_is_error` returning False at every node —
    root included — of a tree whose only defect is a MISSING token. The
    container-scoped answer must be True while every individual thing in the
    answer is fine.
    """
    broken = ParseCoverage(files_in_scope=3, parsed=1, unsupported=1, parse_failed=1)
    whole = ParseCoverage(files_in_scope=2, parsed=1, unsupported=1, parse_failed=0)

    assert broken.scope_has_parse_failure is True
    assert whole.scope_has_parse_failure is False


def test_the_container_predicate_does_not_claim_false_when_nobody_measured():
    """The arm that makes this predicate honest.

    `False` from an unmeasured coverage is exactly the reassuring false this
    ticket exists to remove: it would say "nothing in scope failed" about a
    scope nobody looked at. `None` is the only answer the data supports.
    """
    unmeasured = ParseCoverage(
        files_in_scope=None, parsed=None, unsupported=None, parse_failed=None
    )

    assert unmeasured.scope_has_parse_failure is None
    assert unmeasured.scope_has_parse_failure is not False


def test_unsupported_files_alone_are_not_a_parse_failure():
    """Kills the mutant that answers "anything was not parsed".

    A tree of Python plus a README has one unsupported file and no defect.
    Collapsing the two is the single-counter mistake `ParseStatus` already
    refuses, re-made one layer up.
    """
    coverage = ParseCoverage(files_in_scope=2, parsed=1, unsupported=1, parse_failed=0)

    assert coverage.scope_has_parse_failure is False


# --------------------------------------------------------------------------
# AC5 — `MapStatus` carries it, at all four construction sites, with no
# default.
# --------------------------------------------------------------------------


def test_map_status_cannot_be_constructed_without_deciding_coverage():
    """AC5. The field has no default.

    Named risk 3 on this ticket: adding `ParseCoverage` with a default would
    let the no-partition arm silently claim complete coverage — a confident
    lie that passes its own tests. The only mechanical guard is that the
    constructor refuses.
    """
    with pytest.raises(TypeError):
        MapStatus(  # type: ignore[call-arg]
            freshness=Freshness.NO_PARTITION,
            age_ms=0,
            files_behind=0,
            build_progress=None,
        )


def test_the_no_partition_arm_reports_every_count_as_none(session: Session, tmp_path: Path):
    """AC5's third named test. Nothing was built, so nothing was measured.

    A workspace with no partition for this checkout: the status is
    NO_PARTITION, and a coverage of four zeros here would claim a complete
    index over a repository that was never indexed.
    """
    workspace = Workspace(slug="no-partition", name="no-partition", repo_path="")
    session.add(workspace)
    session.commit()

    status = map_status(session, workspace.id, tmp_path)

    assert status.freshness is Freshness.NO_PARTITION
    assert status.coverage.files_in_scope is None
    assert status.coverage.parsed is None
    assert status.coverage.unsupported is None
    assert status.coverage.parse_failed is None


def test_the_matches_arm_carries_the_coverage_of_the_set_it_searched(
    session: Session, workspace: Workspace, one_failure_repo: Path
):
    """AC5. The fresh path reports real counts, not a stand-in for "fresh"."""
    build_symbol_map(session, workspace.id, one_failure_repo)

    status = map_status(session, workspace.id, one_failure_repo)

    assert status.freshness is Freshness.MATCHES
    assert status.coverage == ParseCoverage(
        files_in_scope=3, parsed=1, unsupported=1, parse_failed=1
    )


def test_a_stale_map_still_reports_the_coverage_of_what_it_indexed(
    session: Session, workspace: Workspace, one_failure_repo: Path
):
    """The mismatch arm. A sha mismatch is a statement about freshness, not
    about parse coverage, and the two must not be conflated: the rows the
    index holds were parsed or not parsed whatever the tree has since done.
    """
    build_symbol_map(session, workspace.id, one_failure_repo)
    (one_failure_repo / "neighbour.py").write_text("def also_here():\n    return 3\n")
    run_git(["add", "-A"], cwd=one_failure_repo, check=True, capture_output=True, text=True)
    run_git(
        ["commit", "-q", "-m", "edit"],
        cwd=one_failure_repo,
        check=True,
        capture_output=True,
        text=True,
    )

    status = map_status(session, workspace.id, one_failure_repo)

    assert status.freshness is Freshness.SHA_MISMATCH
    assert status.coverage.parse_failed == 1


def test_coverage_describes_the_indexed_set_and_files_behind_describes_the_rest(
    session: Session, workspace: Workspace, one_failure_repo: Path
):
    """AC5. The two numbers must not be conflated in prose or in the type.

    `files_in_scope` is what the index describes; `files_behind` is what it
    does not. A mutant that folded the lag into `files_in_scope` would make
    the arithmetic check fail — which is why the check exists — but one that
    folded it into `parse_failed` would not, and would report a file nobody
    tried to parse as one that failed.
    """
    build_symbol_map(session, workspace.id, one_failure_repo)
    (one_failure_repo / "added.py").write_text("def added():\n    return 1\n")
    run_git(["add", "-A"], cwd=one_failure_repo, check=True, capture_output=True, text=True)
    run_git(
        ["commit", "-q", "-m", "add a file"],
        cwd=one_failure_repo,
        check=True,
        capture_output=True,
        text=True,
    )

    status = map_status(session, workspace.id, one_failure_repo)

    assert status.files_behind == 1
    assert status.coverage.files_in_scope == 3
    assert status.coverage.parse_failed == 1


# --------------------------------------------------------------------------
# AC2's symbol-map site: `build_progress` is `float | None`.
# --------------------------------------------------------------------------


def test_a_partition_that_indexed_nothing_has_no_build_progress(
    session: Session, workspace: Workspace, empty_tree_repo: Path
):
    """AC2. `freshness.py:179`'s `else 1.0` becomes `None`.

    The old answer was a fully-built index for a repository that indexed
    nothing — 100% of zero — and the comment acknowledged the zero denominator
    and picked 1.0 anyway. The tree is edited after the build so the verdict
    is a mismatch, which is the only arm that computes the ratio at all.
    """
    build_symbol_map(session, workspace.id, empty_tree_repo)
    run_git(
        ["commit", "-q", "--allow-empty", "-m", "another empty commit"],
        cwd=empty_tree_repo,
        check=True,
        capture_output=True,
        text=True,
    )

    status = map_status(session, workspace.id, empty_tree_repo)

    assert status.freshness is Freshness.SHA_MISMATCH
    assert status.build_progress is None
    assert status.build_progress != 1.0
    assert status.build_progress != 0


def test_a_real_build_progress_is_still_a_number(
    session: Session, workspace: Workspace, one_failure_repo: Path
):
    """The control: a measurable ratio must not go None with the arm above."""
    build_symbol_map(session, workspace.id, one_failure_repo)
    (one_failure_repo / "added.py").write_text("def added():\n    return 1\n")
    run_git(["add", "-A"], cwd=one_failure_repo, check=True, capture_output=True, text=True)
    run_git(
        ["commit", "-q", "-m", "add a file"],
        cwd=one_failure_repo,
        check=True,
        capture_output=True,
        text=True,
    )

    status = map_status(session, workspace.id, one_failure_repo)

    assert status.build_progress == 0.75


# --------------------------------------------------------------------------
# AC5 — every reader ships coverage beside its rows, and the rows are still
# returned.
# --------------------------------------------------------------------------


def test_an_empty_lookup_names_the_parse_failure_that_explains_it(
    session: Session, workspace: Workspace, one_failure_repo: Path
):
    """AC5's first named test, and this ticket's spine.

    `only_in_the_broken_file` is defined in the file `ast.parse` refused, so
    it is in no row of the map. The old answer was `[]` under
    `Freshness.MATCHES`: an honest-looking NOT FOUND over an index that is
    missing a file. The rows are still empty — partial data alongside the
    flag, never instead of it — and the status now says why.
    """
    build_symbol_map(session, workspace.id, one_failure_repo)

    answer = definitions_for(session, workspace.id, one_failure_repo, "only_in_the_broken_file")

    assert answer.rows == []
    assert answer.status.freshness is Freshness.MATCHES
    assert answer.status.coverage.parse_failed == 1
    assert answer.status.coverage.scope_has_parse_failure is True


def test_the_same_empty_lookup_over_a_clean_tree_names_zero(
    session: Session, workspace: Workspace, clean_repo: Path
):
    """AC5's second named test, and what makes the first one mean anything.

    Without this, a coverage value hardcoded to `parse_failed=1` passes. A
    genuine NOT FOUND must be distinguishable from a NOT FOUND standing on a
    file nothing could read.
    """
    build_symbol_map(session, workspace.id, clean_repo)

    answer = definitions_for(session, workspace.id, clean_repo, "only_in_the_broken_file")

    assert answer.rows == []
    assert answer.status.freshness is Freshness.MATCHES
    assert answer.status.coverage.parse_failed == 0
    assert answer.status.coverage.scope_has_parse_failure is False


def test_rows_arrive_with_the_incompleteness_of_the_index_behind_them(
    session: Session, workspace: Workspace, one_failure_repo: Path
):
    """AC5. The flag rides in the same value as the rows.

    `also_here` is defined only in the file that parsed, so the answer is a
    real row — and the scope it came from is still missing a file. A consumer
    reading only `rows` would have no way to learn that, and a `map_status()`
    the caller is trusted to call separately is a convention rather than a
    contract.
    """
    build_symbol_map(session, workspace.id, one_failure_repo)

    answer = definitions_for(session, workspace.id, one_failure_repo, "also_here")

    assert [row.path for row in answer.rows] == ["neighbour.py"]
    assert answer.status.coverage.scope_has_parse_failure is True


@pytest.mark.parametrize("reader", ["definitions_for", "outline_for", "suggest_names"])
def test_no_reader_returns_rows_without_coverage(
    session: Session, workspace: Workspace, one_failure_repo: Path, reader: str
):
    """AC5. "No reader returns rows without coverage."

    Parametrized over the three row-returning readers rather than asserted of
    one: AC5's named tests all use `definitions_for`, so an implementation
    that threaded coverage through that reader alone would satisfy them and
    leave `outline_for` and `suggest_names` answering with the old value.
    """
    build_symbol_map(session, workspace.id, one_failure_repo)
    call = {
        "definitions_for": lambda: definitions_for(
            session, workspace.id, one_failure_repo, "also_here"
        ),
        "outline_for": lambda: outline_for(session, workspace.id, one_failure_repo, "neighbour.py"),
        "suggest_names": lambda: suggest_names(session, workspace.id, one_failure_repo, "also_her"),
    }[reader]

    answer = call()

    assert answer.rows
    assert answer.status.coverage.parse_failed == 1


@pytest.mark.parametrize("reader", ["definitions_for", "outline_for", "suggest_names"])
def test_a_reader_with_no_partition_reports_unmeasured_coverage(
    session: Session, other_workspace: Workspace, one_failure_repo: Path, reader: str
):
    """The cold arm of each reader, which returns early before any count.

    This is where a `MapStatus` field default would do its damage: the early
    return would inherit whatever the default said, and the three readers
    would claim a complete index for a workspace that has never built one.
    """
    call = {
        "definitions_for": lambda: definitions_for(
            session, other_workspace.id, one_failure_repo, "also_here"
        ),
        "outline_for": lambda: outline_for(
            session, other_workspace.id, one_failure_repo, "neighbour.py"
        ),
        "suggest_names": lambda: suggest_names(
            session, other_workspace.id, one_failure_repo, "also_her"
        ),
    }[reader]

    answer = call()

    assert answer.rows == []
    assert answer.status.freshness is Freshness.NO_PARTITION
    assert answer.status.coverage.parse_failed is None


def test_one_workspaces_parse_failures_are_not_anothers(
    session: Session,
    workspace: Workspace,
    other_workspace: Workspace,
    one_failure_repo: Path,
    clean_repo: Path,
):
    """Coverage is per partition, not per process.

    A module-level cache, or a count taken over `SymbolMapFile` without the
    partition predicate, would report the broken tree's failure against the
    clean one. Both are built in the same session so the wrong-scope mutant is
    reachable.
    """
    build_symbol_map(session, workspace.id, one_failure_repo)
    build_symbol_map(session, other_workspace.id, clean_repo)

    broken = map_status(session, workspace.id, one_failure_repo)
    whole = map_status(session, other_workspace.id, clean_repo)

    assert broken.coverage.parse_failed == 1
    assert whole.coverage.parse_failed == 0


# --------------------------------------------------------------------------
# AC6 — we provide the enumeration rather than making every caller walk.
# --------------------------------------------------------------------------


def test_the_defect_list_arrives_with_its_own_status(
    session: Session, workspace: Workspace, one_failure_repo: Path
):
    """AC6's first named test.

    `unparsed_files` returns a `MapRead`, like every other reader, so the
    enumeration carries the freshness and the coverage of the index it was
    read from. A bare list would be the one surface in the package a caller
    could trust without being told whether to.
    """
    build_symbol_map(session, workspace.id, one_failure_repo)

    answer = unparsed_files(session, workspace.id, one_failure_repo)

    assert answer.status.freshness is Freshness.MATCHES
    assert answer.status.coverage.parse_failed == 1
    by_path = {row.path: row for row in answer.rows}
    assert set(by_path) == {"broken.py", "README.md"}
    assert by_path["broken.py"].parse_status is ParseStatus.PARSE_FAILED
    assert by_path["broken.py"].language is SourceLanguage.PYTHON
    assert by_path["broken.py"].parse_error != ""
    assert by_path["README.md"].parse_status is ParseStatus.UNSUPPORTED_LANGUAGE


def test_the_self_scoped_predicate_separates_the_two_reasons_a_file_has_no_symbols(
    session: Session, workspace: Workspace, one_failure_repo: Path
):
    """AC3's self-scoped half of the pair this change creates.

    "This one file failed to parse" is a different question from "this scope
    contains one that did", and both are true here. A README that was never
    opened is not a defect; a `.py` that `ast.parse` refused is.
    """
    build_symbol_map(session, workspace.id, one_failure_repo)

    rows = {row.path: row for row in unparsed_files(session, workspace.id, one_failure_repo).rows}

    assert rows["broken.py"].is_parse_failure is True
    assert rows["README.md"].is_parse_failure is False


def test_the_enumeration_is_ordered_so_two_reads_agree(
    session: Session, workspace: Workspace, one_failure_repo: Path
):
    """Determinism. Two calls over one index return the same list.

    Every other reader in this package sorts explicitly; an unordered
    enumeration would be a flake the first time SQLite picked a different
    plan, and a diff of two reports would show phantom changes.
    """
    build_symbol_map(session, workspace.id, one_failure_repo)

    first = [row.path for row in unparsed_files(session, workspace.id, one_failure_repo).rows]
    second = [row.path for row in unparsed_files(session, workspace.id, one_failure_repo).rows]

    assert first == second == sorted(first)


def test_a_clean_tree_enumerates_only_what_was_never_read(
    session: Session, workspace: Workspace, clean_repo: Path
):
    """Kills the mutant that returns every file, or that returns nothing.

    The clean tree has one unsupported path and no failures, so the honest
    answer is one row whose own predicate is False — not an empty list (which
    would conflate "no defects" with "nothing unparsed") and not two rows.
    """
    build_symbol_map(session, workspace.id, clean_repo)

    rows = unparsed_files(session, workspace.id, clean_repo).rows

    assert [(row.path, row.is_parse_failure) for row in rows] == [("README.md", False)]


def test_the_enumeration_over_no_partition_is_empty_and_says_so(
    session: Session, other_workspace: Workspace, one_failure_repo: Path
):
    """An empty defect list from a cold index must not read as "no defects".

    This is the same shape as every other reader's cold arm, and it is the one
    a caller is most likely to treat as reassurance.
    """
    answer = unparsed_files(session, other_workspace.id, one_failure_repo)

    assert answer.rows == []
    assert answer.status.freshness is Freshness.NO_PARTITION
    assert answer.status.coverage.parse_failed is None


def test_the_defect_row_is_a_detached_frozen_value():
    """Like `SymbolLocation`: not a live ORM row.

    A consumer handed a `SymbolMapFile` would lazy-load through a closed
    session and get an exception where it expected a path, which is the
    failure the rest of this package's readers already avoid by handing back
    values. The four fields AC6 names are the whole of it.
    """
    row = UnparsedFile(
        path="broken.py",
        language=SourceLanguage.PYTHON,
        parse_status=ParseStatus.PARSE_FAILED,
        parse_error="invalid syntax",
    )

    assert (row.path, row.language) == ("broken.py", SourceLanguage.PYTHON)
    assert (row.parse_status, row.parse_error) == (ParseStatus.PARSE_FAILED, "invalid syntax")
    assert row.is_parse_failure is True
    with pytest.raises((AttributeError, TypeError)):
        row.path = "elsewhere.py"  # type: ignore[misc]


def test_the_enumeration_joins_the_package_surface():
    """AC6. `unparsed_files` is in `__all__`, the surface stays sorted, and
    every exported name is in the docstring's function table.

    No hardcoded count: main added `claim_verdicts` and `refresh_at_run_entry`
    to `__all__` after this ticket's surface was measured, and a count
    asserted beside `__all__` reds on the next sibling that exports anything.
    The invariant this ticket actually needs — the docstring's function table
    does not drift from `__all__` — is checked directly instead.
    """
    assert "unparsed_files" in PACKAGE_SURFACE
    assert list(PACKAGE_SURFACE) == sorted(PACKAGE_SURFACE)

    init = (_SOURCE_ROOT / "services" / "symbol_map" / "__init__.py").read_text(encoding="utf-8")
    for name in PACKAGE_SURFACE:
        assert f"{name}(" in init, f"{name} is in __all__ but not in the docstring's table"


def test_the_package_docstring_no_longer_claims_the_old_surface():
    """AC6. The "exactly the seven functions" docstring and the "MapStatus is
    four freshness values" paragraph are both updated.

    Asserted as the absence of the two stale claims plus the presence of the
    new name, not as a match on new prose: the criterion names these two
    sentences specifically because each is a number that is now wrong, and a
    test pinning replacement wording would be a test of copy nobody specified.
    """
    init = (_SOURCE_ROOT / "services" / "symbol_map" / "__init__.py").read_text(encoding="utf-8")

    assert "seven functions" not in init
    assert "four freshness" not in init
    assert "unparsed_files(" in init


def test_the_coverage_docstring_cites_the_convention_it_follows():
    """AC5. The docstring cites `services/retrieval_basis.py`.

    The one piece of prose this ticket does pin, because the criterion pins
    it: without the citation the next contributor adds a third partiality
    shape, which is the thing the out-of-scope list spends four bullets
    refusing.
    """
    doc = ParseCoverage.__doc__ or ""

    assert "retrieval_basis" in doc


# --------------------------------------------------------------------------
# AC6 — the walk-site census, derived from the capability.
#
# Not a hand-written list: the inherited MAX_* learning says a guard
# enumerated by hand over the writers you just fixed is not a chokepoint. The
# census asks "who reads this structure themselves?" of the whole tree, so a
# new caller that walks it reds this test and is told to call
# `unparsed_files` instead.
# --------------------------------------------------------------------------

#: The modules allowed to read `SymbolMapFile` or `.parse_status` directly:
#: the table's own definition, the migration that creates its column, and the
#: package that owns the capability. Everything else is a walk site.
CENSUS_EXEMPT = frozenset(
    {
        "models/domain/symbol_map_tables.py",
        "db/versions/symbol_map.py",
    }
)

#: AC6's published number. 0 modules outside `services/symbol_map/` read the
#: structure for themselves, so every consumer of the defect list goes
#: through the function this ticket adds.
EXTERNAL_WALK_SITES: frozenset[str] = frozenset()


def walk_sites(sources: dict[str, str]) -> set[str]:
    """Modules that read the symbol-map file structure for themselves.

    Two capabilities, because a caller can reach the defect list by either:
    naming `SymbolMapFile` (selecting the rows) or reading a `.parse_status`
    attribute off something (reading the flag).

    Matched on the AST rather than on the source text, which matters:
    `services/worktree_snapshot.py` contains the substring `parse_status`
    twice — in `_parse_status_v2`, a git-porcelain parser with nothing to do
    with the symbol map — and a text scan would publish it as a walk site and
    teach the next reader that the census is noise.
    """
    found: set[str] = set()
    for relative, text in sources.items():
        if "SymbolMapFile" not in text and "parse_status" not in text:
            continue
        for node in ast.walk(ast.parse(text, filename=relative)):
            # py-org: allow-isinstance - ast node dispatch, as tests/import_scan.py does
            if isinstance(node, ast.Name) and node.id == "SymbolMapFile":
                found.add(relative)
            # py-org: allow-isinstance - ast node dispatch
            elif isinstance(node, ast.Attribute) and node.attr == "parse_status":
                found.add(relative)
            # py-org: allow-isinstance - ast node dispatch
            elif isinstance(node, ast.keyword) and node.arg == "parse_status":
                found.add(relative)
    return found


@functools.cache
def _sources() -> dict[str, str]:
    """Every module under `loregarden/`, by path relative to it."""
    return {
        path.relative_to(_SOURCE_ROOT).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(_SOURCE_ROOT.rglob("*.py"))
    }


def test_nothing_outside_the_package_walks_the_structure_itself():
    """AC6. The published external count is 0, and here is the enumeration.

    A new module that selects `SymbolMapFile` or reads `parse_status` reds
    this test. The fix is to call `unparsed_files`, which answers the same
    question and hands back the coverage of the index it read — the thing a
    hand-rolled walk cannot do, because the walker does not know what the
    index is missing.
    """
    outside = {
        relative
        for relative in walk_sites(_sources())
        if not relative.startswith(_PACKAGE) and relative not in CENSUS_EXEMPT
    }

    assert outside == EXTERNAL_WALK_SITES, (
        "These modules read the symbol-map file rows for themselves. Call "
        "`symbol_map.unparsed_files` instead: it returns the same defect list WITH the "
        f"parse coverage of the index behind it, which a walk cannot report: {sorted(outside)}"
    )


def test_the_census_finds_a_walk_site_when_one_is_added():
    """AC6. "Demonstrated to fail when a walk site is added temporarily."

    A census that matched nothing would pass the test above for ever and
    publish a zero it never measured — a measured zero and a broken detector
    are the same output. Run over source text rather than by writing a module
    into the tree, so the demonstration leaves nothing behind.
    """
    added = walk_sites(
        {
            "api/somewhere_new.py": (
                "from loregarden.models.domain import SymbolMapFile\n"
                "from sqlmodel import select\n"
                "def defects(session, partition_id):\n"
                "    return session.exec(select(SymbolMapFile).where(\n"
                "        SymbolMapFile.partition_id == partition_id)).all()\n"
            )
        }
    )
    reads_the_flag = walk_sites(
        {"api/other.py": "def failed(row):\n    return row.parse_status == 'parse_failed'\n"}
    )

    assert added == {"api/somewhere_new.py"}
    assert reads_the_flag == {"api/other.py"}


def test_the_census_does_not_count_a_name_that_merely_contains_the_word():
    """The control for the demonstration above.

    `_parse_status_v2` in `services/worktree_snapshot.py` is the real
    instance: a git-porcelain parser whose name contains `parse_status`. A
    census that counted it would publish a walk site that is not one, and the
    next contributor would learn to ignore this test.
    """
    innocent = walk_sites(
        {
            "services/worktree_snapshot.py": (
                "def _parse_status_v2(repo_root, stdout):\n"
                "    return stdout.split()\n"
                "def snapshot(repo_root, proc):\n"
                "    return _parse_status_v2(repo_root, proc.stdout)\n"
            )
        }
    )

    assert innocent == set()
    assert "services/worktree_snapshot.py" not in walk_sites(_sources())
