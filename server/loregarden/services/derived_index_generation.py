"""The schema generation of a derived index, so a stored one can be refused.

A derived index is rows this build computed from source it no longer holds.
When the RULES that produced them change — which paths get a row, what a
column means, how a pass decides it is done — the rows are still there and
still well-formed, and nothing about reading them looks wrong. A generation
is the one token that makes that difference visible on read: the build stamps
what it computed under, and a reader that finds another token declines to
serve the rows rather than migrating or guessing at them.

**Equality only.** `==` and `!=`, never `<` or `>`, and never parsed into a
number or a date. "Newer is compatible" is exactly the inference this
mechanism exists to forbid: a generation is a name, not a position, and any
difference at all means rebuild. The format follows `FINGERPRINT_SCHEME` — a
short opaque lowercase token — because an integer invites ordering and a date
invites "newer than".

**Bumping one costs a cold build per checkout.** 12.7 s measured over 5,513
files on 2026-12-29, across roughly 90 live checkouts, and seeding is
unavailable to them until the first rebuild publishes a current generation
(`refresh._ancestor_partition`). That is the intended price of a bump, and the
reason the token is moved by hand rather than derived from anything.

**Two compare-on-read instances already exist, one layer down, and this module
records them rather than becoming a third:**

- `services/symbol_map/fingerprint.py :: FINGERPRINT_SCHEME` is hashed into
  every symbol fingerprint AND stored as its prefix, and `grounding.py`'s
  step 2 compares it on read: a scheme bump makes an old corpus
  `UNVERIFIABLE` — regroundable — rather than reporting false drift.
- `services/symbol_map/contents.py :: content_key` self-invalidates. It is a
  hash of the whole extraction, so an extractor that starts reading a file
  differently produces a different key and the old row is never handed out
  for it (`contents.py`'s own paragraph on why no extractor version is
  threaded in).

Neither is changed by lg-code-knowledge-1149, and neither is duplicated here.
What they do NOT cover is the index as a whole: a rule about which paths get
rows at all leaves every fingerprint and every content key untouched. That is
the gap the constant below fills, at the PARTITION level.

**Boundary against lg-code-knowledge-1189** (derived-artifact to
source-content anchors): if it needs a generation, it imports this module and
adds its instance here. Two generation vocabularies agree until the day one of
them is bumped, and then half the checkouts serve rows the other half refuses.
This module is named for the general question for that reason, and names one
constant per derived index.
"""

from __future__ import annotations

#: The generation the symbol map's partitions are built under. Bump it by hand
#: when the refresh's own rules change — which paths get rows, what a row's
#: column means — and every stored partition becomes unusable on the next
#: read, with NO migration. Compared only with == / != (see above).
SYMBOL_MAP_PARTITION_GENERATION = "smp1"

__all__ = ["SYMBOL_MAP_PARTITION_GENERATION"]
