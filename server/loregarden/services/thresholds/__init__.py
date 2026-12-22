"""The threshold registry: locators in code, resolved textually (lg-code-knowledge-1354).

Five watchdog thresholds declared once as constants and hand-copied into a skill
body is five chances to drift, silently, on both sides. This package is the one
answer to "what does the code enforce right now":

- `registry` holds one row per threshold an agent-facing document quotes —
  LOCATORS, never values.
- `resolve` reads the live value out of the code, textually, importing nothing.
- `scan` classifies every numeral in the corpus into two tiers and fails on a
  Tier-1 quote that mismatches or has nothing behind it.
- `documents` is the corpus: which document declares which resolution mode, and
  which consumers each one reaches.
- `render` writes the generated block and the stated-provenance footnote.
- `interpolate` resolves `{{lg:threshold:KEY}}` at render time.
- `audit` turns a scan into the counts the doctor finding publishes.
"""
