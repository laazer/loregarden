"""R6: the anchor set is DERIVED from the document's own citations, never hand-listed.

Specification artifact 6/8 (lg-code-knowledge-1189). A citation is a
slash-bearing token ending in a source extension. `citations.resolve` puts each
one into exactly one `CitationResolution`: EXACT (it is a tracked path),
SUFFIX_UNIQUE (it tail-matches exactly one), AMBIGUOUS (more than one), FOREIGN
(none). EXACT and SUFFIX_UNIQUE become required anchors; AMBIGUOUS and FOREIGN
become none, and both block FRESH.

The defect this exists to stop is the headline one at one remove: a resolver
that falls back to "no anchor required" on an unresolvable path produces a
document reporting FRESH on a smaller count than it should have had. FOREIGN is
therefore a RECORDED outcome, never an absence.

Measured against the live database 2026-12-28: of 6,635 distinct citations, 419
EXACT, 600 SUFFIX_UNIQUE, 5,616 FOREIGN, and 1,386 of 1,452 path-citing
documents carry at least one unresolvable citation.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.models.domain.document_anchor_enums import CitationResolution, DocumentFreshness
from loregarden.services.document_anchors import citations
from sqlalchemy import text
from sqlmodel import Session
from tests.document_anchor_fixtures import (  # noqa: F401 - fixtures by name
    AMBIGUOUS_BODY,
    FOREIGN_BODY,
    LOCAL_ANCHORS,
    LOCAL_BODY,
    TRACKED_FILES,
    anchor_repo_fixture,
    anchor_ticket_fixture,
    commit,
    local_document_fixture,
    make_document,
    reanchor_document,
    resolve_citations,
    state_of,
)

TRACKED = frozenset(TRACKED_FILES)

#: One body producing one citation of each resolution, and nothing else.
FOUR_WAY_BODY = (
    "Derived from `pkg/widget.py`, whose `pkg/config.py` provider matters, and whose "
    "`lib/helpers.ts` is shared. The pattern came from `graphify/hooks.py`.\n"
)

ANCHORING_RESOLUTIONS = (CitationResolution.EXACT, CitationResolution.SUFFIX_UNIQUE)


def _by_token(body: str, tracked=TRACKED) -> dict[str, CitationResolution]:
    return {citation.token: citation.resolution for citation in resolve_citations(body, tracked)}


def _stored_anchor_paths(session: Session, artifact_id: str) -> set[str]:
    rows = session.execute(
        text(
            "SELECT a.path FROM document_anchors a "
            "JOIN document_anchorings n ON a.anchoring_id = n.id "
            "WHERE n.artifact_id = :artifact"
        ),
        {"artifact": artifact_id},
    ).all()
    return {row[0] for row in rows}


# ==========================================================================
# The four resolutions
# ==========================================================================


def test_four_resolutions_are_each_reachable():
    """AC6, the named test. One body, one citation of each resolution."""
    resolved = _by_token(FOUR_WAY_BODY)

    assert resolved == {
        "pkg/widget.py": CitationResolution.EXACT,
        "pkg/config.py": CitationResolution.SUFFIX_UNIQUE,
        "lib/helpers.ts": CitationResolution.AMBIGUOUS,
        "graphify/hooks.py": CitationResolution.FOREIGN,
    }


def test_every_citation_gets_exactly_one_resolution():
    """BREAK: `resolve` is a total function. A resolver that returned only the
    resolvable citations would pass every EXACT and SUFFIX_UNIQUE assertion and
    silently drop the 5,616 FOREIGN ones, which is the defect at one remove."""
    results = list(resolve_citations(FOUR_WAY_BODY, TRACKED))

    assert len(results) == 4
    assert len({citation.token for citation in results}) == 4
    assert all(isinstance(citation.resolution, CitationResolution) for citation in results)


def test_a_resolved_citation_carries_the_tracked_path_it_resolved_to():
    """The anchor is written against the TRACKED path, not the token: a body
    citing `pkg/config.py` must anchor `server/pkg/config.py`, or the hasher
    reads a path that is not there and the document reads SOURCE_GONE forever."""
    resolved = {
        citation.token: citation.path for citation in resolve_citations(FOUR_WAY_BODY, TRACKED)
    }

    assert resolved["pkg/widget.py"] == "pkg/widget.py"
    assert resolved["pkg/config.py"] == "server/pkg/config.py"
    assert resolved["lib/helpers.ts"] == ""
    assert resolved["graphify/hooks.py"] == ""


def test_a_suffix_match_respects_the_path_boundary():
    """BREAK: the naive implementation is `any(t.endswith(token) for t in tracked)`,
    which makes `g/widget.py` resolve to `pkg/widget.py`. A tail match must begin
    at a path segment boundary, so a token that cuts a segment in half is FOREIGN."""
    assert _by_token("See `g/widget.py`.\n") == {"g/widget.py": CitationResolution.FOREIGN}
    assert _by_token("See `er/pkg/config.py`.\n") == {
        "er/pkg/config.py": CitationResolution.FOREIGN
    }
    assert _by_token("See `pkg/widget.py`.\n") == {"pkg/widget.py": CitationResolution.EXACT}


def test_a_token_with_no_slash_is_not_a_citation():
    """The definition's other half. `widget.py` on its own is prose, not a
    citation; counting it would make `config.py` in a sentence a required anchor."""
    assert _by_token("The file `widget.py` renders it.\n") == {}
    assert _by_token("Call `render()` in widget.py, probably.\n") == {}


def test_a_body_citing_nothing_resolves_to_nothing():
    """Boundary: the empty input. An empty result is not an error, and the
    document it describes is UNANCHORED rather than FRESH (R3)."""
    assert list(resolve_citations("# Nothing here at all.\n", TRACKED)) == []
    assert list(resolve_citations("", TRACKED)) == []


def test_resolution_against_an_empty_tracked_set_is_foreign_not_exact():
    """BREAK: boundary. With no tracked paths — an unreadable `git ls-files`, a
    checkout with no commit — every citation is FOREIGN. An implementation that
    read an empty tracked set as "nothing to compare against, so it matches"
    would report every document fresh with zero anchors, which is the ticket."""
    resolved = _by_token(FOUR_WAY_BODY, frozenset())

    assert set(resolved.values()) == {CitationResolution.FOREIGN}


def test_the_same_body_resolves_the_same_way_twice():
    """Determinism: same input, same result. A resolver that iterated a set to
    pick its SUFFIX_UNIQUE winner would answer differently between runs."""
    read = lambda: [  # noqa: E731 - one expression, read twice
        (c.token, c.resolution, c.path) for c in resolve_citations(FOUR_WAY_BODY, TRACKED)
    ]

    assert read() == read()


def test_the_source_extension_set_is_a_module_constant_a_reader_can_extend():
    """A7. A new extension is added in one named place, not buried in a regex."""
    extensions = {
        extension.lstrip(".") for extension in getattr(citations, "SOURCE_EXTENSIONS", ())
    }

    assert {"py", "ts", "tsx", "cjs", "css", "sql", "yaml", "yml", "md", "sh", "toml", "json"} <= (
        extensions
    )


def test_tracked_paths_reads_the_checkout(anchor_repo: Path):
    """The seam freshness and reanchor get their tracked set from. An untracked
    file in the same tree is not a source a document may anchor to."""
    (anchor_repo / "pkg/scratch.py").write_text("# not committed\n", encoding="utf-8")

    tracked = citations.tracked_paths(anchor_repo)

    assert set(TRACKED_FILES) <= set(tracked)
    assert "pkg/scratch.py" not in tracked


# ==========================================================================
# What an unresolved citation does to the state
# ==========================================================================


def test_foreign_citation_blocks_fresh_until_attested(
    db_session: Session, anchor_ticket, anchor_repo: Path
):
    """AC6, the named test. Every anchor matches and one citation names another
    repository: not FRESH until a human attests, per document."""
    document = make_document(db_session, anchor_ticket, body=FOREIGN_BODY)

    reanchor_document(db_session, document.id, repo_root=anchor_repo)
    before = state_of(db_session, document, anchor_repo)

    assert before.state is DocumentFreshness.UNANCHORED, before
    assert before.foreign_citation_count == 1

    reanchor_document(
        db_session,
        document.id,
        repo_root=anchor_repo,
        reason="the reference citation names the surveyed repository",
        foreign_attested=True,
    )

    assert state_of(db_session, document, anchor_repo).state is DocumentFreshness.FRESH


def test_a_foreign_citation_is_counted_not_dropped(
    db_session: Session, anchor_ticket, anchor_repo: Path
):
    """BREAK: FOREIGN is a RECORDED outcome. An implementation that simply did
    not anchor an unresolvable path would report a positive, non-zero, plausible
    anchor count and a fresh state — the headline defect wearing a resolver's hat."""
    document = make_document(db_session, anchor_ticket, body=FOREIGN_BODY)
    reanchor_document(db_session, document.id, repo_root=anchor_repo)

    status = state_of(db_session, document, anchor_repo)

    assert status.anchor_count == len(LOCAL_ANCHORS)
    assert status.foreign_citation_count == 1
    assert status.state is not DocumentFreshness.FRESH


def test_ambiguous_citation_fails_the_gate_and_no_attestation_clears_it(
    db_session: Session, anchor_ticket, anchor_repo: Path
):
    """AC6, the named test. An AMBIGUOUS citation has NO attestation path: it is
    resolved by editing the body to name the full path, and by nothing else."""
    document = make_document(db_session, anchor_ticket, body=AMBIGUOUS_BODY)
    reanchor_document(db_session, document.id, repo_root=anchor_repo)

    assert state_of(db_session, document, anchor_repo).state is not DocumentFreshness.FRESH

    reanchor_document(
        db_session,
        document.id,
        repo_root=anchor_repo,
        reason="ticking the box and hoping",
        foreign_attested=True,
    )

    assert state_of(db_session, document, anchor_repo).state is not DocumentFreshness.FRESH


def test_no_anchor_is_hand_listed(db_session: Session, local_document, anchor_repo: Path):
    """AC6, the named test. The stored anchor paths ARE the EXACT plus
    SUFFIX_UNIQUE resolutions of the document's own body — nothing more, and
    nothing an author chose."""
    reanchor_document(db_session, local_document.id, repo_root=anchor_repo)

    derived = {
        citation.path
        for citation in resolve_citations(LOCAL_BODY, citations.tracked_paths(anchor_repo))
        if citation.resolution in ANCHORING_RESOLUTIONS
    }

    assert _stored_anchor_paths(db_session, local_document.id) == derived == set(LOCAL_ANCHORS)


def test_a_citation_that_becomes_tracked_is_a_required_anchor(
    db_session: Session, anchor_ticket, anchor_repo: Path
):
    """AC6: 'every cited path resolving to a tracked file in this repository
    becomes a required anchor'.

    A citation can be FOREIGN when the document is anchored and resolve to a
    TRACKED file later, which is ordinary work: someone adds the file. From
    that moment the document derives from a local source nothing anchors, and
    `state_for` re-resolves the citations on every read — it counts the
    resolution (`anchorable_citation_count`) and never compares it against the
    stored anchor set, so the unanchored source can be gutted and the document
    still reports FRESH. Defect 4 of the reference, in our own code.
    """
    body = LOCAL_BODY + "\nThe provider also lives in `pkg/newmod.py`, which is load-bearing.\n"
    document = make_document(db_session, anchor_ticket, body=body)
    reanchor_document(db_session, document.id, repo_root=anchor_repo, foreign_attested=True)
    assert state_of(db_session, document, anchor_repo).state is DocumentFreshness.FRESH

    target = anchor_repo / "pkg" / "newmod.py"
    target.write_text("PROVIDER = object()\n", encoding="utf-8", newline="\n")
    commit(anchor_repo, "feat: add the module the document calls load-bearing")

    target.write_text("# the provider is gone\n", encoding="utf-8", newline="\n")
    commit(anchor_repo, "fix: remove the provider the document warns about")

    assert state_of(db_session, document, anchor_repo).state is not DocumentFreshness.FRESH
