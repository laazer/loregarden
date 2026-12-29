"""Whether a derived DOCUMENT still describes the sources it was written from.

lg-code-knowledge-1189. A document — a `write_document` artifact, `run_id` NULL
and format markdown — carries an anchor set derived from its own citations: one
git blob hash per source file its prose depends on. `freshness.state_for`
re-hashes them against the checkout in front of it and answers with one of five
states. Nothing is cached: the answer is recomputed on every read and persisted
nowhere except the stamp `reanchor` writes, because a stored verdict is a
verdict about a moment that has passed.

**How this differs from `services/symbol_map/grounding.py`, which answers a
question of the same shape.** Grounding asks whether a memory node's SYMBOL
anchors still name the symbols they were written against; it needs a symbol-map
partition for the checkout and returns UNVERIFIABLE without one. This package
asks whether a document's SOURCE FILES still hold the bytes they held, at
file-content granularity, with no index at all — which is the point: the check
has to be cheap enough to run on every read and every stage transition, and an
answer that depends on an index is an answer most checkouts cannot give. The
two also disagree about vocabulary on purpose: grounding's MOVED has no
referent for a file-content hash, and its UNVERIFIABLE folds "no index" together
with "detector down", which this package separates into SOURCE_GONE and
DETECTOR_UNAVAILABLE because their remedies differ.

The modules, and why they are split this way:

- `hashing` — the two hashes, and the `.gitattributes` precondition that makes
  the first of them stable.
- `citations` — path-shaped tokens in a body, each resolved to exactly one
  outcome. The anchor set is DERIVED here and is never hand-listed.
- `freshness` — the predicate. It imports nothing from `reanchor`, so the
  transition gate, the four agent read paths, the MCP tools and the API can
  import the answer without pulling in the writer — exactly how
  `symbol_map/freshness.py` is split from `symbol_map/store.py`.
- `reanchor` — the only writer of an anchor set, and the only writer of a
  `fresh` stamp. One artifact per invocation, witnessed, and refused outright
  while any anchored source has vanished.
- `anchor_counts` — the invariant reconciling the denormalised count the
  database's CHECK has to read.
"""
