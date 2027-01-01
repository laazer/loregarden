"""Parse the structured stage-report JSON block agents emit at the end of a run.

See agent_context/agents/common_assets/workflow_enforcement_v1.md — "STAGE REPORT CONTRACT".
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from loregarden.models.domain.block_kinds import BlockKind
from loregarden.models.domain.enums_exit_actions import FindingDisposition
from loregarden.models.domain.provenance import Provenance
from loregarden.services.interruption_messages import (
    INTERRUPTED_RUN_MESSAGE,
    ORPHAN_OF_TERMINAL_ORCH_MESSAGE,
    RESTART_INTERRUPTION_MARKER,
    STRANDED_STAGE_MESSAGE,
)
from loregarden.services.stages.stage_report_contract import STAGE_REPORT_SENTINEL
from loregarden.services.usage_limits import detect_usage_limit
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

#: The closer is `<<<END_STAGE_REPORT>>>`. Agents also write the symmetric
#: `<<<END_LOREGARDEN_STAGE_REPORT>>>`: 12 runs did, every one a complete report
#: that failed closed as "no report". Nothing else could mean that.
_SENTINEL_RE = re.compile(
    r"<<<LOREGARDEN_STAGE_REPORT>>>\s*(\{.*?\})\s*<<<END_(?:LOREGARDEN_)?STAGE_REPORT>>>",
    re.DOTALL,
)

_VALID_STATUSES = {"pass", "fail", "needs_rework", "blocked"}

_SENTINEL = STAGE_REPORT_SENTINEL


@dataclass(frozen=True)
class WaiverItem:
    """One producer-owned unresolved name the finishing report asks to waive."""

    name: str
    reason: str


class SelfCheck(BaseModel):
    """An implementer's answer for one numbered criterion (`agents.self_check`).

    Every part is required and non-blank: an entry that leaves one out does not count.
    """

    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True, str_min_length=1)

    criterion: int
    reached_from: str
    siblings: str
    checked: str


#: The fewest words a finding's `judgment` takes to say why no test shows it.
MIN_JUDGMENT_WORDS = 6


@dataclass(frozen=True)
class Finding:
    """One finding a review, verify or gate stage reported (`finding_bar`).

    A blocking finding is a reject only when it says how the defect is reached
    (`trigger`), what runs between there and the defect (`path`), and what a
    person using the system would meet (`impact`), and either names a `test`
    that fails at the rejected commit (`reject_tests`) or says in `judgment`
    why no test can show the defect. Any other finding says where it went
    (`disposition`, and `ticket` for `assigned_ticket`).
    """

    summary: str
    blocking: bool = False
    trigger: str = ""
    path: str = ""
    impact: str = ""
    disposition: FindingDisposition | None = None
    ticket: str = ""
    #: The disposition as the agent wrote it, when it was not one we know.
    disposition_as_written: str = ""
    #: The test that reproduces the defect, as `path::name` (pytest) or
    #: `path::"exact name"` (jest), failing at the commit the finding rejects.
    test: str = ""
    #: Why no test can show this defect (copy, layout, a design call), when
    #: the finding names none. Shorter than `MIN_JUDGMENT_WORDS` is no reason.
    judgment: str = ""
    #: What inferred the finding and how sure it was, when the agent said.
    #: `registered_at` is never parsed from the payload — `finding_bar
    #: .finding_record` stamps it from the stage's own registration, because it
    #: is the one field the producer cannot answer about itself.
    provenance: Provenance | None = None

    def missing_parts(self) -> list[str]:
        """Which of trigger, path, impact and test-or-judgment a blocking finding leaves out."""
        parts = {"trigger": self.trigger, "path": self.path, "impact": self.impact}
        missing = [name for name, value in parts.items() if not value]
        if not self.test and len(self.judgment.split()) < MIN_JUDGMENT_WORDS:
            missing.append("failing test or judgment")
        return missing


@dataclass(frozen=True)
class Recheck:
    """A recheck round's answer about one of the reviewer's prior findings.

    `id` is the label the prompt gave the prior finding (`P1`, `P2`, …), so the
    answer names the finding without restating it (`recheck_round`).
    """

    id: str
    resolved: bool
    note: str = ""


@dataclass(frozen=True)
class StageReport:
    status: str
    confidence: float
    reroute_to_stage: str | None
    reroute_context: str
    #: The agent the rejecting agent says should redo the work. Before this
    #: field the only place to say it was `reroute_context` prose, which
    #: nothing parsed, so content routing re-dispatched the same wrong
    #: specialist every round (lg-workflow-integrity-765). Validated and
    #: turned into a one-dispatch pin by `apply_stage_route`.
    reroute_to_agent: str | None = None
    #: The acceptance criteria this stage says are not met. The contract has
    #: told agents to supply these since the reject-only-for-an-unmet-criterion
    #: rule landed, and nothing read them — an agent that named its evidence had
    #: it dropped on the floor, and the stage it rerouted to received the
    #: complaint without the grounds (lg-workflow-integrity-205).
    unmet_criteria: list[str] = field(default_factory=list)
    #: On a `blocked` verdict: who can unblock it, in the agent's own words,
    #: validated against `BlockKind`. None when the agent did not say — the
    #: classifier then decides (749). A `decision` carries the `options` a
    #: person will be asked to choose between.
    blocked_kind: BlockKind | None = None
    options: list[str] = field(default_factory=list)
    #: The literal text the agent wrote in `blocked_kind` when it was not a kind
    #: ("awaiting_human" was seen live) — so the history can say so rather than
    #: "named no kind", which is a different mistake.
    kind_as_written: str = ""
    #: On `blocked_kind: tickets`: the tickets this one waits for, as external
    #: ids or UUIDs. The orchestrator links them as prerequisites and holds the
    #: ticket until they land, instead of blocking it and spending a repair turn
    #: on a wait no agent can shorten (lg-milestone-that-1315).
    waiting_on: list[str] = field(default_factory=list)
    #: Producer-owned unresolved names this finishing persist asks to waive.
    #: Parsed apart from the verdict so a malformed list cannot discard status.
    waivers: list[WaiverItem] = field(default_factory=list)
    #: What a review, verify or gate stage found, blocking or not. Parsed apart
    #: from the verdict like the criteria: a malformed list cannot cost the
    #: report its status.
    findings: list[Finding] = field(default_factory=list)
    #: In a recheck round, the answer about each prior blocking finding.
    rechecks: list[Recheck] = field(default_factory=list)
    #: What the later stages should know that they would otherwise rediscover:
    #: where the relevant code is, and the traps. Shown to them by
    #: `agents.stage_digest`; parsed apart so a malformed note cannot cost the
    #: report its status.
    notes_for_next_stage: str = ""
    #: On an implementer's pass, its answer for each acceptance criterion.
    self_check: list[SelfCheck] = field(default_factory=list)


def _embedded_strings(node: object):
    """Yield every string inside a decoded stream-json line that carries a report."""
    if isinstance(node, str):  # py-org: allow-isinstance - walks foreign stream-json of any shape
        if _SENTINEL in node:
            yield node
    # isinstance: walks foreign stream-json of any shape
    elif isinstance(node, dict):  # py-org: allow-isinstance
        for value in node.values():
            yield from _embedded_strings(value)
    # isinstance: walks foreign stream-json of any shape
    elif isinstance(node, list):  # py-org: allow-isinstance
        for value in node:
            yield from _embedded_strings(value)


def _candidate_texts(stdout: str):
    """Yield every text the report block could live in, oldest-to-newest.

    The CLI adapters store stdout as raw `--output-format stream-json` lines, so
    the agent's report reaches us JSON-*escaped* (`>>>\\n{\\n  \\"status\\"...`) and
    the sentinel regex can never match the raw buffer. Decoding each line and
    searching the strings inside recovers it. Plain-text stdout (the local and
    LM Studio runners) still matches directly off the raw buffer.
    """
    yield stdout
    for line in stdout.splitlines():
        line = line.strip()
        if not line.startswith("{") or _SENTINEL not in line:
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError:
            continue
        yield from _embedded_strings(data)


def parse_stage_report(stdout: str) -> StageReport | None:
    """Extract the last sentinel-delimited stage report from agent stdout.

    Returns None if absent or malformed. Never raises — callers must fall back
    to exit-code-only behavior when this returns None.
    """
    if not stdout or _SENTINEL not in stdout:
        return None
    matches: list[str] = []
    for text in _candidate_texts(stdout):
        matches.extend(_SENTINEL_RE.findall(text))
    for candidate in reversed(matches):
        report = _build_report(candidate)
        if report:
            return report
    return None


class _ReportPayload(BaseModel):
    """The sentinel block as an agent actually writes it.

    Modelled rather than shape-checked by hand: agents compose this JSON
    themselves, so it is a foreign payload, and the `isinstance` chain this
    replaces is the pattern the organization gate exists to stop. Pydantic's own
    coercion does the work — no hand-written type tests.

    `extra="ignore"` absorbs fields we do not read, which is what lets the
    criteria below be parsed separately without this model rejecting them.
    """

    model_config = ConfigDict(extra="ignore")

    #: Every field is nullable because agents fill the block symmetrically —
    #: `"reroute_context": null` on a pass is the contract's own shape written
    #: out in full, not a malformed report. A non-optional annotation here does
    #: not reject one field, it discards the whole verdict and fails the stage
    #: closed as "no report", which is the opposite of what the operator needs
    #: to see. `_build_report` supplies the empty value each null stands for.
    status: str | None = ""
    confidence: float | None = 0.0
    reroute_to_stage: str | None = None
    reroute_context: str | None = ""
    reroute_to_agent: str | None = None


class _CriteriaPayload(BaseModel):
    """`unmet_criteria` alone, parsed apart from the verdict on purpose.

    A criterion list an agent got wrong must not cost the report its status —
    that verdict is the one thing this parser exists to recover, and failing the
    whole block over a malformed side field would turn a usable rejection into
    no report at all, which fails the stage closed
    (lg-workflow-integrity-205).
    """

    model_config = ConfigDict(extra="ignore")

    unmet_criteria: list[str] | None = Field(default=None)


class _NotesPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")

    notes_for_next_stage: str | None = Field(default=None)


#: A note is a pointer list, not a report; long ones belong in an artifact.
MAX_NEXT_STAGE_NOTES_CHARS = 2000


def _notes_of(payload: str) -> str:
    """The run's notes for later stages, or "" when it left none or they are unusable."""
    try:
        parsed = _NotesPayload.model_validate_json(payload)
    except ValidationError:
        logger.warning("stage report notes_for_next_stage could not be parsed", exc_info=True)
        return ""
    return (parsed.notes_for_next_stage or "").strip()[:MAX_NEXT_STAGE_NOTES_CHARS]


def _criteria_of(payload: str) -> list[str]:
    """The criteria an agent named, or none when the field is unusable."""
    try:
        parsed = _CriteriaPayload.model_validate_json(payload)
    except ValidationError:
        # "no unmet criteria" is how a passing stage looks, so an unreadable
        # payload would otherwise report the work as meeting every criterion.
        logger.warning("stage report criteria could not be parsed", exc_info=True)
        return []
    return [item.strip() for item in (parsed.unmet_criteria or []) if item.strip()]


class _WaiversPayload(BaseModel):
    """`waivers` alone, parsed apart from the verdict like the criteria.

    A list the agent got wrong must not cost the report its status.
    """

    model_config = ConfigDict(extra="ignore")

    waivers: list[Any] | None = Field(default=None)


def _waivers_of(payload: str) -> list[WaiverItem]:
    """Producer waiver items with a non-empty reason, or none when unusable."""
    try:
        parsed = _WaiversPayload.model_validate_json(payload)
    except ValidationError:
        logger.warning("stage report waivers could not be parsed", exc_info=True)
        return []
    items: list[WaiverItem] = []
    for raw in parsed.waivers or []:
        try:
            item = _WaiverItemPayload.model_validate(raw)
        except ValidationError:
            continue
        name = item.name.strip()
        reason = item.reason.strip()
        if name and reason:
            items.append(WaiverItem(name=name, reason=reason))
    return items


class _FindingsPayload(BaseModel):
    """`findings` alone, parsed apart from the verdict like the waivers."""

    model_config = ConfigDict(extra="ignore")

    findings: list[Any] | None = Field(default=None)
    rechecks: list[Any] | None = Field(default=None)


class _RecheckPayload(BaseModel):
    """One recheck answer as an agent wrote it; one with no `resolved` is no answer."""

    model_config = ConfigDict(extra="ignore")

    id: str
    resolved: bool
    note: str | None = ""


class _FindingPayload(BaseModel):
    """One finding as an agent wrote it. Every field is optional text: a
    finding with a missing part is still a finding, recorded as such."""

    model_config = ConfigDict(extra="ignore")

    summary: str | None = ""
    blocking: bool | None = False
    trigger: str | None = ""
    path: str | None = ""
    impact: str | None = ""
    disposition: str | None = ""
    ticket: str | None = ""
    test: str | None = ""
    judgment: str | None = ""
    #: The two parts of the provenance triple an agent can honestly answer.
    #: `registered_at` is deliberately absent here and from `FINDING_SCHEMA`:
    #: an agent asked where a classifier is wired would fill in a module path
    #: it has no way to know.
    inferred_by: str | None = ""
    confidence: float | None = None

    @field_validator("confidence", mode="before")
    @classmethod
    def _confidence_or_absent(cls, value: object) -> float | None:
        """A confidence that is not a number is absent, not a lost finding.

        Every other field here is optional text for the same reason: a finding
        with one part an agent got wrong is still a finding, recorded as such.
        """
        try:
            return float(value)
        except (TypeError, ValueError):
            return None


def _provenance_of(item: _FindingPayload) -> Provenance | None:
    """The triple as the payload carries it, or None when it carried neither part.

    `registered_at` is the empty string: the omission, recorded rather than
    invented. `finding_bar.finding_record` fills it from the registry at
    admission; nothing in the parser may.
    """
    inferred_by = (item.inferred_by or "").strip()
    if not inferred_by and item.confidence is None:
        return None
    return Provenance(inferred_by=inferred_by, registered_at="", confidence=item.confidence)


def _finding_of(item: _FindingPayload) -> Finding:
    written = (item.disposition or "").strip()
    try:
        disposition = FindingDisposition(written.lower()) if written else None
    except ValueError:
        disposition = None
    return Finding(
        summary=(item.summary or "").strip(),
        blocking=bool(item.blocking),
        trigger=(item.trigger or "").strip(),
        path=(item.path or "").strip(),
        impact=(item.impact or "").strip(),
        disposition=disposition,
        ticket=(item.ticket or "").strip(),
        disposition_as_written=written if disposition is None else "",
        test=(item.test or "").strip(),
        judgment=(item.judgment or "").strip(),
        provenance=_provenance_of(item),
    )


def findings_from(raw_items: list[Any]) -> list[Finding]:
    """Findings from items an agent wrote; one it got wrong is skipped, and logged.

    Shared by the report block and `loregarden_complete_stage(findings=...)`.
    """
    findings: list[Finding] = []
    for raw in raw_items:
        try:
            item = _FindingPayload.model_validate(raw)
        except ValidationError:
            logger.warning("stage report finding %r could not be parsed", raw)
            continue
        finding = _finding_of(item)
        if finding.summary or finding.trigger or finding.impact:
            findings.append(finding)
    return findings


def _findings_payload(payload: str) -> _FindingsPayload:
    try:
        return _FindingsPayload.model_validate_json(payload)
    except ValidationError:
        logger.warning("stage report findings could not be parsed", exc_info=True)
        return _FindingsPayload()


def _findings_of(payload: str) -> list[Finding]:
    return findings_from(_findings_payload(payload).findings or [])


def _rechecks_of(payload: str) -> list[Recheck]:
    """The recheck answers; one an agent got wrong is skipped, and logged."""
    rechecks: list[Recheck] = []
    for raw in _findings_payload(payload).rechecks or []:
        try:
            item = _RecheckPayload.model_validate(raw)
        except ValidationError:
            logger.warning("stage report recheck %r could not be parsed", raw)
            continue
        if item.id.strip():
            rechecks.append(Recheck(item.id.strip(), item.resolved, (item.note or "").strip()))
    return rechecks


class _WaiverItemPayload(BaseModel):
    """One waiver object as an agent wrote it."""

    model_config = ConfigDict(extra="ignore")

    name: str
    reason: str


#: Words agents write for a closed `BlockKind` member, mapped to it. `BlockKind`
#: is closed on purpose, so an alias cannot be a member; but discarding one costs
#: the block its kind, and the message-based fallback then has to guess. Only
#: unambiguous aliases belong here: `environment` is what the enum's own docstring
#: calls `harness` ("the control plane or the environment failed, not the work"),
#: and `ProviderUnavailableCause.HARNESS_BLOCKED` names the nested-`codex exec`
#: sandbox refusal that wrote it. Anything that could mean two kinds stays
#: unknown, because `work` is where an unexplained block belongs.
_BLOCK_KIND_SYNONYMS = {"environment": BlockKind.HARNESS.value}


class _BlockPayload(BaseModel):
    """`blocked_kind` and `options`, parsed apart from the verdict like the
    criteria are: a kind the agent misspelt must not cost the block its
    status — an unreadable kind is an *unclassified* block, not no block."""

    model_config = ConfigDict(extra="ignore")

    blocked_kind: str | None = Field(default=None)
    options: list[str] | None = Field(default=None)
    waiting_on: list[str] | None = Field(default=None)


class _BlockFields(NamedTuple):
    kind: BlockKind | None
    options: list[str]
    kind_as_written: str
    waiting_on: list[str]


def _block_fields_of(payload: str) -> _BlockFields:
    try:
        parsed = _BlockPayload.model_validate_json(payload)
    except ValidationError:
        logger.warning("stage report block fields could not be parsed", exc_info=True)
        return _BlockFields(None, [], "", [])
    waiting_on = [item.strip() for item in (parsed.waiting_on or []) if item.strip()]
    kind: BlockKind | None = None
    unknown = ""
    if parsed.blocked_kind:
        written = parsed.blocked_kind.strip().lower()
        try:
            kind = BlockKind(_BLOCK_KIND_SYNONYMS.get(written, written))
        except ValueError:
            unknown = parsed.blocked_kind.strip()
            logger.warning("stage report named an unknown blocked_kind %r", unknown)
        if kind is BlockKind.ANSWERS:
            # The gate's own word for a hold on inbox questions; an agent naming
            # it would block with no question in the inbox to answer.
            kind, unknown = None, parsed.blocked_kind.strip()
            logger.warning("stage report named blocked_kind %r, which only the gate sets", unknown)
        if kind is BlockKind.TICKETS and not waiting_on:
            # Waiting on tickets it does not name: nothing to link or wait for.
            kind, unknown = None, parsed.blocked_kind.strip()
            logger.warning("stage report named blocked_kind %r with no waiting_on", unknown)
    options = [item.strip() for item in (parsed.options or []) if item.strip()]
    return _BlockFields(kind, options, unknown, waiting_on if kind is BlockKind.TICKETS else [])


class _SelfCheckPayload(BaseModel):
    """`self_check` alone, parsed apart from the verdict like the criteria."""

    model_config = ConfigDict(extra="ignore")

    self_check: list[Any] | None = Field(default=None)


def _self_check_of(payload: str) -> list[SelfCheck]:
    """The complete entries; one an agent got wrong is skipped, and logged."""
    try:
        raw_items = _SelfCheckPayload.model_validate_json(payload).self_check or []
    except ValidationError:
        logger.warning("stage report self_check could not be parsed", exc_info=True)
        return []
    entries: list[SelfCheck] = []
    for raw in raw_items:
        try:
            entries.append(SelfCheck.model_validate(raw))
        except ValidationError:
            logger.warning("stage report self_check entry %r is incomplete", raw)
    return entries


def _build_report(payload: str) -> StageReport | None:
    try:
        parsed = _ReportPayload.model_validate_json(payload)
    except ValidationError:
        # No report and an unreadable one settle the stage differently, and the
        # operator otherwise sees a run that simply "reported nothing".
        logger.warning("stage report payload could not be parsed", exc_info=True)
        return None
    if parsed.status not in _VALID_STATUSES:
        return None
    block = _block_fields_of(payload)
    return StageReport(
        status=parsed.status,
        confidence=max(0.0, min(1.0, parsed.confidence or 0.0)),
        reroute_to_stage=parsed.reroute_to_stage or None,
        reroute_context=parsed.reroute_context or "",
        reroute_to_agent=(parsed.reroute_to_agent or "").strip() or None,
        unmet_criteria=_criteria_of(payload),
        blocked_kind=block.kind,
        options=block.options,
        kind_as_written=block.kind_as_written,
        waiting_on=block.waiting_on,
        waivers=_waivers_of(payload),
        findings=_findings_of(payload),
        rechecks=_rechecks_of(payload),
        notes_for_next_stage=_notes_of(payload),
        self_check=_self_check_of(payload),
    )


# Signatures of an agent run that died from infrastructure — an API/usage-limit,
# overload, or CLI credential error — rather than reporting bad work. The Claude
# CLI ends its stream with a JSON result carrying `terminal_reason`; `api_error`
# is its label for a non-recoverable API failure (usage limit included). The text
# signatures catch the same across adapters and log lines. Kept deliberately
# narrow: a false "transient" only pauses a real rejection (recoverable on
# resume), whereas too broad would mask genuine failures as retryable.
_TRANSIENT_TERMINAL_REASONS = ("api_error",)
_TRANSIENT_SIGNATURES = (
    "usage limit",
    "rate limit",
    "rate_limit",
    "overloaded",
    "quota exceeded",
    "too many requests",
    "service unavailable",
)
# A CLI that cannot authenticate never reaches the model, so it has no opinion on
# the work. Parallel lanes make these common: concurrent `cursor-agent` launches
# contend for the same macOS keychain item and lose their saved login mid-read.
_AUTH_FAILURE_SIGNATURES = (
    "keychain",
    "errsecduplicateitem",
    "agent logout",
    "invalid api key",
    "not logged in",
)
# The control plane killing its own agent. The largest single cause of failed
# runs by a wide margin — 82 of 179, against 28 for every provider-side limit
# combined — and the one this classifier missed for longest, so a reload during
# `implement` was rerouted for rework as though the implementer had reported bad
# work, or blocked a ticket under a message telling a human to re-run the stage.
#
# The canonical strings are `run_interruption`'s, imported rather than copied:
# they are matched exactly elsewhere (`blocked_by_interruption` reads
# `blocking_issues` against that frozenset), and a second, drifting copy here
# would classify a message the other half of the system no longer writes.
_CONTROL_PLANE_DEATH_SIGNATURES = tuple(
    message.lower()
    for message in (
        INTERRUPTED_RUN_MESSAGE,
        STRANDED_STAGE_MESSAGE,
        ORPHAN_OF_TERMINAL_ORCH_MESSAGE,
    )
) + (
    # `run_lease`'s wording for a run nothing renewed. Not in that frozenset,
    # because a reaped lease is not resumable the way a reload is — but it is
    # equally not the agent reporting on the work.
    "agent run lease expired",
    # Every chat surface's and the scoper's own phrasing for the same event. Five
    # modules wrote one and this classifier knew none of them until the real
    # `stderr` values in `agent_runs` were run past it — see
    # `RESTART_INTERRUPTION_MARKER`.
    RESTART_INTERRUPTION_MARKER,
)

logger = logging.getLogger(__name__)


class _CliResultLine(BaseModel):
    """The one field this module wants off a CLI stream envelope.

    A model rather than a `dict` read with `.get`, because that is what the
    boundary rule asks for and because it does the type check for free: a JSON
    line that is a list, a number, or an object whose `terminal_reason` is not a
    string fails validation instead of needing an `isinstance` to notice.
    """

    model_config = ConfigDict(extra="ignore")

    terminal_reason: str = ""


class CliResultEnvelope(BaseModel):
    """A CLI stream's closing envelope: `{"type": "result", "result": "<final text>"}`.

    Its own model, not a field on `_CliResultLine`: a `result` that is not a
    string would then fail that line's validation and hide its `terminal_reason`.
    """

    model_config = ConfigDict(extra="ignore")

    type: str = ""
    result: str = ""
    #: The session the run's turn belonged to; what a resume continues.
    session_id: str = ""
    #: The CLI's own verdict on the turn: an auth failure or an exhausted budget
    #: still closes with a `result`, carrying the error as its text.
    is_error: bool = False


def result_envelope(stdout: str) -> CliResultEnvelope | None:
    """The last `result` envelope in a stream-json transcript, or None."""
    for raw in reversed(stdout.splitlines()):
        line = raw.strip()
        if not line.startswith("{") or '"result"' not in line:
            continue
        try:
            parsed = CliResultEnvelope.model_validate_json(line)
        except (
            ValidationError
        ):  # silent-ok: interleaved non-envelope JSON; the next line up is tried
            continue
        if parsed.type == "result":  # py-org: allow-string - the CLI's own envelope type
            return parsed
    return None


def final_agent_message(stdout: str) -> str:
    """The run's final assistant text as the CLI reported it, or "" when it reported none.

    Claude and cursor-agent both close a stream-json run with a `result`
    envelope carrying it. What a run said last is the best evidence of why it
    stopped: a run that ended "waiting for the suite to finish" says so there.
    """
    envelope = result_envelope(stdout)
    return envelope.result if envelope is not None else ""


def structured_terminal_reason(stdout: str) -> str | None:
    """The CLI's own ``terminal_reason``, read as a field, or None if it said none.

    Preferred over searching the transcript, because the transcript contains the
    agent's writing as well as the harness's. `is_transient_failure` used to ask
    whether the words "terminal_reason" and "api_error" both appeared anywhere in
    stdout+stderr — a condition an agent editing this very module satisfies.

    Read from the last JSON line carrying the field, because the result envelope
    is written last and a long run streams many events before it. A line that is
    not JSON, or JSON this model rejects, is skipped rather than treated as an
    answer: the CLIs interleave plain text with their stream, and a parse failure
    is not a verdict.
    """
    for raw in reversed(stdout.splitlines()):
        line = raw.strip()
        if not line.startswith("{") or "terminal_reason" not in line:
            continue
        try:
            parsed = _CliResultLine.model_validate_json(line)
        except ValidationError:
            continue
        if parsed.terminal_reason:
            return parsed.terminal_reason.lower()
    return None


def is_transient_failure(stdout: str, stderr: str) -> bool:
    """True when a *failed* agent run died from infrastructure rather than
    reporting bad work: an API/usage limit, an overload, a CLI that could not
    authenticate, or this control plane stopping its own agent (a server reload,
    a stranded stage, an expired lease).

    Such a failure is not a rework signal: the stage should pause for a
    human/resume, not reroute upstream (which wastes a cycle and, with the rework
    loop cap, inches toward blocking for the wrong reason). Only meaningful for a
    run whose status is FAILED — a clean run that merely mentions these words in
    its output is not a transient failure, so callers must gate on status first.
    """
    reason = structured_terminal_reason(stdout)
    if reason is not None:
        # The CLI said, in a field, why it stopped, and that answer is final —
        # both ways. A harness that reports `completed` did not die of
        # infrastructure however much the transcript talks about keychains.
        #
        # This replaces, rather than fronts, the test that used to live here:
        # `"terminal_reason" in blob and any(r in blob ...)` over lowercased
        # stdout+stderr. That condition is satisfied by an agent *writing about*
        # classification — including the agent that edited this module — and
        # keeping it as a fallback kept the false positive alive, which is how
        # `test_an_agent_writing_about_api_errors_is_not_an_api_error` failed
        # when the structured read was added in front of it.
        return reason in _TRANSIENT_TERMINAL_REASONS

    blob = f"{stdout}\n{stderr}".lower()
    if any(sig in blob for sig in _AUTH_FAILURE_SIGNATURES):
        return True
    if any(sig in blob for sig in _CONTROL_PLANE_DEATH_SIGNATURES):
        return True
    if any(sig in blob for sig in _TRANSIENT_SIGNATURES):
        return True
    # The substring list above predates the Claude CLI's current wording, which
    # names the window instead of the word "limit" it was written for: "You've hit
    # your session limit · resets 3pm" matched nothing here, so a quota death was
    # rerouted for rework as though the agent had reported bad work.
    return detect_usage_limit(stdout, stderr) is not None


def harness_cause_label(stdout: str, stderr: str) -> str:
    """Closed cause bucket for a failed run's stdout/stderr.

    Display/summary only — never used to decide whether HARNESS_FAILURE_CLUSTER
    fires. Labels may name timeouts; ``is_transient_failure`` still excludes them
    from the fire share. Buckets are derived from existing interruption /
    transient / run_errors signatures — no parallel substring list.
    """
    blob = f"{stdout}\n{stderr}".lower()
    if INTERRUPTED_RUN_MESSAGE.lower() in blob:
        return "reload"
    if RESTART_INTERRUPTION_MARKER in blob:
        return "restart"
    if "agent run lease expired" in blob:
        return "lease"
    if ORPHAN_OF_TERMINAL_ORCH_MESSAGE.lower() in blob:
        return "orphan"
    if STRANDED_STAGE_MESSAGE.lower() in blob:
        return "stranded"
    if "agent timed out after" in blob:
        return "timeout"
    if any(sig in blob for sig in _AUTH_FAILURE_SIGNATURES):
        return "auth"
    if detect_usage_limit(stdout, stderr) is not None:
        return "usage"
    if any(sig in blob for sig in _TRANSIENT_SIGNATURES):
        return "usage"
    return "other"


def stage_report_artifact_content(stage_key: str, report: StageReport) -> dict:
    """Build the `context`-artifact `content` payload for a parsed stage report.

    Shape keeps both the generic {title, rows} the client Context tab already
    renders, plus flat fields the per-stage list matches on `stage_key`.
    """
    return {
        "stage_key": stage_key,
        "status": report.status,
        "confidence": report.confidence,
        "reroute_to_stage": report.reroute_to_stage,
        "reroute_context": report.reroute_context,
        "reroute_to_agent": report.reroute_to_agent,
        "rows": [
            {"k": "status", "v": report.status},
            {"k": "confidence", "v": f"{report.confidence:.2f}"},
            {"k": "reroute_to_stage", "v": report.reroute_to_stage or "—"},
            {"k": "reroute_context", "v": report.reroute_context or "—"},
            {"k": "reroute_to_agent", "v": report.reroute_to_agent or "—"},
        ],
    }
