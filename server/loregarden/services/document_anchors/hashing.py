"""The two hashes: one per anchored source file, one for the document's own body.

**`blob_hash` is git's.** sha1 over the bytes `blob <length>\\0` and then the
file's bytes — exactly what `git hash-object` returns — so an operator can
verify an anchor by hand with one command. It is a content fingerprint and not
a security boundary; sha1 is chosen because it is what git itself stores.

Computed in process, never by a `git hash-object` subprocess per file: the
reference this came from makes cheapness its whole claim, and 52 subprocesses
on the worst document is not cheap.

**THE PRECONDITION.** A text file's blob hash differs between a CRLF checkout
and an LF one, so these hashes are stable across operating systems only because
`.gitattributes` declares a global `* text=auto` and git normalizes line endings
on the way in. That declaration sits ABOVE the `-text` fixture lines there,
because git's last matching pattern wins. Remove it, or let a later line
override it, and every anchor written on one machine reads as drifted on
another — with nothing failing anywhere to say so.

A future `git add --renormalize` would rewrite blobs and drift every anchor at
once. Named here as a known risk rather than handled: there is nothing a hasher
can do about it, and an operator doing it deliberately needs to know.

**`body_hash` is a different function on purpose.** sha256 over the markdown
body with CRLF and bare CR folded to LF. It is the WITNESS a re-anchor is
checked against, never an anchor: one function for both would make a body edit
and a source edit indistinguishable, and the normalization is what makes a
re-anchor after a pure line-ending change correctly read as *no change* and
still require a recorded reason.
"""

from __future__ import annotations

import hashlib

#: The header git puts in front of a blob's bytes before hashing it.
_BLOB_HEADER = b"blob %d\0"


def blob_hash(data: bytes) -> str:
    """The git blob hash of *data*, as 40 lowercase hex characters.

    `bytes` only. A `str` argument is a `TypeError` rather than an implicit
    encode: hashing a differently-encoded object returns a digest that is the
    right shape, stable, and wrong, so every anchor on it mismatches silently.
    """
    try:
        # `memoryview` is the buffer protocol asking the question directly: a
        # `str` has no buffer, so this is where it is refused rather than being
        # encoded behind the caller's back.
        payload = bytes(memoryview(data))
    except TypeError as exc:
        raise TypeError(f"blob_hash takes the file's bytes, not {type(data).__name__}") from exc
    return hashlib.sha1(_BLOB_HEADER % len(payload) + payload, usedforsecurity=False).hexdigest()


def body_hash(text: str) -> str:
    """sha256 over *text* with line endings folded to LF: the re-anchor witness."""
    normalised = text.replace("\r\n", "\n").replace("\r", "\n")
    return hashlib.sha256(normalised.encode("utf-8")).hexdigest()
