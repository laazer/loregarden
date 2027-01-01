#!/usr/bin/env python3
"""Write the threshold block into every document that is generated, not rendered.

`docs/thresholds.md` holds the whole table, written here from the registry. A
document read straight out of the worktree (`AGENTS.md`, `CLAUDE.md`, some common
assets) cannot use a placeholder, which would reach an agent as a literal brace,
so it carries the same renderer's footnote for the rows it quotes.

Run it after editing a threshold:

    uv run --project server python scripts/generate_threshold_docs.py

`server/tests/test_threshold_docs.py::test_generated_block_is_current` fails
while any block is stale, because a stale block tells an agent a number the code
does not enforce — which is the drift this whole mechanism exists to prevent.
The staleness test does NOT run this script: it renders with the same function
and compares, so it checks the file in the tree rather than the script's
idempotence.

`--check` writes nothing and exits non-zero when a block is stale, for a caller
that wants the answer without the edit.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
# A sibling module, found the same way whether this runs as a script or is
# loaded by path in a test.
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(_ROOT / "server"))

from managed_block import (  # noqa: E402
    RefusedError,
    read_lines,
    refuse_symlink,
    split_block,
    write_lines,
)

from loregarden.services.thresholds.documents import SOURCE_DOCS  # noqa: E402
from loregarden.services.thresholds.registry import THRESHOLDS  # noqa: E402
from loregarden.services.thresholds.render import (  # noqa: E402
    BLOCK_BEGIN,
    BLOCK_END,
    expected_block,
)

#: What is written above the block when a document has none yet. The block is
#: appended rather than placed by guesswork: where in a document it belongs is
#: the author's decision, and moving it is not this script's business.
_SECTION_HEADING = "## Thresholds"


def _compose(rest: list[str], block: list[str]) -> list[str]:
    body = [line for line in rest]
    while body and not body[-1].strip():
        body.pop()
    return [*body, "", _SECTION_HEADING, "", *block]


def write_document(root: Path, row, *, check: bool) -> tuple[bool, str]:
    """``(changed, message)`` for one document."""
    expected = expected_block(THRESHOLDS, row)
    if expected is None:
        return False, ""
    target = root / row.path
    if not target.is_file():
        return True, f"stale: {row.path} (missing)"
    refuse_symlink(target)
    original, newline = read_lines(target)
    rest, existing = split_block(original, BLOCK_BEGIN, BLOCK_END, path=target)
    block = [BLOCK_BEGIN, *expected.split("\n"), BLOCK_END]
    updated = _compose(rest, block) if not existing else _replace(original, block)
    if updated == original:
        return False, f"ok: {row.path} is current"
    if check:
        return True, f"stale: {row.path}"
    write_lines(target, updated, newline)
    return True, f"{'refreshed' if existing else 'installed'}: {row.path}"


def _replace(original: list[str], block: list[str]) -> list[str]:
    """The file with its existing block swapped in place, so nothing moves."""
    begin = next(i for i, line in enumerate(original) if line.strip() == BLOCK_BEGIN)
    end = next(i for i, line in enumerate(original) if line.strip() == BLOCK_END)
    return [*original[:begin], *block, *original[end + 1 :]]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true", help="report staleness, write nothing"
    )
    parser.add_argument("--root", default=str(_ROOT), help="the checkout to write into")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    if args.check:
        print("checking generated threshold documents (read-only)")
    stale = 0
    for row in SOURCE_DOCS:
        try:
            changed, message = write_document(root, row, check=args.check)
        except RefusedError as exc:
            if not args.check:
                raise
            print(f"stale: {row.path} (malformed managed block: {exc})")
            stale += 1
            continue
        if message:
            print(message)
        if changed and args.check:
            stale += 1
    if stale:
        print(
            "generated threshold documents are stale; recover with "
            "scripts/generate_threshold_docs.py"
        )
    elif args.check:
        print("generated threshold documents are current")
    return 1 if stale else 0


if __name__ == "__main__":
    raise SystemExit(main())
