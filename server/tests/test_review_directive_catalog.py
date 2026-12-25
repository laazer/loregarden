"""The declared catalog: what the directive is allowed to say, before anything renders it.

Covers R1.e, R2.c/d, R3.a/c, R4.a, R5.d/e, R6.a/c of the spec
(artifact `b185bfac-328b-4fe4-8fca-bed68c1d6d1c`).

Every assertion here is about the DECLARATION, not the prose: a row that silences
a lane without saying what its gate cannot see is the one way this feature makes
the repo worse (R6), so it is caught at the catalog before a renderer can read it.

The tree is read once, in a module-scoped fixture, and only the files named — no
walk, no `ast.parse`.
"""

from __future__ import annotations

import dataclasses
import re

import pytest
import yaml
from loregarden.models.domain.threshold_enums import ProvenanceKind, ResolutionOutcome
from loregarden.services.finding_bar import JUDGING_AGENTS
from loregarden.services.review_directive import catalog as cat
from loregarden.services.review_directive import inventory as inv
from loregarden.services.stages.stage_report import Finding
from loregarden.services.thresholds.registry import live_value, threshold_by_key
from tests.repo_paths import OWN_CHECKOUT_ROOT

# OWN_CHECKOUT_ROOT, not REPO_ROOT: every repo file read here — the catalog's
# threshold locator, `lefthook.yml`, `.lefthook/scripts/registry-checks.sh`,
# `code_review_rules_v1.md`, `CLAUDE.md` — is one THIS BRANCH adds or edits.
# Through REPO_ROOT a run that inherits `LOREGARDEN_REPO_ROOT` naming the
# primary checkout (the stage gates do, with cwd in the ticket's worktree)
# reads a tree without those edits, and the assertions fail on files that are
# present and correct beside them. See tests/repo_paths.py.


BUDGET_KEY = "REVIEW_FINDING_BUDGET_PER_LANE"

#: The four review lanes R9 names. Every one is in `finding_bar.JUDGING_AGENTS`.
LANES = ("architecture_reviewer", "security_reviewer", "static_qa", "visual_qa")

#: `code_review_rules_v1.md` is the repo's own severity vocabulary (R3's
#: "the repo's own vocabulary"), and §*Waivers are claims* is what R6's
#: shape-versus-truth sentence has to cite.
RULES_DOC = "agent_context/agents/common_assets/code_review_rules_v1.md"
WAIVERS_SECTION = "Waivers are claims"


@pytest.fixture(scope="module")
def rules_text() -> str:
    return (OWN_CHECKOUT_ROOT / RULES_DOC).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# R6 — no gate row silences what its gate does not check.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("row", cat.GATE_COVERAGE, ids=lambda row: row.gate_key)
def test_every_gate_row_says_both_what_it_covers_and_what_it_does_not(row):
    """R6.a. An empty `does_not_cover` is a failing test, not a default: a row
    reading only "py_silent_except_check.py — swallowed exceptions" silences the
    **Critical** waiver-truth finding the repo explicitly demands."""
    assert row.covers.strip(), f"{row.gate_key} says nothing about what it covers"
    assert row.does_not_cover.strip(), f"{row.gate_key} declares no does_not_cover"


@pytest.mark.parametrize("row", cat.GATE_COVERAGE, ids=lambda row: row.gate_key)
def test_does_not_cover_is_not_a_placeholder_that_reads_as_an_answer(row):
    """Kills the smallest mutation that passes the test above: a row filled in
    with "n/a", "-" or "nothing" is non-empty and says nothing, which is worse
    than blank because the catalog test then reads as satisfied."""
    reads_as_empty = {"n/a", "na", "none", "nothing", "tbd", "todo", "-", "--", "?", "."}

    assert row.does_not_cover.strip().lower().rstrip(".") not in reads_as_empty
    assert len(row.does_not_cover.split()) >= 4, row.does_not_cover


#: The word that states a gate's language limit in the only place a reviewer
#: reads, the row itself. A `py_`-prefixed script name is a naming convention,
#: not a coverage claim, and a path ending `.py` inside `covers` names the
#: gate's own home rather than the files it opens.
_LANGUAGE_LIMIT_WORD = "python"


def _python_only_check_jobs() -> frozenset[str]:
    """Pre-commit `checks` jobs whose glob can only ever select Python files.

    Read from `lefthook.yml` rather than listed here, so a job that widens its
    glob leaves this set by itself instead of leaving a stale exemption behind.
    """
    document = yaml.safe_load((OWN_CHECKOUT_ROOT / inv.LEFTHOOK).read_text(encoding="utf-8"))
    names: set[str] = set()
    for job in (document.get("pre-commit") or {}).get("jobs") or []:
        if job.get("name") != "checks":
            continue
        for member in (job.get("group") or {}).get("jobs") or []:
            patterns = [p.strip() for p in re.findall(r"[^{},]+", (member.get("glob") or ""))]
            if patterns and all(p.endswith(".py") for p in patterns):
                names.add(str(member.get("name")))
    return frozenset(names)


@pytest.mark.parametrize("row", cat.GATE_COVERAGE, ids=lambda row: row.gate_key)
def test_a_python_only_gate_says_so_in_the_row_that_silences_a_lane(row):
    """R6. A row rendered into a lane's COVERAGE section is read as "a
    deterministic gate already asserts this". `py-git-subprocess` is glob-limited
    to `*.py` and parses Python with `ast`, so the same `git` invocation in a
    `.lefthook/scripts/*.sh` hook — where `GIT_DIR` is already bound — is invisible
    to it. A row whose `covers` is language-neutral therefore silences the lane
    about the surface the gate never opens. Only rows that reach a lane are
    asserted: a `lanes=()` row renders into no directive and silences nobody."""
    if not row.lanes or row.gate_key not in _python_only_check_jobs():
        pytest.skip(f"{row.gate_key} is not a Python-only gate rendered into a lane")
    text = (row.covers + " " + row.does_not_cover).lower()

    assert _LANGUAGE_LIMIT_WORD in text, (
        f"{row.gate_key} is rendered to {row.lanes} and its gate only ever opens "
        f"Python files, but neither sentence says so: "
        f"covers={row.covers!r} does_not_cover={row.does_not_cover!r}"
    )


def test_the_waiver_shape_gates_are_declared_and_are_all_in_the_catalog():
    """R6.c's precondition. A `WAIVER_SHAPE_GATES` set that drifts out of the
    catalog makes the next test vacuous — it would iterate over nothing."""
    assert cat.WAIVER_SHAPE_GATES, "no waiver-shape gates declared"
    keys = {row.gate_key for row in cat.GATE_COVERAGE}
    assert cat.WAIVER_SHAPE_GATES <= keys, cat.WAIVER_SHAPE_GATES - keys


@pytest.mark.parametrize("gate_key", sorted(cat.WAIVER_SHAPE_GATES))
def test_a_waiver_shape_gate_says_it_checks_the_shape_and_never_the_claim(gate_key, rules_text):
    """R6.c. `code_review_rules_v1.md` §*Waivers are claims* grades a false
    `silent-ok:` **Critical** and a false `ux-ok:` **High** — exactly the findings
    a bare coverage row would silence. The sentence must name the distinction AND
    cite the section, so a reviewer can follow it."""
    row = next(row for row in cat.GATE_COVERAGE if row.gate_key == gate_key)
    text = row.does_not_cover.lower()

    assert "shape" in text, row.does_not_cover
    assert "true" in text or "truth" in text, row.does_not_cover
    assert WAIVERS_SECTION.lower() in text, row.does_not_cover
    assert f"## {WAIVERS_SECTION}" in rules_text, "the cited section no longer exists"


# ---------------------------------------------------------------------------
# R1.e — "no gates" and "could not read the gates" are different outputs.
# ---------------------------------------------------------------------------


def test_a_dispatcher_that_cannot_say_which_gates_exist_raises_rather_than_returning_none(
    monkeypatch,
):
    """R1.e. `organization_gate_service.list_gates` raises `GateListError` on
    purpose. A handler that turns it into `[]` makes the drift check compare the
    catalog against nothing and report green — the "examined nothing, exited 0"
    failure this repo has already paid for once."""
    from loregarden.services import organization_gate_service as gates

    def boom() -> list[str]:
        raise gates.GateListError("the dispatcher could not list gates")

    monkeypatch.setattr(inv, "list_gates", boom, raising=False)
    monkeypatch.setattr(gates, "list_gates", boom)

    with pytest.raises((inv.GateInventoryError, gates.GateListError)):
        inv.gate_inventory(OWN_CHECKOUT_ROOT)


def test_an_empty_inventory_is_drift_against_every_catalog_row_not_an_empty_answer():
    """R1.d. The mutation: comparing two sets and returning the symmetric
    difference reads as `[]` when the left side is empty, so a parse failure
    passes. An empty inventory must be LOUD."""
    drift = inv.catalog_drift(
        OWN_CHECKOUT_ROOT, inventory=inv.GateInventory(dispatcher=(), jobs=())
    )

    assert drift, "an empty gate inventory produced no drift"


# ---------------------------------------------------------------------------
# R3 — the severity table.
# ---------------------------------------------------------------------------


def test_the_table_declares_the_four_tiers_once_each(rules_text):
    """R3.a, and R3.c's left half: no tier the repo's own vocabulary does not
    carry. Read out of `code_review_rules_v1.md` rather than retyped here, so a
    rename of a tier fails this test instead of silently diverging."""
    tiers = [row.repo_tier for row in cat.SEVERITY_TABLE]

    assert sorted(tiers) == sorted({"Critical", "High", "Medium", "Low"}), tiers
    for tier in tiers:
        assert tier in rules_text, f"{tier} is not a tier code_review_rules_v1.md names"


def test_exactly_one_row_is_not_reported_and_it_is_the_bottom_tier():
    """R3's "exactly one row is not reported". Two unreported rows would quietly
    drop Medium; zero would restore the sentence this ticket exists to replace."""
    unreported = [row for row in cat.SEVERITY_TABLE if not row.reported]

    assert len(unreported) == 1, [row.repo_tier for row in unreported]
    assert unreported[0].repo_tier == "Low"


def test_the_two_blocking_tiers_are_critical_and_high_and_medium_is_not():
    """R3's right-hand column, mapped onto `Finding.blocking` rather than a rival
    scale. A table that marks Medium blocking rejects a stage for something the
    criterion says is recorded and never rejects."""
    by_tier = {row.repo_tier: row for row in cat.SEVERITY_TABLE}

    assert by_tier["Critical"].blocking is True
    assert by_tier["High"].blocking is True
    assert by_tier["Medium"].blocking is False
    assert by_tier["Low"].blocking is False


def test_the_table_names_no_report_field_the_finding_dataclass_does_not_have():
    """R3.c's right half. The criterion maps onto the two vocabularies that
    exist; a `report_shape` naming `severity` would be the third one `out_of_scope`
    refuses."""
    fields = {field.name for field in dataclasses.fields(Finding)}

    for row in cat.SEVERITY_TABLE:
        named = set(row.report_fields)
        assert named <= fields, f"{row.repo_tier} names {named - fields}, absent from Finding"
    assert "severity" not in fields, "Finding grew a severity field; R3's mapping is now wrong"


def test_the_bottom_rows_rule_forbids_both_a_downgrade_and_a_rewording():
    """R3.b's declaration half. "Omit Low" alone is what the repo already said and
    is exactly what a Low re-framed as a Medium walks through: the rule has to
    forbid the two escapes by name."""
    rule = next(row for row in cat.SEVERITY_TABLE if not row.reported).rule.lower()

    assert "downgrade" in rule, rule
    assert "wording" in rule or "reword" in rule or "another" in rule, rule


# ---------------------------------------------------------------------------
# R4 — two kinds of silence, each labelled.
# ---------------------------------------------------------------------------


def test_a_scope_exclusion_cannot_be_constructed_without_its_reason():
    """R4.a. A `SilenceReason` with a default is a `SilenceReason` nobody ever
    sets: the whole criterion is that each silence is LABELLED, so the field is
    required and its absence is a TypeError, not a quiet COVERAGE."""
    with pytest.raises(TypeError):
        cat.ScopeExclusion(  # type: ignore[call-arg]
            subject="pre-existing debt outside the diff",
            authority="a review judges this diff",
            note="every gate is diff-scoped",
        )


@pytest.mark.parametrize("row", cat.SCOPE_EXCLUSIONS, ids=lambda row: row.subject)
def test_every_exclusion_carries_a_known_silence_reason(row):
    """R4.a. The enum is closed; a string would re-open it."""
    assert isinstance(row.reason, cat.SilenceReason)
    assert row.reason in (cat.SilenceReason.COVERAGE, cat.SilenceReason.SCOPE)


@pytest.mark.parametrize(
    "row",
    [row for row in cat.SCOPE_EXCLUSIONS if row.reason is cat.SilenceReason.SCOPE],
    ids=lambda row: row.subject,
)
def test_every_scope_entry_names_who_does_own_it(row):
    """R4.c at the catalog. "Not ours" with no owner is the gap this criterion
    exists to close: it reads to the next reader as "nobody checks this"."""
    assert row.authority.strip(), f"{row.subject} names no owner"
    assert len(row.authority.split()) >= 2, row.authority


def test_the_seeded_scope_exclusions_include_the_two_the_spec_names():
    """R4's seed list. Both are SCOPE, not COVERAGE: no gate asserts either, and
    filing them under coverage is the exact misread the criterion forbids."""
    subjects = " | ".join(row.subject.lower() for row in cat.SCOPE_EXCLUSIONS)

    assert "pr" in subjects and "narrative" in subjects, subjects
    assert "pre-existing" in subjects or "outside the diff" in subjects, subjects


# ---------------------------------------------------------------------------
# R5 — risk classes.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("risk", cat.RISK_CLASSES, ids=lambda risk: risk.name)
def test_every_risk_classs_authority_document_exists_in_this_tree(risk):
    """R5.d. The `services/git/git_subprocess.py` rename is why: an authority doc
    that moved leaves the class pointing a reviewer at nothing, and a reviewer
    told to "read these first" reads nothing and reports nothing."""
    assert (OWN_CHECKOUT_ROOT / risk.authority).exists(), f"{risk.name} -> {risk.authority}"


@pytest.mark.parametrize("risk", cat.RISK_CLASSES, ids=lambda risk: risk.name)
def test_every_risk_class_names_triggers_a_lane_and_what_a_machine_cannot_see(risk):
    """R5.e, plus the field that stops a class being a restatement of a gate. A
    class with no lane is declared and never routed anywhere."""
    assert risk.triggers, f"{risk.name} declares no triggers"
    assert risk.lanes, f"{risk.name} names no lane"
    assert set(risk.lanes) <= JUDGING_AGENTS, set(risk.lanes) - JUDGING_AGENTS
    assert len(risk.why_a_machine_cannot_see_it.split()) >= 5, risk.why_a_machine_cannot_see_it


def test_the_risk_classes_between_them_reach_all_four_review_lanes():
    """R5.e's other direction. Nine classes that all route to the architecture
    lane satisfy every per-class assertion above and leave three lanes with no
    risk index at all."""
    reached = {lane for risk in cat.RISK_CLASSES for lane in risk.lanes}

    assert set(LANES) <= reached, set(LANES) - reached


@pytest.mark.parametrize("risk", cat.RISK_CLASSES, ids=lambda risk: risk.name)
def test_a_trigger_prefix_is_repo_relative_and_not_anchored_or_globbed(risk):
    """`agent_scope.is_path_in_scope` matches a path equal to a prefix or under
    it — no globbing, no leading slash. A trigger written `**/db/versions/*` or
    `/server/...` matches nothing and the class never routes, silently."""
    for trigger in risk.triggers:
        assert trigger == trigger.strip(), repr(trigger)
        assert not trigger.startswith("/"), trigger
        assert "*" not in trigger, trigger
        assert not trigger.endswith("/"), trigger


# ---------------------------------------------------------------------------
# R2 — the budget is a threshold row, not a literal.
# ---------------------------------------------------------------------------


def test_the_budget_is_a_registered_threshold_measured_against_this_tree():
    """R2.c. A constant hand-copied into prose is a second copy of the number;
    the registry holds the locator and the code holds the value."""
    spec = threshold_by_key(BUDGET_KEY)

    assert spec is not None, f"{BUDGET_KEY} is not in THRESHOLDS"
    assert spec.provenance_kind is ProvenanceKind.MEASURED
    assert spec.locator.endswith(":FINDING_BUDGET"), spec.locator
    assert "review_directive/catalog.py" in spec.locator, spec.locator


def test_the_registered_locator_resolves_to_the_constant_the_catalog_holds():
    """R2.c's other half: a row whose locator stops resolving is the drift this
    mechanism exists to catch, and `live_value` is where it shows."""
    resolved = live_value(OWN_CHECKOUT_ROOT, BUDGET_KEY)

    assert resolved is not None
    assert resolved.outcome is ResolutionOutcome.RESOLVED, resolved.reason
    assert resolved.value == cat.FINDING_BUDGET


def test_the_budget_is_positive():
    """R2.d. A budget of 0 renders as finished prose and tells every lane to
    report nothing."""
    assert cat.FINDING_BUDGET > 0


def test_the_row_says_what_the_measurement_cannot_see():
    """R2's stated limit. `findings_recorded` counts findings that were RECORDED;
    a lane that rejected outright emitted findings this census never saw. Said in
    the row rather than left for a reviewer to find."""
    spec = threshold_by_key(BUDGET_KEY)

    assert spec is not None
    assert "findings_recorded" in spec.cannot_see, spec.cannot_see
    assert spec.change_condition.strip() and spec.rerun_after.strip()
