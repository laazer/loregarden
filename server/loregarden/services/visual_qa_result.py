"""What a `visual_qa` lane must have recorded before its claimed pass means anything.

The lane reviews a ticket in a browser, on an instance of the TICKET'S OWN
workspace, and reports. Its report is the whole of its value, and a report is
only worth reading if it cannot lie by omission — so the rules live in a
validated record rather than in the role's prose. A role file can ask for a
dimensions line; only a model can refuse a verdict that has none.

Five honesty rules, each one a field plus a validator, and each one taken from a
report shape that already works elsewhere:

- **What was compared, at what size.** Both captures carry their size in device
  pixels and their `density` (`window.devicePixelRatio` at capture time, not a
  CSS ratio and not an unlabelled scale). A full-page fidelity claim is refused
  when the two sizes or the two densities differ — at different scales the
  honest claim is narrower, and `bounded_regions` with the regions named is how
  it is made.
- **An explicit empty at each severity** (PilotDeck's "P0/P1/P2 remaining:
  none."). A severity with neither a count nor an explicit none is not a report;
  `count=0` and "nobody looked" are different claims and must not collapse.
- **The baseline separated** (brocrew). Three inherited test failures and none
  new is a pass; none inherited and three new is not, and one total cannot say
  which.
- **Evidence by id, never by a path.** `review_kit.ingest_review_kit` already
  copies a screenshot into the control plane's own store and replaces the path
  with a capture_id, so this record references those ids. A path reaching here
  means the bytes live on one machine and nobody else can open them. There is no
  second store.
- **A third outcome.** An accepted limit the lane reached is reported
  `accepted`; one it never reached is `not_reached`, which is neither a finding
  nor a pass, because calling it accepted would be a claim about something the
  lane never looked at. A hold is `outstanding` and has no other value: a lane
  cannot discharge a hold that exists because no automated check can reach the
  fact.

And the non-capture. A workspace that declares neither an instance template nor
a runner cannot be reviewed in a browser at all; the record says so as
`not_captured`, carrying the slug and what was missing, and
`missing_visual_qa_result` holds the lane's pass. That is the difference between
"we looked and it is fine" and "nothing looked", which is the whole reason this
module exists.

And the ticket with nothing to look at. AC10 settles what a UI ticket is — a
design output that does NOT carry `no_change_reason` — so an output that DOES
carry one says nobody can see a change, and the lane is owed no capture. The
hold stands aside there (`_no_user_facing_surface`), whether the lane recorded
nothing or recorded `not_captured`: both say nobody looked, and on that ticket
nothing is there to look at. A captured record is still judged. The alternative is
not a stricter lane but a jammed one: a `not_captured` is false wherever the
workspace declares an instance template, and a captured verdict is refused for
citing copy the design stage never decided, so every backend-only ticket's
review stage came back NEEDS_REWORK on every round with no record it could
honestly write. A hold with no honest way out is not a standard; it is an outage.

And the surface that is not a web page. A sprite batch's change is a set of
images: there is no instance to drive and no viewport to size, so the browser
rules (an instance template that resolves, a desktop and a phone width) have
nothing to apply to, and its lane had no record it could honestly write. Its
stage declares `review_surface: rendered_asset`, and the record says the same in
`surface`; then the instance and viewport rules stand aside and every other one
still applies — what was compared, the captures by id, a line per severity, the
baseline, the decided copy. The STAGE declares it, never the lane, so the hold
refuses a record whose surface differs from its stage's: a web-page ticket's lane
cannot write itself out of the browser. blob-sprite-studio-226 (2026-12-04) was
held three rounds on a sprite review that had already found its one defect,
because the only record that wrote was `not_captured`.

And the surface that is a terminal. A CLI change's surface is a command, its
exit code and the bytes it wrote on stdout and stderr: no instance, no viewport,
and no screenshot either, because the capture store holds images. Its stage
declares `review_surface: terminal` and the record carries a `TerminalRun`
block, which IS its evidence — so the browser rules stand aside, the capture_id
rule stands aside with them, and every other rule still applies. The defect that
added it was not "the terminal surface is missing" but the class above it: an
unenumerated member of a closed vocabulary falling into a default branch that
owed evidence it could not produce. Hence `VisualReviewSurface.drives_an_instance`
— the launch question asked once, on the vocabulary itself, so a fourth member
cannot silently inherit the browser path. lg-carry-product-825 sat at `implement`
for two rounds with its code work complete and measured in detail (exit 2, stdout
0 bytes, stderr one 923-byte line), because the three records its stage admitted
were all false.
"""

from __future__ import annotations

import json
import logging
from enum import StrEnum

from loregarden.agents.registry import VISUAL_QA_AGENT_ID
from loregarden.mcp.tool_ids import McpTool
from loregarden.models.domain import (
    Artifact,
    ArtifactKind,
    Ticket,
    VisualReviewSurface,
    Workspace,
)
from loregarden.services.instance_launch_record import visual_lane_launch_fault
from loregarden.services.local_instances import get_template_source
from loregarden.services.review_config import CONFIG_FILE, readable_config
from loregarden.services.review_kit import capture_exists, is_capture_id
from loregarden.services.studio_routing import ticket_stage_definition
from loregarden.services.tickets.ticket_workspace_binding import workspace_for_ticket
from loregarden.services.ux_answers import latest_ux_answers
from loregarden.services.workspace_capture_runner import capture_declaration
from loregarden.services.workspace_instance_templates import (
    SEPARATOR,
    TEMPLATE_FILE,
)
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    ValidatorFunctionWrapHandler,
    model_validator,
)
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

RECORD_TOOL = "loregarden_record_visual_qa_result"

#: AC5's two widths, in CSS pixels: a desktop and a phone, as numbers rather
#: than as a judgement. 1280 is the narrowest desktop the product targets and
#: 430 the widest phone; both bounds are inclusive.
DESKTOP_MIN_CSS_PX = 1280
PHONE_MAX_CSS_PX = 430


class VisualQaOutcome(StrEnum):
    PASS = "pass"
    FINDINGS = "findings"
    #: Nothing was looked at. Never a pass; see `missing_visual_qa_result`.
    NOT_CAPTURED = "not_captured"


class FidelityClaim(StrEnum):
    FULL_PAGE = "full_page"
    BOUNDED_REGIONS = "bounded_regions"
    #: No fidelity claim at all, which a non-capture makes.
    NOT_CLAIMED = "not_claimed"


class VisualQaSeverity(StrEnum):
    P0 = "p0"
    P1 = "p1"
    P2 = "p2"


class AcceptedLimitOutcome(StrEnum):
    #: The lane reached this boundary and reports it as the design's accepted one.
    ACCEPTED = "accepted"
    #: The lane never reached it. Neither a finding nor a pass.
    NOT_REACHED = "not_reached"


class HoldStatus(StrEnum):
    #: The only value. A hold exists because no automated check can establish
    #: the fact, so the lane that cannot establish it cannot discharge it.
    OUTSTANDING = "outstanding"


class _Record(BaseModel):
    #: `use_attribute_docstrings`: the field prose below is what the recording
    #: tool's generated schema advertises to the lane, so a field's existence
    #: and its meaning are written in one place. It goes HERE, on the model that
    #: declares the fields, because the config on a subclass (the tool's `Call`,
    #: `services/operations/visual_qa_operations.py`) does not reach a parent's
    #: fields. A `#:` comment is invisible to pydantic; a docstring is not.
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, use_attribute_docstrings=True
    )


class Viewport(_Record):
    label: str
    width_css_px: int
    height_css_px: int


class Capture(_Record):
    """One side of the comparison, with the size it was actually taken at."""

    capture_id: str
    width_device_px: int
    height_device_px: int
    #: `window.devicePixelRatio` at capture time.
    density: float

    @model_validator(mode="after")
    def _measured_and_stored(self) -> Capture:
        if not is_capture_id(self.capture_id):
            raise ValueError(
                f"capture_id {self.capture_id!r} is not an id this control plane stored: "
                "attach the screenshot through a review kit, which replaces the path with a "
                "capture_id, and reference that id here"
            )
        if self.width_device_px <= 0 or self.height_device_px <= 0:
            raise ValueError("a capture's dimensions in device pixels must both be positive")
        if self.density <= 0:
            raise ValueError(
                f"density {self.density!r} is not a devicePixelRatio: record "
                "`window.devicePixelRatio` at capture time, not a scale factor"
            )
        return self

    @property
    def size(self) -> tuple[int, int]:
        return (self.width_device_px, self.height_device_px)


class SeverityReport(_Record):
    """One severity's line. Either a count, or an explicit none — never neither."""

    severity: VisualQaSeverity
    count: int | None = None
    none_found: bool = False

    @model_validator(mode="after")
    def _one_claim_only(self) -> SeverityReport:
        if self.count is None and not self.none_found:
            raise ValueError(
                f"severity {self.severity.value} carries neither a count nor an explicit none: "
                "say how many were found, or say none_found"
            )
        if self.count is not None and self.none_found:
            raise ValueError(
                f"severity {self.severity.value} claims both a count and none_found; "
                "one or the other is a report"
            )
        if self.count is not None and self.count < 0:
            raise ValueError(f"severity {self.severity.value} cannot have a negative count")
        return self


class AcceptedDifference(_Record):
    region: str
    reason: str

    @model_validator(mode="after")
    def _named_and_reasoned(self) -> AcceptedDifference:
        if not self.region or not self.reason:
            raise ValueError(
                "an accepted difference names its region and the reason it is accepted"
            )
        return self


class Baseline(_Record):
    """Pre-existing failures kept apart from new ones, as brocrew separates them."""

    pre_existing_test_failures: int
    pre_existing_typecheck_failures: int
    new_test_failures: int
    new_typecheck_failures: int

    @model_validator(mode="after")
    def _counts_are_counts(self) -> Baseline:
        counts = (
            self.pre_existing_test_failures,
            self.pre_existing_typecheck_failures,
            self.new_test_failures,
            self.new_typecheck_failures,
        )
        if any(count < 0 for count in counts):
            raise ValueError("a baseline failure count cannot be negative")
        return self


class LimitReport(_Record):
    """An accepted limit of the design, and what the lane did about it."""

    limit: str
    #: Required, and three-valued by design: a defaulted field would report
    #: every unexamined boundary as accepted.
    outcome: AcceptedLimitOutcome

    @model_validator(mode="after")
    def _named(self) -> LimitReport:
        if not self.limit:
            raise ValueError("an accepted limit names the boundary it is about")
        return self


class Hold(_Record):
    """A release hold the automated check cannot reach: who, what act, and why."""

    hold: str
    person: str
    act: str
    reason: str
    status: HoldStatus = HoldStatus.OUTSTANDING

    @model_validator(mode="after")
    def _owned(self) -> Hold:
        named = (
            ("hold", self.hold),
            ("person", self.person),
            ("act", self.act),
            ("reason", self.reason),
        )
        for name, value in named:
            if not value:
                raise ValueError(
                    f"a hold names the person, the act and the reason; {name} is empty"
                )
        return self


class NotCaptured(_Record):
    """Why nothing was looked at, in the workspace's own terms."""

    workspace_slug: str
    missing: list[str]

    @model_validator(mode="after")
    def _says_what_was_missing(self) -> NotCaptured:
        if not self.workspace_slug:
            raise ValueError("a non-capture names the workspace it could not capture")
        if not [item for item in self.missing if item]:
            raise ValueError(
                "a non-capture names what the workspace is missing (an instance template, a "
                "runner); an empty reason is the silent green this outcome exists to prevent"
            )
        return self


class TerminalRun(_Record):
    """The evidence a terminal has: the command, its exit code, and each stream's bytes.

    Every field REQUIRED with no default, so pydantic's own "Field required"
    fires before any after-validator could speak — and that generic error names
    the field while saying nothing about zero, which is the one thing a lane
    whose stdout really was empty needs to be told (0 bytes on stdout is
    lg-carry-product-825's honest answer, and a lane handed "Field required" may
    "fix" its record by inventing a count). So the decided sentences are carried
    by a `mode="wrap"` validator that reads pydantic's OWN missing-field errors
    and restates them: the fields stay required, and the refusal says a zero is
    an answer.
    """

    command: str
    """The command run, verbatim, so the verdict can be re-run."""
    exit_code: int
    """The exit code it returned. Required and undefaulted: a defaulted exit
    code reports an exit nobody examined as a success."""
    stdout_bytes: int
    """Bytes written on stdout. Zero is an answer, not an absence."""
    stderr_bytes: int
    """Bytes written on stderr. Zero is an answer, not an absence."""

    @model_validator(mode="wrap")
    @classmethod
    def _every_field_is_answered(
        cls, data: object, handler: ValidatorFunctionWrapHandler
    ) -> TerminalRun:
        """Restate pydantic's missing-field errors in the sentences the lane needs.

        Asked of pydantic's own report rather than of the raw payload, so there
        is no second reading of the input shape to drift from the model's. Any
        error that is not a missing field is re-raised untouched.
        """
        try:
            return handler(data)
        except ValidationError as exc:
            absent = {
                str(error["loc"][0])
                for error in exc.errors()
                if error["type"] == "missing" and error["loc"]
            }
            if absent & {"stdout_bytes", "stderr_bytes"}:
                raise ValueError(
                    "a terminal record states the byte count on stdout and on stderr, zero "
                    "included: absent and zero are different claims, and zero bytes on a "
                    "stream is a finding about the stream rather than a missing field"
                ) from exc
            if "command" in absent:
                raise ValueError(
                    "a terminal record must name the command it ran: a verdict on a terminal "
                    "nobody can re-run is unreviewable"
                ) from exc
            if "exit_code" in absent:
                raise ValueError(
                    "a terminal record states the exit_code the command returned, zero "
                    "included: absent and zero are different claims, and an exit nobody "
                    "examined must not read as a success"
                ) from exc
            raise

    @model_validator(mode="after")
    def _re_runnable_and_counted(self) -> TerminalRun:
        if not self.command:
            raise ValueError(
                "a terminal record must name the command it ran: a verdict on a terminal "
                "nobody can re-run is unreviewable"
            )
        for name, count in (("stdout", self.stdout_bytes), ("stderr", self.stderr_bytes)):
            if count < 0:
                raise ValueError(
                    f"a terminal record reports {count} bytes on {name}: no stream wrote a "
                    "negative number of bytes, so that count was invented rather than measured"
                )
        return self


class VisualQaResult(_Record):
    """One `visual_qa` lane's verdict, in the shape its pass is judged against."""

    workspace_slug: str
    """The TICKET'S workspace slug. `instance_template` must be qualified with it."""
    surface: VisualReviewSurface = VisualReviewSurface.WEB_PAGE
    """web_page, rendered_asset or terminal: the surface this stage declares,
    which the stage brief names. rendered_asset reviews images the change
    produces (sprite sheets, contact sheets, loops, in-scene previews): send no
    instance_template and no viewports, and name each compared image and the
    scale it was viewed at in compared_regions. terminal reviews a command's own
    output (a refusal message, an exit code, the bytes on each stream): send no
    instance_template and no viewports, and state the command, its exit code and
    each stream's byte count in the terminal block. A record whose surface
    differs from the stage's is held."""
    instance_template: str = ""
    """The instance template driven, as <workspace>/<name>, as
    `workspace_instance_templates` names them. Required for a captured web_page
    record; empty for a non-capture and for a rendered_asset record, where there
    was no instance to drive."""
    outcome: VisualQaOutcome
    """pass, findings or not_captured."""
    # Empty defaults everywhere below, and they are not a way out: the
    # validators refuse an empty one wherever the verdict needs it — two
    # viewports in the two width bands, a severity line, a baseline, both
    # captures measured, a compared region, a capture_id. Absent and empty mean
    # the same thing for these, and the honesty is in the refusal rather than
    # in forcing the lane to spell out a null.
    viewports: list[Viewport] = Field(default_factory=list)
    """The viewports compared, one >= 1280 CSS px and one <= 430."""
    reference: Capture | None = None
    """The reference side of the comparison, measured in DEVICE pixels."""
    implementation: Capture | None = None
    """The implementation side of the comparison, measured in DEVICE pixels."""
    fidelity: FidelityClaim = FidelityClaim.NOT_CLAIMED
    """full_page, bounded_regions or not_claimed."""
    compared_regions: list[str] = Field(default_factory=list)
    """What was compared, named."""
    severities: list[SeverityReport] = Field(default_factory=list)
    """A count or an explicit none at each severity."""
    accepted_differences: list[AcceptedDifference] = Field(default_factory=list)
    """The differences this lane accepts, each with the reason it is accepted."""
    # The one field with NO default, and the exception proves the rule above: no
    # validator can tell "the console was clean" from "nobody read the console",
    # so a `[]` default would collapse the two. Absent is refused;
    # empty-and-present is the clean answer.
    console_errors: list[str]
    """Browser console errors seen. Send [] when there were none; omitting the
    field is refused, because absent and empty are different claims."""
    baseline: Baseline | None = None
    """Pre-existing failures kept apart from the ones this change introduced."""
    decided_copy_compared: list[str] = Field(default_factory=list)
    """The literal copy the design stage decided, which this lane compared against."""
    accepted_limits: list[LimitReport] = Field(default_factory=list)
    """Each boundary the design accepted, and whether the lane reached it."""
    holds: list[Hold] = Field(default_factory=list)
    """What is held for a person to establish, with who, what act and why."""
    evidence_capture_ids: list[str] = Field(default_factory=list)
    """capture_ids a review kit stored for this ticket. Never a path."""
    not_captured: NotCaptured | None = None
    """Instead of a verdict: the workspace that could not be captured and what
    it is missing."""
    terminal: TerminalRun | None = None
    """On a terminal surface, the evidence a terminal has: the command run, its
    exit code, and the byte count on stdout and on stderr. Required there, where
    no capture_id is owed because this block is the evidence; refused on every
    other surface, where no command was run."""
    capture_declared_when_recorded: bool | None = None
    """Server-written: whether this ticket's tree declared a capture runner when
    the result was recorded. The lane omits it; a later repair reads it so a
    package.json mtime change is not mistaken for the runner appearing."""

    @property
    def captured(self) -> bool:
        return self.outcome is not VisualQaOutcome.NOT_CAPTURED

    @model_validator(mode="after")
    def _as_the_lane_is_judged(self) -> VisualQaResult:
        self._check_non_capture()
        self._check_stray_terminal()
        self._check_evidence()
        if not self.captured:
            return self
        # An explicit branch per surface, and deliberately not a lookup keyed on
        # `drives_an_instance`: WHAT a surface must carry is not derivable from
        # whether it launches anything, and a member reaching another member's
        # branch would either refuse its own conforming record or accept a
        # foreign one. A new member with no branch here falls to the browser
        # rules and fails AC7's enumeration test rather than shipping quietly.
        if self.surface is VisualReviewSurface.TERMINAL:
            self._check_terminal()
        elif self.surface is VisualReviewSurface.RENDERED_ASSET:
            self._check_rendered_asset()
        else:
            self._check_instance()
            self._check_viewports()
        self._check_fidelity()
        self._check_findings()
        return self

    def _check_stray_terminal(self) -> None:
        """A terminal block on a record of any other surface, refused not ignored.

        The same rule `_check_non_capture` keeps for a stray `not_captured`
        block: a block belonging to another surface is a claim about a command
        this lane did not run, and ignoring it would let one record carry two
        stories.
        """
        if self.surface is not VisualReviewSurface.TERMINAL and self.terminal is not None:
            raise ValueError(
                f"a {self.surface.value} record carries a terminal block: no command is run to "
                "review this surface, so send the block only on a terminal record"
            )

    def _check_non_capture(self) -> None:
        if self.captured and self.not_captured is not None:
            raise ValueError(
                f"outcome {self.outcome.value} carries a not_captured block: a lane that could "
                "not capture cannot also report a verdict on what it saw"
            )
        if not self.captured and self.not_captured is None:
            raise ValueError(
                "an outcome of not_captured needs a not_captured block naming the workspace "
                "and what it is missing"
            )

    def _check_evidence(self) -> None:
        for capture_id in self.evidence_capture_ids:
            if not is_capture_id(capture_id):
                raise ValueError(
                    f"evidence {capture_id!r} is a filesystem path, not a capture_id: the bytes "
                    "must reach the control plane's own store (a review kit replaces the path "
                    "with an id) and be referenced by that id"
                )
        # The path refusal above applies to every surface; this one does not.
        # The capture store holds images (`review_kit`: PNG/JPEG/GIF/WebP under
        # MAX_CAPTURE_BYTES), so a terminal lane has no id it could honestly
        # cite, and demanding one would refuse the conforming record for a
        # screenshot nobody can take — this ticket's own trap, rebuilt one layer
        # down. Its TerminalRun block is its evidence, which is why
        # `_check_terminal` refuses that block when it is absent.
        #
        # Asked as `is TERMINAL` and NOT as `drives_an_instance`: a rendered
        # asset launches nothing either, and its evidence is still pixels
        # somebody else must be able to open.
        if (
            self.captured
            and self.surface is not VisualReviewSurface.TERMINAL
            and not self.evidence_capture_ids
        ):
            raise ValueError(
                "a visual verdict with no evidence at all is unreviewable: reference the "
                "capture_ids the review kit stored"
            )

    def _check_instance(self) -> None:
        if not self.instance_template:
            raise ValueError(
                "the record must name the instance template it drove, qualified as "
                f"<workspace>{SEPARATOR}<name>"
            )
        workspace, separator, _name = self.instance_template.partition(SEPARATOR)
        if not separator:
            raise ValueError(
                f"instance template {self.instance_template!r} is unqualified: templates are "
                f"named <workspace>{SEPARATOR}<name>, and a bare name belongs to no workspace"
            )
        if workspace != self.workspace_slug:
            raise ValueError(
                f"instance template {self.instance_template!r} belongs to {workspace!r}, and "
                f"this ticket is {self.workspace_slug!r}: a lane that drove {workspace!r}'s own "
                f"instance reviewed the wrong product. Name a {self.workspace_slug!r} template."
            )

    def _check_rendered_asset(self) -> None:
        """No instance and no viewport, and saying what was compared instead.

        An instance or viewport on a rendered-asset record is a claim about a
        browser nobody drove, so it is refused rather than ignored.
        """
        if self.instance_template:
            raise ValueError(
                f"a rendered_asset record names instance template {self.instance_template!r}: "
                "no instance runs for a rendered asset, so send instance_template empty"
            )
        if self.viewports:
            raise ValueError(
                "a rendered_asset record carries viewports: an image has no viewport, so send "
                "none and name the scale each image was viewed at in compared_regions"
            )
        if not [region for region in self.compared_regions if region]:
            raise ValueError(
                "a rendered_asset record must name what it compared (each sheet, loop and "
                "in-scene preview, and the scale it was viewed at) in compared_regions"
            )

    def _check_terminal(self) -> None:
        """No instance, no viewport, no device pixels — and the terminal block instead.

        `_check_rendered_asset`'s voice, and its principle: a browser field on a
        terminal record is a claim about something nobody drove, so it is
        refused rather than ignored. Each refusal names the field AND why the
        field cannot exist here, because a lane told only "invalid" fills it in
        again.
        """
        if self.instance_template:
            raise ValueError(
                f"a terminal record names instance template {self.instance_template!r}: no "
                "instance runs for a terminal, so send instance_template empty"
            )
        if self.viewports:
            raise ValueError(
                "a terminal record carries viewports: a stream of bytes has no viewport, so "
                "send none and state the command, its exit code and the byte count on each "
                "stream in the terminal block"
            )
        for name, capture in (
            ("reference", self.reference),
            ("implementation", self.implementation),
        ):
            if capture is not None:
                raise ValueError(
                    f"a terminal record carries a measured capture in {name}: no device pixels "
                    "exist for a stream of bytes, so send neither side and state the byte count "
                    "on each stream in the terminal block"
                )
        if self.fidelity is not FidelityClaim.NOT_CLAIMED:
            raise ValueError(
                f"a terminal record claims fidelity {self.fidelity.value}: there is no image to "
                f"compare at a scale, so send fidelity {FidelityClaim.NOT_CLAIMED.value}"
            )
        if self.terminal is None:
            raise ValueError(
                "a terminal record must carry a terminal block: the command run, its exit code, "
                "and the byte count on stdout and on stderr are the evidence a terminal has, "
                "and a verdict without them is a claim about bytes nobody counted"
            )
        if not [copy for copy in self.decided_copy_compared if copy]:
            raise ValueError(
                "a terminal record must name the literal copy it compared against the design "
                "output's decided text in decided_copy_compared: a refusal message is copy, and "
                "on this surface the copy is the only thing there is to look at"
            )

    def _check_viewports(self) -> None:
        widths = [viewport.width_css_px for viewport in self.viewports]
        if len(self.viewports) < 2:
            raise ValueError(
                "record at least two viewports: one desktop width "
                f"(>= {DESKTOP_MIN_CSS_PX} CSS px) and one phone width (<= {PHONE_MAX_CSS_PX})"
            )
        if not any(width >= DESKTOP_MIN_CSS_PX for width in widths):
            raise ValueError(
                f"no viewport is a desktop width (>= {DESKTOP_MIN_CSS_PX} CSS px): {widths}"
            )
        if not any(width <= PHONE_MAX_CSS_PX for width in widths):
            raise ValueError(
                f"no viewport is a phone width (<= {PHONE_MAX_CSS_PX} CSS px): {widths}"
            )

    def _check_fidelity(self) -> None:
        if self.fidelity is FidelityClaim.NOT_CLAIMED:
            return
        if self.reference is None or self.implementation is None:
            raise ValueError(
                f"a fidelity verdict of {self.fidelity.value} needs both captures measured: "
                "record each side's dimensions in device pixels and its density"
            )
        if not self.compared_regions:
            raise ValueError(
                f"a fidelity verdict of {self.fidelity.value} must name what it compared"
            )
        same_scale = (
            self.reference.size == self.implementation.size
            and self.reference.density == self.implementation.density
        )
        if self.fidelity is FidelityClaim.FULL_PAGE and not same_scale:
            raise ValueError(
                "full-page fidelity cannot be claimed when the two captures are at different "
                f"scales (reference {self.reference.size} at {self.reference.density}x, "
                f"implementation {self.implementation.size} at {self.implementation.density}x): "
                "claim bounded_regions and name the bounded regions compared"
            )

    def _check_findings(self) -> None:
        if not self.severities:
            raise ValueError("report every severity checked, each with a count or an explicit none")
        if self.baseline is None:
            raise ValueError(
                "record the baseline: pre-existing test and typecheck failures kept apart from "
                "new ones, because one total cannot say which"
            )
        if not [copy for copy in self.decided_copy_compared if copy]:
            raise ValueError(
                "cite the decided copy this lane compared against: the design stage settled each "
                "state's literal copy, and a lane that names none did not check the decision"
            )


def latest_visual_qa_result(session: Session, ticket: Ticket) -> VisualQaResult | None:
    """The result last recorded for ``ticket``, or None when it has none.

    A recorded artifact that no longer validates raises ``ValueError`` naming
    it, as `latest_ux_answers` does: this module wrote it, so a row that fails
    is a dishonest report rather than an absent one, and those two must not
    collapse into one answer.
    """
    artifact = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.VISUAL_QA_RESULT)
        .order_by(col(Artifact.created_at).desc())
    ).first()
    if artifact is None:
        return None
    try:
        return VisualQaResult.model_validate(json.loads(artifact.content_json or "{}"))
    except (ValidationError, ValueError) as exc:
        raise ValueError(
            f"{ticket.external_id}'s recorded visual QA result ({artifact.id}) no longer "
            f"validates: {exc}"
        ) from exc


def workspace_declarations(
    session: Session, workspace: Workspace, ticket: Ticket | None
) -> tuple[list[str], list[str]]:
    """What ``workspace`` declares for a visual review of ``ticket``, and what it is missing.

    The lane drives an instance and photographs it, so it can be missing a
    launchable instance template (`.loregarden/instances.yaml`, a stored
    template, or code for loregarden's own) or the capture runner
    (`client/package.json` or root `package.json` `scripts.visual-qa` plus the
    entry file that script names), read from the ticket's own tree first. With
    no ticket it is read from the primary checkout only, which is what the
    doctor asks about a workspace. Returned as (declared, missing) so the
    lane's hold can say what to commit rather than "no record".

    `.loregarden/review.yaml` is listed when declared and never owed. It is the
    runner behind the Review page's launch button (`review_launcher`), started
    for a person; no agent tool launches it, so a workspace without one is not
    missing anything the lane uses. Owing it held loregarden's own UI tickets
    (lg-work-model-2925 and two others, 2026-12-06) although its lane had
    captured eleven times through its built-in templates with no review.yaml.
    """
    declared: list[str] = []
    missing: list[str] = []
    templates = get_template_source().for_workspace(session, workspace, ticket)
    names = [entry.qualified_name for entry in templates.launchable()]
    if names:
        declared.append(f"{TEMPLATE_FILE} ({', '.join(sorted(names))})")
    else:
        missing.append(str(TEMPLATE_FILE))
    capture = capture_declaration(session, workspace, ticket)
    if capture.is_declared:
        declared.append(capture.declared)
    else:
        missing.append(capture.missing)
    if readable_config(workspace) is not None:
        declared.append(str(CONFIG_FILE))
    return declared, missing


def stamp_capture_declaration(
    session: Session, ticket: Ticket, result: VisualQaResult
) -> VisualQaResult:
    """Write whether capture was declared on ``ticket``'s tree at record time.

    Repair of a spent review budget reads this stamp. A later package.json
    mtime change is not the runner appearing, and an unstamped historical row
    still falls back to dating the declaration.
    """
    workspace = workspace_for_ticket(session, ticket)
    declared = workspace is not None and capture_declaration(session, workspace, ticket).is_declared
    return result.model_copy(update={"capture_declared_when_recorded": declared})


def resolves_for_workspace(
    session: Session, workspace: Workspace, template: str, ticket: Ticket
) -> bool:
    """Whether ``template`` is a launchable instance template of ``workspace`` for ``ticket``.

    Read from the ticket's own tree first: the lane launched the instance from
    that tree's file, so judging it against the primary checkout's would refuse
    a template the launch itself resolved.
    """
    found = get_template_source().for_workspace(session, workspace, ticket)
    return any(entry.qualified_name == template for entry in found.launchable())


def missing_visual_qa_result(session: Session, ticket: Ticket, *, agent_id: str) -> str:
    """Why a passing run of ``agent_id`` cannot pass ``ticket`` yet, or "".

    Agent-scoped, and that is load-bearing: `parallel_stage.member_result` calls
    `collect_signals` with the LANE's agent id, so this fires for `visual_qa`
    alone. The other three review lanes start no browser, and charging them with
    owing a capture would turn three honest passes into three rework rounds on
    every review stage in every product workspace.
    """
    if agent_id != VISUAL_QA_AGENT_ID:
        return ""
    workspace = workspace_for_ticket(session, ticket)
    try:
        result = latest_visual_qa_result(session, ticket)
    except ValueError as exc:
        return _hold(str(exc), session, workspace, ticket)
    if result is None or not result.captured:
        try:
            no_surface = _no_user_facing_surface(session, ticket)
        except ValueError as exc:
            # The design output exists and no longer validates, so whether this
            # ticket has a surface at all is UNKNOWN rather than False. The lane
            # keeps owing its capture — an unreadable record is not a claim that
            # nothing is visible — and says which record it could not read, so
            # the held agent is told the real cause instead of being asked for a
            # capture nobody could have known was owed.
            return (
                f"{exc}, so whether {ticket.external_id} has a user-facing surface cannot be "
                "read, and this lane does not pass on an unreadable design output: re-record "
                "the design answers, then report pass again."
            )
        if no_surface:
            return ""
    if result is None:
        return _hold(
            f"No visual QA result is recorded for {ticket.external_id}", session, workspace, ticket
        )
    if not result.captured:
        return _hold(
            f"{ticket.external_id}'s visual QA result reports not_captured for "
            f"{result.not_captured.workspace_slug}, which is missing "
            f"{', '.join(result.not_captured.missing)}",
            session,
            workspace,
            ticket,
        )
    surface_fault = _surface_fault(session, ticket, workspace, result)
    if surface_fault:
        return surface_fault
    unopenable = _missing_evidence(ticket, result)
    if unopenable:
        return unopenable
    return _amendment_owed(session, ticket)


def _surface_fault(
    session: Session, ticket: Ticket, workspace: Workspace | None, result: VisualQaResult
) -> str:
    """Why a captured record does not match what its stage reviews, or "".

    The surface first: a record whose surface the stage did not declare is held
    whichever way round, because the template decides what the lane looks at.
    Then, on a surface that drives an instance, the instance it names must
    resolve. The surface itself answers whether it does
    (`VisualReviewSurface.drives_an_instance`) rather than this line comparing
    against one named member: a surface that launches nothing has no instance to
    resolve, and a member left out of a comparison here is held for an empty
    template it is forbidden to carry.
    """
    declared = stage_review_surface(session, ticket)
    if result.surface is not declared:
        return _hold(
            f"{ticket.external_id}'s visual QA result reviews a {result.surface.value} surface, "
            f"and its stage {ticket.workflow_stage_key!r} declares {declared.value}: the "
            "workflow template decides what this lane looks at, not the lane",
            session,
            workspace,
            ticket,
        )
    if not declared.drives_an_instance or workspace is None:
        return ""
    if resolves_for_workspace(session, workspace, result.instance_template, ticket):
        return ""
    return _hold(
        f"{ticket.external_id}'s visual QA result names instance template "
        f"{result.instance_template!r}, which does not resolve for {workspace.slug}",
        session,
        workspace,
        ticket,
    )


def _missing_evidence(ticket: Ticket, result: VisualQaResult) -> str:
    """Why the record's captures cannot be opened, or "".

    The record's own validators check that every capture id is SHAPED like an
    id this store wrote; nothing checked that it ever wrote one, so the single
    rule that ties this lane's verdict to pixels somebody else can open was
    discharged by a well-formed invented string.

    Read-time, and not a validator: `latest_visual_qa_result` raises on a record
    that no longer validates, so an existence check there would turn an honest
    past record into an unreadable verdict the day its captures were pruned. A
    hold is where "nobody can open this evidence" belongs, and it names every
    id it could not open — the measured ceiling is 15 on one live record, about
    540 characters, so hiding any of them would only cost a rework round each.

    Ordered before `_amendment_owed` for the reason that function's own
    docstring gives: do not send the lane to amend a record whose more basic
    fault went unsaid for a round.
    """
    cited = list(result.evidence_capture_ids)
    for side in (result.reference, result.implementation):
        # Both sides are optional — absent on a `not_claimed` record — so an
        # absent one is skipped rather than dereferenced inside a verdict.
        if side is not None:
            cited.append(side.capture_id)
    missing = [
        capture_id
        for capture_id in dict.fromkeys(cited)
        if not capture_exists(ticket.id, capture_id)
    ]
    if not missing:
        return ""
    return (
        f"{ticket.external_id}'s visual QA result names capture ids no file answers under the "
        f"review capture store ({', '.join(missing)}), so its evidence is a well-formed string "
        "rather than pixels anybody else can open. Store each screenshot with "
        f"`{McpTool.ATTACH_EVIDENCE.value}`, in a review-kit `screenshots` block, which copies "
        f"the bytes in and hands back the capture_id it stored; call `{RECORD_TOOL}` again with "
        "those ids, then report pass again."
    )


def _amendment_owed(session: Session, ticket: Ticket) -> str:
    """Why the surface record still owes its as-built block, or "".

    Last of the holds, deliberately: a record that breaks an older rule must be
    told about THAT, or the lane is sent to amend a record whose template does
    not even resolve and the real fault goes unsaid for a round.

    Owed only where there is a design output that names a surface. A ticket with
    none owes nothing: `amend_with_built_surface` raises when there is no record
    to amend and the `ui-design` stage can be skipped, so firing here would ask
    the lane for something no tool could give it — the shape of the outage this
    check already carries one correction for. A ticket whose output carries
    `no_change_reason` owes nothing either, which is the same agreement
    `_no_user_facing_surface` already keeps with `missing_ux_answers`.
    """
    try:
        answers = latest_ux_answers(session, ticket)
    except ValueError as exc:
        # Not a pass, and not this hold either: the record cannot be read, so
        # whether an amendment is owed is unknown. Named, so the lane is told
        # the real cause rather than asked to amend an unreadable row.
        return (
            f"{exc}, and this lane amends that record with what it measured: re-record the "
            "design answers, then report pass again."
        )
    if answers is None or answers.no_change_reason or answers.built_surface is not None:
        return ""
    return (
        f"{ticket.external_id}'s surface record carries no `built_surface`, so the design "
        "output says what would be built and nothing says what was. This lane cannot pass "
        f"without it: call `{RECORD_TOOL}` again with a `built_surface` block — the file you "
        "rendered from, the values you measured (name and value, the unit in the value), your "
        "one-word disposition (ship, ship_with_fixes or do_not_ship) with requested_fixes "
        "whenever it is not `ship`, and on an operate surface whether it is built from the "
        "platform's standard components. It is amended onto the design record, at one address "
        "with the promise it reports on."
    )


def visual_qa_environment_fault(session: Session, ticket: Ticket, *, agent_id: str) -> str:
    """Why the visual lane had nothing to look with for ``ticket``, or "".

    A recorded `not_captured` is the lane's claim about its workspace. This is
    the server checking that claim: only when the workspace, read for this
    ticket, really is missing a declaration is the non-capture a fault of the
    environment. No agent turn on this ticket can commit a file to the
    workspace's repository, so sending the ticket back for rework spends a
    round of the loop cap on a re-run that has to come back the same. Any other
    non-capture (the workspace declares a launchable instance, so the lane could
    have captured) stays the lane's hold in `missing_visual_qa_result`.
    """
    if agent_id != VISUAL_QA_AGENT_ID:
        return ""
    workspace = workspace_for_ticket(session, ticket)
    if workspace is None:
        return ""
    try:
        result = latest_visual_qa_result(session, ticket)
    # silent-ok: missing_visual_qa_result holds the lane on this same error and names the record
    except ValueError:
        return ""
    if result is None or result.captured or _owes_no_capture(session, ticket):
        return ""
    if not stage_review_surface(session, ticket).drives_an_instance:
        # Nothing is launched to review this surface, so no missing declaration
        # can be why nothing was looked at: the non-capture stays the lane's own
        # hold in `missing_visual_qa_result`. Asked on the surface itself, so a
        # member added later cannot inherit the browser's fall-through — which
        # is the fall-through lg-carry-product-3292 was filed for.
        return ""
    _declared, missing = workspace_declarations(session, workspace, ticket)
    if not missing:
        return _launch_refused(session, ticket)
    files = ", ".join(missing)
    return (
        f"{ticket.external_id}'s visual QA lane recorded not_captured: {workspace.slug} is "
        f"missing {files}, so there is {_nothing_to(missing)} for a visual review. "
        f"Commit {files} to {workspace.slug}'s repository, then resume the review stage. "
        "Re-running the lane cannot add them, so this is not sent back for rework."
    )


def _nothing_to(missing: list[str]) -> str:
    """Launch, photograph, or both, from which declaration half is absent."""
    template_missing = str(TEMPLATE_FILE) in missing
    runner_missing = any(item != str(TEMPLATE_FILE) for item in missing)
    if template_missing and runner_missing:
        return "nothing to launch or photograph"
    if runner_missing:
        return "nothing to photograph"
    return "nothing to launch"


def _launch_refused(session: Session, ticket: Ticket) -> str:
    """The fault when the workspace declares an instance and the machine refused the launch.

    Only a refusal the server itself recorded for this round's visual-lane
    launch counts (`instance_launch_record.visual_lane_launch_fault`). Without
    one, the non-capture is the lane's word alone, and it stays the lane's hold.
    """
    try:
        refused = visual_lane_launch_fault(session, ticket)
    except ValueError:
        # Not a pass: the lane's own hold in `missing_visual_qa_result` still
        # applies, so an unreadable record costs a rework round, never a green.
        logger.warning("unreadable instance launch record on %s", ticket.external_id, exc_info=True)
        return ""
    if refused is None:
        return ""
    return (
        f"{ticket.external_id}'s visual QA lane recorded not_captured, and the server saw "
        f"{refused.template} {refused.describe()}: {refused.error}. "
        "Nothing of the ticket's change ran, so a rework round cannot fix it. Clear the "
        "machine (free a port, restore the launcher), then resume the review stage."
    )


def _no_user_facing_surface(session: Session, ticket: Ticket) -> bool:
    """Whether the design stage said nobody can see a change in this ticket.

    AC10 settles what a UI ticket is, and settles it as the design output's own
    claim about itself rather than as a guess from changed paths: an output
    carrying `no_change_reason` names no surface, so there is nothing for the
    lane to drive and no capture it is owed.

    `missing_ux_answers._undecided` already returns [] on exactly this record,
    and the lane must give the same answer or the two disagree about the same
    ticket. Without it every backend-only ticket's review stage was held on
    every round with no record it could honestly write — a `not_captured` is
    false wherever the workspace DOES declare an instance template, and a
    captured verdict is refused by `_check_findings` for citing no
    `decided_copy_compared`, copy a `no_change_reason` output never decided. The
    blast radius was not only the product workspaces: loregarden's own v3 review
    stage has carried this lane since migration 0123.

    Checked where no result is recorded, and where the recorded one is a
    `not_captured`: a non-capture claims nothing about the surface, so on a
    ticket with none it says only what the design stage already said. A
    CAPTURED record is still judged on it, so a dishonest verdict on a
    no-surface ticket is caught rather than excused. lg-nightly-canary-3001
    (2026-12-06) was a backend-only ticket whose lane recorded `not_captured`
    with "no user-facing surface" as its reason, and was blocked for a
    review.yaml it never needed.

    Raises ``ValueError`` from `latest_ux_answers` when the recorded output no
    longer validates, and does NOT turn that into False: "nobody can see a
    change" and "nobody can read the record" are different claims, and
    collapsing them would let a corrupt row excuse the lane. The caller folds
    the raise into a hold that names the record.
    """
    answers = latest_ux_answers(session, ticket)
    return answers is not None and bool(answers.no_change_reason)


def _owes_no_capture(session: Session, ticket: Ticket) -> bool:
    """`_no_user_facing_surface`, with an unreadable design output read as "owed"."""
    try:
        return _no_user_facing_surface(session, ticket)
    # silent-ok: missing_visual_qa_result reads the same record, holds the lane and names it
    except ValueError:
        return False


def stage_review_surface(session: Session, ticket: Ticket) -> VisualReviewSurface:
    """The surface ``ticket``'s current stage declares for its visual lane.

    `WEB_PAGE` when the stage cannot be read (no workflow, or a key the template
    does not define): that is the stricter surface, so an unreadable stage map
    can only cost the lane a capture, never excuse it from one.
    """
    stage = ticket_stage_definition(session, ticket)
    if stage is None:
        return VisualReviewSurface.WEB_PAGE
    return stage.review_surface


def _hold(problem: str, session: Session, workspace: Workspace | None, ticket: Ticket) -> str:
    """``problem``, plus what the workspace declares for ``ticket`` and the tool that answers it.

    One branch per surface, each with its own instruction, and deliberately not
    a widened else: a terminal stage falling through to the browser instruction
    is lg-carry-product-3292's defect restated as copy — a lane told to send
    viewports for a surface that has none is held exactly as before.
    """
    surface = stage_review_surface(session, ticket)
    if surface is VisualReviewSurface.TERMINAL:
        return (
            f"{problem}, and this lane cannot pass without one: a claimed pass with no "
            "conforming record is a surface nobody looked at. This stage reviews a terminal, "
            "so no instance is launched and nothing is opened in a browser. Call "
            f"`{RECORD_TOOL}` with surface={VisualReviewSurface.TERMINAL.value}, no "
            "instance_template and no viewports, a terminal block naming the command run, its "
            "exit code and the byte count on stdout and on stderr, the literal copy compared "
            "against the design output's decided text in decided_copy_compared, a count or an "
            "explicit none at each severity, the baseline and console_errors (send []) — no "
            "capture_ids are owed, because the command, the exit code and the byte counts are "
            "the evidence a terminal has — then report pass again."
        )
    if surface is VisualReviewSurface.RENDERED_ASSET:
        return (
            f"{problem}, and this lane cannot pass without one: a claimed pass with no "
            "conforming record is a surface nobody looked at. This stage reviews a rendered "
            f"asset, so no instance is launched. Call `{RECORD_TOOL}` with surface="
            "rendered_asset, no instance_template and no viewports, compared_regions naming "
            "each image and the scale it was viewed at, a count or an explicit none at each "
            "severity, the baseline, the decided copy compared, console_errors (send []) and "
            "the capture_ids of the images a review kit stored — then report pass again."
        )
    where = ""
    if workspace is not None:
        declared, missing = workspace_declarations(session, workspace, ticket)
        where = (
            f" {workspace.slug} declares "
            + (", ".join(declared) if declared else "nothing for a visual review")
            + (f" and is missing {', '.join(missing)}." if missing else ".")
        )
    return (
        f"{problem}, and this lane cannot pass without one: a claimed pass with no conforming "
        f"record is a surface nobody looked at.{where} Call `{RECORD_TOOL}` with the viewports, "
        "both captures' dimensions and densities, a count or an explicit none at each severity, "
        "the baseline, console_errors and the capture_ids of the screenshots a review kit "
        "stored — or with outcome=not_captured naming what the workspace is missing — then "
        "report pass again."
    )
