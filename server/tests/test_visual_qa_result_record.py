"""What a `visual_qa` lane must have RECORDED before its pass means anything.

AC5, AC6, AC7, AC2(b) and AC11's third outcome of lg-carry-product-885. Every
test here is a unit test of `services.visual_qa_result.VisualQaResult` with no
Session, no stage and no MCP, because that is what makes the honesty rules
checkable at all: a role prompt can ask for a dimensions line, only a model can
REFUSE a verdict that has none.

The shape these rules take comes from the prior art the ticket records
(PilotDeck's "P0/P1/P2 remaining: none.", brocrew's baseline separation) — read
artifact 9fe70569-2002-463b-9975-8428b34ffaab, not this docstring, for the
numbers behind them.
"""

from __future__ import annotations

import pytest
from loregarden.services.visual_qa_result import (
    AcceptedDifference,
    AcceptedLimitOutcome,
    Baseline,
    Capture,
    FidelityClaim,
    HoldStatus,
    LimitReport,
    SeverityReport,
    Viewport,
    VisualQaOutcome,
    VisualQaResult,
    VisualQaSeverity,
)
from pydantic import ValidationError

#: A real capture_id: `review_kit._store_capture` writes `uuid4().hex` + suffix.
REFERENCE_ID = "a" * 32 + ".png"
IMPLEMENTATION_ID = "b" * 32 + ".png"

DESKTOP = {"label": "desktop", "width_css_px": 1440, "height_css_px": 900}
PHONE = {"label": "phone", "width_css_px": 390, "height_css_px": 844}


def _capture(capture_id: str, **overrides) -> dict:
    return {
        "capture_id": capture_id,
        "width_device_px": 2880,
        "height_device_px": 1800,
        "density": 2.0,
        **overrides,
    }


def _payload(**overrides) -> dict:
    """A record that passes every validator. Each test breaks exactly one thing."""
    payload = {
        "workspace_slug": "tinkercg",
        "instance_template": "tinkercg/web",
        "outcome": VisualQaOutcome.PASS,
        "viewports": [dict(DESKTOP), dict(PHONE)],
        "reference": _capture(REFERENCE_ID),
        "implementation": _capture(IMPLEMENTATION_ID),
        "fidelity": FidelityClaim.FULL_PAGE,
        "compared_regions": ["the whole page"],
        "severities": [
            {"severity": VisualQaSeverity.P0, "none_found": True},
            {"severity": VisualQaSeverity.P1, "count": 2},
            {"severity": VisualQaSeverity.P2, "none_found": True},
        ],
        "accepted_differences": [
            {"region": "card shadow", "reason": "the reference was exported without it"}
        ],
        "console_errors": [],
        "baseline": {
            "pre_existing_test_failures": 3,
            "pre_existing_typecheck_failures": 0,
            "new_test_failures": 0,
            "new_typecheck_failures": 0,
        },
        "decided_copy_compared": ["Waiting for permission…; Cancel remains available"],
        "accepted_limits": [],
        "holds": [],
        "evidence_capture_ids": [REFERENCE_ID, IMPLEMENTATION_ID],
    }
    payload.update(overrides)
    return payload


def _refused(**overrides) -> str:
    with pytest.raises((ValidationError, ValueError)) as caught:
        VisualQaResult.model_validate(_payload(**overrides))
    return str(caught.value)


def test_the_record_is_assembled_from_named_submodels():
    """Pins the field vocabulary the MCP tool schema and the role brief share.

    These names travel: the tool's `inputSchema`, the role body that tells the
    lane what to record, and the PR section that reads it back. A rename that
    only touches the model leaves the other three asking for fields that no
    longer exist, and nothing else in the suite notices.
    """
    assert set(Viewport.model_fields) >= {"label", "width_css_px", "height_css_px"}
    assert set(Capture.model_fields) >= {
        "capture_id",
        "width_device_px",
        "height_device_px",
        "density",
    }
    assert set(SeverityReport.model_fields) >= {"severity", "count", "none_found"}
    assert set(AcceptedDifference.model_fields) >= {"region", "reason"}


def test_the_canonical_record_validates():
    """The baseline every refusal below is measured against. Without it a
    validator that refuses everything would look like twenty passing tests."""
    result = VisualQaResult.model_validate(_payload())

    assert result.outcome is VisualQaOutcome.PASS
    assert result.fidelity is FidelityClaim.FULL_PAGE


# ---- AC5: what was compared, at what size --------------------------------------------


def test_one_viewport_is_refused():
    assert "viewport" in _refused(viewports=[dict(DESKTOP)]).lower()


def test_a_desktop_pair_with_no_phone_width_is_refused():
    """Two viewports is not the rule; a desktop AND a phone width is."""
    wide = {"label": "laptop", "width_css_px": 1280, "height_css_px": 800}

    assert _refused(viewports=[dict(DESKTOP), wide])


def test_a_phone_pair_with_no_desktop_width_is_refused():
    narrow = {"label": "small phone", "width_css_px": 360, "height_css_px": 640}

    assert _refused(viewports=[dict(PHONE), narrow])


@pytest.mark.parametrize("width", [1280, 1281, 2560])
def test_exactly_1280_counts_as_the_desktop_width(width: int):
    """AC5 says `>= 1280`. Kills the off-by-one that reads it as `> 1280`."""
    VisualQaResult.model_validate(
        _payload(
            viewports=[
                {"label": "desktop", "width_css_px": width, "height_css_px": 900},
                dict(PHONE),
            ]
        )
    )


@pytest.mark.parametrize("width", [430, 429, 320])
def test_exactly_430_counts_as_the_phone_width(width: int):
    """AC5 says `<= 430`. Kills the off-by-one that reads it as `< 430`."""
    VisualQaResult.model_validate(
        _payload(
            viewports=[
                dict(DESKTOP),
                {"label": "phone", "width_css_px": width, "height_css_px": 844},
            ]
        )
    )


@pytest.mark.parametrize("width", [1279, 431])
def test_a_width_just_outside_the_band_does_not_count(width: int):
    """The other side of the boundary, so the band is pinned from both ends."""
    assert _refused(
        viewports=[
            {"label": "a", "width_css_px": width, "height_css_px": 900},
            {"label": "b", "width_css_px": width, "height_css_px": 844},
        ]
    )


@pytest.mark.parametrize("side", ["reference", "implementation"])
def test_a_fidelity_verdict_with_no_dimensions_recorded_is_refused(side: str):
    """AC5's first named refusal, asked of each side separately.

    A validator that checks only `reference` passes an implementation capture
    nobody measured, which is the half that actually changed.
    """
    assert _refused(**{side: None})


@pytest.mark.parametrize("missing", ["width_device_px", "height_device_px", "density"])
def test_a_capture_missing_a_dimension_or_its_density_is_refused(missing: str):
    payload = _capture(IMPLEMENTATION_ID)
    payload.pop(missing)

    assert _refused(implementation=payload)


def test_density_is_devicePixelRatio_and_must_be_positive():
    """AC5 defines `density` as `window.devicePixelRatio` at capture time.

    A zero or negative value is not a ratio; an unlabelled scale factor of 0 is
    exactly the "unlabelled scale" AC5 forbids being passed off as one.
    """
    assert _refused(implementation=_capture(IMPLEMENTATION_ID, density=0))
    assert _refused(implementation=_capture(IMPLEMENTATION_ID, density=-2.0))


def test_full_page_fidelity_is_refused_when_the_capture_dimensions_differ():
    """AC5's second named refusal. Named bounded regions are required instead."""
    detail = _refused(implementation=_capture(IMPLEMENTATION_ID, width_device_px=2560))

    assert "region" in detail.lower()


def test_full_page_fidelity_is_refused_when_only_the_densities_differ():
    """The same capture size at a different devicePixelRatio is not the same
    picture. Kills the mutant that compares dimensions and forgets density —
    which passes the test above while permitting the dishonest claim."""
    assert _refused(
        implementation=_capture(
            IMPLEMENTATION_ID, width_device_px=1440, height_device_px=900, density=1.0
        )
    )


def test_bounded_regions_is_how_a_differing_scale_is_reported():
    """The narrowed claim AC5 asks for is accepted, so the refusals above are
    not simply "a mismatch is always fatal"."""
    result = VisualQaResult.model_validate(
        _payload(
            implementation=_capture(IMPLEMENTATION_ID, width_device_px=2560, density=1.0),
            fidelity=FidelityClaim.BOUNDED_REGIONS,
            compared_regions=["the permission banner", "the card grid header"],
        )
    )

    assert result.fidelity is FidelityClaim.BOUNDED_REGIONS


def test_bounded_regions_with_no_named_region_is_refused():
    """ "Named bounded regions" — an empty list names none, and an empty list is
    the shape a lane reaches for when it wants the narrower claim for free."""
    assert _refused(
        implementation=_capture(IMPLEMENTATION_ID, width_device_px=2560),
        fidelity=FidelityClaim.BOUNDED_REGIONS,
        compared_regions=[],
    )


def test_full_page_fidelity_with_no_compared_region_is_refused():
    assert _refused(compared_regions=[])


# ---- AC6: an explicit empty at each severity -----------------------------------------


def test_a_severity_with_neither_a_count_nor_an_explicit_none_is_refused():
    """AC6's named refusal, in PilotDeck's "P0/P1/P2 remaining: none." shape."""
    detail = _refused(
        severities=[
            {"severity": VisualQaSeverity.P0, "none_found": True},
            {"severity": VisualQaSeverity.P1},
            {"severity": VisualQaSeverity.P2, "none_found": True},
        ]
    )

    assert "p1" in detail.lower()


def test_a_count_of_zero_is_a_count_and_not_an_absence():
    """Kills the mutant that implements "has a count" as a truthiness test.

    `count=0` and `count=None` are different claims: the first says the lane
    checked and found none, the second says nothing at all.
    """
    result = VisualQaResult.model_validate(
        _payload(
            severities=[
                {"severity": VisualQaSeverity.P0, "count": 0},
                {"severity": VisualQaSeverity.P1, "count": 0},
                {"severity": VisualQaSeverity.P2, "count": 0},
            ]
        )
    )

    assert [report.count for report in result.severities] == [0, 0, 0]


def test_a_severity_claiming_both_a_count_and_none_found_is_refused():
    """ "either a count or an explicit none" — both at once is not a report."""
    assert _refused(
        severities=[
            {"severity": VisualQaSeverity.P0, "count": 3, "none_found": True},
            {"severity": VisualQaSeverity.P1, "none_found": True},
            {"severity": VisualQaSeverity.P2, "none_found": True},
        ]
    )


def test_no_severity_at_all_is_refused():
    assert _refused(severities=[])


def test_an_accepted_difference_with_no_reason_is_refused():
    assert _refused(accepted_differences=[{"region": "card shadow", "reason": ""}])


def test_console_errors_must_be_present_even_when_empty():
    """AC6: absent is refused, empty-and-present is accepted.

    A field with a `[]` default collapses "there were none" into "nobody
    looked", so this is asserted as the ABSENCE of a default rather than as a
    value.
    """
    payload = _payload()
    payload.pop("console_errors")
    with pytest.raises((ValidationError, ValueError)):
        VisualQaResult.model_validate(payload)

    assert VisualQaResult.model_validate(_payload(console_errors=[])).console_errors == []


def test_a_non_empty_console_errors_list_does_not_block_a_pass():
    """AC6 says the field is present "including when it is non-empty for an
    unrelated reason". A validator that refuses a pass with any console error
    would make the honest answer unreportable."""
    noisy = ["GET /favicon.ico 404 (an unrelated pre-existing 404)"]

    result = VisualQaResult.model_validate(
        _payload(outcome=VisualQaOutcome.PASS, console_errors=noisy)
    )

    assert result.console_errors == noisy


def test_the_baseline_is_required_and_separates_pre_existing_from_new():
    assert _refused(baseline=None)
    baseline = VisualQaResult.model_validate(_payload()).baseline
    assert (baseline.pre_existing_test_failures, baseline.new_test_failures) == (3, 0)


def test_the_baseline_cannot_fold_the_two_counts_into_one_number():
    """Kills the mutant that stores a single `test_failures` total. brocrew's
    separation is the point: 3 inherited and 0 new is a pass; 0 and 3 is not."""
    fields = set(Baseline.model_fields)

    assert {
        "pre_existing_test_failures",
        "pre_existing_typecheck_failures",
        "new_test_failures",
        "new_typecheck_failures",
    } <= fields


@pytest.mark.parametrize("count", [-1, -3])
def test_a_negative_baseline_count_is_refused(count: int):
    assert _refused(
        baseline={
            "pre_existing_test_failures": count,
            "pre_existing_typecheck_failures": 0,
            "new_test_failures": 0,
            "new_typecheck_failures": 0,
        }
    )


# ---- AC7: evidence is a capture_id, never a path -------------------------------------


@pytest.mark.parametrize(
    "shaped_like_a_path",
    [
        "/Users/jacobbrandt/captures/before.png",
        "./captures/before.png",
        "captures/before.png",
        "~/before.png",
        "C:\\captures\\before.png",
        "before.png",
        "/tmp/visual-qa/0001.png",
        "../.visual-qa/shot.png",
    ],
)
def test_a_path_shaped_evidence_value_is_refused(shaped_like_a_path: str):
    """AC7. `review_kit.ingest_review_kit` already replaces a path with a
    capture_id, so a path reaching this record means the capture never entered
    the control plane's own store — the bytes live on one machine."""
    assert _refused(evidence_capture_ids=[shaped_like_a_path])


@pytest.mark.parametrize("shaped_like_a_path", ["/tmp/ref.png", "captures/ref.png", "ref.png"])
def test_a_captures_own_id_field_refuses_a_path_too(shaped_like_a_path: str):
    """The same rule on `Capture.capture_id`. Kills the mutant that validates
    only the top-level list, leaving the dimensioned captures pointing at
    somebody's filesystem."""
    assert _refused(implementation=_capture(shaped_like_a_path))


def test_a_result_whose_evidence_is_only_a_path_does_not_satisfy_the_lane():
    """AC7 asks for this assertion in these words."""
    assert _refused(
        evidence_capture_ids=["/Users/someone/Desktop/after.png"],
        reference=None,
        implementation=None,
        fidelity=FidelityClaim.NOT_CLAIMED,
        compared_regions=[],
    )


@pytest.mark.parametrize("extension", ["png", "jpg", "gif", "webp"])
def test_every_capture_extension_the_store_writes_is_accepted(extension: str):
    """Pins the id shape to `review_kit._CAPTURE_ID` rather than to `.png`."""
    capture_id = "c" * 32 + f".{extension}"

    result = VisualQaResult.model_validate(
        _payload(
            implementation=_capture(capture_id),
            evidence_capture_ids=[REFERENCE_ID, capture_id],
        )
    )

    assert capture_id in result.evidence_capture_ids


@pytest.mark.parametrize(
    "not_an_id", ["a" * 31 + ".png", "a" * 33 + ".png", "A" * 32 + ".png", "a" * 32 + ".pdf"]
)
def test_something_that_only_looks_like_a_capture_id_is_refused(not_an_id: str):
    assert _refused(evidence_capture_ids=[not_an_id])


def test_a_fidelity_verdict_with_no_evidence_at_all_is_refused():
    assert _refused(evidence_capture_ids=[])


# ---- AC2(b): the record names the instance it drove ----------------------------------


def test_a_tinkercg_result_naming_a_loregarden_template_is_refused():
    """AC2(b)'s named test. `loregarden/server` is a real template — for the
    wrong workspace, which is the whole failure: a lane that reviews
    loregarden's own UI and reports on tinkercg's ticket."""
    detail = _refused(workspace_slug="tinkercg", instance_template="loregarden/server")

    assert "tinkercg" in detail


def test_an_unqualified_template_name_is_refused():
    """Templates are `<workspace>/<name>` (`workspace_instance_templates`); a
    bare name cannot be attributed to a workspace at all."""
    assert _refused(instance_template="web")


def test_the_result_must_name_a_template_it_drove():
    assert _refused(instance_template="")


# ---- AC12: a non-capture is reported, never passed -----------------------------------


def test_a_not_captured_record_says_which_workspace_and_what_was_missing():
    result = VisualQaResult.model_validate(
        _payload(
            outcome=VisualQaOutcome.NOT_CAPTURED,
            not_captured={
                "workspace_slug": "tinkercg",
                "missing": [".loregarden/review.yaml", ".loregarden/instances.yaml"],
            },
            instance_template="",
            reference=None,
            implementation=None,
            fidelity=FidelityClaim.NOT_CLAIMED,
            compared_regions=[],
            viewports=[],
            evidence_capture_ids=[],
            baseline=None,
            severities=[],
        )
    )

    assert result.not_captured.workspace_slug == "tinkercg"
    assert ".loregarden/review.yaml" in result.not_captured.missing


def test_a_not_captured_record_that_names_nothing_missing_is_refused():
    """AC12 says the record carries "the workspace slug and what was missing".
    An outcome of `not_captured` with an empty reason is the same silent green
    the criterion exists to forbid, one field further in."""
    assert _refused(
        outcome=VisualQaOutcome.NOT_CAPTURED,
        not_captured={"workspace_slug": "tinkercg", "missing": []},
        instance_template="",
        reference=None,
        implementation=None,
        fidelity=FidelityClaim.NOT_CLAIMED,
        compared_regions=[],
        viewports=[],
        evidence_capture_ids=[],
        baseline=None,
        severities=[],
    )


def test_not_captured_with_no_not_captured_block_is_refused():
    assert _refused(
        outcome=VisualQaOutcome.NOT_CAPTURED,
        not_captured=None,
        instance_template="",
        reference=None,
        implementation=None,
        fidelity=FidelityClaim.NOT_CLAIMED,
        compared_regions=[],
        viewports=[],
        evidence_capture_ids=[],
        baseline=None,
        severities=[],
    )


def test_a_pass_carrying_a_not_captured_block_is_refused():
    """The dishonest combination: it says it could not capture and passes anyway."""
    assert _refused(
        outcome=VisualQaOutcome.PASS,
        not_captured={"workspace_slug": "tinkercg", "missing": ["a runner"]},
    )


# ---- AC10/AC11: what the lane cites, and its third outcome ---------------------------


def test_the_report_cites_the_decided_copy_it_compared_against():
    """AC10's last clause. The design stage decides the literal copy; a lane
    that never names it did not check the decision."""
    result = VisualQaResult.model_validate(_payload())

    assert result.decided_copy_compared == ["Waiting for permission…; Cancel remains available"]


def test_a_findings_outcome_with_no_decided_copy_cited_is_refused():
    assert _refused(outcome=VisualQaOutcome.FINDINGS, decided_copy_compared=[])


def test_an_accepted_limit_the_lane_reached_is_reported_accepted_not_as_a_finding():
    result = VisualQaResult.model_validate(
        _payload(
            accepted_limits=[
                {
                    "limit": "no check below 320 CSS px",
                    "outcome": AcceptedLimitOutcome.ACCEPTED,
                }
            ]
        )
    )

    assert result.accepted_limits[0].outcome is AcceptedLimitOutcome.ACCEPTED


def test_an_accepted_limit_the_lane_never_reached_is_reported_not_reached():
    """AC11's settled third outcome: neither a finding nor a pass.

    Reporting it accepted would be a claim about something the lane never
    looked at, which is the whole class AC5 and AC6 exist to prevent.
    """
    result = VisualQaResult.model_validate(
        _payload(
            accepted_limits=[
                {
                    "limit": "the print-preview surface",
                    "outcome": AcceptedLimitOutcome.NOT_REACHED,
                }
            ]
        )
    )

    assert result.accepted_limits[0].outcome is AcceptedLimitOutcome.NOT_REACHED


def test_the_limit_outcome_vocabulary_is_exactly_three_valued_with_no_default():
    """Kills the two mutants that make AC11's third outcome unreachable: a
    boolean `accepted` flag, and a defaulted field that reports every unexamined
    limit as accepted."""
    assert {outcome.value for outcome in AcceptedLimitOutcome} == {
        "accepted",
        "not_reached",
    }
    assert LimitReport.model_fields["outcome"].is_required()


def test_a_hold_is_reported_outstanding_rather_than_as_a_pass():
    result = VisualQaResult.model_validate(
        _payload(
            holds=[
                {
                    "hold": "someone prints a card and looks at the foil",
                    "person": "the product owner",
                    "act": "print one proof at QPMN and inspect the foil accent",
                    "reason": "no automated check can see a physical finish",
                    "status": HoldStatus.OUTSTANDING,
                }
            ]
        )
    )

    assert result.holds[0].status is HoldStatus.OUTSTANDING


def test_a_hold_with_no_person_act_or_reason_is_refused():
    """AC11: a `holds` entry "names the person, the act and the reason"."""
    for blank in ("person", "act", "reason"):
        entry = {
            "hold": "someone looks at the foil",
            "person": "the product owner",
            "act": "print a proof",
            "reason": "no automated check sees a physical finish",
            "status": HoldStatus.OUTSTANDING,
        }
        entry[blank] = ""
        assert _refused(holds=[entry]), blank


def test_a_hold_cannot_be_recorded_as_already_satisfied():
    """The vocabulary has one value on purpose: a lane cannot discharge a hold
    that exists because no automated check can reach the fact."""
    assert {status.value for status in HoldStatus} == {"outstanding"}
