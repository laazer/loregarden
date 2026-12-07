"""The legacy import, on an excerpt shaped like the real scratch files.

The real files are gitignored, so they cannot be a fixture. This excerpt keeps
their shapes: a per-source section with numbered passes, an `Appends (n):` list
mixing external ids and bare numbers, a prioritised STILL UNREAD list with a
bracketed later pass inside it, a lettered multi-source pass section, and link
notes recording licence, outcome and pass label.
"""

from __future__ import annotations

import pytest
from loregarden.models.domain import Workspace
from loregarden.models.domain.survey_enums import (
    LicenceBasis,
    LicenceUse,
    SurveySourceStatus,
    SurveyTicketAction,
)
from loregarden.models.domain.survey_tables import (
    SurveyCoverage,
    SurveyLegacySection,
    SurveyPass,
    SurveyPassTicket,
    SurveySource,
    SurveySourceWorkspace,
)
from loregarden.services.reference_survey.legacy_import import import_legacy, split_sections
from sqlmodel import Session, col, select
from tests.factories import make_ticket
from tests.survey_support import build_world

QUEUE = """# Reference-survey queue — set of 2026-10-12

Standing drill per repo: map the whole tree before reading any of it.

---

## 9. openharness — PASS 1 DONE, MULTIPLE PASSES REMAIN
   autonomous-ai/openharness · MIT · TypeScript · 16,869 files · @0ad6af54
   The same product as loregarden at ~10x the size.
   Pass 1 (2026-10-13) read: AGENTS.md, CLAUDE.md.
   Pass 1 appends (2): lg-legacy-a-1 267.
   Pass 2 (2026-10-13) read docs/design/engine-interface.md. Appends (1): lg-legacy-a-2.
   STILL UNREAD — in rough priority order:
     provider/reference-provider/src/{server,store}.ts,
       example-provider/src/{jsonl,recap}.ts
     docs/design/2026-10-08-other-engines-out-of-core.md (22k)
     docs/design/2026-10-03-harnessd.md §§ Services
     [PASS 3 DONE 2026-10-13: council.md. Appends (1): lg-legacy-a-3.]

## 12. ThinkTerm — PASS 1 DONE, MULTIPLE PASSES REMAIN
RoversX/ThinkTerm, GPL-3.0-only (WezTerm parts stay MIT) — PATTERNS ONLY, DO NOT COPY CODE.
Read in pass 1: README (full). Appends (1): lg-legacy-a-1.
[PASS 2 DONE 2026-10-13: the agent_status source. Appends (1): lg-legacy-a-2.]

## 27 — PASS P: the host recomputes the verdict (2026-10-16)

One repository, MIT, nothing executed. Mentions lg-legacy-a-3.
"""

LINKS = """# Ref Projects and Brainstorming

## Ref GitHub Links 8/24/2026
- https://github.com/nextlevelbuilder/ui-ux-pro-max-skill (MIT — SURVEYED 2026-10-16, pass P. A UI/UX knowledge base. Appends (2): lg-legacy-a-1, lg-legacy-a-2; also names lg-legacy-a-3.)
- https://github.com/acme/unlabelled (**APACHE-2.0**, full text verified. A monorepo of separate services whose memory layer distils each finished task into a skill; the gate is unreachable on the failure path. Filed on lg-legacy-a-2.)
- https://github.com/mikjee/warpdrv (AGPL-3.0, resolved at source — NOT SURVEYED 2026-10-16, pass Q, declined.)
- (blobert) https://github.com/VAST-AI-Research/TripoSplat
- https://github.com/acme/oneliner (the survey drill itself, as a skill)
- https://github.com/acme/fsl (Functional Source License 1.1 with an Apache-2.0 future grant — NOT SURVEYED 2026-10-16, pass Q.)
- https://github.com/acme/polyform (PolyForm Noncommercial 1.0.0 — NOT SURVEYED 2026-10-16, pass Q, and declined on licence.)
- https://github.com/acme/triple (Triple-licensed GPL-3.0-or-later / LGPL-3.0-or-later with SPDX headers — NOT SURVEYED 2026-10-16.)
- https://github.com/acme/written (Apache-2.0, Python; the find is a REVERSAL: v1 reconciled ADD/UPDATE/DELETE, v3 is ADD-only with a dedupe on read, and the migration note says why: updates destroyed provenance faster than they fixed errors.)
- https://github.com/autonomous-ai/openharness (MIT, TypeScript, 16,869 files, @0ad6af54. The same product as ours at ten times the size: a value then AGGREGATES DIFFERENTLY IN TWO PLACES, excluded from total() because it would double count, and EXCLUDED ITEMS STAY REACHABLE SOMEWHERE.)
- https://github.com/acme/lean (MIT — SURVEYED 2026-10-17, pass Q. Long prose follows here for a while so that the word appears only well past the opening clause of the note, as the real notes do: three candidates excluded for failing.)
"""

BRIEF = "# UX brief\n\n## Addendum 1\n\nRead the instruments first.\n"


@pytest.fixture(name="ctx")
def ctx_fixture(isolated_db, tmp_path):
    session = Session(isolated_db)
    world = build_world(session)
    for n in (1, 2, 3):
        make_ticket(
            session,
            workspace_id=world.workspace_id,
            external_id=f"lg-legacy-a-{n}",
            title=f"legacy {n}",
        )
    directory = tmp_path / "ref_projects"
    directory.mkdir()
    (directory / "SURVEY_QUEUE.md").write_text(QUEUE)
    (directory / "ref_gh_links.md").write_text(LINKS)
    (directory / "UXBRIEF.md").write_text(BRIEF)
    yield session, directory
    session.close()


def _source(session, name):
    return session.exec(select(SurveySource).where(SurveySource.name == name)).one()


def _passes(session, source):
    return session.exec(
        select(SurveyPass)
        .where(SurveyPass.source_id == source.id)
        .order_by(col(SurveyPass.ordinal))
    ).all()


def _links(session, survey_pass):
    return {
        (link.legacy_ref, link.action, link.ticket_id is not None)
        for link in session.exec(
            select(SurveyPassTicket).where(SurveyPassTicket.pass_id == survey_pass.id)
        )
    }


def test_sections_reassemble_into_the_file():
    assert "".join(body for _, body in split_sections(QUEUE)) == QUEUE


def test_import_is_lossless_and_parses_the_deep_entries(ctx):
    session, directory = ctx
    report = import_legacy(session, directory, workspace_slug="loregarden")
    assert report.lossless == {"SURVEY_QUEUE.md": True, "ref_gh_links.md": True, "UXBRIEF.md": True}
    stored = session.exec(
        select(SurveyLegacySection)
        .where(SurveyLegacySection.origin == "SURVEY_QUEUE.md")
        .order_by(col(SurveyLegacySection.ordinal))
    ).all()
    assert "".join(row.body for row in stored) == QUEUE

    harness = _source(session, "openharness")
    assert (harness.url, harness.pinned_commit, harness.licence_name) == (
        "https://github.com/autonomous-ai/openharness", "0ad6af54", "MIT",
    )  # fmt: skip
    assert (harness.licence_basis, harness.licence_use) == (
        LicenceBasis.RECORDED_BY_HAND,
        LicenceUse.FULL,
    )
    passes = _passes(session, harness)
    assert [p.label for p in passes] == ["PASS 1", "PASS 2", "PASS 3"]
    assert _links(session, passes[0]) == {
        ("lg-legacy-a-1", SurveyTicketAction.APPENDED, True),
        ("267", SurveyTicketAction.APPENDED, False),  # a bare number is kept, never guessed
    }
    assert _links(session, passes[1]) == {("lg-legacy-a-2", SurveyTicketAction.APPENDED, True)}
    assert _links(session, passes[2]) == {("lg-legacy-a-3", SurveyTicketAction.APPENDED, True)}
    unread = session.exec(
        select(SurveyCoverage)
        .where(SurveyCoverage.source_id == harness.id)
        .order_by(col(SurveyCoverage.priority))
    ).all()
    assert [(u.path, u.priority) for u in unread] == [
        ("provider/reference-provider/src/{server,store}.ts", 1),
        ("docs/design/2026-10-08-other-engines-out-of-core.md", 2),
        ("docs/design/2026-10-03-harnessd.md", 3),
    ]
    assert "example-provider/src/{jsonl,recap}.ts" in unread[0].note
    assert not any(u.in_map for u in unread)

    thinkterm = _source(session, "ThinkTerm")
    assert (thinkterm.licence_name, thinkterm.licence_use) == (
        "GPL-3.0-only",
        LicenceUse.PATTERNS_ONLY,
    )
    assert [p.label for p in _passes(session, thinkterm)] == ["PASS 1", "PASS 2"]
    assert report.ticket_refs_unresolved == 1


def test_link_notes_set_outcome_and_tie_lettered_passes_to_sources(ctx):
    session, directory = ctx
    import_legacy(session, directory, workspace_slug="loregarden")
    surveyed = _source(session, "ui-ux-pro-max-skill")
    assert surveyed.status is SurveySourceStatus.DONE
    assert [p.label for p in _passes(session, surveyed)] == ["PASS P"]
    declined = _source(session, "warpdrv")
    assert declined.status is SurveySourceStatus.REFUSED
    assert "NOT SURVEYED" in declined.refused_reason
    assert declined.licence_use is LicenceUse.PATTERNS_ONLY
    candidate = _source(session, "TripoSplat")
    assert (candidate.status, candidate.approval_id) == (SurveySourceStatus.PROPOSED, None)


def test_a_second_import_changes_nothing(ctx):
    session, directory = ctx
    import_legacy(session, directory, workspace_slug="loregarden")
    counts = [
        len(session.exec(select(model)).all())
        for model in (
            SurveySource,
            SurveyPass,
            SurveyPassTicket,
            SurveyCoverage,
            SurveyLegacySection,
        )
    ]
    again = import_legacy(session, directory, workspace_slug="loregarden")
    assert (again.sources_created, again.passes_created, again.unread_items) == (0, 0, 0)
    assert [
        len(session.exec(select(model)).all())
        for model in (
            SurveySource,
            SurveyPass,
            SurveyPassTicket,
            SurveyCoverage,
            SurveyLegacySection,
        )
    ] == counts


def test_a_dry_run_writes_nothing(ctx):
    session, directory = ctx
    report = import_legacy(session, directory, workspace_slug="loregarden", commit=False)
    assert report.passes_created > 0
    assert session.exec(select(SurveySource)).all() == []
    assert session.exec(select(SurveyLegacySection)).all() == []


def test_a_word_in_the_survey_prose_does_not_refuse_a_surveyed_source(ctx):
    """Five surveyed sources were imported as refused: their notes say "excluded"
    about findings. Only the note's opening clause states the outcome."""
    session, directory = ctx
    import_legacy(session, directory, workspace_slug="loregarden")
    harness = _source(session, "openharness")
    assert (harness.status, harness.refused_reason) == (SurveySourceStatus.DONE, "")
    assert _source(session, "lean").status is SurveySourceStatus.DONE
    assert _source(session, "warpdrv").status is SurveySourceStatus.REFUSED


def test_a_written_finding_marks_a_source_surveyed_and_a_one_liner_does_not(ctx):
    session, directory = ctx
    import_legacy(session, directory, workspace_slug="loregarden")
    assert _source(session, "written").status is SurveySourceStatus.DONE
    assert _source(session, "oneliner").status is SurveySourceStatus.PROPOSED


def test_a_note_that_does_not_open_with_a_licence_leaves_it_unclassified(ctx):
    """rea's note opens "the survey drill itself…": "the" is not a licence."""
    session, directory = ctx
    import_legacy(session, directory, workspace_slug="loregarden")
    oneliner = _source(session, "oneliner")
    assert (oneliner.licence_name, oneliner.licence_use, oneliner.licence_basis) == ("", None, None)
    assert _source(session, "written").licence_name == "Apache-2.0"


@pytest.mark.parametrize(
    "name, licence, use",
    [
        ("fsl", "FSL-1.1", LicenceUse.PATTERNS_ONLY),
        ("polyform", "PolyForm-Noncommercial-1.0.0", LicenceUse.PATTERNS_ONLY),
        ("triple", "GPL-3.0-or-later", LicenceUse.PATTERNS_ONLY),
    ],
)
def test_a_licence_written_as_prose_is_still_recorded(ctx, name, licence, use):
    """Ivy-Tendril (FSL-1.1) and mellowyak (PolyForm NC) were excluded by hand;
    their notes spell the licence out rather than as an identifier. Source-available
    licences are patterns-only now, so the recorded use says so."""
    session, directory = ctx
    import_legacy(session, directory, workspace_slug="loregarden")
    source = _source(session, name)
    assert (source.licence_name, source.licence_use) == (licence, use)


def test_a_link_note_is_the_surveys_record_and_its_tickets_are_linked(ctx):
    """65 of the live link notes name tickets; none were linked at first."""
    session, directory = ctx
    import_legacy(session, directory, workspace_slug="loregarden")
    surveyed = _source(session, "ui-ux-pro-max-skill")
    (record,) = _passes(session, surveyed)
    assert record.label == "PASS P"
    assert record.finished_at is not None and record.finished_at.date().isoformat() == "2026-10-16"
    assert "A UI/UX knowledge base." in record.legacy_text
    assert {(ref, action) for ref, action, _ in _links(session, record)} == {
        ("lg-legacy-a-1", SurveyTicketAction.APPENDED),
        ("lg-legacy-a-2", SurveyTicketAction.APPENDED),
        ("lg-legacy-a-3", SurveyTicketAction.MENTIONED),
    }
    unlabelled = _source(session, "unlabelled")
    assert (unlabelled.licence_name, unlabelled.licence_use) == ("Apache-2.0", LicenceUse.FULL)
    assert [p.label for p in _passes(session, unlabelled)] == ["RECORD"]


def test_nothing_is_written_as_a_placeholder_and_a_rerun_clears_old_ones(ctx):
    session, directory = ctx
    import_legacy(session, directory, workspace_slug="loregarden")
    assert all(not s.question for s in session.exec(select(SurveySource)))
    assert all(not p.question and not p.outcome_note for p in session.exec(select(SurveyPass)))
    # What the first import of 2026-10-22 wrote, before this fix.
    harness = _source(session, "openharness")
    harness.question = "(not recorded in the legacy files)"
    first = _passes(session, harness)[0]
    first.question = "(not recorded in the legacy entry)"
    first.outcome_note = "Imported from the legacy survey queue; the outcome was recorded as prose."
    session.add_all([harness, first])
    session.commit()
    import_legacy(session, directory, workspace_slug="loregarden")
    session.refresh(harness)
    session.refresh(first)
    assert (harness.question, first.question, first.outcome_note) == ("", "", "")


def _link(session, source):
    return session.exec(
        select(SurveySourceWorkspace).where(SurveySourceWorkspace.source_id == source.id)
    ).one()


def test_the_report_counts_every_source_it_read_and_each_one_it_created(ctx):
    session, directory = ctx
    first = import_legacy(session, directory, workspace_slug="loregarden")
    sources = session.exec(select(SurveySource)).all()

    assert first.sources_created == len(sources)
    assert first.sources_seen >= first.sources_created
    again = import_legacy(session, directory, workspace_slug="loregarden")
    assert (again.sources_seen, again.sources_created) == (first.sources_seen, 0)


def test_every_imported_source_serves_the_importing_workspace(ctx):
    session, directory = ctx
    import_legacy(session, directory, workspace_slug="loregarden")
    workspace = session.exec(select(Workspace).where(Workspace.slug == "loregarden")).one()

    for source in session.exec(select(SurveySource)):
        link = _link(session, source)
        assert (link.workspace_id, link.queued_reason) == (workspace.id, source.queued_reason)


def test_a_rerun_clears_a_placeholder_question_on_the_workspace_link_and_keeps_real_ones(ctx):
    session, directory = ctx
    import_legacy(session, directory, workspace_slug="loregarden")
    harness, written = _source(session, "openharness"), _source(session, "written")
    placeholder_link, real_link = _link(session, harness), _link(session, written)
    placeholder_link.question = "(not recorded in the legacy files)"
    real_link.question = "Which reversal applies to our memory layer?"
    written.question = "Why did v3 go ADD-only?"
    session.add_all([placeholder_link, real_link, written])
    session.commit()

    import_legacy(session, directory, workspace_slug="loregarden")

    session.expire_all()
    assert _link(session, harness).question == ""
    assert _link(session, written).question == "Which reversal applies to our memory layer?"
    assert _source(session, "written").question == "Why did v3 go ADD-only?"


def test_an_import_is_committed_where_another_session_reads_it(ctx):
    session, directory = ctx
    import_legacy(session, directory, workspace_slug="loregarden")
    with Session(session.get_bind()) as other:
        assert other.exec(select(SurveySource)).all()
        assert other.exec(select(SurveyLegacySection)).all()


def test_a_missing_file_is_reported_and_the_others_still_import(ctx):
    session, directory = ctx
    (directory / "SURVEY_QUEUE.md").unlink()
    report = import_legacy(session, directory, workspace_slug="loregarden")
    assert len(report.warnings) == 1
    assert "SURVEY_QUEUE.md" in report.warnings[0]
    assert _source(session, "openharness"), "the links file still imports"
    assert session.exec(
        select(SurveyLegacySection).where(SurveyLegacySection.origin == "UXBRIEF.md")
    ).all(), "and so does the file after it"


def test_an_unknown_workspace_is_refused_before_anything_is_written(ctx):
    session, directory = ctx
    with pytest.raises(ValueError, match="no-such-workspace"):
        import_legacy(session, directory, workspace_slug="no-such-workspace")
    assert session.exec(select(SurveySource)).all() == []
