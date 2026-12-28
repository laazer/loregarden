"""A test that hangs must fail, not stall the suite.

Not a test of pytest-timeout — that is the plugin's own business. This guards the
*configuration*, because losing it is silent in exactly the way that matters: the
suite keeps passing, and the next deadlock presents as a run that never returns.
It cost 25 minutes of diagnosing a healthy run on 2026-09-11, and the only reason
it was resolvable at all was `ps` showing 55% CPU.

Asserts the invariant, not the number. 300 is a judgement call that should be
free to move with the longest stall measured here; "there is a ceiling, and
SIGALRM fails the one test rather than killing the run" is the part that must
not.
"""

import bisect
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
import tomllib
from tests.repo_paths import REPO_ROOT

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"


def _ini_options() -> dict:
    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["tool"]["pytest"]["ini_options"]


def test_a_per_test_wall_clock_ceiling_is_configured():
    timeout = _ini_options().get("timeout")
    assert isinstance(timeout, int) and timeout > 0, (
        "No pytest `timeout` in pyproject.toml: a hung test would stall the whole "
        "suite instead of failing, and a 44-minute run gives no signal either way."
    )


def test_the_ceiling_fails_one_test_rather_than_killing_the_run():
    """`thread` would abort the process and lose every result after the hang."""
    assert _ini_options().get("timeout_method") == "signal"


def test_the_ceiling_clears_the_slowest_test_by_a_wide_margin():
    """A ceiling tight enough to flake under load is worse than none: it teaches
    everyone to re-run. The slowest test measured was 9.55s."""
    assert _ini_options()["timeout"] >= 60


def test_the_plugin_backing_the_ceiling_is_a_declared_dependency():
    """Without the dependency the ini key is inert — pytest warns about an
    unknown option and every test runs uncapped."""
    raw = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    groups = [
        raw["project"]["optional-dependencies"]["dev"],
        raw["dependency-groups"]["dev"],
    ]
    for group in groups:
        assert any(spec.startswith("pytest-timeout") for spec in group), group


# ===========================================================================
# lg-carry-product-3289 — one ceiling, in one place, and every site that
# names it names the live value.
#
# The defect: the per-test ceiling was written twice, in this ini and in
# `.github/workflows/ci.yml`'s `--timeout` override, with nothing tying them —
# and ten more places in this tree stated it as prose. Spec artifact
# aa76df36-a5c3-4aea-9bad-49e9dc781383 holds the census (R1-R8).
# ===========================================================================

CI_WORKFLOW = Path(REPO_ROOT) / ".github" / "workflows" / "ci.yml"

#: Every `--timeout <n>` written anywhere in a workflow file. Matched on the
#: TEXT, not on parsed YAML: the flag lives inside a `run:` block scalar, so a
#: parser hands back one string and a reader looking for a key finds nothing.
#: Over-matching inside ci.yml is harmless — any `--timeout` in that file is in
#: scope. Under-matching is the failure mode this whole criterion exists to stop.
_CLI_TIMEOUT_RE = re.compile(r"--timeout[=\s]+(\d+)")


def _ceiling() -> int:
    """The live per-test ceiling: the one place it is set, after this ticket."""
    return _ini_options()["timeout"]


def test_the_ceiling_outlasts_the_longest_stall_measured_here():
    """AC3/R1. The number is not set against the slowest TEST but against the
    longest STALL, because a stalled worker fails whatever test it was holding:
    on 2026-11-23 all four CI workers stalled at once and the four tests they
    held failed together at 182-187 s.

    Asserted as the invariant, not as the literal 300, for the reason this
    module's docstring already gives — and because the literal is pinned once,
    in the threshold registry row, where `resolve_row` reads it out of this file
    and `test_threshold_docs.py::test_generated_block_is_current` fails on drift.
    A second literal here would be the third copy of a number this ticket exists
    to reduce to one.
    """
    assert _ceiling() >= 187, (
        f"the ceiling is {_ceiling()}s, inside the longest stall measured here "
        "(182-187s on 2026-11-23): a stall would still fail whatever tests it held"
    )


def test_ci_does_not_set_a_per_test_timeout_disagreeing_with_the_ini():
    """AC2/AC5/R2. The tie that stops the two copies coming back.

    `.github/workflows/ci.yml` runs its Pytest step under
    `defaults.run.working-directory: server`, so it already reads this ini.
    Agreement is the invariant, not absence: re-adding `--timeout 300` while the
    ini says 300 is a second copy of the same answer and is allowed to pass —
    what may never pass is two numbers with nothing tying them, which is the
    state this ticket exists to end.
    """
    overrides = [int(value) for value in _CLI_TIMEOUT_RE.findall(CI_WORKFLOW.read_text("utf-8"))]

    disagreeing = [value for value in overrides if value != _ceiling()]
    assert disagreeing == [], (
        f"{CI_WORKFLOW.name} passes --timeout {disagreeing}, and "
        f"server/pyproject.toml [tool.pytest.ini_options] timeout is {_ceiling()}. "
        "Both numbers answer the same question for two runners; the ini is the one "
        "place the value belongs, and CI already reads it."
    )


def test_the_tie_would_catch_a_disagreeing_override_rather_than_only_its_absence():
    """The mutation that passes `test_ci_does_not_set_a_per_test_timeout_…` as
    written above: a test that asserts the flag is ABSENT. It is green today for
    the wrong reason, and it would also be green on a workflow that re-added
    `--timeout 180` under a different flag spelling. Exercise the matcher on text
    instead of trusting the live file to stay in one shape.
    """
    agreeing = f"          uv run pytest -q -n auto --timeout {_ceiling()} $files\n"
    disagreeing = "          uv run pytest -q -n auto --timeout 180 $files\n"
    equals_form = "          uv run pytest -q -n auto --timeout=180 $files\n"

    assert [int(v) for v in _CLI_TIMEOUT_RE.findall(agreeing)] == [_ceiling()]
    assert [int(v) for v in _CLI_TIMEOUT_RE.findall(disagreeing)] == [180]
    assert [int(v) for v in _CLI_TIMEOUT_RE.findall(equals_form)] == [180]


def _ceiling_comment() -> str:
    """The comment block above the ini's `timeout =` line, as one prose string.

    Unwrapped on purpose: the comment is wrapped at 80 columns, so every sentence
    worth asserting on is split across two lines and a substring check against the
    raw text passes for the wrong reason. "detecting it in two minutes rather than
    one" is the sentence this ticket must remove, and it is wrapped after "in".
    """
    lines = PYPROJECT.read_text(encoding="utf-8").splitlines()
    index = next(i for i, line in enumerate(lines) if re.match(r"^timeout\s*=", line))
    block = []
    for line in reversed(lines[:index]):
        if not line.startswith("#"):
            break
        block.append(line.lstrip("#").strip())
    return re.sub(r"\s+", " ", " ".join(reversed(block))).strip()


def test_the_comment_states_the_measurement_behind_the_number_as_it_now_stands():
    """AC3/AC6/R3. The comment is updated, never contradicted.

    What it must carry: the stall the number was chosen against (2026-11-23,
    182-187 s), the slowest test measured (9.55 s on the 2026-09-11 profile) —
    which is what makes the margin legible — the run-level bound the longer
    ceiling is traded against (`LOREGARDEN_TEST_WALL_LIMIT_SECONDS`), and the
    `signal` paragraph, which is still true and stays.
    """
    comment = _ceiling_comment()

    assert "2026-11-23" in comment, comment
    assert "182-187" in comment, comment
    assert "9.55" in comment, comment
    assert "LOREGARDEN_TEST_WALL_LIMIT_SECONDS" in comment, comment
    assert "SIGALRM" in comment, comment
    assert "re-run" in comment, comment


def test_the_comment_states_what_the_ceiling_cannot_see():
    """AC1's second branch, in the authority itself as well as in the run's
    output (`tests/stall_report.py`): a stall that held exactly one test is not
    distinguishable from a genuinely slow test by anything inside a run."""
    assert re.search(r"exactly one test", _ceiling_comment()), _ceiling_comment()


@pytest.mark.parametrize(
    "contradicted",
    [
        "detecting it in two minutes rather than one",
        "~12x the slowest test",
    ],
)
def test_the_comment_carries_no_sentence_the_new_ceiling_contradicts(contradicted: str):
    """AC6 says update, never contradict. Both sentences were true of 120 and are
    false of anything past it: the first names the detection delay, the second the
    margin. A comment that stacked the new paragraph on top of these would pass
    every assertion above while still teaching the old number's reasoning."""
    assert contradicted not in _ceiling_comment(), _ceiling_comment()


# ---------------------------------------------------------------------------
# AC8/R8 — every live site in this tree names the live value
# ---------------------------------------------------------------------------

#: Suffixes the walk reads. Tracked files only (`git ls-files`), so a stale copy
#: in an untracked scratch tree is not a finding and `.venv` never appears.
_SCANNED_SUFFIXES = (".py", ".toml", ".yml", ".yaml", ".md", ".sh", ".cjs")

#: A per-test wall-clock ceiling for this suite is somewhere between a minute
#: and an hour. The bound is what keeps the scan off `%.120s` format specifiers,
#: the 5 s per-test ratchet in `tests/slow_test_ceiling.py`, and every other
#: small number written with a seconds marker.
_PLAUSIBLE_CEILING = range(60, 3601)

#: A number written as seconds: `120`, `120s`, `120 s`, `120.0s`. The lookbehind
#: drops `182-187s`, where the number is one end of a measured RANGE rather than
#: a ceiling anybody set.
_SECONDS_RE = re.compile(r"(?<![\w.\-])(\d{2,4})(?:\.\d+)?\s?s\b")

#: The number directly qualifying the thing it bounds (`<n>s ceiling`,
#: `<n>s per-test timeout`), written with no digits here so this comment is not
#: itself a site the walk below reports. Deliberately narrow: a bare `<n>s timeout` matches
#: npm's, uv's and the chat-wait's too, and those are different questions.
_QUALIFIES_RE = re.compile(
    _SECONDS_RE.pattern + r"\s+(?:per-test\s+|global\s+)?ceiling"
    r"|" + _SECONDS_RE.pattern + r"\s+(?:per-test|global)\s+timeout",
    re.I,
)

#: This ceiling's vocabulary. A sentence using any of it is talking about the
#: suite's per-test pytest ceiling, so every plausible seconds value in that
#: sentence is a claim about the live number.
_CEILING_VOCABULARY_RE = re.compile(
    r"per-test\s+(?:wall[- ]clock\s+)?(?:timeout|ceiling)"
    r"|global\s+(?:timeout|ceiling)"
    r"|suite'?s?\s+(?:[\w-]+\s+){0,2}(?:timeout|ceiling)"
    r"|pytest'?s?\s+(?:[\w-]+\s+){0,2}timeout"
    r"|the\s+global\b"
    r"|--timeout",
    re.I,
)

_SENTENCE_RE = re.compile(r"[.;\n]")
_WRAPPED_RE = re.compile(r"\n[ \t]*(?:#:?|\*|//)?[ \t]*")

#: Sites the walk matches and must NOT fail on, each with the reason it is
#: exempt. An allowlist entry, never a silent skip — and
#: `test_every_exemption_still_matches_the_text_it_names` keeps the list from
#: being padded, since a dead entry is how an exemption becomes a blanket.
EXEMPT_SITES = (
    (
        "server/tests/test_gate_python_guard.py",
        "The 120 s ceiling did not fail because the guard is slow",
        "A dated account of what happened UNDER the old ceiling (census row 11). True as "
        "written, and in the past tense; rewriting it would erase lg-carry-product-831's "
        "own diagnosis, which is the measurement the new ceiling rests on.",
    ),
    (
        "server/loregarden/services/stages/stage_timeouts.py",
        "whose old 600s ceiling produced most of the recorded timeout deaths",
        "A DIFFERENT ceiling — the per-stage budget, not the suite's per-test one — and in "
        "the past tense. The walk keys on this ceiling's vocabulary rather than on a file "
        "list, so a sibling ceiling phrased the same way is matched too; that is the price "
        "of a walk that also catches a site nobody listed, and it is paid here once.",
    ),
)


class _OffsetMap:
    """Maps an offset in the unwrapped text back to the original, by segment.

    The unwrapped text is the original's verbatim runs with each joined wrap
    replaced by one space, so a bisect over where each run starts answers any
    offset — and no per-character list is built for a 3,000-file walk.
    """

    def __init__(self) -> None:
        self.flat_starts: list[int] = []
        self.original_starts: list[int] = []

    def add(self, flat_start: int, original_start: int) -> None:
        self.flat_starts.append(flat_start)
        self.original_starts.append(original_start)

    def __getitem__(self, flat_index: int) -> int:
        segment = bisect.bisect_right(self.flat_starts, flat_index) - 1
        return self.original_starts[segment] + flat_index - self.flat_starts[segment]


def _unwrapped(text: str) -> tuple[str, _OffsetMap]:
    """``text`` with prose line-wraps joined, plus a map back to its offsets.

    A wrapped comment splits the claim across two lines (`The suite's global` /
    `timeout is 120s`), and a scan that read lines would miss exactly the sites
    that wrote the most careful sentence. Only prose wraps are joined — a line
    ending in `,`, `{`, `(`, `:` or `=` is code, and joining a dict's entries
    into one 'sentence' is how a scan starts matching numbers from two
    neighbouring rows.

    Jumps newline to newline rather than copying character by character: the
    walk reads every tracked file, and a per-character loop cost it ~25 s of
    profile time, past the suite's per-test ceiling.
    """
    pieces: list[str] = []
    offsets = _OffsetMap()
    flat_length = 0
    run_start = 0  # where the verbatim run being copied begins in ``text``
    scanned = 0  # ``text`` before this has updated ``last_visible``
    last_visible = ""  # the output's last non-whitespace character so far
    newline = text.find("\n")
    while newline != -1:
        visible = text[scanned:newline].rstrip()
        if visible:
            last_visible = visible[-1]
        scanned = newline + 1
        match = _WRAPPED_RE.match(text, newline)
        if match is not None:
            following = text[match.end() : match.end() + 1]
            if following.islower() and last_visible and last_visible not in ",;{[(:=":
                offsets.add(flat_length, run_start)
                pieces.append(text[run_start:newline])
                flat_length += newline - run_start
                offsets.add(flat_length, newline)
                pieces.append(" ")
                flat_length += 1
                run_start = scanned = match.end()
        newline = text.find("\n", scanned)
    offsets.add(flat_length, run_start)
    pieces.append(text[run_start:])
    return "".join(pieces), offsets


def _sentences(text: str):
    position = 0
    for match in _SENTENCE_RE.finditer(text):
        yield position, text[position : match.start()]
        position = match.end()
    yield position, text[position:]


def _tracked_files(root: Path) -> list[str]:
    completed = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        capture_output=True,
        text=True,
        check=True,
        env={k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")},
    )
    return [rel for rel in completed.stdout.split("\0") if rel.endswith(_SCANNED_SUFFIXES)]


def _exempt(sentence: str) -> bool:
    """Matched by SENTENCE, not by path, for one reason worth stating.

    `EXEMPT_SITES` quotes the sentences it exempts, so this module is itself a
    file stating them — and an allowlist that exempted them only where they
    originally live would fail the walk on its own source. The snippets are whole
    distinctive sentences, so a copy elsewhere is the same claim; the path is kept
    in each entry and `test_every_exemption_still_matches_the_text_it_names`
    holds it to the file it names.
    """
    return any(snippet in sentence for _path, snippet, _reason in EXEMPT_SITES)


def _toml_findings(relative: str, text: str, live: int) -> list[str]:
    findings: list[str] = []
    for match in re.finditer(r"^timeout\s*=\s*(\d+)", text, re.M):
        if int(match.group(1)) != live:
            line = text[: match.start()].count("\n") + 1
            findings.append(
                f"{relative}:{line} sets the ini timeout to {match.group(1)}, not the live {live}"
            )
    return findings


#: `_SECONDS_RE` without its lookbehind, and with the gap between the number and
#: its `s` allowed to be a prose wrap, searched over a file's RAW text. Any number
#: a sentence of the unwrapped text matches is matched here at the same digits:
#: unwrapping only turns a wrap into one space, a number never spans a wrap (a
#: joined line starts lowercase), and the character after the `s` is a non-word
#: one in both texts. So a file this finds nothing in has no prose finding, and
#: the walk neither unwraps it nor splits it into sentences.
_ANY_SECONDS_RE = re.compile(r"\d{2,4}(?:\.\d+)?(?:\n[ \t]*(?:#:?|\*|//)?[ \t]*|\s)?s\b")


@dataclass(frozen=True)
class _ScannedFile:
    """One tracked file, prepared once for every ``live`` value it is judged against.

    ``flat`` and ``offsets`` are set only when the file writes some number as
    seconds; the rest of the tree is read, kept for its ``.toml`` ini line, and
    never unwrapped.
    """

    relative: str
    text: str
    flat: str = ""
    offsets: _OffsetMap | None = None


def scan_tree(root: Path) -> list[_ScannedFile]:
    """Every tracked file in ``root`` the walk reads, unwrapped where it could matter."""
    scanned: list[_ScannedFile] = []
    for relative in _tracked_files(root):
        try:
            text = (root / relative).read_text(encoding="utf-8")
        except (
            OSError,
            UnicodeDecodeError,
        ):  # silent-ok: an unreadable tracked file states no ceiling, and the walk reports what it read
            continue
        if _ANY_SECONDS_RE.search(text):
            flat, offsets = _unwrapped(text)
            scanned.append(_ScannedFile(relative, text, flat, offsets))
        else:
            scanned.append(_ScannedFile(relative, text))
    return scanned


def _sentence_around(flat: str, position: int) -> tuple[int, str]:
    """The `_sentences` sentence of ``flat`` holding ``position``, with its start."""
    start = max(flat.rfind(separator, 0, position) for separator in ".;\n") + 1
    ends = [flat.find(separator, position) for separator in ".;\n"]
    end = min((found for found in ends if found != -1), default=len(flat))
    return start, flat[start:end]


def _prose_findings(file: _ScannedFile, live: int) -> list[str]:
    """Judged only in the sentences holding a number written as seconds — every
    other sentence has nothing `_SECONDS_RE` can match, so the result is the
    same as judging all of them."""
    findings: list[str] = []
    if file.offsets is None:
        return findings
    judged: set[int] = set()
    for candidate in _ANY_SECONDS_RE.finditer(file.flat):
        start, sentence = _sentence_around(file.flat, candidate.start())
        if start in judged:
            continue
        judged.add(start)
        vocabulary = _CEILING_VOCABULARY_RE.search(sentence)
        for match in _SECONDS_RE.finditer(sentence):
            number = int(match.group(1))
            if number not in _PLAUSIBLE_CEILING or number == live:
                continue
            if not (vocabulary or _QUALIFIES_RE.match(sentence, match.start())):
                continue
            if _exempt(sentence):
                continue
            line = file.text[: file.offsets[start + match.start()]].count("\n") + 1
            findings.append(
                f"{file.relative}:{line} states the ceiling as {number}s; the live value in "
                f"server/pyproject.toml [tool.pytest.ini_options] timeout is {live}s "
                f"— {sentence.strip()[:120]}"
            )
    return findings


def stale_ceiling_sites(root: Path | list[_ScannedFile], live: int) -> list[str]:
    """Every tracked file in ``root`` naming a per-test ceiling that is not ``live``.

    Walks the tree rather than a listed set of files, so an eleventh site nobody
    wrote down fails this too — which is the whole of AC8. Each finding names the
    file, the line, the number found and the live value, because a scan whose
    message says only "drift" sends the reader back to the grep. ``root`` may be
    a `scan_tree` result, so tests judging one tree against two values read it once.
    """
    files = scan_tree(root) if isinstance(root, Path) else root
    findings: list[str] = []
    for file in files:
        if file.relative.endswith(".toml"):
            findings.extend(_toml_findings(file.relative, file.text, live))
        findings.extend(_prose_findings(file, live))
    return findings


@pytest.fixture(scope="module")
def repo_tree() -> list[_ScannedFile]:
    """This checkout's tracked files, read once for the two tests that judge it."""
    return scan_tree(Path(REPO_ROOT))


def test_every_site_in_this_tree_names_the_live_ceiling(repo_tree: list[_ScannedFile]):
    """AC8/R8. One criterion over the class, proven by a walk rather than a list.

    Ten live sites were censused (spec aa76df36) and the plan had two of them;
    the point of walking is the eleventh nobody censused either. A site naming
    the ceiling as a live number while the code enforces another is prose that
    teaches the wrong number to whoever reads it next, which is how four of this
    ticket's own sites survived lg-carry-product-831.
    """
    assert stale_ceiling_sites(repo_tree, _ceiling()) == []


def test_the_walk_reaches_the_sites_outside_pyproject_and_ci(repo_tree: list[_ScannedFile]):
    """The mutation that passes the test above on a tree that HAS drifted: a walk
    that reads only `server/pyproject.toml` and `.github/workflows/ci.yml` — the
    two the plan named. Scan the live tree against a value nothing states and
    assert the known prose sites are among the findings, so the walk is shown to
    reach production code and three test modules, not just the obvious two.
    """
    findings = stale_ceiling_sites(repo_tree, _ceiling() + 1)
    files = {finding.split(":", 1)[0] for finding in findings}

    assert {
        "server/pyproject.toml",
        "server/loregarden/services/capacity/capacity_activity.py",
        "server/tests/test_land_verification_receipt.py",
        "server/tests/test_stage_machine_properties.py",
        "server/tests/test_gate_python_guard.py",
    } <= files, sorted(files)


def test_an_unlisted_site_fails_the_walk_too(tmp_path: Path):
    """AC8's actual requirement: not 'the ten are fixed' but 'an eleventh fails'.
    A new file nobody censused, in a directory nobody named."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "docs").mkdir()
    # Interpolated rather than written out: a literal stale number in this file
    # is a site the walk reports, and the walk reads this module too.
    stale = 300 - 180
    (tmp_path / "docs" / "runbook.md").write_text(
        f"A hung test is caught by the suite's per-test timeout of {stale}s.\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)

    findings = stale_ceiling_sites(tmp_path, 300)

    assert len(findings) == 1, findings
    assert "docs/runbook.md:1" in findings[0]
    assert "120" in findings[0] and "300" in findings[0]


def test_the_walk_reads_a_claim_wrapped_across_two_lines(tmp_path: Path):
    """`test_land_verification_receipt.py` writes 'The suite's global' and
    'timeout is 120s' on separate lines. A line-at-a-time scan finds neither
    half, and the site that wrote the most careful sentence is the one it
    misses."""
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "mod.py").write_text(
        '"""Why this mark is 600.\n\nThe suite\'s global\ntimeout is 120s, barely 3x that.\n"""\n',
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)

    assert len(stale_ceiling_sites(tmp_path, 300)) == 1


@pytest.mark.parametrize(
    "text",
    [
        "Truncated with `%.120s` so a long argv does not fill the log.\n",
        "A test over the 5s per-test ceiling fails unless it says why.\n",
        "The profile window is 120 s wide.\n",
        "The four tests they held failed together, at 182-187s.\n",
        "npm ci is given a 60s timeout because the registry is slow.\n",
    ],
)
def test_the_walk_does_not_claim_a_number_that_is_not_this_ceiling(tmp_path: Path, text: str):
    """An over-broad scan is a loud failure rather than a silent one, which is the
    only reason this mechanism is affordable — but a scan that failed on every
    `%.120s` in the tree would be turned off within a week. These five shapes all
    exist here: a format specifier, the 5 s ratchet in `tests/slow_test_ceiling.py`
    (a different question), a profile window, the measured RANGE the new ceiling
    was chosen against, and another tool's timeout.
    """
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "note.md").write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)

    assert stale_ceiling_sites(tmp_path, 300) == []


def test_every_exemption_still_matches_the_text_it_names():
    """An exemption whose text no longer exists is a blanket nobody notices: the
    entry stops exempting one sentence and starts documenting a decision that was
    silently reverted. Two entries, and both must still be real."""
    missing = [
        f"{path}: {snippet!r}"
        for path, snippet, _reason in EXEMPT_SITES
        if snippet not in (Path(REPO_ROOT) / path).read_text(encoding="utf-8")
    ]
    assert missing == [], missing


def test_every_exemption_carries_a_reason_that_is_not_blank():
    """R8: each exemption carries its reason in the test rather than being a
    silent skip. A tuple of paths would pass every other test in this section."""
    for path, snippet, reason in EXEMPT_SITES:
        assert len(reason.split()) >= 12, (path, snippet, reason)


def test_this_modules_own_docstring_names_the_live_ceiling():
    """Census row 10, the one site the walk structurally cannot reach: this
    module's docstring says '120 is a judgement call', a bare number with no
    seconds marker, so no vocabulary rule matches it — and it is the ceiling's
    own guard module, which makes it the worst place in the tree to name a dead
    value. Held by a dedicated assertion instead, and the gap is recorded.
    """
    flat, _ = _unwrapped(__doc__ or "")
    sentence = next(text for _, text in _sentences(flat) if "judgement call" in text)
    numbers = {int(n) for n in re.findall(r"(?<![\w.-])(\d{2,4})(?![\w.-])", sentence)}

    assert numbers == {_ceiling()}, (
        f"this module's docstring calls {sorted(numbers)} the judgement call, where the "
        f"live ceiling is {_ceiling()}: {sentence.strip()}"
    )
