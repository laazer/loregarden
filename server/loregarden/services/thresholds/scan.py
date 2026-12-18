"""The two-tier scanner: every quoted number in the corpus, classified (AC2).

Read literally, "fail on a number with nothing behind it" is unshippable: the
corpus holds roughly a hundred numerals and most of them are ticket ids,
dependency versions, dates, ports, HTTP statuses and measurements. So the
scanner sorts every numeral into one of two tiers, and only one of them can
fail:

- **Tier 1** is threshold-shaped: its sentence carries a cue from the FROZEN cue
  list, or a backticked ALL_CAPS identifier, a backticked `--flag`, or a
  backticked `LOREGARDEN_*` var. A Tier-1 quote must be registered, and
  `MISMATCHED` and `NO_CONSTANT` both fail — a quote in no row at all is
  `NO_CONSTANT`, which is what keeps the criterion's teeth.
- **Tier 2** is classified and counted, never failed, into the FROZEN class
  list. A Tier-2 numeral fitting no class is `NOT_EVALUATED` and is published as
  such; it is never a pass.

Both lists are frozen by the spec. Widening either is the silent failure this
ticket exists to prevent: a class that exempts more than its name claims ships
green and resolves nothing, which is the worst outcome available. Two
exemptions are therefore rules rather than holes — a `measurement` REQUIRES a
date beside it, and a ticket reference must be an external id or `#`-prefixed,
because a bare `595` in prose is shape-identical to a threshold.

Inline backticks are not an exemption. Only a fenced block is: `timeout: 600000`
is a real quote written in inline backticks, and it is in the live corpus
exactly that way.

**Order, where a numeral could be two things.** A numeral a sentence ATTRIBUTES
to a registry row is always checked against the code, cue or no cue — that is
what keeps the criterion's teeth. Only an unattributable numeral falls through
to the exemption classes, and a DATED measurement is taken as the measurement it
says it is rather than demanding a constant be invented for an incident report.
A date is the whole of that exemption's price: an undated measurement is
`NOT_EVALUATED` and published as a hole, because an undated exemption reads as
coverage.

**A date is not a quote.** It is what dates a measurement, so a date is held
back rather than reported as three quotes (its year, month and day), and the
`date` class is emitted only for a text whose numerals are all dates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from loregarden.models.domain.threshold_enums import ProvenanceKind, ResolutionOutcome
from loregarden.services.thresholds.resolve import resolve_locator, value_in_declared_unit

#: FROZEN by the spec (assumption A2). Widening it needs a new census, attached.
#: A cue inside SNAKE_CASE is not a cue: `\bcap\b` does not match
#: `SKILL_PROMPT_CAP`, and the identifier limb below is what catches that
#: sentence. Without the word boundary every `max_cap_value` drags unrelated
#: numerals into the fail set, which is how a scanner gets deleted within a day.
CUES: tuple[str, ...] = (
    "at most",
    "at least",
    "default",
    "cap",
    "capped",
    "limit",
    "ceiling",
    "threshold",
    "timeout",
    "budget",
    "over",
    "under",
    "per",
    "exceeds",
    "no more than",
    "no fewer than",
)

_CUE_RE = re.compile("|".join(rf"\b{re.escape(cue)}\b" for cue in CUES), re.IGNORECASE)


class QuoteTier(StrEnum):
    """Which tier a numeral occurrence landed in."""

    TIER_1 = "tier_1"
    TIER_2 = "tier_2"


class Tier2Class(StrEnum):
    """FROZEN by the spec. Each class has a fixture that lands in it and no other."""

    TICKET_REFERENCE = "ticket-reference"
    DEPENDENCY_VERSION = "dependency-version"
    DATE = "date"
    PORT = "port"
    HTTP_STATUS = "http-status"
    MEASUREMENT = "measurement"
    CODE_SAMPLE = "code-sample"


class Tier2Hole(StrEnum):
    """A stated hole the audit publishes a count for, as a typed member.

    The count used to be derived by prefix-matching this module's `detail`
    prose, so rewording a sentence took the published number to 0 with every
    test still green — "nothing checked this" reading as "checked and fine",
    which is the failure AC12 clause (c) is written against.
    """

    #: A single digit in a cue sentence that is in no registry row: examined,
    #: deliberately not failed, and counted so the exemption is visible.
    SINGLE_DIGIT = "single-digit"
    #: A numeral inside a fenced block: a code sample, not a quote.
    FENCED_BLOCK = "fenced-block"


@dataclass(frozen=True)
class Quote:
    """One numeral occurrence, and what checking it concluded."""

    numeral: str
    tier: QuoteTier
    outcome: ResolutionOutcome
    path: str
    line: int
    #: The registry key it was attributed to; "" when none could be.
    key: str = ""
    #: What a reader needs to act on the outcome — never empty on a failure.
    detail: str = ""
    #: What the code says, as text, when that could be read. "" when it could not.
    constant: str = ""
    tier2_class: Tier2Class | None = None
    #: The stated hole this quote falls in, when it falls in one.
    hole: Tier2Hole | None = None


@dataclass(frozen=True)
class ScanResult:
    """Every quote found, and every document that could not be read.

    `unreadable` is the reason the audit can be WARN rather than PASS: a
    `try: read except: continue` loop reports '0 unresolved' over a corpus it
    never opened, which is the conflict-check bug CLAUDE.md records.
    """

    quotes: tuple[Quote, ...] = ()
    unreadable: tuple[str, ...] = ()


#: A numeral: digits, with thousands separators and decimal points kept inside
#: it. No exclusion of an adjacent hyphen or en-dash, so `1200-line cap` and
#: `600–800ms` are both found rather than skipped by the punctuation next door.
_NUMERAL_RE = re.compile(r"\d[\d,_.]*")

#: A full external id, a `#`-prefixed number, or a migration id. A bare number
#: is deliberately NOT a ticket reference: see the module docstring.
_TICKET_RE = re.compile(
    r"\b[a-z]{2,4}-[a-z][a-z-]*-\d+\b|#\d+\b|(?i:\bmigrations?\s+#?\d{3,4}\b)|\b\d{8}_[a-z][\w]*\b"
)

#: Only these names version a numeral. A declared list, because "a word then a
#: number" would exempt most of the corpus.
_TOOLS = (
    "React",
    "Jest",
    "Pydantic",
    "Python",
    "TypeScript",
    "Vite",
    "Zustand",
    "FastAPI",
    "SQLModel",
    "SQLAlchemy",
    "Tauri",
    "Node",
    "npm",
    "SQLite",
    "pytest",
    "oxlint",
    "lefthook",
    "Alembic",
    "Vitest",
    "Ruff",
    "Pylint",
    "httpx",
    "uvicorn",
    "Obsidian",
    "Opus",
    "Sonnet",
    "Haiku",
    "Fable",
    "Tailwind",
)
_VERSION_RE = re.compile(rf"\b(?:{'|'.join(re.escape(tool) for tool in _TOOLS)})\s+v?\d[\d.]*\b")

#: ISO, `YYYY-MM`, and `Month YYYY`.
_MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
_DATE_RE = re.compile(
    rf"\b\d{{4}}-\d{{2}}(?:-\d{{2}})?\b|\b(?:{'|'.join(_MONTHS)})\s+\d{{4}}\b",
    re.IGNORECASE,
)

_PORT_RE = re.compile(
    r"(?i:\bports?\s+\d{2,5}\b)|\b\d{1,3}(?:\.\d{1,3}){3}:\d{2,5}\b|\blocalhost:\d{2,5}\b"
)
_HTTP_RE = re.compile(r"(?i:\bhttp\s+\d{3}\b)|(?i:\bstatus\s+\d{3}\b)|(?i:\b\d{3}\s+response\b)")

#: The limbs that make a sentence Tier-1 beside the cue list. An ALL_CAPS
#: identifier is SNAKE_CASE in capitals: a single capitalised word in backticks
#: is a filename (`AGENTS.md`) or a status word (`PASS`), not a constant — so it
#: needs an underscore, or to be a key the registry actually holds.
_BACKTICKED_RE = re.compile(r"`([^`]+)`")
_ALL_CAPS_RE = re.compile(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b")
_FLAG_RE = re.compile(r"(?<![\w-])--[a-zA-Z][\w-]*")
_LOOSE_CAPS_RE = re.compile(r"\b[A-Z][A-Z0-9_]{2,}\b")
_CSS_TOKEN_RE = re.compile(r"(?<![\w-])--[a-z][\w-]*")

#: A markdown table row is one sentence: its cells belong together, and the key
#: cell is what attributes the value cell. A colon does NOT end a sentence here —
#: `timeout: 600000` is one quote written in inline backticks, and splitting on
#: the colon would put the cue on one side of it and the number on the other.
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

#: A fence opens with a run of at least three backticks or tildes and closes
#: only on a run of the SAME character at least as long. Toggling one boolean on
#: every run closes the outer fence at the first inner one, which hands the rest
#: of the block back to the scanner: `ui_primitives_v1.md` wraps four-backtick
#: examples around three-backtick ones, and a cue sentence after the inner fence
#: would be reported as a Tier-1 failure against a registry the sample is not in.
_FENCE_RE = re.compile(r"^\s*(`{3,}|~{3,})")


def _sentences(line: str) -> list[tuple[int, int]]:
    """Sentence spans within one line, as `(start, end)` offsets."""
    if line.lstrip().startswith("|"):
        return [(0, len(line))]
    spans: list[tuple[int, int]] = []
    start = 0
    for match in _SENTENCE_SPLIT_RE.finditer(line):
        spans.append((start, match.start()))
        start = match.end()
    spans.append((start, len(line)))
    return [span for span in spans if span[1] > span[0]]


def _class_spans(line: str) -> list[tuple[int, int, Tier2Class]]:
    """Every classified span on a line, in the order a numeral is tested against."""
    spans: list[tuple[int, int, Tier2Class]] = []
    for pattern, member in (
        (_TICKET_RE, Tier2Class.TICKET_REFERENCE),
        (_VERSION_RE, Tier2Class.DEPENDENCY_VERSION),
        (_PORT_RE, Tier2Class.PORT),
        (_HTTP_RE, Tier2Class.HTTP_STATUS),
        (_DATE_RE, Tier2Class.DATE),
    ):
        spans.extend((m.start(), m.end(), member) for m in pattern.finditer(line))
    return spans


def _identifiers(sentence: str) -> set[str]:
    """Backticked identifiers in `sentence` that can name a constant.

    An ALL_CAPS identifier counts wherever it sits inside the span, because a
    document writes `` `MAX_REWORK_REROUTES = 3` ``. A flag or a CSS token
    counts only when the span IS the token: `` `var(--ac)` `` is a colour, and
    the percentage beside it in a `color-mix(…)` example is not a threshold.
    """
    found: set[str] = set()
    for span in _BACKTICKED_RE.findall(sentence):
        found.update(_ALL_CAPS_RE.findall(span))
        found.update(_LOOSE_CAPS_RE.findall(span))
        stripped = span.strip()
        if _FLAG_RE.fullmatch(stripped) or _CSS_TOKEN_RE.fullmatch(stripped):
            found.add(stripped)
    return found


def _is_tier1_sentence(sentence: str, known: set[str]) -> bool:
    if _CUE_RE.search(sentence):
        return True
    for identifier in _identifiers(sentence):
        if "_" in identifier or identifier.startswith("--") or identifier in known:
            return True
    return False


def _known_names(thresholds) -> tuple[dict[str, str], set[str]]:
    """``{name: key}`` for every row, and the set of those names.

    A row is nameable by its key and by its locator's symbol, because a
    document writes whichever of the two reads better.
    """
    by_name: dict[str, str] = {}
    for spec in thresholds:
        by_name.setdefault(spec.key, spec.key)
        if not spec.locator.startswith("none:"):
            by_name.setdefault(spec.locator.rsplit(":", 1)[-1], spec.key)
    return by_name, set(by_name)


def _numeral_int(numeral: str) -> int | None:
    """The integer a numeral is, or None when it is not one.

    `1.0` is a confidence, not a threshold quote, and a parser that threw the
    dot away would read it as `10` and then look for a constant of that value.
    """
    cleaned = numeral.replace(",", "").replace("_", "")
    return int(cleaned) if cleaned.isdigit() else None


def _resolve_quote(repo_root: Path, spec, numeral: int) -> tuple[ResolutionOutcome, str, str]:
    """What the code says about `numeral` quoted against `spec`."""
    resolved = resolve_locator(repo_root, spec.locator, spec.unit)
    if resolved.outcome is ResolutionOutcome.UNENFORCED:
        return ResolutionOutcome.UNENFORCED, f"{spec.key}: {resolved.reason}", spec.value_display
    if resolved.outcome is not ResolutionOutcome.RESOLVED or resolved.value is None:
        return (
            ResolutionOutcome.NO_CONSTANT,
            f"{spec.key} ({spec.locator}): {resolved.reason}",
            "",
        )
    in_unit = value_in_declared_unit(resolved.value, spec.unit)
    if in_unit is None:
        return (
            ResolutionOutcome.MISMATCHED,
            f"{spec.key} declares unit {spec.unit!r}, which does not divide {resolved.value}",
            str(resolved.value),
        )
    unit = f" {spec.unit}" if spec.unit else ""
    if in_unit != numeral:
        return (
            ResolutionOutcome.MISMATCHED,
            f"{spec.key} is {in_unit}{unit} ({spec.locator})",
            str(in_unit),
        )
    return (
        ResolutionOutcome.RESOLVED,
        f"{spec.key} is {in_unit}{unit} ({spec.locator})",
        str(in_unit),
    )


def _attribute(
    sentence: str, numeral: int | None, by_name: dict[str, str], thresholds, repo_root: Path
):
    """The row this quote is about, or None.

    When a sentence names more than one row, the one whose live value equals the
    quoted number wins; otherwise the first by name. A sentence naming two
    constants is prose to rewrite, and guessing wrong there would manufacture a
    mismatch rather than report one.
    """
    rows = []
    for identifier in sorted(_identifiers(sentence)):
        key = by_name.get(identifier)
        if key is None:
            continue
        row = next((spec for spec in thresholds if spec.key == key), None)
        if row is not None and row not in rows:
            rows.append(row)
    if not rows and numeral is not None:
        # A number no constant holds has no symbol to be named by, so the only
        # thing that can recognise it is the row's own quoted value. Restricted
        # to `none:` rows on purpose: letting any row be attributed by value
        # would make `at most 50` resolve against whichever constant happens to
        # be 50, which is the opposite of a drift check.
        return next(
            (
                spec
                for spec in thresholds
                if spec.locator.startswith("none:")
                and _numeral_int(spec.value_display.split("–")[0]) == numeral
            ),
            None,
        )
    if not rows:
        return None
    if numeral is not None:
        for row in rows:
            resolved = resolve_locator(repo_root, row.locator, row.unit)
            if (
                resolved.value is not None
                and value_in_declared_unit(resolved.value, row.unit) == numeral
            ):
                return row
    return rows[0]


def _content_lines(lines: list[str]) -> list[tuple[int, str, bool]]:
    """Each line worth reading, paired with whether it sits inside a fence.

    Blank lines and the fence markers themselves are dropped; what is left is
    `(index, line, in_fence)`. A fence closes only on a run of the same
    character at least as long as the one that opened it.
    """
    out: list[tuple[int, str, bool]] = []
    fence: str | None = None
    for index, line in enumerate(lines):
        opener = _FENCE_RE.match(line)
        if opener is not None:
            run = opener.group(1)
            if fence is None:
                fence = run
            elif run[0] == fence[0] and len(run) >= len(fence):
                fence = None
            continue
        if line.strip():
            out.append((index, line, fence is not None))
    return out


def scan_text(text: str, *, path: str, repo_root: Path, thresholds=()) -> list[Quote]:
    """Every numeral occurrence in `text`, classified and checked."""
    repo_root = Path(repo_root)
    by_name, known = _known_names(thresholds)
    lines = text.split("\n")
    paragraph_of, paragraph_text = _paragraphs(lines)

    quotes: list[Quote] = []
    dated_only: list[Quote] = []
    for index, line, in_fence in _content_lines(lines):
        spans = _class_spans(line)
        sentences = _sentences(line)
        for match in _NUMERAL_RE.finditer(line):
            numeral = match.group().rstrip(".,_")
            if not numeral or not numeral[0].isdigit():
                continue
            if in_fence:
                quotes.append(
                    Quote(
                        numeral=numeral,
                        tier=QuoteTier.TIER_2,
                        outcome=ResolutionOutcome.NOT_EVALUATED,
                        path=path,
                        line=index + 1,
                        tier2_class=Tier2Class.CODE_SAMPLE,
                        hole=Tier2Hole.FENCED_BLOCK,
                        detail="inside a fenced block; nothing checked it",
                    )
                )
                continue
            sentence = _sentence_at(line, sentences, match.start())
            # The stripped end, not the match's: a sentence-final `0151.` must
            # still sit inside the `migration 0151` span that classifies it.
            member = _class_of(spans, match.start(), match.start() + len(numeral))
            quote = _classify(
                numeral=numeral,
                line_no=index + 1,
                path=path,
                sentence=sentence,
                member=member,
                paragraph=paragraph_text.get(paragraph_of[index], ""),
                known=known,
                by_name=by_name,
                thresholds=thresholds,
                repo_root=repo_root,
            )
            if quote.tier2_class is Tier2Class.DATE:
                # A date is not a quoted threshold; it is what dates a
                # measurement. It is held back and emitted only when the text
                # holds no other numeral at all, so a dated sentence does not
                # report its day, month and year as three quotes.
                dated_only.append(quote)
                continue
            quotes.append(quote)
    if not quotes:
        quotes.extend(dated_only)
    return quotes


def _paragraphs(lines: list[str]) -> tuple[dict[int, int], dict[int, str]]:
    """``line index -> paragraph id`` and ``paragraph id -> its text``."""
    paragraph_of: dict[int, int] = {}
    texts: dict[int, list[str]] = {}
    current = 0
    for index, line in enumerate(lines):
        if not line.strip():
            current += 1
            continue
        paragraph_of[index] = current
        texts.setdefault(current, []).append(line)
    return paragraph_of, {key: "\n".join(value) for key, value in texts.items()}


def _sentence_at(line: str, spans: list[tuple[int, int]], offset: int) -> str:
    for start, end in spans:
        if start <= offset < end:
            return line[start:end]
    return line


def _class_of(spans: list[tuple[int, int, Tier2Class]], start: int, end: int) -> Tier2Class | None:
    for span_start, span_end, member in spans:
        if span_start <= start and end <= span_end:
            return member
    return None


def _is_recorded_measurement(row, numeral: str, sentence: str) -> bool:
    """Whether `numeral` is the measurement `row` records, not a quote of its value.

    A generated registry row is one sentence — its cells belong together, which
    is what attributes the value cell to the key cell — so the figures in a
    MEASURED row's own provenance are attributed to the row too and read as
    quotes of its value, which they are not: the stall that
    `PYTEST_PER_TEST_TIMEOUT_SECONDS` was chosen against ran 182-187s, and the
    ceiling chosen against it is 300s. This module's own rule for an incident
    report applies here, at the same price and no lower: the sentence must DATE
    it, the row must record it as a measurement rather than a judgement, and the
    figure must be one the row's own `reason` states. The row's displayed value
    is never exempted — that is the quote the drift check is for.
    """
    if row.provenance_kind is not ProvenanceKind.MEASURED:
        return False
    if numeral in row.value_display:
        return False
    return bool(_DATE_RE.search(sentence)) and numeral in row.reason


def _classify(
    *,
    numeral: str,
    line_no: int,
    path: str,
    sentence: str,
    member: Tier2Class | None,
    paragraph: str,
    known: set[str],
    by_name: dict[str, str],
    thresholds,
    repo_root: Path,
) -> Quote:
    value = _numeral_int(numeral)
    tier1_sentence = _is_tier1_sentence(sentence, known)
    if member is None and value is not None and tier1_sentence:
        row = _attribute(sentence, value, by_name, thresholds, repo_root)
        if row is not None and _is_recorded_measurement(row, numeral, sentence):
            return Quote(
                numeral=numeral,
                tier=QuoteTier.TIER_2,
                outcome=ResolutionOutcome.NOT_EVALUATED,
                path=path,
                line=line_no,
                key=row.key,
                tier2_class=Tier2Class.MEASUREMENT,
                detail=(
                    f"a dated measurement inside {row.key}'s own recorded provenance, "
                    "not a quote of its value"
                ),
            )
        if row is not None:
            outcome, detail, constant = _resolve_quote(repo_root, row, value)
            return Quote(
                numeral=numeral,
                tier=QuoteTier.TIER_1,
                outcome=outcome,
                path=path,
                line=line_no,
                key=row.key,
                detail=detail,
                constant=constant,
            )
        if _DATE_RE.search(sentence):
            # Scoped to the SENTENCE, tighter than the Tier-2 measurement rule:
            # a markdown table is one paragraph, so a single dated row would
            # otherwise exempt every number in the table.
            return Quote(
                numeral=numeral,
                tier=QuoteTier.TIER_2,
                outcome=ResolutionOutcome.NOT_EVALUATED,
                path=path,
                line=line_no,
                tier2_class=Tier2Class.MEASUREMENT,
                detail="a dated measurement, in no registry row",
            )
        if len(str(value)) > 1:
            return Quote(
                numeral=numeral,
                tier=QuoteTier.TIER_1,
                outcome=ResolutionOutcome.NO_CONSTANT,
                path=path,
                line=line_no,
                detail=(
                    "threshold-shaped and in no registry row: nothing, not even a recorded "
                    "decision, is behind it"
                ),
            )
        # A single digit in a cue sentence is EXAMINED but not failed when it is
        # in no row: the alternative manufactures a Tier-1 failure from every
        # incidental digit, and the count is published as a stated hole.
        return Quote(
            numeral=numeral,
            tier=QuoteTier.TIER_2,
            outcome=ResolutionOutcome.NOT_EVALUATED,
            path=path,
            line=line_no,
            hole=Tier2Hole.SINGLE_DIGIT,
            detail="a single digit in a threshold-shaped sentence, in no registry row",
        )
    if member is None and value is not None and _DATE_RE.search(paragraph):
        member = Tier2Class.MEASUREMENT
    return Quote(
        numeral=numeral,
        tier=QuoteTier.TIER_2,
        outcome=ResolutionOutcome.NOT_EVALUATED,
        path=path,
        line=line_no,
        tier2_class=member,
        detail="" if member else "fits no exemption class; nothing checked it",
    )


def scan_corpus(repo_root: Path, *, docs, thresholds, db_bodies) -> ScanResult:
    """Scan every document in the table and every database body an agent reads."""
    repo_root = Path(repo_root)
    quotes: list[Quote] = []
    unreadable: list[str] = []
    for row in docs:
        try:
            text = (repo_root / row.path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            unreadable.append(row.path)
            continue
        quotes.extend(scan_text(text, path=row.path, repo_root=repo_root, thresholds=thresholds))
    for name, body in db_bodies.items():
        # A None body is a body an operator owns, which `documents.db_bodies`
        # says in its own docstring "is a different fact from 'could not read
        # it'". `run_audit` publishes that set as `not_evaluated_documents`;
        # recording it here as well would publish one body as both facts and
        # force WARN on a tree whose only condition is a deliberate non-check.
        # `unreadable` belongs to the read that actually failed, above.
        if body is None:
            continue
        quotes.extend(scan_text(body, path=name, repo_root=repo_root, thresholds=thresholds))
    return ScanResult(quotes=tuple(quotes), unreadable=tuple(unreadable))


__all__ = [
    "CUES",
    "Quote",
    "QuoteTier",
    "ScanResult",
    "Tier2Class",
    "Tier2Hole",
    "scan_corpus",
    "scan_text",
]
