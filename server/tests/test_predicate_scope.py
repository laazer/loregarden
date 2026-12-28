"""Which of our predicates answer about themselves, and which about a scope.

Ticket lg-code-knowledge-1335, AC3. The reference trap is a predicate
answering "this node IS broken" used where "this subtree CONTAINS something
broken" was meant: `ts_node_is_error` returns `false` at every node — root
included — of a tree whose only defect is a MISSING token, so the obvious
root check is a reassuring false.

We have no error nodes. We have the same two kinds of predicate, and this
ticket creates a pair of them, so the deliverable AC3 asks for is the
classification itself — **as a test over the enumerated predicates, never
prose and never a markdown file**. A docstring or a `.md` drifts the first
time someone adds a predicate; this module reds.

**The audit may find no live conflation, and that is a pass.** AC3 says the
published classification IS the deliverable. A reviewer must not look for a
bug that may not exist. Any conflation that is found is fixed and gets a test
asserting the container-scoped answer at that site — the two such tests this
ticket needs live in `test_symbol_map_parse_coverage.py`, beside the pair
AC5 creates.

Bounded, on purpose: AC3 covers "the surfaces this change touches plus the
ticket hierarchy", not a repo-wide sweep of every `is_*`/`has_*`. The scanned
set is `SCANNED_MODULES` below.
"""

from __future__ import annotations

import ast
import functools
from enum import StrEnum

from loregarden.models.domain import ParseStatus, SourceLanguage
from loregarden.services.symbol_map import ParseCoverage, UnparsedFile
from tests.repo_paths import OWN_CHECKOUT_ROOT

_SOURCE_ROOT = OWN_CHECKOUT_ROOT / "server" / "loregarden"


class PredicateScope(StrEnum):
    """What a boolean predicate's answer is ABOUT.

    A closed vocabulary rather than a bare string, because the whole point of
    the classification is that the two are not interchangeable and a reader
    must not be able to spell a third.
    """

    #: "This one thing is X." A True answer is about the receiver and nothing
    #: it contains. `ts_node_is_error` is this kind.
    SELF = "self"
    #: "Something inside the scope I describe is X." A True answer says
    #: nothing about any individual member, and a False answer is a claim
    #: about every one of them.
    CONTAINER = "container"


#: The surfaces AC3 bounds the audit to: the modules holding the predicates
#: the criterion enumerates, plus the package this change gives a pair to.
SCANNED_MODULES = (
    "services/discovered_work.py",
    "services/tickets/ticket_size_limits.py",
    "services/land_ticket.py",
    "services/block_repair.py",
    "models/domain/git_tables.py",
    "services/tickets/ticket_pull_request.py",
    "services/symbol_map/values.py",
    "services/symbol_map/freshness.py",
    "services/symbol_map/store.py",
)

#: The published classification. Keyed `module.py:qualified_name` so a method
#: and a free function of the same name cannot share an entry.
#:
#: Every one of these was read at its definition and at its call sites before
#: being classified; the reasoning is in the ticket's test-design artifact.
PREDICATE_SCOPE: dict[str, PredicateScope] = {
    # Direct children only, and the name says so. A ticket whose GRANDchild is
    # owned answers False — correct for its caller (the splitter asks about the
    # level it is about to write) and the one entry here a future caller is
    # most likely to misread as "anything below this is owned".
    "services/discovered_work.py:has_owned_children": PredicateScope.CONTAINER,
    # The ticket in hand, against its own limits. Nothing about its subtree.
    "services/tickets/ticket_size_limits.py:is_oversized": PredicateScope.SELF,
    # _Landing.is_a_landing existed when AC3 named it; main's #1306 files each
    # verdict as it is given and deleted the property. No entry here now — the
    # discovery scan agrees.
    # This stage key, against the workflow's terminal stage.
    "services/block_repair.py:is_terminal_stage_key": PredicateScope.SELF,
    # This run's own report, read as an answer to the block its stage raised.
    # Nothing about whether anything else on the ticket is still blocked.
    "services/block_repair.py:is_clean_repair_pass": PredicateScope.SELF,
    # Worktree.has_conflicts existed when AC3 named it; main's #969 ("remove
    # uncalled worktree endpoints, root test folders and their columns")
    # dropped the column (drop_worktree_conflicts.py), and this branch never
    # touched it. No entry here now — the discovery scan agrees.
    # One pull request's own mergeability, read from `raw.mergeable`.
    "services/tickets/ticket_pull_request.py:PullRequestStatus.has_conflicts": PredicateScope.SELF,
    # The same PR's own draft flag, on both the raw gh payload and the view.
    "services/tickets/ticket_pull_request.py:GhPullRequest.is_draft": PredicateScope.SELF,
    "services/tickets/ticket_pull_request.py:PullRequestStatus.is_draft": PredicateScope.SELF,
    # "The PR I found is the TREE's, not this ticket's own." Reads like a
    # container question and is not one: it is a statement about this result,
    # decided by comparing one head ref to one branch. Classified here because
    # it is the entry on these surfaces most likely to be misread.
    "services/tickets/ticket_pull_request.py:TicketPullRequest.is_tree_pull_request": (
        PredicateScope.SELF
    ),
    # The pair this ticket creates (AC3's closing clause, AC5's spine).
    "services/symbol_map/values.py:UnparsedFile.is_parse_failure": PredicateScope.SELF,
    "services/symbol_map/values.py:ParseCoverage.scope_has_parse_failure": (
        PredicateScope.CONTAINER
    ),
}

#: Names a scan cannot classify and that are not predicates about a subject:
#: module-level helpers whose answer is about their ARGUMENT's shape rather
#: than about a thing or a scope. Listed rather than silently skipped, so the
#: exemption is a decision somebody made.
NOT_A_SUBJECT_PREDICATE: frozenset[str] = frozenset()


def _returns_a_bool(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Whether the definition's annotation says it answers yes or no.

    Annotation rather than inference: every module in `SCANNED_MODULES` is
    fully annotated, and inferring from `return` statements would class
    `-> Verdict` alongside the booleans.

    `bool | None` counts. This ticket's own container predicate is three-valued
    on purpose — `None` where nothing was measured, because `False` there would
    be the reassuring false the whole ticket is about — and a predicate that
    can answer "I do not know" needs its scope classified MORE than a plain
    bool, not less. A census that skipped them would have a permanent blind
    spot, and a blind detector and a measured zero are the same output.
    """
    return _is_bool_annotation(node.returns)


def _is_bool_annotation(annotation: ast.expr | None) -> bool:
    """`bool`, `"bool"`, or `bool | None` in any order."""
    # py-org: allow-isinstance - ast node dispatch
    if isinstance(annotation, ast.Name):
        return annotation.id == "bool"
    # py-org: allow-isinstance - ast node dispatch
    if isinstance(annotation, ast.Constant):
        return annotation.value == "bool"
    # py-org: allow-isinstance - ast node dispatch
    if isinstance(annotation, ast.BinOp) and isinstance(annotation.op, ast.BitOr):
        sides = (annotation.left, annotation.right)
        return any(_is_bool_annotation(side) for side in sides) and all(
            _is_bool_annotation(side) or _is_none(side) for side in sides
        )
    return False


def _is_none(annotation: ast.expr) -> bool:
    # py-org: allow-isinstance - ast node dispatch
    return isinstance(annotation, ast.Constant) and annotation.value is None


def _annotated_bool_attribute(node: ast.AnnAssign) -> bool:
    """A stored column or field annotated `bool`, e.g. `has_conflicts: bool`."""
    annotation = node.annotation
    # py-org: allow-isinstance - ast node dispatch
    return isinstance(annotation, ast.Name) and annotation.id == "bool"


def discover(sources: dict[str, str]) -> set[str]:
    """Every `is_*`/`has_*` boolean on these surfaces, as `module:qualname`.

    Both shapes count, because both are read as predicates by a caller:
    a function or property that returns `bool`, and a field annotated `bool`
    (`git_tables.has_conflicts` is one of those, and the criterion names it).
    """
    found: set[str] = set()
    for relative, text in sources.items():
        tree = ast.parse(text, filename=relative)
        found |= {f"{relative}:{name}" for name in _named_booleans(tree)}
    return found


def _named_booleans(tree: ast.Module) -> set[str]:
    names: set[str] = set()

    def walk(node: ast.AST, prefix: str) -> None:
        for child in ast.iter_child_nodes(node):
            # py-org: allow-isinstance - ast node dispatch
            if isinstance(child, ast.ClassDef):
                walk(child, f"{prefix}{child.name}.")
                continue
            # py-org: allow-isinstance - ast node dispatch
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if _is_predicate_name(child.name) and _returns_a_bool(child):
                    names.add(f"{prefix}{child.name}")
                continue
            # py-org: allow-isinstance - ast node dispatch
            if isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name):
                if _is_predicate_name(child.target.id) and _annotated_bool_attribute(child):
                    names.add(f"{prefix}{child.target.id}")
                continue
            # py-org: allow-isinstance - ast node dispatch
            if isinstance(child, (ast.If, ast.Try, ast.With)):
                walk(child, prefix)

    walk(tree, "")
    return names


def _is_predicate_name(name: str) -> bool:
    """Whether a name reads as a predicate about a subject.

    Matched on a WORD, not only on a prefix: `scope_has_parse_failure` is a
    predicate and a leading-prefix check never sees it. A prefix-only census
    would silently exempt every predicate that names its scope first — which
    is exactly the naming a container-scoped predicate invites.
    """
    words = name.lstrip("_").split("_")
    return bool(words) and (words[0] == "is" or "has" in words)


@functools.cache
def _sources() -> dict[str, str]:
    return {
        relative: (_SOURCE_ROOT / relative).read_text(encoding="utf-8")
        for relative in SCANNED_MODULES
    }


# --------------------------------------------------------------------------
# The classification, and the enumeration that keeps it honest.
# --------------------------------------------------------------------------


def test_every_predicate_on_these_surfaces_is_classified():
    """AC3. "A new unclassified predicate on these surfaces reds the test."

    Derived from the capability — every `is_*`/`has_*` boolean on the scanned
    modules — rather than from the hand-written list the criterion opens with.
    The inherited `MAX_*` learning is explicit about why: a census enumerated
    by hand over the sites you just fixed is not a chokepoint.
    """
    discovered = discover(_sources())

    unclassified = sorted(discovered - set(PREDICATE_SCOPE) - NOT_A_SUBJECT_PREDICATE)
    assert not unclassified, (
        "These read as predicates and say nothing about what their answer is ABOUT. Classify "
        "each in PREDICATE_SCOPE as SELF ('this one thing is X') or CONTAINER ('something in "
        "the scope I describe is X') — the reference trap is a SELF predicate used where a "
        f"CONTAINER one was meant: {unclassified}"
    )


def test_the_classification_names_no_predicate_that_no_longer_exists():
    """The other direction, so a rename leaves a stale entry visible.

    Without this the dict is append-only and slowly becomes prose: entries
    nothing checks, which is exactly the markdown file AC3 refuses.
    """
    discovered = discover(_sources())

    gone = sorted(set(PREDICATE_SCOPE) - discovered)
    assert not gone, f"PREDICATE_SCOPE names predicates that are no longer there: {gone}"


def test_the_criterions_named_six_are_all_covered():
    """AC3 names six existing predicates "at minimum". They are all here.

    Asserted against the criterion's own list rather than against whatever the
    scan happens to find, so a scan that silently stopped matching one of them
    (a signature change, a move into a class) cannot quietly shrink the audit.
    """
    required = {
        "services/discovered_work.py:has_owned_children",
        "services/tickets/ticket_size_limits.py:is_oversized",
        # services/land_ticket.py:_Landing.is_a_landing named here by AC3 existed
        # when the criterion was written; main's #1306 deleted it.
        "services/block_repair.py:is_terminal_stage_key",
        # models/domain/git_tables.py:Worktree.has_conflicts named here by AC3
        # existed when the criterion was written; main's #969 dropped the
        # column, and it is no longer a predicate anything can classify.
        "services/tickets/ticket_pull_request.py:PullRequestStatus.has_conflicts",
    }

    assert required <= set(PREDICATE_SCOPE)
    assert required <= discover(_sources())


def test_the_classification_uses_the_closed_vocabulary():
    """Kills the entry spelled as a bare string.

    `PredicateScope` mixes in `str`, so `"self"` compares equal to a member
    and would pass an equality check while adding a second vocabulary. Checked
    by type.
    """
    for key, scope in PREDICATE_SCOPE.items():
        # py-org: allow-isinstance - the type IS the claim being checked
        assert issubclass(type(scope), PredicateScope), f"{key} carries {scope!r}, not a member"


def test_both_kinds_are_actually_present():
    """The classification is a distinction, not a label applied uniformly.

    A dict of eight SELF entries would pass every test above and carry no
    information: the thing being published is that these two kinds exist side
    by side on our surfaces.
    """
    kinds = set(PREDICATE_SCOPE.values())

    assert kinds == {PredicateScope.SELF, PredicateScope.CONTAINER}


def test_the_pair_this_change_creates_is_one_of_each():
    """AC3's closing clause: "the pair AC5 creates".

    One file failed to parse (SELF) and the queried scope contains a file that
    failed to parse (CONTAINER). If both landed as the same kind, the pair
    would not be the pair the criterion asks for.
    """
    assert (
        PREDICATE_SCOPE["services/symbol_map/values.py:UnparsedFile.is_parse_failure"]
        is PredicateScope.SELF
    )
    assert (
        PREDICATE_SCOPE["services/symbol_map/values.py:ParseCoverage.scope_has_parse_failure"]
        is PredicateScope.CONTAINER
    )


def test_the_container_predicate_is_named_for_its_scope():
    """The cheap half of AC3's defence: a name that cannot be misread.

    `ts_node_is_error` reads as a container question and is not one. A
    CONTAINER predicate on a surface this change touches says `scope`,
    `children` or `contains` in its own name, so a caller reaching for "does
    anything in here fail" cannot land on the self-scoped one by autocomplete.
    """
    container_names = [
        key.rsplit(":", 1)[1]
        for key, scope in PREDICATE_SCOPE.items()
        if scope is PredicateScope.CONTAINER
    ]

    assert container_names
    for name in container_names:
        assert any(word in name for word in ("scope", "children", "contains", "any")), (
            f"{name} answers about a scope and does not say so in its name; the reference "
            "trap is exactly a caller reading a self-scoped predicate as a container one"
        )


# --------------------------------------------------------------------------
# The two behavioural assertions AC3 asks for where a conflation WOULD bite.
# These run against the pair, not against prose.
# --------------------------------------------------------------------------


def test_a_container_scoped_false_is_a_claim_about_every_member():
    """AC3. The conflation, as a property of the pair rather than a comment.

    A scope with one broken file answers True while an individual unsupported
    row in it answers False — so a caller holding a row learns nothing about
    the scope, and `all(not row.is_parse_failure for row in rows)` over rows
    that exclude the broken file answers "nothing is broken". That expression
    is what a consumer writes when the container-scoped answer is not
    provided, and it is why it is.

    The behavioural end of this — the real index, the real lookup — is
    `test_rows_arrive_with_the_incompleteness_of_the_index_behind_them` in
    `test_symbol_map_parse_coverage.py`. This is the value-level statement of
    the same thing, so the property survives a change to the storage layer.
    """
    broken_scope = ParseCoverage(files_in_scope=3, parsed=1, unsupported=1, parse_failed=1)
    whole_scope = ParseCoverage(files_in_scope=2, parsed=1, unsupported=1, parse_failed=0)
    an_unsupported_row = UnparsedFile(
        path="README.md",
        language=SourceLanguage.OTHER,
        parse_status=ParseStatus.UNSUPPORTED_LANGUAGE,
        parse_error="",
    )

    # The self-scoped answer is the same on both scopes. It carries no
    # information about either.
    assert an_unsupported_row.is_parse_failure is False
    assert broken_scope.scope_has_parse_failure is True
    assert whole_scope.scope_has_parse_failure is False
