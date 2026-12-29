"""The path-shaped tokens in a document's prose, each resolved to exactly one outcome.

The anchor set is DERIVED from here and is never hand-listed, because an author
who lists their own dependencies leaves out the one they forgot — in the
surveyed reference, the config file the prose spent two bullets on was in no
anchor list, so deleting the provider it describes would have made the page's
loudest warning false while the anchor still reported fresh.

**A citation is a slash-bearing token ending in a source extension.** The slash
is half the definition: `widget.py` on its own is prose, and counting it would
make `config.py` in a sentence a required anchor.

**`resolve` is a TOTAL function.** Every citation it finds comes back carrying
one of the four resolutions, FOREIGN included. A resolver that returned only
the resolvable ones would quietly require no anchor for the other 5,616 and
produce a document reporting fresh on a smaller count than it should have had —
the headline defect wearing a resolver's hat.

Measured against the live database joined with `git ls-files` (5,520 tracked
paths) on 2026-12-28: of 6,635 distinct citations, 419 EXACT, 600
SUFFIX_UNIQUE, 5,616 FOREIGN. 2,893 of 3,127 documents are reference-survey
findings citing paths inside the repository they surveyed, which is why FOREIGN
has to be a recorded outcome: without it the retrofit makes 1,386 documents
permanently SOURCE_GONE and unfixable by any re-anchor.

**Two accepted over-readings, both erring stale-side.** A path mentioned
incidentally in prose that happens to resolve becomes a required anchor the
prose does not depend on, and a path inside a fenced code block is read the same
as one in a sentence. Over-anchoring reports drift that does not matter;
under-anchoring reports fresh when it does. The remedy for both is editing the
body.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from loregarden.models.domain.document_anchor_enums import CitationResolution
from loregarden.services.git.git_subprocess import run_git

#: What counts as a source file, by extension. The set the repository's own
#: gates already grade. ADD A NEW EXTENSION HERE — one named place a reader can
#: find, rather than buried inside the regex below, which is built from it.
SOURCE_EXTENSIONS: frozenset[str] = frozenset(
    {
        "py",
        "ts",
        "tsx",
        "cjs",
        "mjs",
        "js",
        "jsx",
        "css",
        "sql",
        "yaml",
        "yml",
        "md",
        "sh",
        "toml",
        "json",
        "rs",
        "go",
    }
)

#: A slash-bearing token whose last segment ends in one of those extensions.
#: The lookbehind stops a match starting mid-token, and the lookahead stops
#: `widget.pyx` reading as `widget.py`.
_CITATION = re.compile(
    r"(?<![A-Za-z0-9_/.\-])"
    r"(?:[A-Za-z0-9_][A-Za-z0-9_.+\-]*/)+"
    r"[A-Za-z0-9_][A-Za-z0-9_.+\-]*"
    r"\.(?:" + "|".join(sorted(SOURCE_EXTENSIONS)) + r")"
    r"(?![A-Za-z0-9_])"
)


@dataclass(frozen=True)
class Citation:
    """One cited path, as written, and what it turned out to be."""

    #: The token exactly as the body wrote it, so a refusal can quote it back.
    token: str
    resolution: CitationResolution
    #: The tracked path it resolved to; "" when it resolved to none. The ANCHOR
    #: is written against this, not against the token: a body citing
    #: `pkg/config.py` anchors `server/pkg/config.py`, or the hasher reads a
    #: path that is not there and the document reads SOURCE_GONE forever.
    path: str


#: The two resolutions that become required anchors.
ANCHORING_RESOLUTIONS = frozenset({CitationResolution.EXACT, CitationResolution.SUFFIX_UNIQUE})


def _tail_matches(token: str, tracked: frozenset[str]) -> list[str]:
    """Tracked paths *token* is a whole-segment tail of.

    The naive form — `tracked.endswith(token)` — makes `g/widget.py` resolve to
    `pkg/widget.py`, so a tail has to begin at a path segment boundary.
    """
    suffix = "/" + token
    return sorted(path for path in tracked if path.endswith(suffix))


def resolve(body: str, tracked_paths: frozenset[str]) -> Sequence[Citation]:
    """Every citation in *body*, in the order the body writes them, deduplicated.

    An empty result is not an error: a document citing nothing resolves to
    nothing, and the document it describes is UNANCHORED rather than FRESH.

    With an empty *tracked_paths* — an unreadable `git ls-files`, a checkout
    with no commit — every citation is FOREIGN. Reading "nothing to compare
    against" as "everything matches" is this ticket in one line.
    """
    found: list[Citation] = []
    seen: set[str] = set()
    for match in _CITATION.finditer(body):
        token = match.group(0)
        if token in seen:
            continue
        seen.add(token)
        if token in tracked_paths:
            found.append(Citation(token, CitationResolution.EXACT, token))
            continue
        matches = _tail_matches(token, tracked_paths)
        if len(matches) == 1:
            found.append(Citation(token, CitationResolution.SUFFIX_UNIQUE, matches[0]))
        elif matches:
            found.append(Citation(token, CitationResolution.AMBIGUOUS, ""))
        else:
            found.append(Citation(token, CitationResolution.FOREIGN, ""))
    return tuple(found)


def tracked_paths(repo_root: Path) -> frozenset[str]:
    """Every path git tracks in *repo_root*.

    Read ONCE per freshness call and never once per citation: the reference's
    whole claim for this mechanism is that the check is cheap.

    Raises `OSError` when there is no checkout to read — which is the signal
    `freshness.state_for` turns into DETECTOR_UNAVAILABLE. Returning an empty
    set instead would be indistinguishable from a repository tracking nothing,
    and every citation would read FOREIGN as though somebody had looked.
    """
    if not repo_root.is_dir():
        raise OSError(f"not a checkout: {repo_root}")
    listed = run_git(["ls-files", "-z"], cwd=repo_root, check=False, capture_output=True, text=True)
    if listed.returncode != 0:
        raise OSError(
            f"git ls-files failed in {repo_root}: {(listed.stderr or listed.stdout).strip()}"
        )
    return frozenset(path for path in listed.stdout.split("\0") if path)
