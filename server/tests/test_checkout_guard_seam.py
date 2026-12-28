"""`checkout_guard` spells its one answer once, and names its real callers.

lg-carry-product-3031, criterion **C5** (amended from finding
lg-carry-product-3374; long form artifact `spec-r6-guard-seam`). A new module
rather than more of `test_ticket_checkout_release.py`, which C5 names among
the five suites that must pass **unchanged**.

Baseline measured at 069dc16c53, reproduced by these tests as failures: the
main-checkout sentence and its `main_working_tree` call each appear TWICE in
`services/checkout_guard.py` (:160-161, :188-189); `_ignored_loss` does not
exist; and `ticket_checkout_release_operations._unregenerable` asks
`unregenerable_loss` to DECIDE and `checkout_release.unregenerable_refusal`
(-> `checkout_removal_refusal`) to SHAPE, so `git status --ignored` and the
`find_precious` walk each run TWICE over one refused directory.

The contract, for the implementer:

* extract the ignored-file half as a private ``_ignored_loss(path)``;
* ``unregenerable_loss`` becomes the main-checkout check **plus**
  ``_ignored_loss``, and ``checkout_removal_refusal`` falls through to
  ``_ignored_loss`` — **not** to ``unregenerable_loss``, whose main check it
  has already asked;
* the ticket release's refusal path walks each directory once, which means
  deciding and shaping from ONE answer rather than asking the guard twice;
* each public function's docstring names only callers that exist.

**Behaviour does not change and the two entry points are NOT collapsed.** The
second half of this module is the part that says so: `unregenerable_loss` must
still be blind to the tree's own work (`checkout_loss`), because the operation
reports the member that fired under its own key and `discard_uncommitted`
speaks for exactly those premises.
"""

from __future__ import annotations

import ast
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import (
    RunStatus,
    TicketState,
    Workspace,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services import checkout_guard
from loregarden.services.checkout_guard import (
    checkout_removal_refusal,
    unregenerable_loss,
)
from loregarden.services.operations import (
    Caller,
    OperationId,
    Transport,
    run_operation,
)
from loregarden.services.tickets.ticket_worktree import resolve_execution_root
from sqlmodel import Session
from tests.repo_paths import REPO_ROOT
from tests.worktree_helpers import git, make_repo, make_run
from tests.worktree_helpers import make_ticket_on_id_branch as _ticket

#: The one sentence C5 counts. A fragment rather than the whole literal only so
#: that the assertion names what is duplicated; `grep -c` of either returns 1
#: once the extraction lands, and a literal re-wrapped across source lines
#: fails this test exactly as it fails C5's own grep.
MAIN_CHECKOUT_SENTENCE = "or git could not say which checkout is main"

#: The guard's module source, read once. Three of C5's clauses are claims about
#: the source itself ("appears exactly ONCE", "names only callers that exist"),
#: which is why they are checked by parsing it rather than by reading it.
GUARD_PATH = Path(checkout_guard.__file__)

OPERATION_PATH = (
    REPO_ROOT / "server/loregarden/services/operations/ticket_checkout_release_operations.py"
)


# ---------------------------------------------------------------------------
# fixtures and helpers
# ---------------------------------------------------------------------------


@pytest.fixture(name="session")
def session_fixture(isolated_db):
    with Session(isolated_db) as session:
        yield session


@pytest.fixture(name="repo")
def repo_fixture(tmp_path):
    return make_repo(tmp_path)


@pytest.fixture(name="workspace")
def workspace_fixture(session, repo):
    ws = Workspace(slug="proj", name="proj", repo_path=str(repo))
    session.add(ws)
    session.commit()
    session.refresh(ws)
    return ws


def _commit_in(path: Path, name: str = "work.txt") -> None:
    (path / name).write_text(f"real work in {path.name}\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "work")


def _ignoring(path: Path, pattern: str) -> None:
    """Commit a `.gitignore`, so the tree is CLEAN and only the guard can keep it."""
    (path / ".gitignore").write_text(f"{pattern}\n")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "ignores")


def _tree(session, workspace, external_id="LG-SEAM"):
    ticket = _ticket(session, workspace, external_id=external_id)
    run = make_run(session, workspace, ticket, f"run-{external_id}")
    path = resolve_execution_root(session, run, ticket, workspace)
    run.status = RunStatus.SUCCEEDED
    session.add(run)
    session.commit()
    return ticket, path


def _close(session, ticket) -> None:
    ticket.state = TicketState.DONE
    ticket.resolved_at = utcnow()
    session.add(ticket)
    session.commit()


def _precious_tree(session, workspace, external_id="LG-SEAM"):
    """A CLOSED ticket's clean, committed checkout holding one ignored `.env`."""
    ticket, path = _tree(session, workspace, external_id)
    _ignoring(path, ".env")
    (path / ".env").write_text("TOKEN=irreplaceable\n")
    _close(session, ticket)
    return ticket, path


def _clean_tree(session, workspace, external_id="LG-SEAM-CLEAN"):
    ticket, path = _tree(session, workspace, external_id)
    _commit_in(path)
    _close(session, ticket)
    return ticket, path


def _release_tool(session, ticket, **arguments) -> dict:
    """The operation handler itself, with no MCP transport."""
    return run_operation(
        session,
        OperationId.TICKET_CHECKOUT_RELEASE,
        {"ticket_id": ticket.external_id, "workspace_slug": "proj", **arguments},
        Caller(Transport.MCP),
    )


@contextmanager
def _probes():
    """Count the guard's three expensive probes while the REAL ones still run.

    `wraps`, not a stub: a counter over a fake would pass against an
    implementation that asks git nothing at all, and every count below is
    asserted together with the answer the real walk produced. The three are
    counted where the guard itself looks them up, so a caller reaching them
    through `checkout_release` is counted too.
    """
    counts = {"main_tree": 0, "status_ignored": 0, "walk": 0}
    real_run_git = checkout_guard.run_git

    def counting_run_git(args, *rest, **kwargs):
        if any("--ignored" in str(arg) for arg in args):
            counts["status_ignored"] += 1
        return real_run_git(args, *rest, **kwargs)

    real_main_tree = checkout_guard.main_working_tree
    real_walk = checkout_guard.find_precious

    def wrapped_main_tree(tree):
        counts["main_tree"] += 1
        return real_main_tree(tree)

    def wrapped_walk(root):
        counts["walk"] += 1
        return real_walk(root)

    with (
        mock.patch.object(checkout_guard, "run_git", counting_run_git),
        mock.patch.object(checkout_guard, "main_working_tree", wrapped_main_tree),
        mock.patch.object(checkout_guard, "find_precious", wrapped_walk),
    ):
        yield counts


def _guard_source() -> str:
    return GUARD_PATH.read_text(encoding="utf-8")


def _function(name: str) -> ast.FunctionDef:
    for node in ast.parse(_guard_source()).body:
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"checkout_guard has no function {name}")


def _called_names(name: str) -> set[str]:
    """The plain function names `name`'s own body calls."""
    return {
        node.func.id
        for node in ast.walk(_function(name))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    }


def _call_count(name: str) -> int:
    """How many times the module calls `name`, anywhere in it."""
    return sum(
        1
        for node in ast.walk(ast.parse(_guard_source()))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == name
    )


def _calls_unregenerable_loss(path: Path) -> bool:
    """Does this module CALL `unregenerable_loss`, rather than mention it?

    Parsed, not grepped: `checkout_release`'s docstring names the function as
    the thing a caller with its own premise gate asks INSTEAD of the whole
    guard, and a text search counts that prose as a caller. A docstring that
    explains the seam is the opposite of a caller that widens it.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError:  # pragma: no cover - a module that does not parse is not a caller
        return False
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
        if name == "unregenerable_loss":
            return True
    return False


def _sentences(text: str) -> list[str]:
    return [part for part in text.replace("\n", " ").split(". ") if part.strip()]


# ===========================================================================
# C5, first clause — the main-checkout question is spelled once
# ===========================================================================


def test_the_main_checkout_sentence_appears_once_in_the_module():
    """C5: `grep -c` for the sentence literal in the module returns 1.

    Two copies of one sentence is the drift this criterion exists to close: the
    second copy is the one a wording change misses, and the two entry points
    then answer one directory two different ways.
    """
    assert _guard_source().count(MAIN_CHECKOUT_SENTENCE) == 1


def test_git_is_asked_which_checkout_is_main_in_one_place_in_the_module():
    """C5, and the mutation that would otherwise pass the test above: hide the
    duplication behind a module constant and keep BOTH calls.

    Counted by parsing, not by grepping for `main_working_tree(`, which is a
    substring of `is_main_working_tree(` and of the import line.
    """
    assert _call_count("main_working_tree") == 1, "the uncached subprocess is still asked twice"
    assert _call_count("is_main_working_tree") == 1, "the main-checkout test is still made twice"


def test_the_ignored_file_half_is_one_function_both_entry_points_reach():
    """C5: `_ignored_loss(path)` exists, and is the seam both callers end at.

    `checkout_removal_refusal` must fall through to `_ignored_loss`, NOT to
    `unregenerable_loss` — falling through to the latter is what asks the
    main-checkout question a second time, which is the defect. Asserted on the
    structure because the extraction IS the criterion; the call counts below
    are what prove it did not merely get renamed.
    """
    assert _function("_ignored_loss").name.startswith("_"), "the ignored-file half stays private"
    assert "_ignored_loss" in _called_names("unregenerable_loss"), (
        "unregenerable_loss must be the main check plus _ignored_loss, not a second copy of the walk"
    )
    fallthrough = _called_names("checkout_removal_refusal")
    assert "_ignored_loss" in fallthrough, "checkout_removal_refusal must fall through to the half"
    assert "unregenerable_loss" not in fallthrough, (
        "falling through to unregenerable_loss asks the main-checkout question twice"
    )
    # The walk and the subprocess themselves live in one place each, so a
    # "fix" that adds `_ignored_loss` beside a surviving inline copy fails.
    assert _call_count("find_precious") == 1
    assert _call_count("_ignored_entries") == 1


# ===========================================================================
# C5, second clause — each probe runs once per directory
# ===========================================================================


def test_checkout_removal_refusal_asks_each_probe_once(session, workspace):
    """C5: `main_working_tree` runs ONCE per `checkout_removal_refusal` call.

    Today it runs twice — the function asks the main-checkout question itself
    and then falls through to `unregenerable_loss`, which asks it again. The
    refusal is asserted in the same test: a guard that answered nothing would
    make every count 0 and pass a bare "not twice".
    """
    _ticket_, path = _precious_tree(session, workspace, "LG-PROBE-ONE")

    with _probes() as counts:
        refusal = checkout_removal_refusal(path)

    assert refusal is not None and ".env" in refusal, refusal
    assert counts == {"main_tree": 1, "status_ignored": 1, "walk": 1}, counts


def test_the_ticket_release_refusal_walks_the_directory_once(session, workspace):
    """C5: `git status --ignored` and `find_precious` each run ONCE per
    directory on the ticket-checkout release's refusal path, not twice.

    The measured defect: `_unregenerable` asks `unregenerable_loss` to DECIDE
    and `checkout_release.unregenerable_refusal` to SHAPE, and both walk. The
    payload is asserted beside the counts so that deleting the guard call —
    which also makes the counts 1 and 0 — fails instead of passing.
    """
    ticket, path = _precious_tree(session, workspace, "LG-PROBE-OP")

    with _probes() as counts:
        result = _release_tool(session, ticket)

    assert result["outcome"] == "refused", result
    assert result["detail"].startswith("Nothing was deleted: ") and ".env" in result["detail"]
    assert path.is_dir() and (path / ".env").exists()
    assert counts["status_ignored"] == 1, f"git status --ignored ran {counts['status_ignored']}x"
    assert counts["walk"] == 1, f"find_precious walked the directory {counts['walk']}x"


def test_the_ticket_release_asks_which_checkout_is_main_once(session, workspace):
    """C5, the same refusal path, counted for the third probe.

    A separate test so the failure localizes: an implementation that cached the
    ignored-file answer but still asked the whole guard twice would pass the
    two counts above and ask git twice for the topology.
    """
    ticket, _path = _precious_tree(session, workspace, "LG-PROBE-OP-MAIN")

    with _probes() as counts:
        result = _release_tool(session, ticket)

    assert result["outcome"] == "refused", result
    assert counts["main_tree"] == 1, f"main_working_tree ran {counts['main_tree']}x"


def test_a_removable_checkout_is_judged_once_too(session, workspace):
    """C5's complement: the DELETED path asks the question once and no more.

    The refusal path is the one C5 measures, but an implementation that walks
    twice whenever it is about to succeed pays the same cost on the common
    case. `find_precious` is not reached at all: nothing here is ignored.
    """
    ticket, path = _clean_tree(session, workspace, "LG-PROBE-DELETE")

    with _probes() as counts:
        result = _release_tool(session, ticket)

    assert result["outcome"] == "deleted", result
    assert not path.exists()
    assert counts["status_ignored"] == 1, counts
    assert counts["walk"] == 0, counts


# ===========================================================================
# C5, third clause — the docstrings name only callers that exist
# ===========================================================================


def test_unregenerable_loss_names_its_one_real_caller_and_no_other():
    """C5: it has exactly one caller outside the module, and says so.

    The header names Branch Triage's per-path removal today; that caller asks
    `checkout_removal_refusal`. A docstring that names a caller it does not
    have sends the next reader to the wrong seam, which is how the second
    entry point got added in the first place.
    """
    doc = ast.get_docstring(_function("unregenerable_loss")) or ""
    assert "loregarden_release_ticket_checkout" in doc, doc
    assert "branch triage" not in doc.lower(), "it names a caller that asks the other entry point"
    assert "machine" not in doc.lower(), "Machine -> Disk asks checkout_removal_refusal"


def test_checkout_removal_refusal_names_both_callers_it_really_has():
    """C5: Machine -> Disk AND branch triage's pre-flight, with the reason.

    Branch triage reads it as a pre-flight — `delete_branch` checks every
    checkout of a branch before removing any — and that reason is why the two
    entry points are not collapsed. A docstring that omits the second caller
    is the half of the contradiction that invites the next narrowing.
    """
    doc = (ast.get_docstring(_function("checkout_removal_refusal")) or "").lower()
    assert "machine" in doc, doc
    assert "branch triage" in doc, doc
    assert "pre-flight" in doc, "the reason branch triage asks the whole guard is not stated"


def test_the_module_header_does_not_attribute_branch_triage_to_the_wrong_half():
    """C5: the two modules stop contradicting each other.

    Checked sentence by sentence rather than over the whole header, because the
    header must still mention branch triage — as a caller of
    `checkout_removal_refusal`. What it may not do is name it in the same
    breath as `unregenerable_loss`.
    """
    header = ast.get_docstring(ast.parse(_guard_source())) or ""
    offenders = [
        sentence
        for sentence in _sentences(header)
        if "unregenerable_loss" in sentence and "branch triage" in sentence.lower()
    ]
    assert not offenders, offenders


def test_the_docstring_claim_is_checked_against_the_tree():
    """C5 says "checked by grep": the claim above is only true while the tree
    agrees with it.

    Without this, the two docstring tests pass by tautology — they assert a
    docstring against itself. A fourth caller added later must either change
    the docstring or fail here.
    """
    callers = sorted(
        path.relative_to(REPO_ROOT).as_posix()
        for path in (REPO_ROOT / "server/loregarden").rglob("*.py")
        if path != GUARD_PATH and _calls_unregenerable_loss(path)
    )
    assert callers == [OPERATION_PATH.relative_to(REPO_ROOT).as_posix()], callers


# ===========================================================================
# Behaviour does not change, and the two entry points are NOT collapsed
# ===========================================================================


def test_unregenerable_loss_is_still_blind_to_the_trees_own_work(session, workspace):
    """C5: the entry points are NOT collapsed — the load-bearing assertion.

    If the extraction makes `unregenerable_loss` ask the whole guard, the
    operation reports `stranded_head` as `uncommitted` and refuses the
    `discard_uncommitted` arm on a merely dirty tree. A dirty tree with nothing
    ignored must be invisible to this half and visible to the other.
    """
    _ticket_, path = _tree(session, workspace, "LG-SEAM-DIRTY")
    _commit_in(path)
    (path / "scratch.txt").write_text("uncommitted\n")

    assert unregenerable_loss(path) is None, "the half that no premise can see sees the work"
    whole = checkout_removal_refusal(path)
    assert whole is not None and "uncommitted" in whole.lower(), whole


def test_a_stranded_head_is_still_reported_as_a_stranded_head(session, workspace):
    """C5: `checkout_loss`'s members keep their own words at the whole-guard
    entry point, and stay invisible at the other.

    The exact collapse C5 names: reported through `unregenerable_loss` a
    stranded HEAD would come back as the ignored-file/main-checkout answer, and
    through the operation as `uncommitted`.
    """
    _ticket_, path = _tree(session, workspace, "LG-SEAM-STRANDED")
    _commit_in(path)
    git(path, "checkout", "-q", "--detach", "HEAD")
    _commit_in(path, "stranded.txt")

    assert unregenerable_loss(path) is None
    whole = checkout_removal_refusal(path)
    assert whole is not None and whole.startswith("HEAD holds "), whole


def test_a_dirty_tree_is_answered_before_anything_is_walked(session, workspace):
    """C5 pins the ORDER, not just the count: `checkout_loss` is asked before
    the fallthrough.

    An extraction that asked `_ignored_loss` first would answer a dirty tree
    holding an `.env` with the `.env` — true, but not the thing the person has
    to fix first — and would pay for a walk on every dirty checkout.
    """
    _ticket_, path = _tree(session, workspace, "LG-SEAM-ORDER")
    _commit_in(path)
    (path / "scratch.txt").write_text("uncommitted\n")

    with _probes() as counts:
        whole = checkout_removal_refusal(path)

    assert whole is not None and "uncommitted" in whole.lower(), whole
    assert counts["status_ignored"] == 0 and counts["walk"] == 0, counts


def test_the_main_checkout_short_circuits_both_entry_points(session, workspace, repo):
    """C5: one sentence, two readers — and nothing is walked to reach it.

    The main checkout is the highest-cost refusal in the module; after the
    extraction it has one literal, so both entry points must still produce it
    and neither may fall through past it.
    """
    with _probes() as whole_counts:
        whole = checkout_removal_refusal(repo)
    with _probes() as half_counts:
        half = unregenerable_loss(repo)

    assert whole is not None and MAIN_CHECKOUT_SENTENCE in whole, whole
    assert half == whole, "the two entry points answer one directory differently"
    assert whole_counts["status_ignored"] == 0 and whole_counts["walk"] == 0, whole_counts
    assert half_counts["status_ignored"] == 0 and half_counts["walk"] == 0, half_counts


def test_ignored_loss_alone_does_not_answer_the_main_checkout_question(repo):
    """C5: the main half really moved OUT of the ignored half.

    `_ignored_loss` is called by name here — C5 names it — because this is the
    one assertion that distinguishes a real extraction from a copy left inside
    the walk. Asked of the repository's own main checkout, which holds nothing
    ignored and nothing precious, it must answer None: the main-checkout
    sentence coming back from here means the question is still asked twice,
    once per half.
    """
    ignored_loss = getattr(checkout_guard, "_ignored_loss", None)
    assert ignored_loss is not None, "checkout_guard._ignored_loss does not exist"

    assert ignored_loss(repo) is None, "the ignored-file half still answers about the main checkout"
    assert unregenerable_loss(repo) is not None, "the main check was dropped, not moved"


def test_both_entry_points_give_one_directory_the_same_ignored_file_sentence(session, workspace):
    """C5's drift test for the seam itself: one `_ignored_loss`, one answer.

    Asserts the REFUSAL from each before comparing them — two Nones compare
    equal and prove nothing, which is how a vacuous conformance test passes for
    years.
    """
    _ticket_, path = _precious_tree(session, workspace, "LG-SEAM-DRIFT")

    whole = checkout_removal_refusal(path)
    half = unregenerable_loss(path)

    assert whole is not None and ".env" in whole, whole
    assert half is not None and ".env" in half, half
    assert whole == half


def test_a_path_that_is_already_gone_loses_nothing_at_either_entry_point(tmp_path):
    """The empty/absent input from the edge matrix, at both halves.

    A directory already gone loses nothing; git only has to forget it. An
    extraction that moved the `exists()` check into one half and not the other
    would make one of these raise or ask git about a path that is not there.
    """
    missing = tmp_path / "never-existed"

    with _probes() as counts:
        assert checkout_removal_refusal(missing) is None
        assert unregenerable_loss(missing) is None

    assert counts == {"main_tree": 0, "status_ignored": 0, "walk": 0}, counts


def test_git_failing_to_list_what_it_ignores_fails_closed_at_both_entry_points(session, workspace):
    """The failing dependency, at both halves. `_ignored_entries` returns None
    on a non-zero exit, and a half that read that as "nothing is ignored" would
    destroy exactly the tree it cannot see into.

    The git subprocess is the one true external boundary here, so it is the
    only thing replaced; `main_working_tree` reads git through `git_trees` and
    is deliberately left real, so the main-checkout answer is not what is being
    measured.
    """
    _ticket_, path = _clean_tree(session, workspace, "LG-SEAM-GITFAIL")
    failed = mock.Mock(returncode=128, stdout="", stderr="fatal: not a git repository")

    with mock.patch.object(checkout_guard, "run_git", return_value=failed):
        whole = checkout_removal_refusal(path)
        half = unregenerable_loss(path)

    assert whole is not None and "ignores" in whole, whole
    assert half == whole, "one half fails closed and the other does not"
