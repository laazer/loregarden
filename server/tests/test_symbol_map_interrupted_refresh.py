"""An interrupted generation is classified by the next writer, never as a clean
start (lg-code-knowledge-1149, R2 / R5 / R6 / R8).

Spec artifact `fb9f43b2-9f84-4495-af97-71d23e795062`, with corrections C1
(no published-marker column — `store.apply_extractions:305-383` writes one
generation in ONE transaction, so the two interruption states are told apart by
whether the partition holds file rows), C4 (the new members reach MCP replies
through `index_envelope`'s raw-string seam, with no edit to 304's files) and C5
(the classification authorises nothing, which is what makes the window's length
safe to be wrong about).

**The bad state.** `refresh._stamp_building:288` stamps `refresh_started_at` and
the stamp is cleared only in `refresh_symbol_map`'s `except BaseException` —
which a SIGKILL skips. Nothing else in the package clears it, so that checkout
reads `Freshness.BUILDING` forever while every test about a SUCCESSFUL refresh
stays green. `idle_partitions.RETENTION` bounds it at three days except for each
workspace's NEWEST partition, which is kept whatever its age and skipped as a
seed — so the worst case is a permanently pinned seed that every new worktree
cold-builds past.

**What this suite is adversarial about.** Three implementations pass a naive
version of these tests:

1. One that reads the stamp's age and never CLASSIFIES — the verdict changes,
   nothing is logged, and the next refresh still treats a stamp it found as its
   own. `test_the_next_refresh_records_the_interruption_before_it_re_stamps` is
   the only thing that notices.
2. One whose repair deletes the pinned partition. Every "it is no longer
   pinned" assertion goes green and a published generation is thrown away —
   which is why R8.2 counts rows and contents rather than verdicts.
3. One that distinguishes the two interruption states by a column instead of by
   the rows, reintroducing the marker C1 removed. The reachability tests below
   construct both states from rows alone.

No real-time wait anywhere: every stamp is SET to an age
(`tests/test_suite_clock_hermeticity.py::test_no_unreviewed_real_time_wait`).
Imports of the not-yet-written members are made INSIDE each test so a missing
member fails that test rather than collection of the whole file.
"""

from __future__ import annotations

import ast
import logging
import re
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from loregarden.models.domain import (
    Freshness,
    GroundingVerdict,
    InvariantReentry,
    SymbolMapContent,
    SymbolMapFile,
    SymbolMapPartition,
)
from loregarden.models.domain.enums import utcnow
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.symbol_map import build_symbol_map, map_status, refresh_symbol_map
from loregarden.services.symbol_map.checkout_identity import identify
from loregarden.services.symbol_map.values import UNMEASURED_COVERAGE
from sqlalchemy import text
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.symbol_map_repos import (  # noqa: F401 - fixtures resolved by name
    ancestor_checkouts_fixture,
    grounding_repo_fixture,
    other_workspace_fixture,
    refresh_repo_fixture,
    session_fixture,
    workspace_fixture,
)

SERVER_PACKAGE = OWN_CHECKOUT_ROOT / "server" / "loregarden"
REFRESH_MODULE = SERVER_PACKAGE / "services" / "symbol_map" / "refresh.py"
#: Where the liveness window is DEFINED. A leaf beside the writer rather than
#: inside it: `refresh` imports `freshness`, so a window living in `refresh`
#: forced `freshness` and `partitions` into function-local imports to dodge
#: the cycle, and a lazy import is how a cycle hides rather than how it is
#: resolved. `refresh` still imports the name, which is why `_window()` below
#: can keep reading it from there.
WINDOW_MODULE = SERVER_PACKAGE / "services" / "symbol_map" / "liveness.py"

#: The constant R6 settles, by name. The spec fixed the value (10 minutes), its
#: module and its comment's contents; the spelling is test-design's.
WINDOW_CONSTANT = "INTERRUPTED_REFRESH_AFTER"

#: The invariant R8 registers, by name. The spec fixed its four jobs and its
#: home (`services/symbol_map/partitions.py`, beside ORPHANED_SYMBOL_MAP_PARTITION)
#: and left the name open.
INVARIANT_NAME = "no_symbol_map_partition_is_pinned_building"


def _window() -> timedelta:
    from loregarden.services.symbol_map import refresh as refresh_module

    return getattr(refresh_module, WINDOW_CONSTANT)


def _interrupted() -> Freshness:
    return Freshness.INTERRUPTED


def _interrupted_after_publishing() -> Freshness:
    return Freshness.INTERRUPTED_AFTER_PUBLISHING


#: Every verdict this ticket adds. R2.1 is asserted over exactly this set, so a
#: third member added later inherits the stale-side rule or fails here.
def _new_members() -> tuple[Freshness, ...]:
    return (_interrupted(), _interrupted_after_publishing())


# ---------------------------------------------------------------------------
# R5.2 / R5.3 / R6.2 — what a reader of a stamped partition is told
# ---------------------------------------------------------------------------


def test_a_stamp_inside_the_window_still_reads_building(
    session: Session, workspace, refresh_repo: Path
):
    """R5.3 and R6.2's lower half: a genuinely live peer.

    MUTANT THIS KILLS: a window of zero, or a comparison written the wrong way
    round. Either calls every live refresh interrupted, and every other test in
    this file would pass — the whole suite is about the OTHER side of the
    boundary, so this is the only thing standing between the ticket and a
    reader that never says BUILDING again.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    _stamp_age(session, _partition_id(session, workspace.id, refresh_repo), _window() - _ONE_SECOND)

    assert map_status(session, workspace.id, refresh_repo).freshness is Freshness.BUILDING


def test_a_stamp_past_the_window_over_rows_reads_interrupted_after_publishing(
    session: Session, workspace, refresh_repo: Path
):
    """R5.2's published arm, and C1's claim that the ROWS answer the question.

    This is the ordinary case, not the exotic one: `seed_from_ancestor` commits
    the seeded partition AND its copied file rows, and only then does
    `_stamp_building` stamp. So a SIGKILL during the incremental pass that
    follows leaves a complete, consistent generation at the ancestor's sha with
    a stamp on top — work that may have landed, neither done nor failed.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    partition_id = _partition_id(session, workspace.id, refresh_repo)
    assert _file_row_count(session, partition_id) > 0, "the arrangement: a published generation"
    _stamp_age(session, partition_id, _window() + _ONE_SECOND)

    status = map_status(session, workspace.id, refresh_repo)

    assert status.freshness is _interrupted_after_publishing()
    assert status.freshness is not Freshness.BUILDING, "not an endless BUILDING"


def test_a_stamp_past_the_window_over_no_rows_reads_interrupted(
    session: Session, workspace, refresh_repo: Path
):
    """R5.2's unpublished arm: a generation that published nothing.

    Narrow by construction — every partition-minting path commits rows with the
    partition — so the state is built directly rather than through a writer, and
    this test says so rather than implying a path that does not exist.

    MUTANT THIS KILLS: one interruption member doing both jobs. The two states
    are different facts for a consumer: nothing to serve, versus work that may
    have landed. Collapsing them hides whichever is rarer, which is the same
    mistake `ParseStatus` exists not to make.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    partition_id = _partition_id(session, workspace.id, refresh_repo)
    _delete_file_rows(session, partition_id)
    _stamp_age(session, partition_id, _window() + _ONE_SECOND)

    status = map_status(session, workspace.id, refresh_repo)

    assert _file_row_count(session, partition_id) == 0, "the arrangement: nothing published"
    assert status.freshness is _interrupted()


def test_the_window_boundary_is_one_second_either_side(
    session: Session, workspace, refresh_repo: Path
):
    """R6.2, as the one assertion that pins the boundary rather than a region.

    MUTANT THIS KILLS: a window read in the wrong unit — `minutes=10` compared
    against milliseconds, or a `timedelta` compared against a float of seconds.
    Each of those is off by three orders of magnitude and still passes a test
    that stamps "an hour ago" against "just now".

    Exactly AT the window is deliberately not asserted: the spec says "inside"
    reads BUILDING and "past it" reads interrupted, and leaves the instant
    itself undecided. Recorded as a spec gap rather than guessed at — pinning
    it here would invent a rule nobody agreed, and either answer is safe
    because R6.3 means the classification authorises nothing.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    partition_id = _partition_id(session, workspace.id, refresh_repo)

    _stamp_age(session, partition_id, _window() - _ONE_SECOND)
    inside = map_status(session, workspace.id, refresh_repo).freshness
    _stamp_age(session, partition_id, _window() + _ONE_SECOND)
    past = map_status(session, workspace.id, refresh_repo).freshness

    assert inside is Freshness.BUILDING
    assert past in _new_members()


def test_an_interrupted_verdict_reports_no_sha_and_no_measured_coverage(
    session: Session, workspace, refresh_repo: Path
):
    """What rides in `index_state`'s neighbours (C4).

    `index_envelope` takes the verdict as a RAW STRING and returns it verbatim,
    so these two members change `loregarden_find_code` and
    `loregarden_search_memory` replies with no edit to 304's files. The sha
    beside it must not claim the index describes a commit: a partition mid-way
    through an abandoned generation is not an index this build has read.

    MUTANT THIS KILLS: the new arms falling through to the `SHA_MISMATCH`-shaped
    tail of `status_for`, which reports `partition.head_sha` and a measured
    coverage — a confident sha out of a generation nobody finished.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    partition_id = _partition_id(session, workspace.id, refresh_repo)
    _stamp_age(session, partition_id, _window() + _ONE_SECOND)

    status = map_status(session, workspace.id, refresh_repo)

    assert status.freshness is _interrupted_after_publishing()
    assert status.indexed_sha is None
    assert status.coverage == UNMEASURED_COVERAGE


# ---------------------------------------------------------------------------
# R2.1 — the over-flag direction, pinned rather than written
# ---------------------------------------------------------------------------


def test_every_member_this_ticket_adds_lands_stale_side(
    session: Session, workspace, refresh_repo: Path
):
    """R2.1 — the direction, as a property of the SET rather than of two cases.

    Enumerated from `_new_members()`, so a third build-state member added later
    inherits the rule or fails here. The claim is not "these two are not
    MATCHES"; it is that a partition genuinely IN each state yields a verdict
    that is not MATCHES, which is what makes a consumer fall back to live grep.

    MUTANT THIS KILLS: the new arms placed after the `MATCHES` return in
    `_verdict`, so a stamped partition at a matching sha reads MATCHES and the
    designed grep fallback never fires. Every "the verdict is X" test above
    could still pass if the arms were reachable only from a mismatched sha;
    this one arranges a MATCHING sha on purpose.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    partition_id = _partition_id(session, workspace.id, refresh_repo)
    head_at_build = _partition(session, workspace.id, refresh_repo).head_sha

    for member in _new_members():
        _arrange(session, partition_id, member)
        assert _partition(session, workspace.id, refresh_repo).head_sha == head_at_build, (
            "the arrangement: the stored sha still equals live HEAD"
        )
        status = map_status(session, workspace.id, refresh_repo)
        assert status.freshness is member
        assert status.freshness is not Freshness.MATCHES, (
            f"{member.value} must land stale-side: a consumer falls back to live grep on it"
        )


def test_the_freshness_docstring_states_the_over_flag_direction():
    """R2's prose half, asserted on the phrases a later change would have to
    delete to break the rule.

    A docstring is not provable, which is why criterion 2 names BOTH halves:
    the test above is the provable one, and this refuses a change that keeps the
    behaviour and loses the reason. Matched on the direction's words and on each
    of the three named analogue arms, not on a paraphrase.
    """
    from loregarden.services.symbol_map import freshness

    doc = (freshness.__doc__ or "").lower()

    assert "over-flag" in doc, "state the direction, not three behaviours"
    assert "under-flag" in doc, "and name what it must not do"
    assert "live grep" in doc, "and why: what a consumer does with a stale verdict"
    for arm in ("unbornheaderror", "oserror", "no_partition", "sha_mismatch"):
        assert arm in doc, f"name this package's analogue of the reference's cases: {arm}"


def test_the_enum_docstring_argues_the_new_members_on_the_build_state_axis():
    """R5's "why these are not the fifth member the docstring refuses".

    `symbol_map_enums.py:72-89` argues, specifically, that a DIRTY WORKING TREE
    is not a fifth member — because the comparison is an indexed sha against
    live HEAD, which cannot see an uncommitted edit. That is the COMPARISON
    axis. These two are on the BUILD-STATE axis `BUILDING` already occupies, and
    the docstring has to carry that argument beside them or the next reader
    deletes them citing its own first paragraph.
    """
    doc = (Freshness.__doc__ or "").lower()

    assert "build" in doc and "axis" in doc, "name the axis the new members are on"
    assert "dirty working tree" in doc, "the existing argument stays: it is about the other axis"
    for member in _new_members():
        assert member.value in doc, f"{member.value} is argued where it is declared"


# ---------------------------------------------------------------------------
# R5.1 — the NEXT refresh classifies, and says so
# ---------------------------------------------------------------------------


def test_the_next_refresh_records_the_interruption_before_it_re_stamps(
    session: Session, workspace, refresh_repo: Path, caplog
):
    """R5.1, through a REAL refresh over a real git repository.

    The state is arranged the only way it is reachable: the stamp is set and
    the `except BaseException` that would clear it is skipped, which is what a
    SIGKILL does. A refresh is then run normally.

    MUTANT THIS KILLS — and it is today's behaviour, so it is the defect itself:
    a refresh that simply overwrites the stamp it found. The map ends up
    correct, every existing refresh test passes, and a generation that may have
    landed is recorded nowhere. `warning` and not `info`, because `debug` and
    `info` sit below the default handler level and a failure reported there is
    reported nowhere (CLAUDE.md, *No silent failures*).
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    partition_id = _partition_id(session, workspace.id, refresh_repo)
    _stamp_age(session, partition_id, _window() + timedelta(minutes=5))

    with caplog.at_level(logging.WARNING, logger="loregarden.services.symbol_map.refresh"):
        report = refresh_symbol_map(session, workspace.id, refresh_repo)

    assert report.ok is True, "the classification repairs rather than refusing"
    warnings = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert warnings, "an interruption the next writer found is recorded, never swallowed"
    said = " ".join(record.getMessage() for record in warnings)
    assert partition_id in said, "name the partition a person has to look at"
    assert re.search(r"interrupt", said, re.IGNORECASE), "and say what was found"
    assert _partition(session, workspace.id, refresh_repo).refresh_started_at is None, (
        "and the pass that classified it finishes by clearing the stamp"
    )


def test_a_refresh_over_a_live_stamp_classifies_nothing(
    session: Session, workspace, refresh_repo: Path, caplog
):
    """The control for the test above, and the mutant it kills is the loud one:
    a classifier that fires on EVERY stamp it finds.

    A stamp inside the window is an ordinary concurrent refresh — the state
    `refresh_started_at` exists for. Warning about it on every parallel
    dispatch would be a run log nobody reads, which is the same failure as a
    silent one wearing the opposite costume.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    partition_id = _partition_id(session, workspace.id, refresh_repo)
    _stamp_age(session, partition_id, _window() - timedelta(minutes=1))

    with caplog.at_level(logging.WARNING, logger="loregarden.services.symbol_map.refresh"):
        refresh_symbol_map(session, workspace.id, refresh_repo)

    assert not [
        record
        for record in caplog.records
        if record.levelno >= logging.WARNING and re.search(r"interrupt", record.getMessage(), re.I)
    ], "a live peer's stamp is not an interruption"


def test_an_interruption_at_another_generation_is_still_classified(
    session: Session, workspace, refresh_repo: Path, caplog
):
    """R5.1 over the state the live database is in the moment R4's migration lands.

    `db/versions/symbol_map_watermarks.py` deliberately does not backfill, so
    every partition that already exists reads `index_generation == ""` until it
    is rebuilt — and a generation BUMP (R4's own mechanism) puts every
    partition there again. A pinned stamp and a foreign generation therefore
    co-occur in the ordinary case, not a contrived one.

    MUTANT THIS KILLS: `refresh_symbol_map`'s generation arm returns
    `_full_build(...)` before `_classify_an_interrupted_refresh` is reached, so
    the interruption is overwritten in silence by `apply_extractions`'
    `refresh_started_at = None`. The map ends up correct and every other test
    in this module stays green — which is exactly the defect R5 names: the next
    writer treated it as a clean start.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    partition_id = _partition_id(session, workspace.id, refresh_repo)
    session.execute(
        text("UPDATE symbol_map_partitions SET index_generation = '' WHERE id = :pid"),
        {"pid": partition_id},
    )
    session.commit()
    _stamp_age(session, partition_id, _window() + timedelta(minutes=5))

    with caplog.at_level(logging.WARNING, logger="loregarden.services.symbol_map.refresh"):
        report = refresh_symbol_map(session, workspace.id, refresh_repo)

    assert report.ok is True, "the classification repairs rather than refusing"
    said = " ".join(
        record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING
    )
    assert re.search(r"interrupt", said, re.IGNORECASE), (
        "an interruption the next writer found is classified whichever arm that writer "
        "takes; a full build for a foreign generation is still the next writer"
    )
    assert partition_id in said, "name the partition a person has to look at"


def test_the_classification_starts_no_refresh_and_drops_no_row(
    session: Session, workspace, refresh_repo: Path
):
    """R6.3, and the reason it is safe to be wrong about the window (C5).

    READING an interrupted partition must authorise nothing: no refresh
    started, no file row deleted, no content dropped. That is what makes
    misjudging a live peer cost recovery latency rather than a row — and it is
    the property the review is told to check BEFORE arguing about 10 minutes.

    MUTANT THIS KILLS: a reader that "helpfully" kicks off a rebuild, or clears
    the stamp it judged. Two writers would then refresh one partition
    concurrently on the strength of a guess about a peer's liveness.
    """
    build_symbol_map(session, workspace.id, refresh_repo)
    partition_id = _partition_id(session, workspace.id, refresh_repo)
    _stamp_age(session, partition_id, _window() + _ONE_SECOND)
    before = (
        _file_row_count(session, partition_id),
        _content_count(session),
        _partition(session, workspace.id, refresh_repo).refresh_started_at,
        _partition(session, workspace.id, refresh_repo).head_sha,
    )

    for _ in range(3):
        assert map_status(session, workspace.id, refresh_repo).freshness in _new_members()

    session.expire_all()
    after = (
        _file_row_count(session, partition_id),
        _content_count(session),
        _partition(session, workspace.id, refresh_repo).refresh_started_at,
        _partition(session, workspace.id, refresh_repo).head_sha,
    )
    assert after == before, "a read classifies; it does not act"


# ---------------------------------------------------------------------------
# R5.4 — the pinned partition stops being permanently unseedable
# ---------------------------------------------------------------------------


def test_a_partition_stamped_past_the_window_is_offered_as_a_seed(
    session: Session, workspace, ancestor_checkouts
):
    """R5.4, and the defect's real cost.

    `_ancestor_partition:169` filters `refresh_started_at == None` blanketly, so
    a pinned partition is skipped as a seed forever — and
    `idle_partitions.py:32-34` keeps each workspace's NEWEST partition whatever
    its age. A pinned newest partition is therefore kept for good AND never
    seeded from, so every new worktree in that workspace pays a cold build
    (12.7 s measured, this checkout, 5,513 files).

    A seed reads only COMMITTED rows, so seeding from a partition whose stamp
    is past the window copies the previous committed generation consistently —
    the same thing a seed from any unpinned ancestor does.
    """
    from loregarden.services.symbol_map.refresh import seed_from_ancestor
    from loregarden.services.symbol_map.sources import head_sha

    primary, cold, _moved = ancestor_checkouts
    build_symbol_map(session, workspace.id, primary)
    _stamp_age(session, _partition_id(session, workspace.id, primary), _window() + _ONE_SECOND)

    seeded = seed_from_ancestor(session, workspace.id, cold, head_sha(cold))

    assert seeded is not None, "a stamp nothing is clearing must not make an ancestor unseedable"
    assert _file_row_count(session, seeded.id) > 0


def test_a_partition_stamped_inside_the_window_is_still_not_offered_as_a_seed(
    session: Session, workspace, ancestor_checkouts
):
    """R5.4's other half: the filter narrows to LIVE builds, it does not go away.

    A candidate mid-refresh holds a generation in progress, and the whole point
    of the stamp is that nothing serves one as complete.

    MUTANT THIS KILLS: the filter deleted outright, which satisfies the test
    above and reintroduces exactly the bug `refresh_started_at` was added for.
    """
    from loregarden.services.symbol_map.refresh import seed_from_ancestor
    from loregarden.services.symbol_map.sources import head_sha

    primary, cold, _moved = ancestor_checkouts
    build_symbol_map(session, workspace.id, primary)
    _stamp_age(session, _partition_id(session, workspace.id, primary), _window() - _ONE_SECOND)

    assert seed_from_ancestor(session, workspace.id, cold, head_sha(cold)) is None


def test_live_peers_do_not_crowd_the_seed_candidate_limit(
    session: Session, workspace, ancestor_checkouts
):
    """The liveness filter belongs in SQL, ahead of `_SEED_CANDIDATE_LIMIT`.

    The limit exists to bound the git `merge-base` probes a cold start pays,
    and it is applied to `built_at DESC`. A liveness predicate evaluated in
    PYTHON afterwards spends the whole budget on rows it then discards: with
    `_SEED_CANDIDATE_LIMIT` live-stamped partitions newer than the only
    seedable ancestor, the ancestor is never in the window at all and the
    checkout pays a full cold build (12.7 s measured) while every other seed
    test in this module stays green.

    MUTANT THIS KILLS: exactly that — the predicate moved back out of the
    query into the loop (review round 2, item A2). The decoys here are current
    generation and genuinely live, so the only thing that saves the seed is
    the database refusing to return them.
    """
    from loregarden.services.derived_index_generation import SYMBOL_MAP_PARTITION_GENERATION
    from loregarden.services.symbol_map.refresh import _SEED_CANDIDATE_LIMIT, seed_from_ancestor
    from loregarden.services.symbol_map.sources import head_sha

    primary, cold, _moved = ancestor_checkouts
    build_symbol_map(session, workspace.id, primary)
    ancestor = _partition(session, workspace.id, primary)

    for index in range(_SEED_CANDIDATE_LIMIT):
        session.add(
            SymbolMapPartition(
                workspace_id=workspace.id,
                checkout_identity=f"decoy{index:016x}",
                checkout_root=f"/tmp/decoy-{index}",
                head_sha="",
                # Newer than the real ancestor, so `built_at DESC` reaches
                # these first, and stamped NOW, so each is a genuine live peer.
                built_at=ancestor.built_at + timedelta(minutes=index + 1),
                refresh_started_at=utcnow().replace(tzinfo=None),
                index_generation=SYMBOL_MAP_PARTITION_GENERATION,
            )
        )
    session.commit()
    session.expire_all()

    seeded = seed_from_ancestor(session, workspace.id, cold, head_sha(cold))

    assert seeded is not None, (
        f"{_SEED_CANDIDATE_LIMIT} live peers newer than the ancestor must not consume "
        "the candidate budget: the liveness predicate belongs in the query"
    )
    assert _file_row_count(session, seeded.id) > 0


# ---------------------------------------------------------------------------
# R5.5 — grounding names the interruption, not the sha sentence
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("member_name", ["INTERRUPTED", "INTERRUPTED_AFTER_PUBLISHING"])
def test_grounding_names_the_interruption_rather_than_the_sha_sentence(
    session: Session, workspace, refresh_repo: Path, member_name: str
):
    """R5.5 and C4's one consumer.

    `grounding._no_comparison_reason:276-297` is the single consumer that needs
    a new arm — every other branches on `is Freshness.MATCHES` and degrades to
    live grep, so the new members fail open everywhere else by construction.
    Its default sentence is "the map describes X, this checkout is Y", which
    under an interruption at a MATCHING sha reads "the map describes abc123,
    this checkout is abc123" — a sentence that explains nothing and invites the
    reader to conclude the tool is broken.

    MUTANT THIS KILLS: the new members falling through to that default.
    `UNVERIFIABLE` would still be returned, so a test asserting only the verdict
    passes; only the REASON changes.
    """
    from loregarden.models.domain import ExtractorTier
    from loregarden.services.symbol_map.grounding import SymbolAnchor, verdicts_for

    build_symbol_map(session, workspace.id, refresh_repo)
    partition_id = _partition_id(session, workspace.id, refresh_repo)
    _arrange(session, partition_id, getattr(Freshness, member_name))

    anchor = SymbolAnchor(
        qualified_name="pkg.alpha.alpha",
        fingerprint="sym1:" + "0" * 32,
        path="pkg/alpha.py",
        checkout_identity=identify(refresh_repo),
        extractor_tier=ExtractorTier.PYTHON_AST,
    )
    read = verdicts_for(session, workspace.id, refresh_repo, [anchor])

    assert read.status.freshness is getattr(Freshness, member_name)
    checks = list(read.rows.values())
    assert checks, "every anchor gets a verdict, never a dropped key"
    for check in checks:
        assert check.verdict is GroundingVerdict.UNVERIFIABLE
        assert re.search(r"interrupt", check.reason, re.IGNORECASE), (
            f"the reason must name the interruption; got {check.reason!r}"
        )
        assert "this checkout is" not in check.reason, (
            "and must not be the sha-comparison sentence, which under a matching "
            "sha names the same sha twice"
        )


# ---------------------------------------------------------------------------
# R6.1 — the window is named once, with its measurement
# ---------------------------------------------------------------------------


def test_the_window_constant_is_defined_in_exactly_one_file():
    """R6.1's first half.

    Two spellings of one window is two answers to "is this peer alive", and the
    pair disagrees exactly when it matters: at the boundary.

    The file it must be defined in moved from `refresh.py` to the `liveness.py`
    leaf (review round 2, item A3): three modules need this fact — the writer
    that sets the stamp, the reader that interprets it and the invariant that
    repairs it — and with it in `refresh` the other two had to import it inside
    a function to dodge the `refresh -> freshness` cycle. The guarantee this
    test makes is unchanged; only where it looks for the one definition is.
    """
    definers = {
        path.relative_to(SERVER_PACKAGE).as_posix()
        for path in SERVER_PACKAGE.rglob("*.py")
        if WINDOW_CONSTANT in path.read_text(encoding="utf-8")
        and WINDOW_CONSTANT in _module_level_names(path.read_text(encoding="utf-8"))
    }

    assert definers == {"services/symbol_map/liveness.py"}, (
        f"{WINDOW_CONSTANT} is defined once, in the leaf every reader of the stamp and "
        f"the writer that sets it can import at module scope; found {sorted(definers)}"
    )


def test_the_window_is_ten_minutes_and_its_comment_carries_the_measurement():
    """R6.1's second half: the ONE invented number in this ticket says where it
    came from, and that it is a measured run rather than production telemetry.

    `RefreshReport.elapsed_ms` is persisted nowhere, so there are no observed
    durations in the live database; the figures are one measured pass on this
    repository under a 1-cpu lease. A later reader deciding whether to move the
    number needs that distinction, because "we measured once" and "this is what
    production does" license different edits.

    MUTANT THIS KILLS: the number changed and the comment left alone, which is
    the ordinary way a measured constant turns into folklore.
    """
    assert _window() == timedelta(minutes=10)

    comment = _comment_above(WINDOW_MODULE.read_text(encoding="utf-8"), WINDOW_CONSTANT).lower()

    assert comment, f"{WINDOW_CONSTANT} carries a comment stating its measurement"
    assert "12,679" in comment or "12679" in comment, "the cold full build it is a multiple of"
    assert "2026-12-29" in comment, "the date it was measured"
    assert "measured" in comment, "and that it is a measured run"
    assert "telemetry" in comment or "production" in comment, (
        "and not production telemetry, which is the distinction a later reader needs"
    )


# ---------------------------------------------------------------------------
# R8 — the pinned stamp as a bad state: re-entry, prevention
# ---------------------------------------------------------------------------


def test_the_pinned_stamp_invariant_is_registered_as_a_defect():
    """R8.1's registration half.

    `DEFECT` and not `EXPECTED`: nothing legitimate enters this state. A writer
    that leaves a stamp past the liveness window skipped a guard, and
    `test_invariants.py`'s parametrised contract then requires a `prevented_by`
    pointer and convergence on production's shape.

    Registering is TWO edits — `INVARIANTS` and `reconciliation.PERIODIC_STEPS`
    — and `test_every_invariant_is_scheduled_exactly_once` is what says so; this
    asserts the first and the generic test covers the second.
    """
    from loregarden.services.symbol_map.partitions import (
        NO_SYMBOL_MAP_PARTITION_IS_PINNED_BUILDING as invariant,
    )

    assert invariant.name == INVARIANT_NAME
    assert invariant in INVARIANTS, "add it to INVARIANTS and to reconciliation.PERIODIC_STEPS"
    assert invariant.reentry is InvariantReentry.DEFECT
    assert invariant.ticket == "lg-code-knowledge-1149"
    assert invariant.prevented_by, "a DEFECT names the test that proves the guard"
    assert invariant.repair is not None, "report-only would refire forever: nothing else clears it"


def test_the_detector_names_only_partitions_stamped_past_the_window(
    session: Session, workspace, other_workspace, refresh_repo: Path, ancestor_checkouts
):
    """R8's detector, over a population holding each shape at once.

    Three partitions: one unstamped, one stamped inside the window (a live
    peer), one stamped past it. Only the third is a violation.

    MUTANT THIS KILLS: a detector keyed on `refresh_started_at is not null`,
    which is the obvious reading of "pinned" and names every concurrent refresh
    on the machine — on a box running parallel stage dispatch that is a
    defect-escalating firehose, filed as a BUG per pass.
    """
    from loregarden.services.symbol_map.partitions import (
        NO_SYMBOL_MAP_PARTITION_IS_PINNED_BUILDING as invariant,
    )

    primary, _cold, _moved = ancestor_checkouts
    build_symbol_map(session, workspace.id, refresh_repo)
    build_symbol_map(session, workspace.id, primary)
    build_symbol_map(session, other_workspace.id, refresh_repo)

    clean = _partition_id(session, other_workspace.id, refresh_repo)
    live = _partition_id(session, workspace.id, primary)
    pinned = _partition_id(session, workspace.id, refresh_repo)
    _stamp_age(session, live, _window() - _ONE_SECOND)
    _stamp_age(session, pinned, _window() + _ONE_SECOND)

    violations = list(invariant.detect(session))

    assert {v.subject_id for v in violations} == {pinned}, (
        f"neither the unstamped {clean} nor the live {live} is a violation"
    )
    assert violations[0].entered_at is not None, (
        "a DEFECT re-entry is judged against `since`, so the stamp's own time is reported"
    )
    assert "refresh" in violations[0].detail.lower()


def test_the_repair_re_stamps_and_leaves_every_row_and_content_in_place(
    session: Session, workspace, refresh_repo: Path
):
    """R8.2, and the mutant that reads as a clean fix.

    MUTANT THIS KILLS: a repair that deletes the pinned partition. Every "it is
    no longer pinned" assertion goes green, the invariant converges, and a
    published generation — possibly the workspace's only seed — is thrown away,
    costing every checkout in it a cold build. `partitions.py`'s own
    `delete_partition` is RIGHT THERE and is the wrong tool here.

    So the repair is asserted on what it PRESERVED, not on what it cleared.
    """
    from loregarden.services.symbol_map.partitions import (
        NO_SYMBOL_MAP_PARTITION_IS_PINNED_BUILDING as invariant,
    )

    build_symbol_map(session, workspace.id, refresh_repo)
    partition_id = _partition_id(session, workspace.id, refresh_repo)
    _stamp_age(session, partition_id, _window() + _ONE_SECOND)
    before = (
        _file_row_count(session, partition_id),
        _content_count(session),
        _partition(session, workspace.id, refresh_repo).head_sha,
    )

    violations = list(invariant.detect(session))
    repaired = invariant.repair(session, violations)
    session.expire_all()

    assert repaired == len(violations) == 1
    assert session.get(SymbolMapPartition, partition_id) is not None, "the partition survives"
    assert (
        _file_row_count(session, partition_id),
        _content_count(session),
        _partition(session, workspace.id, refresh_repo).head_sha,
    ) == before, "the repair re-stamps or clears; it never deletes rows or drops a content"
    assert list(invariant.detect(session)) == [], "and one pass leaves nothing for the next"


def test_the_repair_rechecks_each_subject_before_it_writes(
    session: Session, workspace, refresh_repo: Path
):
    """The world moves between detect and repair — a live refresh may have
    started on the partition this pass judged.

    MUTANT THIS KILLS: a repair that clears whatever it was handed. It would
    clear a stamp a refresh set thirty seconds ago, and the reader that enters
    mid-pass is then handed a half-written index as complete — the exact failure
    `refresh_started_at` exists to prevent, reintroduced by its own repair.
    """
    from loregarden.services.symbol_map.partitions import (
        NO_SYMBOL_MAP_PARTITION_IS_PINNED_BUILDING as invariant,
    )

    build_symbol_map(session, workspace.id, refresh_repo)
    partition_id = _partition_id(session, workspace.id, refresh_repo)
    _stamp_age(session, partition_id, _window() + _ONE_SECOND)
    violations = list(invariant.detect(session))
    assert violations

    _stamp_age(session, partition_id, timedelta(seconds=5))  # a live refresh started
    repaired = invariant.repair(session, violations)
    session.expire_all()

    assert repaired == 0
    assert _partition(session, workspace.id, refresh_repo).refresh_started_at is not None, (
        "a stamp that became live between detect and repair is left alone"
    )
    assert map_status(session, workspace.id, refresh_repo).freshness is Freshness.BUILDING


def test_the_detector_refuses_rather_than_sweeping_when_every_partition_looks_pinned(
    session: Session, workspace, other_workspace, refresh_repo: Path, ancestor_checkouts
):
    """R8's "adopting that module's refusal rule".

    `partitions.py`'s documented rule: "every partition looks pinned" and "I
    could not tell" are different answers, and the second is a refusal, not a
    sweep. A clock that jumped forward, or a database opened on another host,
    makes every stamp look stale at once — and a pass that reported each one
    individually would file a DEFECT bug per partition for a condition that is
    about the clock and not about any writer.

    The refusal is filed against `REFUSAL_SUBJECT`, never a partition id, so a
    repair handed it finds nothing of its own to act on and clears nothing.
    """
    from loregarden.services.symbol_map.partitions import (
        NO_SYMBOL_MAP_PARTITION_IS_PINNED_BUILDING as invariant,
    )
    from loregarden.services.symbol_map.partitions import REFUSAL_SUBJECT

    primary, _cold, _moved = ancestor_checkouts
    build_symbol_map(session, workspace.id, refresh_repo)
    build_symbol_map(session, workspace.id, primary)
    build_symbol_map(session, other_workspace.id, refresh_repo)
    stamps = [
        _partition_id(session, workspace.id, refresh_repo),
        _partition_id(session, workspace.id, primary),
        _partition_id(session, other_workspace.id, refresh_repo),
    ]
    for partition_id in stamps:
        _stamp_age(session, partition_id, _window() + timedelta(hours=1))

    violations = list(invariant.detect(session))

    assert [v.subject_id for v in violations] == [REFUSAL_SUBJECT], (
        "a mass stale-stamp reading is a refusal, not three findings"
    )
    assert "refused" in violations[0].detail.lower()
    assert invariant.repair(session, violations) == 0
    session.expire_all()
    for partition_id in stamps:
        assert session.get(SymbolMapPartition, partition_id) is not None


def test_every_writer_of_the_refresh_stamp_is_enumerated():
    """R8's prevention job: the CLASS of writer, not the instance.

    A stamp cleared only in `except BaseException` was reachable because exactly
    one writer set it and exactly one path cleared it, and nothing said so. The
    three sites are `_stamp_building` (sets), `_clear_refresh_stamp` (clears)
    and `apply_extractions` (clears in the transaction that publishes the rows);
    the classifier is the fourth, and it re-stamps.

    A fourth writer added anywhere else owes one of those two contracts, and
    this is where it is told. Enumerated from the package source rather than by
    exercising one path, because exercising a path proves that path.
    """
    writers: dict[str, list[str]] = {}
    for path in SERVER_PACKAGE.rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        if "refresh_started_at" not in source:
            continue
        functions = _functions_assigning(source, "refresh_started_at")
        if functions:
            writers[path.relative_to(SERVER_PACKAGE).as_posix()] = sorted(functions)

    assert set(writers) <= {
        "services/symbol_map/refresh.py",
        "services/symbol_map/store.py",
        "services/symbol_map/partitions.py",
        "models/domain/symbol_map_tables.py",
    }, (
        "a new writer of the BUILDING stamp must either clear it in the transaction "
        f"that publishes its rows, or be the classifier; found {writers}"
    )
    assert "_stamp_building" in writers.get("services/symbol_map/refresh.py", []), (
        "the setter is still where this test thinks it is"
    )
    assert "apply_extractions" in writers.get("services/symbol_map/store.py", []), (
        "and the publishing clear is still inside the one row-minting transaction"
    )


# ---------------------------------------------------------------------------
# Arrangement helpers. Every stamp is SET, never waited for.
# ---------------------------------------------------------------------------

_ONE_SECOND = timedelta(seconds=1)


def _stamp_age(session: Session, partition_id: str, age: timedelta) -> None:
    """Stamp *partition_id* as having begun a refresh *age* ago.

    A direct UPDATE and an `expire_all` afterwards: an ORM attribute set leaves
    the in-session object and the row disagreeing, and a reader using the
    cached object reads the stamp the test thought it had replaced. Written as
    naive UTC because SQLAlchemy's SQLite `DateTime` drops tzinfo on write and
    `freshness._as_utc` is the reader that puts it back.
    """
    session.rollback()
    stamp: datetime = (utcnow() - age).replace(tzinfo=None)
    session.execute(
        text("UPDATE symbol_map_partitions SET refresh_started_at = :at WHERE id = :pid"),
        {"at": stamp, "pid": partition_id},
    )
    session.commit()
    session.expire_all()


def _arrange(session: Session, partition_id: str, member: Freshness) -> None:
    """Put *partition_id* into the state *member* names.

    The two interruption states are told apart by whether the partition holds
    file rows (C1), so this is the one place the suite encodes that mapping —
    a test that arranged it inline would be asserting its own arrangement.
    """
    if member is _interrupted():
        _delete_file_rows(session, partition_id)
    else:
        _ensure_a_file_row(session, partition_id)
    _stamp_age(session, partition_id, _window() + _ONE_SECOND)


def _ensure_a_file_row(session: Session, partition_id: str) -> None:
    """Give *partition_id* a committed generation again if it has none.

    Needed because arranging the two states in one test is destructive in one
    direction only: `_delete_file_rows` empties the partition, and nothing
    puts a row back, so a loop over both members would arrange the published
    state over an emptied partition and read the unpublished verdict. Named
    here rather than inline in the loop, beside the mapping it restores.
    """
    if _file_row_count(session, partition_id):
        return
    content_id = session.exec(select(SymbolMapContent.id)).first()
    assert content_id, "the build left contents behind; deleting file rows does not drop them"
    session.add(
        SymbolMapFile(
            partition_id=partition_id,
            path="pkg/alpha.py",
            content_id=content_id,
            indexed_sha="deadbeef",
        )
    )
    session.commit()
    session.expire_all()


def _delete_file_rows(session: Session, partition_id: str) -> None:
    session.rollback()
    session.execute(
        text("DELETE FROM symbol_map_checkout_files WHERE partition_id = :pid"),
        {"pid": partition_id},
    )
    session.commit()
    session.expire_all()


def _partition(session: Session, workspace_id: str, root: Path) -> SymbolMapPartition:
    return session.exec(
        select(SymbolMapPartition).where(
            SymbolMapPartition.workspace_id == workspace_id,
            SymbolMapPartition.checkout_identity == identify(root),
        )
    ).one()


def _partition_id(session: Session, workspace_id: str, root: Path) -> str:
    return _partition(session, workspace_id, root).id


def _file_row_count(session: Session, partition_id: str) -> int:
    return len(
        session.exec(
            select(SymbolMapFile.id).where(SymbolMapFile.partition_id == partition_id)
        ).all()
    )


def _content_count(session: Session) -> int:
    return len(session.exec(select(SymbolMapContent.id)).all())


# ---------------------------------------------------------------------------
# Source readers for the census tests.
# ---------------------------------------------------------------------------


def _module_level_names(source: str) -> set[str]:
    bound: set[str] = set()
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign):
            bound |= {t.id for t in node.targets if isinstance(t, ast.Name)}
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            bound.add(node.target.id)
    return bound


def _comment_above(source: str, name: str) -> str:
    """The `#`/`#:` comment block immediately above *name*'s assignment.

    The form `idle_partitions.RETENTION` and `COLD_BUILD_BUDGET_MS` already use,
    which is why the measurement is asserted there rather than in a docstring.
    """
    lines = source.splitlines()
    for index, line in enumerate(lines):
        if re.match(rf"^{re.escape(name)}\s*[:=]", line):
            block: list[str] = []
            cursor = index - 1
            while cursor >= 0 and lines[cursor].lstrip().startswith("#"):
                block.insert(0, lines[cursor].lstrip().lstrip("#:").strip())
                cursor -= 1
            return " ".join(block)
    return ""


def _functions_assigning(source: str, attribute: str) -> set[str]:
    """Every function in *source* that ASSIGNS *attribute*.

    Counts `x.attr = v` and `.values(attr=v)` and `SymbolMapPartition(attr=v)`.
    A bare read is not a write, so a reader of the stamp is not a writer of it.
    """
    found: set[str] = set()

    def writes(node: ast.AST) -> bool:
        for child in ast.walk(node):
            if isinstance(child, (ast.Assign, ast.AnnAssign)):
                targets = child.targets if isinstance(child, ast.Assign) else [child.target]
                if any(isinstance(t, ast.Attribute) and t.attr == attribute for t in targets):
                    return True
            if isinstance(child, ast.Call) and any(
                kw.arg == attribute for kw in child.keywords if kw.arg
            ):
                return True
        return False

    for node in _walk_functions(ast.parse(source)):
        if writes(node):
            found.add(node.name)
    return found


def _walk_functions(tree: ast.AST) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef]:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node
