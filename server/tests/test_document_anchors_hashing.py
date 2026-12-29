"""R1 and R2: a per-file CONTENT hash, and the precondition that makes it stable.

Specification artifact 4/8 (lg-code-knowledge-1189). An anchor stores the git
BLOB hash of one source file — sha1 over `blob <len>\\0` and the bytes — so an
unrelated commit does not invalidate it and an operator can check one by hand
with `git hash-object`. A text file's blob hash differs between a CRLF and an
LF checkout, so the hash is stable across operating systems only because
`.gitattributes` declares a global `text=auto`; git's LAST matching pattern
wins, so that line must sit ABOVE the three existing `-text` fixture lines.

Both orderings of `.gitattributes` load without error and only the fixture
bytes change, which is why the ordering assertion is the only thing that
catches it (spec 4/8, R2 risk).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from loregarden.services.document_anchors import hashing
from tests.document_anchor_fixtures import (
    TRACKED_FILES,
    anchor_repo_fixture,  # noqa: F401 - fixture by name
    commit,
    git,
)
from tests.repo_paths import OWN_CHECKOUT_ROOT

# ==========================================================================
# R1 — the hash is content, and it is git's
# ==========================================================================


def test_blob_hash_matches_git_hash_object(anchor_repo: Path):
    """AC1. The anchor is checkable by hand: `git hash-object` on the same file."""
    for rel in TRACKED_FILES:
        data = (anchor_repo / rel).read_bytes()
        expected = git(anchor_repo, "hash-object", rel).stdout.strip()

        assert hashing.blob_hash(data) == expected, rel


def test_an_unrelated_commit_leaves_every_anchor_equal(anchor_repo: Path):
    """AC1. A commit touching no anchored file changes no anchor: content, not history."""
    before = {rel: hashing.blob_hash((anchor_repo / rel).read_bytes()) for rel in TRACKED_FILES}
    (anchor_repo / "UNRELATED.txt").write_text("a commit about something else\n", encoding="utf-8")
    head_before = git(anchor_repo, "rev-parse", "HEAD").stdout.strip()
    commit(anchor_repo, "chore: something else entirely")

    after = {rel: hashing.blob_hash((anchor_repo / rel).read_bytes()) for rel in TRACKED_FILES}

    assert git(anchor_repo, "rev-parse", "HEAD").stdout.strip() != head_before
    assert after == before


def test_blob_hash_is_not_a_bare_digest_of_the_bytes():
    """BREAK: the smallest wrong implementation is `sha1(data).hexdigest()`.

    It is 40 lowercase hex characters, it is stable, it is deterministic, and it
    agrees with itself on every round trip — so every test that only compares a
    hash to another of its own hashes still passes. Only the git header pins it.
    """
    data = b"def render():\n    return 1\n"

    digest = hashing.blob_hash(data)

    assert digest != hashlib.sha1(data).hexdigest()
    assert digest != hashlib.sha256(data).hexdigest()
    assert digest == hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def test_blob_hash_of_an_empty_file_is_gits_empty_blob(anchor_repo: Path):
    """BREAK: boundary. An empty file is where a length-prefix bug shows first,
    and git's answer for it is a constant anyone can check."""
    (anchor_repo / "pkg/empty.py").write_bytes(b"")

    assert hashing.blob_hash(b"") == git(anchor_repo, "hash-object", "pkg/empty.py").stdout.strip()


def test_blob_hash_refuses_a_str():
    """BREAK: spec 4/8 risk — a caller handing it a `str` hashes a different
    object and every anchor silently mismatches. It must raise, not encode."""
    with pytest.raises(TypeError):
        hashing.blob_hash("def render():\n    return 1\n")  # type: ignore[arg-type]


def test_blob_hash_is_lowercase_hex_of_forty_characters():
    """The wire format an operator compares against `git hash-object` output."""
    digest = hashing.blob_hash(b"x")

    assert len(digest) == 40
    assert digest == digest.lower()
    assert all(character in "0123456789abcdef" for character in digest)


# ==========================================================================
# R1 — the body hash is a different function, and is never an anchor
# ==========================================================================


def test_body_hash_is_not_the_blob_hash_and_normalises_line_endings():
    """BREAK: one function for both would make the witness (R8) and the anchor
    the same value, so a body edit and a source edit would be indistinguishable.

    CRLF and bare CR normalise to LF, so a re-anchor after a pure line-ending
    change is correctly judged as no change and still needs a reason (A9).
    """
    body = "# Title\n\nOne line.\n"

    assert hashing.body_hash(body) != hashing.blob_hash(body.encode("utf-8"))
    assert hashing.body_hash("# Title\r\n\r\nOne line.\r\n") == hashing.body_hash(body)
    assert hashing.body_hash("# Title\r\rOne line.\r") == hashing.body_hash(
        "# Title\n\nOne line.\n"
    )
    assert len(hashing.body_hash(body)) == 64


def test_body_hash_separates_bodies_that_differ_by_one_character():
    """BREAK: a normaliser that stripped all whitespace would pass the test above
    and collapse two different documents onto one witness."""
    assert hashing.body_hash("# Title\n\nOne line.\n") != hashing.body_hash(
        "# Title\n\nOne lines.\n"
    )
    assert hashing.body_hash("a b\n") != hashing.body_hash("ab\n")


# ==========================================================================
# R2 — the precondition is declared, ordered, and stated where the hasher is
# ==========================================================================

GITATTRIBUTES = OWN_CHECKOUT_ROOT / ".gitattributes"

#: The three byte-exact fixture trees that must keep their `-text` and must stay
#: BELOW the new global line (spec 4/8).
FIXTURE_OVERRIDES = (
    "client/src/test/fixtures/**",
    "scripts/mutation/fixtures/**",
    "server/tests/fixtures/**",
)


def _attribute_lines() -> list[tuple[int, str]]:
    """Every non-comment, non-blank line of `.gitattributes`, with its index."""
    lines = GITATTRIBUTES.read_text(encoding="utf-8").splitlines()
    return [
        (index, line.strip())
        for index, line in enumerate(lines)
        if line.strip() and not line.strip().startswith("#")
    ]


def test_gitattributes_text_auto_precedes_fixture_overrides():
    """AC2, the named test. Git's last matching pattern wins, so the global
    declaration goes first and the fixture trees keep their `-text`."""
    entries = _attribute_lines()
    globals_ = [i for i, line in entries if line.split()[0] == "*" and "text=auto" in line.split()]
    assert globals_, (
        ".gitattributes declares no global `* text=auto`, so a blob hash is not "
        f"stable across checkouts; it holds {[line for _, line in entries]}"
    )

    overrides = {line.split()[0]: i for i, line in entries if "-text" in line.split()[1:]}
    assert set(FIXTURE_OVERRIDES) <= set(overrides), (
        f"the byte-exact fixture trees lost their `-text` entries: {sorted(overrides)}"
    )
    for pattern in FIXTURE_OVERRIDES:
        assert max(globals_) < overrides[pattern], (
            f"`* text=auto` is at line {max(globals_)} and `{pattern} -text` at "
            f"{overrides[pattern]}; git's LAST match wins, so this ordering strips "
            "the fixture trees of their byte-exactness"
        )


def test_git_itself_agrees_on_both_halves_of_the_precondition():
    """BREAK: the ordering test reads the file; this one asks git, which is the
    only authority on last-match-wins. A parser that agreed with a wrong file
    would pass the test above and fail this one."""
    source = git(OWN_CHECKOUT_ROOT, "check-attr", "text", "--", "server/loregarden/main.py").stdout
    fixture = git(
        OWN_CHECKOUT_ROOT, "check-attr", "text", "--", "server/tests/fixtures/placeholder.json"
    ).stdout

    assert source.strip().endswith(": auto"), (
        "git reports no `text` attribute for an ordinary source file, so nothing "
        f"normalises its line endings: {source.strip()!r}"
    )
    assert fixture.strip().endswith(": unset"), (
        f"the fixture tree lost its `-text`: {fixture.strip()!r}"
    )


def test_the_hasher_states_its_precondition():
    """AC2. The precondition is stated where the detector lives, so a reader who
    reaches for `blob_hash` learns what it depends on without finding this test."""
    docstring = hashing.__doc__ or ""

    assert ".gitattributes" in docstring
    assert "text=auto" in docstring


def test_no_anchor_field_stores_a_commit_sha_or_a_modification_time():
    """AC1. "Not a commit sha, not a timestamp" is a claim about the SCHEMA, and
    a column named `commit_sha` or `mtime` on the anchor row would make the
    passing hash tests irrelevant."""
    from loregarden.models.domain import document_anchor_tables  # noqa: F401 - registers the tables
    from sqlmodel import SQLModel

    columns = {column.name for column in SQLModel.metadata.tables["document_anchors"].columns}

    assert "blob_hash" in columns
    forbidden = {"commit_sha", "commit", "head_sha", "mtime", "modified_at", "source_mtime"}
    assert not (columns & forbidden), f"document_anchors stores history, not content: {columns}"
