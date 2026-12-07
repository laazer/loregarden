"""`review_kit.capture_exists`: whether the bytes behind a capture_id are there.

lg-carry-product-2946. `is_capture_id` answers "is this spellable by our store";
nothing answered "did our store ever write it", so the visual lane's evidence
requirement — the one rule that ties its verdict to pixels somebody else can
open — was satisfied by a well-formed invented string.

Two halves, and the second is why this module exists at all:

- **The predicate**, exercised against a real directory tree rather than a mock.
  Existence is a question about the filesystem; a mocked `Path` proves only that
  the test author agrees with themselves.
- **One owner of the layout.** The store is PER-TICKET
  (`captures_root()/<ticket_id>/<capture_id>`, written by `_store_capture`), and
  `capture_path` is the function that already knows that. A second
  `captures_root() / …` expression here would be the drift AC2 exists to
  prevent, and the specific wrong turn is measured: of the 188 distinct capture
  ids live records carry, 0 are missing under their own ticket's directory and
  all 188 are missing under a flat `captures_root()`. A flat predicate passes
  every unit test an author would naturally write (fabricate an id, assert
  held) and holds all 25 honest records forever.

Every test here points `settings.review_captures_dir` at a `tmp_path`.
`captures_root()` resolves against `settings.repo_root` at call time, so a test
that did not would read the worktree's own `data/review-captures` — empty in a
fresh worktree, which makes every id look missing and every assertion below
pass for the wrong reason.

`capture_exists` is reached as `review_kit.capture_exists` so this module still
collects while the implementation is red.
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from uuid import uuid4

import pytest
from loregarden.config import settings
from loregarden.services import review_kit, visual_qa_result

#: What `_store_capture` writes: a PNG signature and some bytes. Existence is
#: the only question this predicate owns, so the content is deliberately not
#: load-bearing — but it is a real image, because a fixture that could not have
#: come from the store teaches the next reader the wrong shape.
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32

STORED_ID = "a" * 32 + ".png"
OTHER_ID = "b" * 32 + ".png"


@pytest.fixture(name="store")
def store_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The review capture store, rooted in `tmp_path` and otherwise empty."""
    root = tmp_path / "review-captures"
    monkeypatch.setattr(settings, "review_captures_dir", root)
    return root


@pytest.fixture(name="ticket_id")
def ticket_id_fixture() -> str:
    return str(uuid4())


def _write(store: Path, *parts: str) -> Path:
    path = store.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PNG)
    return path


# ---- AC2: the predicate, over a real tree --------------------------------------------


def test_a_capture_the_store_wrote_exists(store: Path, ticket_id: str):
    _write(store, ticket_id, STORED_ID)

    assert review_kit.capture_exists(ticket_id, STORED_ID) is True


def test_a_capture_nothing_wrote_does_not_exist(store: Path, ticket_id: str):
    """The defect itself: a well-formed id that was never stored.

    `is_capture_id` says yes to this string, which is exactly how the visual
    lane's evidence requirement came to accept it.
    """
    assert review_kit.is_capture_id(STORED_ID) is True
    assert review_kit.capture_exists(ticket_id, STORED_ID) is False


def test_a_capture_stored_flat_at_the_root_does_not_exist(store: Path, ticket_id: str):
    """The mutation that passes every other test in this module: resolving
    `captures_root() / capture_id` instead of delegating to `capture_path`.

    This is not hypothetical — it is the fix the ticket originally prescribed.
    Measured read-only on the live database: all 188 distinct capture ids live
    records carry are missing under a flat root, so a flat predicate holds all
    25 honest records forever while reporting green here.
    """
    _write(store, STORED_ID)

    assert review_kit.capture_exists(ticket_id, STORED_ID) is False


def test_a_capture_stored_under_another_ticket_does_not_exist(store: Path, ticket_id: str):
    """One ticket's evidence is not another's. Kills a predicate that globs the
    store, or that ignores the ticket argument it was handed."""
    _write(store, str(uuid4()), STORED_ID)

    assert review_kit.capture_exists(ticket_id, STORED_ID) is False


def test_the_ticket_argument_is_not_ignored(store: Path, ticket_id: str):
    """Same id, two tickets, one stored. A predicate that drops `ticket_id`
    answers True for both and passes the single-ticket tests above."""
    _write(store, ticket_id, STORED_ID)
    other_ticket = str(uuid4())

    assert review_kit.capture_exists(ticket_id, STORED_ID) is True
    assert review_kit.capture_exists(other_ticket, STORED_ID) is False


def test_the_capture_argument_is_not_ignored(store: Path, ticket_id: str):
    """And the mirror: a predicate that only checks the ticket's directory
    exists answers True for every id once one capture is stored."""
    _write(store, ticket_id, STORED_ID)

    assert review_kit.capture_exists(ticket_id, STORED_ID) is True
    assert review_kit.capture_exists(ticket_id, OTHER_ID) is False


def test_an_empty_store_answers_false_rather_than_raising(store: Path, ticket_id: str):
    """The store directory need not exist: a workspace whose lane has never
    attached a capture has no directory at all, and the hold must be able to
    say "nothing answers this id" rather than crash inside a verdict."""
    assert not store.exists()
    assert review_kit.capture_exists(ticket_id, STORED_ID) is False


@pytest.mark.parametrize(
    "capture_id",
    [
        "",
        "a" * 31 + ".png",
        "a" * 33 + ".png",
        "A" * 32 + ".png",
        "a" * 32 + ".pdf",
        "../" + "a" * 32 + ".png",
        "nested/" + "a" * 32 + ".png",
        "/etc/passwd",
    ],
)
def test_a_malformed_capture_id_does_not_exist(store: Path, ticket_id: str, capture_id: str):
    """Delegating to `capture_path` inherits its id regexes, so a traversal
    attempt is refused by shape before any path is built. Asserted here because
    the predicate's callers pass ids straight from a record."""
    assert review_kit.capture_exists(ticket_id, capture_id) is False


@pytest.mark.parametrize("bad_ticket", ["", "not a ticket id", "../..", "a" * 65])
def test_a_malformed_ticket_id_does_not_exist(store: Path, bad_ticket: str):
    _write(store, "a" * 36, STORED_ID)

    assert review_kit.capture_exists(bad_ticket, STORED_ID) is False


def test_a_directory_in_the_capture_id_s_place_is_not_a_capture(store: Path, ticket_id: str):
    """`capture_path` asks `is_file`, not `exists`. A directory named like a
    capture id is not bytes a reviewer can open."""
    (store / ticket_id / STORED_ID).mkdir(parents=True)

    assert review_kit.capture_exists(ticket_id, STORED_ID) is False


def test_the_same_question_gets_the_same_answer_twice(store: Path, ticket_id: str):
    """Determinism: no caching that would answer from a store state that has
    since changed. A pruned capture must read as absent on the next verdict."""
    _write(store, ticket_id, STORED_ID)
    assert review_kit.capture_exists(ticket_id, STORED_ID) is True
    assert review_kit.capture_exists(ticket_id, STORED_ID) is True

    (store / ticket_id / STORED_ID).unlink()

    assert review_kit.capture_exists(ticket_id, STORED_ID) is False
    assert review_kit.capture_exists(ticket_id, STORED_ID) is False


def test_the_predicate_answers_a_boolean_and_not_a_path(store: Path, ticket_id: str):
    """`capture_path` returns `Path | None`, which is truthy-but-not-True. A
    caller writing `if not capture_exists(...)` is fine either way; a test
    asserting `is True` is not, and the hold's detail is built from this answer."""
    _write(store, ticket_id, STORED_ID)

    answer = review_kit.capture_exists(ticket_id, STORED_ID)

    assert answer is True
    assert review_kit.capture_exists(ticket_id, OTHER_ID) is False


# ---- AC2: one owner, and it is the one that owns the layout ---------------------------


def test_the_predicate_takes_the_ticket_and_the_capture_in_that_order():
    """AC2's signature, corrected from the ticket's original one-argument form.

    The store is per-ticket, so a one-argument `capture_exists(capture_id)` can
    never find a file. Pinned by name and order because the call site passes
    both positionally.
    """
    parameters = list(inspect.signature(review_kit.capture_exists).parameters)

    assert parameters == ["ticket_id", "capture_id"]


def _top_level_functions(module) -> list[ast.FunctionDef]:
    tree = ast.parse(inspect.getsource(module))
    return [node for node in tree.body if isinstance(node, ast.FunctionDef)]


def test_the_predicate_sits_immediately_after_capture_path():
    """AC2's placement. Not cosmetic: the next reader looking for "does this
    capture exist" finds it beside the function that resolves the path, which
    is what stops a second answer being written somewhere else."""
    names = [node.name for node in _top_level_functions(review_kit)]

    assert "capture_exists" in names, names
    assert names[names.index("capture_path") + 1] == "capture_exists", names


def test_the_predicate_delegates_to_capture_path_and_never_rebuilds_the_path():
    """AC2's substance, and the only structural assertion that can catch the
    flat-store bug before it reaches a verdict.

    A predicate that names `captures_root` has become the store layout's second
    owner, and the two drift the day the layout changes — which is precisely
    how the ticket's own prescription came to describe a store that has not
    existed since `_store_capture` started writing per-ticket directories.
    """
    node = next(
        function
        for function in _top_level_functions(review_kit)
        if function.name == "capture_exists"
    )
    called = {
        child.func.id
        for child in ast.walk(node)
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
    }
    attributes = {child.attr for child in ast.walk(node) if isinstance(child, ast.Attribute)}
    names = {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}

    assert "capture_path" in called, called
    assert "captures_root" not in names, "the layout has one owner, and it is capture_path"
    assert not attributes & {"is_file", "exists"}, attributes


# ---- AC2/AC4: the verdict side owns no filesystem question ----------------------------


def test_the_visual_lane_module_opens_no_file_itself():
    """AC2. `visual_qa_result` asks `review_kit`; it does not look.

    The whole point of the predicate is that the existence question has one
    owner. An `is_file()` beside the hold would satisfy every behavioural test
    in `test_visual_qa_lane_holds.py` and reintroduce the second owner.
    """
    tree = ast.parse(inspect.getsource(visual_qa_result))
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}

    assert not attributes & {"is_file", "exists", "iterdir", "glob"}, attributes
    assert "captures_root" not in names, names
    assert "capture_path" not in names, "ask capture_exists; capture_path answers a path"


def _validator_functions(module) -> list[ast.FunctionDef]:
    """Every method of ``module`` carrying a `model_validator` decorator."""
    tree = ast.parse(inspect.getsource(module))
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any("model_validator" in ast.dump(decorator) for decorator in node.decorator_list)
    ]


def test_no_model_validator_asks_the_store_anything():
    """AC4, structurally. The behavioural half is in
    `test_visual_qa_lane_holds.py` (a record whose captures were pruned still
    validates); this is the half that catches an implementer who wires the
    predicate into `_check_evidence` because that is where the shape check
    already lives.

    The reason is load-bearing: `latest_visual_qa_result` RAISES on a record
    that no longer validates, so an existence check inside a validator turns a
    capture pruned from the store next month into a raise on an honest past
    record — a verdict that cannot be read rather than a hold that names what
    is missing.
    """
    validators = _validator_functions(visual_qa_result)
    assert validators, "the module's honesty rules are model validators; none were found"

    for node in validators:
        names = {child.id for child in ast.walk(node) if isinstance(child, ast.Name)}
        attributes = {child.attr for child in ast.walk(node) if isinstance(child, ast.Attribute)}
        forbidden = names & {"capture_exists", "capture_path", "captures_root", "open"}
        assert not forbidden, f"{node.name} asks the filesystem: {forbidden}"
        assert not attributes & {"is_file", "exists", "read_bytes"}, node.name
