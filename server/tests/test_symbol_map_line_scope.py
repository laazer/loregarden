"""A persisted positional identifier states its scope (lg-code-knowledge-1146,
criterion 10).

Its own module, and deliberately not beside the `MapOutcome` tests: those
cannot even be collected until the enum exists, and a criterion whose whole
deliverable is a comment at a definition must be able to fail on its own
assertion rather than on somebody else's import.

A line number is the one field in this schema that is true of exactly one
commit. `fingerprint` beside it (lg-code-knowledge-368, landed) is the
identity, and nothing says so where either `line` is defined. No rename, no
schema change: the deliverable is the note.

`OWN_CHECKOUT_ROOT` rather than `REPO_ROOT`, because the source files under
assertion belong to THIS branch — read through the override, a note this
branch adds reads as missing whenever `LOREGARDEN_REPO_ROOT` names the primary
checkout (`tests/repo_paths.py`'s own docstring).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

#: The two places this repository persists a line number, with the definition
#: each note must sit at. Read from source rather than from a docstring: a
#: `#:` field comment is where the next author stands, and it cannot be
#: reached at runtime.
_LINE_DEFINITIONS = (
    (Path("server/loregarden/models/domain/symbol_map_tables.py"), "line: int"),
    (Path("server/loregarden/services/symbol_map/store.py"), "line: int"),
)

#: What the note has to say, as the three claims rather than as a sentence: a
#: wording assertion would fail on a rewrite that still says all three.
_REQUIRED_CLAIMS = (
    ("head_sha",),
    ("reformat",),
    ("rename",),
    ("fingerprint",),
)


def _note_above(source: str, definition: str) -> str:
    """The comment block immediately above *definition*, as one lowered string."""
    lines = source.splitlines()
    index = next(i for i, text in enumerate(lines) if text.strip().startswith(definition))
    collected: list[str] = []
    cursor = index - 1
    while cursor >= 0 and lines[cursor].strip().startswith("#"):
        collected.append(lines[cursor].strip().lstrip("#").strip())
        cursor -= 1
    return " ".join(reversed(collected)).lower()


@pytest.mark.parametrize(
    ("relative", "definition"),
    _LINE_DEFINITIONS,
    ids=["symbol-map-symbol-row", "symbol-location-value"],
)
def test_a_persisted_line_number_states_its_scope_where_it_is_defined(relative, definition):
    """Criterion 10. Both places, read from the source files themselves.

    A line number is the one field in this schema that is true only of one
    commit, and the `fingerprint` column beside it (lg-code-knowledge-368,
    landed) is the identity. The note has to be AT the definition, because the
    author who is about to anchor a claim on a line is standing there.
    """
    source = (OWN_CHECKOUT_ROOT / relative).read_text(encoding="utf-8")
    note = _note_above(source, definition)
    assert note, f"{relative}: no comment at all above `{definition}`"
    for claim in _REQUIRED_CLAIMS:
        assert any(word in note for word in claim), (
            f"{relative}: the note above `{definition}` does not say {claim[0]}; "
            "criterion 10 asks for the sha scope, the instability under "
            "reformat and rename, and that the fingerprint is the identity"
        )
    assert "identity" in note, (
        "the note must say the line is never the identity, not merely that a "
        "fingerprint exists next to it"
    )
