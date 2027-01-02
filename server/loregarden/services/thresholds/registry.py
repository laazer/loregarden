"""One row per threshold an agent-facing document quotes (AC6-AC9).

The registry holds **locators, not values**. The live value is read out of the
code at resolve time, so a row whose locator stops resolving is a test failure
and prose and constant cannot drift without one of them being visibly wrong.
That is the whole mechanism: five constants hand-copied into a skill body is
five chances to drift silently, and a second copy of the number in this file
would be a sixth.

Every row also carries what a reader of the generated block needs and a bare
table never says: where the constant lives, why the value is what it is, the
condition under which it may be changed, what must be re-run after changing it,
and what the threshold **cannot see** — so a passing check is not read as a
passing judgement.

`NOT_EVALUATED` provenance is a value in its own right. A row nobody justified
says so; a reason invented at the keyboard is the one outcome worse than the
honest third value, and no test can catch it.
"""

from __future__ import annotations

from pathlib import Path

from loregarden.models.domain.threshold_enums import ProvenanceKind
from loregarden.services.thresholds.resolve import UNIT_FACTORS
from pydantic import BaseModel, ConfigDict, model_validator

#: What a `NOT_EVALUATED` cell prints. Never an empty cell, a dash or
#: whitespace, which read as "no provenance needed" and undo AC4 in silence.
NOT_EVALUATED_WORDS = "not evaluated"

#: Strings that read as "there is nothing here". A required clause may not be
#: one of them: a dash is not an answer.
_READS_AS_EMPTY = frozenset({"", "-", "--", "—", "–", ".", "n/a", "na", "tbd", "none", "todo", "?"})

_LOCATOR_KINDS = ("python:", "ts:", "sh:", "toml:", "none:")


def _blank(value: str) -> bool:
    return value.strip().lower() in _READS_AS_EMPTY


class ThresholdSpec(BaseModel):
    """One threshold: where its constant lives, and everything a reader needs.

    There is deliberately no `value` field. `value_display` is the form a
    document quotes, which is what the scanner compares *against* the code; it
    is never the authority for what the code enforces.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: The key a placeholder and a generated row name it by.
    key: str
    #: `python:<path>:<SYMBOL>`, `ts:…`, `sh:…`, `toml:<path>:<dotted.key>`,
    #: or `none:<why>`.
    locator: str
    #: The unit `value_display` is written in. Declared, never inferred.
    unit: str = ""
    #: How a document quotes it (`3000`, `10 MB`, `600–800ms`).
    value_display: str = ""
    provenance_kind: ProvenanceKind
    source_url: str = ""
    reason: str = ""
    #: `path:SYMBOL`, in prose a reader can follow.
    where_the_constant_lives: str
    #: When the value may be changed at all.
    change_condition: str
    #: What must be re-run after changing it.
    rerun_after: str
    #: What a passing check does NOT tell you.
    cannot_see: str

    @model_validator(mode="after")
    def _check(self) -> ThresholdSpec:
        if _blank(self.key) or _blank(self.locator):
            raise ValueError("a row needs a key and a locator")
        if not self.locator.startswith(_LOCATOR_KINDS):
            raise ValueError(
                f"{self.key}: locator {self.locator!r} names no known kind "
                f"({', '.join(_LOCATOR_KINDS)})"
            )
        if _blank(self.locator.split(":", 1)[1]):
            raise ValueError(f"{self.key}: locator {self.locator!r} records nothing after its kind")
        if self.unit.strip().lower() not in UNIT_FACTORS:
            raise ValueError(
                f"{self.key}: unit {self.unit!r} is not declared in resolve.UNIT_FACTORS, so a "
                "quote in it could only be matched by guessing the magnitude"
            )
        if self.provenance_kind is ProvenanceKind.EXTERNAL_SOURCE and not _is_url(self.source_url):
            raise ValueError(
                f"{self.key}: EXTERNAL_SOURCE needs a source_url a reader can follow, not "
                f"{self.source_url!r}"
            )
        if self.provenance_kind is ProvenanceKind.REASONED and _blank(self.reason):
            raise ValueError(f"{self.key}: REASONED needs the reason written down")
        if self.provenance_kind is ProvenanceKind.MEASURED and _blank(self.reason):
            raise ValueError(f"{self.key}: MEASURED needs the measurement and its date in `reason`")
        required = (
            ("where_the_constant_lives", self.where_the_constant_lives),
            ("change_condition", self.change_condition),
            ("rerun_after", self.rerun_after),
            ("cannot_see", self.cannot_see),
        )
        for name, value in required:
            if _blank(value):
                raise ValueError(f"{self.key}: {name} is required and may not read as empty")
        return self

    @property
    def provenance_display(self) -> str:
        """The provenance cell: a link, a reason, or the literal words."""
        if self.provenance_kind is ProvenanceKind.EXTERNAL_SOURCE:
            return f"external source — {self.source_url}"
        if self.provenance_kind is ProvenanceKind.MEASURED:
            return f"measured — {self.reason}"
        if self.provenance_kind is ProvenanceKind.REASONED:
            return f"reasoned — {self.reason}"
        return NOT_EVALUATED_WORDS


def _is_url(value: str) -> bool:
    return value.strip().startswith(("http://", "https://")) and " " not in value.strip()


def _row(
    key: str,
    locator: str,
    *,
    unit: str = "",
    value_display: str,
    provenance_kind: ProvenanceKind,
    source_url: str = "",
    reason: str = "",
    where: str = "",
    change_condition: str,
    rerun_after: str,
    cannot_see: str,
) -> ThresholdSpec:
    """A row whose `where_the_constant_lives` defaults to its own locator."""
    if not where:
        kind, _, tail = locator.partition(":")
        where = tail if kind != "none" else tail
    return ThresholdSpec(
        key=key,
        locator=locator,
        unit=unit,
        value_display=value_display,
        provenance_kind=provenance_kind,
        source_url=source_url,
        reason=reason,
        where_the_constant_lives=where,
        change_condition=change_condition,
        rerun_after=rerun_after,
        cannot_see=cannot_see,
    )


#: Re-run after editing any row, named here once so every row can point at it.
_BLOCK_TEST = "server/tests/test_threshold_docs.py::test_generated_block_is_current"
_REGISTRY_TEST = "server/tests/test_threshold_registry.py::test_every_code_locator_resolves_against_the_live_tree"
_SCAN_TEST = "server/tests/test_threshold_scan.py::test_scanner_over_the_live_corpus_reports_zero_tier1_failures"

THRESHOLDS: tuple[ThresholdSpec, ...] = (
    _row(
        "PYTEST_PER_TEST_TIMEOUT_SECONDS",
        "toml:server/pyproject.toml:tool.pytest.ini_options.timeout",
        unit="seconds",
        value_display="300",
        provenance_kind=ProvenanceKind.MEASURED,
        reason="measured 2026-11-23 in CI: all four xdist workers stalled at once and the four"
        " tests they held failed together at 182-187s, so the ceiling is set against the longest"
        " stall rather than the slowest test (9.55s)",
        change_condition="raise it only against a longer measured stall, and lower it only when"
        " no stall this long is reachable; CI reads this key and must not pass --timeout of its"
        " own",
        rerun_after="server/tests/test_hang_ceiling_configured.py::test_every_site_in_this_tree_names_the_live_ceiling",
        cannot_see="whether a timeout was a stalled runner or the test's own slowness — a stall"
        " that held exactly one test is indistinguishable from inside a run, which is what"
        " server/tests/stall_report.py's verdict says in the run's own output",
    ),
    _row(
        "SLOW_TEST_CEILING_SECONDS",
        "python:server/tests/slow_test_ceiling.py:CEILING_SECONDS",
        unit="seconds",
        value_display="5",
        provenance_kind=ProvenanceKind.MEASURED,
        reason="measured 2026-11-26 over three CI server-suite profiles (15,484 test ids):"
        " p90 0.45s, p99 2.27s, p99.9 7.57s, so a typical test has tenfold headroom and the"
        " tests above it are the tail it stops growing",
        change_condition="lower it with a new CI profile showing the tail moved; CI scales it by"
        " the runner's load factor, so never raise it to absorb a loaded runner",
        rerun_after="server/tests/test_slow_test_ceiling.py::test_an_unmarked_test_over_the_ceiling_fails_with_its_time_and_the_ceiling",
        cannot_see="whether a test under it is slow for a reason worth fixing, or a breach was"
        " the test's own cost or first-touch work it happened to meet",
    ),
    _row(
        "STAGE_TEST_BUDGET_SECONDS",
        "python:.lefthook/scripts/stage_test_budget.py:STAGE_TEST_BUDGET_SECONDS",
        unit="seconds",
        value_display="2",
        provenance_kind=ProvenanceKind.MEASURED,
        reason="measured 2026-12-19 at load average 72-160 on 10 CPUs: 30 tests from CI's 0.4-5s"
        " call band took a median 0.79x their CI time here (p90 2.9x, worst 4.7x); none CI timed"
        " under 0.65s went over it, and at the median it is about half the CI ceiling",
        change_condition="only with a new measurement of this machine's time against CI's for"
        " the same tests; it has no load factor, so it must leave the CI ceiling's headroom on"
        " a loaded machine",
        rerun_after="server/tests/test_stage_test_budget.py::test_a_slow_changed_test_refuses_the_stage_naming_it_its_time_and_the_rule",
        cannot_see="whether a test under it will meet first-touch work on a CI runner, or a test"
        " the stage did not change has grown slow",
    ),
    _row(
        "SKILL_PROMPT_CAP",
        "python:server/loregarden/skills/registry.py:SKILL_PROMPT_CAP",
        unit="chars",
        value_display="3000",
        provenance_kind=ProvenanceKind.REASONED,
        reason="a skill is a procedure, and past this the rest of the prompt is squeezed out",
        change_condition="raise it only when a skill body is genuinely longer than this and the"
        " whole body is needed in the prompt",
        rerun_after=_BLOCK_TEST,
        cannot_see="whether the kept characters are the useful ones",
    ),
    _row(
        "CONTROL_PLANE_MODULE_CAP",
        "python:server/loregarden/agents/mcp_context.py:CONTROL_PLANE_MODULE_CAP",
        unit="chars",
        value_display="12000",
        provenance_kind=ProvenanceKind.REASONED,
        reason="the control-plane module is the longest asset an agent must read in full",
        change_condition="raise it only together with the module it caps, after rendering the"
        " module against it",
        rerun_after="server/tests/test_common_asset_caps.py::test_capped_common_asset_fits_its_cap",
        cannot_see="whether the section the cut removed was the one that mattered",
    ),
    _row(
        "MEMORY_PROTOCOL_MODULE_CAP",
        "python:server/loregarden/agents/mcp_context.py:MEMORY_PROTOCOL_MODULE_CAP",
        unit="chars",
        value_display="8000",
        provenance_kind=ProvenanceKind.REASONED,
        reason="the memory protocol fits inside this with its tables intact",
        change_condition="raise it only together with the module it caps, after rendering the"
        " module against it",
        rerun_after="server/tests/test_common_asset_caps.py::test_capped_common_asset_fits_its_cap",
        cannot_see="whether the section the cut removed was the one that mattered",
    ),
    _row(
        "DRIVE_WAKE_MIN_INTERVAL_SECONDS",
        "python:server/loregarden/services/initiative_drive.py:DRIVE_WAKE_MIN_INTERVAL_SECONDS",
        unit="seconds",
        value_display="600",
        provenance_kind=ProvenanceKind.REASONED,
        reason="a woken turn that starts work waits on it for minutes; ten minutes lets one"
        " turn's moves show on the ledger before the next wake judges them",
        change_condition="lower it only with a measured turn length shorter than it; raising"
        " it delays the answer to a breaker trip",
        rerun_after="server/tests/test_initiative_drive.py::test_a_wake_inside_the_minimum_interval_is_held_and_fires_later",
        cannot_see="whether the stall it holds back was urgent",
    ),
    _row(
        "DRIVE_LANDING_STALL_SECONDS",
        "python:server/loregarden/services/initiative_drive.py:DRIVE_LANDING_STALL_SECONDS",
        unit="seconds",
        value_display="3600",
        provenance_kind=ProvenanceKind.REASONED,
        reason="a landing normally reaches main through the merge queue well inside an hour;"
        " past that it is sitting, not moving",
        change_condition="raise it if merge-queue runs routinely take longer than it",
        rerun_after="server/tests/test_initiative_drive.py::test_a_landing_off_main_wakes_only_past_the_threshold",
        cannot_see="whether the work is queued and about to land",
    ),
    _row(
        "DRIVE_NO_PROGRESS_WAKES",
        "python:server/loregarden/services/initiative_drive.py:DRIVE_NO_PROGRESS_WAKES",
        unit="count",
        value_display="3",
        provenance_kind=ProvenanceKind.REASONED,
        reason="three turns in a row that moved nothing is evidence the stall needs a person,"
        " the same bound as MAX_REWORK_REROUTES",
        change_condition="change it with MAX_REWORK_REROUTES, which states the same judgement",
        rerun_after="server/tests/test_initiative_drive.py::test_wakes_that_move_nothing_stop_drive_with_a_reason",
        cannot_see="whether a wake's work is still in flight and will land later",
    ),
    _row(
        "FOLLOW_MAIN_DRAIN_AFTER_SECONDS",
        "python:server/loregarden/config.py:FOLLOW_MAIN_DRAIN_AFTER_SECONDS",
        unit="seconds",
        value_display="7200",
        provenance_kind=ProvenanceKind.REASONED,
        reason="nothing is held while a change waits, so waiting is cheap and draining is not;"
        " replaying the days to 2026-12-23, a single wait lasted this long",
        change_condition="lower it when landed fixes must reach the server sooner; raising it"
        " leaves the server further behind main on a busy machine",
        rerun_after="server/tests/test_follow_main.py::test_follow_main_reloads_within_the_bound_while_work_is_continuously_in_flight",
        cannot_see="whether the work the reload cuts short was nearly done",
    ),
    _row(
        "FOLLOW_MAIN_DRAIN_SECONDS",
        "python:server/loregarden/config.py:FOLLOW_MAIN_DRAIN_SECONDS",
        unit="seconds",
        value_display="600",
        provenance_kind=ProvenanceKind.REASONED,
        reason="agents outlive the reload, so it waits only for gates and chat turns, and it"
        " idles every lane while it does",
        change_condition="raise it if drains keep cutting short gates that were about to pass;"
        " it is also how long the lanes stay held if a requested reload never comes",
        rerun_after="server/tests/test_reload_hold.py::test_the_drain_reloads_when_its_window_closes_and_holds_through_the_reload",
        cannot_see="how much work the reload interrupts, which the next boot's reap settles",
    ),
    _row(
        "FOLLOW_MAIN_BEHIND_WARN_SECONDS",
        "python:server/loregarden/config.py:FOLLOW_MAIN_BEHIND_WARN_SECONDS",
        unit="seconds",
        value_display="1800",
        provenance_kind=ProvenanceKind.REASONED,
        reason="most waits end within minutes, so by then something is keeping the server from"
        " a fix that landed",
        change_condition="keep it under FOLLOW_MAIN_DRAIN_AFTER_SECONDS so the operator hears"
        " before the drain cuts work short",
        rerun_after="server/tests/test_follow_main.py::test_a_server_behind_main_past_the_threshold_warns_naming_the_holder",
        cannot_see="whether what holds the reload is worth waiting for",
    ),
    _row(
        "NIGHTLY_CANARY_MAX_SKIP_DAYS",
        "python:server/loregarden/config.py:NIGHTLY_CANARY_MAX_SKIP_DAYS",
        unit="days",
        value_display="7",
        provenance_kind=ProvenanceKind.REASONED,
        reason="a week bounds how long a break the fingerprint cannot see (a provider, the"
        " workspace's own repository) goes unfound, at one run in seven for an unchanged"
        " workspace",
        change_condition="lower it when a canary finds a break no fingerprinted input moved for;"
        " raising it trades that finding for tokens",
        rerun_after="server/tests/test_nightly_canary_cost.py::test_an_unchanged_workspace_still_runs_at_the_staleness_bound",
        cannot_see="what changed outside the fingerprint since the pass a skip rests on",
    ),
    _row(
        "CHECKOUT_PARK_IDLE_HOURS",
        "python:server/loregarden/services/abandoned_checkouts.py:CHECKOUT_PARK_IDLE_HOURS",
        unit="hours",
        value_display="1",
        provenance_kind=ProvenanceKind.REASONED,
        reason="parking changes only which branch the checkout is on, while every ticket in the"
        " tree waits for it; an hour with no edit and no process in it is not a merge someone"
        " is in the middle of",
        change_condition="raise it if someone returns to a merge by hand and finds it parked;"
        " lower it only if trees are seen waiting out the hour",
        rerun_after="server/tests/test_abandoned_checkouts.py::test_a_checkout_someone_is_using_is_left_alone",
        cannot_see="whether a person who stepped away means to finish the merge today",
    ),
    _row(
        "WORKTREE_SWEEP_IDLE_HOURS",
        "python:server/loregarden/config.py:WORKTREE_SWEEP_IDLE_HOURS",
        unit="hours",
        value_display="72",
        provenance_kind=ProvenanceKind.REASONED,
        reason="three days outlasts a weekend away from a tree; the window only spares a tree a"
        " person may come back to, since the in-use check protects one a session is working in"
        " and a clean tree whose branch keeps its commits loses nothing when it goes",
        change_condition="lower it when untracked trees fill the disk faster than the sweep"
        " reclaims them; raise it if a person finds a tree they meant to come back to gone",
        rerun_after="server/tests/test_worktree_sweep.py::test_a_tree_touched_inside_the_window_is_not_asked_about",
        cannot_see="whether a person means to return to a clean tree they have left",
    ),
    _row(
        "LANDED_BRANCH_SWEEP_IDLE_HOURS",
        "python:server/loregarden/config.py:LANDED_BRANCH_SWEEP_IDLE_HOURS",
        unit="hours",
        value_display="336",
        provenance_kind=ProvenanceKind.REASONED,
        reason="two weeks, longer than a worktree's window because the costs are reversed: a"
        " branch takes no disk to speak of, and a session whose checkout the worktree sweep"
        " removed needs its branch to resume",
        change_condition="lower it when landed branches pile up faster than it clears them; raise"
        " it if a session is found that could not resume because its branch was gone",
        rerun_after="server/tests/test_landed_branch_sweep.py::test_a_branch_moved_inside_the_window_is_kept",
        cannot_see="whether a session that has not run since means to resume on the branch",
    ),
    _row(
        "MAX_CRITERION_CHARS",
        "python:server/loregarden/services/acceptance_criteria.py:MAX_CRITERION_CHARS",
        unit="characters",
        value_display="600",
        provenance_kind=ProvenanceKind.MEASURED,
        reason="measured 2026-12-17: just under the ninetieth percentile of the criteria"
        " written before the count cap landed; after it the average length doubled",
        change_condition="raise it only with a measured class of single-behaviour criteria"
        " that cannot be said shorter; the detail belongs in an artifact",
        rerun_after="server/tests/test_criterion_length_cap.py::test_a_new_criterion_past_the_cap_is_refused_and_nothing_is_written",
        cannot_see="whether a short criterion is one behaviour or two",
    ),
    _row(
        "MAX_REWORK_REROUTES",
        "python:server/loregarden/services/rework_feedback.py:MAX_REWORK_REROUTES",
        unit="reroutes",
        value_display="3",
        provenance_kind=ProvenanceKind.REASONED,
        reason="three framings of one fix falsified in a row is evidence about the method",
        change_condition="clear one ticket's cap with loregarden_requeue_ticket instead; raise"
        " the constant only with a named unmet criterion",
        rerun_after="server/tests/test_rework_routing.py::test_a_reject_at_the_cap_still_blocks",
        cannot_see="whether the rounds already spent found anything a criterion asked for",
    ),
    _row(
        "MAX_TICKET_REROUTES",
        "python:server/loregarden/services/rework_feedback.py:MAX_TICKET_REROUTES",
        unit="reroutes",
        value_display="6",
        provenance_kind=ProvenanceKind.MEASURED,
        reason="twice the per-stage cap; replaying the 31 days to 2027-01-02 it pauses 17 of 211"
        " reworked tickets and stops 57 later rounds, where 4 would pause 55",
        change_condition="replay the ledger again and name what the new value would have paused",
        rerun_after="server/tests/test_rework_feedback.py::test_a_ticket_bounced_between_stages_pauses",
        cannot_see="whether the rounds already spent found anything a criterion asked for",
    ),
    _row(
        "MAX_SCREENSHOTS",
        "python:server/loregarden/services/review_kit.py:MAX_SCREENSHOTS",
        unit="screenshots",
        value_display="12",
        provenance_kind=ProvenanceKind.REASONED,
        reason="a reviewer reads one picture per claim, and a kit past this is a gallery",
        change_condition="raise it only when a single review genuinely needs more claims pictured",
        rerun_after="server/tests/test_review_queue.py::test_ingest_stores_screenshot_and_replaces_its_path",
        cannot_see="whether any picture shows what its caption claims",
    ),
    _row(
        "MAX_CAPTURE_BYTES",
        "python:server/loregarden/services/review_kit.py:MAX_CAPTURE_BYTES",
        unit="MB",
        value_display="10 MB",
        provenance_kind=ProvenanceKind.REASONED,
        reason="a full-page screenshot of this control plane's largest pane fits well inside it",
        change_condition="raise it only when a legitimate capture is refused",
        rerun_after="server/tests/test_review_queue.py::test_ingest_stores_screenshot_and_replaces_its_path",
        cannot_see="whether the capture is of the surface the ticket changed",
    ),
    _row(
        "MAX_VIDEO_BYTES",
        "python:server/loregarden/services/review_kit.py:MAX_VIDEO_BYTES",
        unit="MB",
        value_display="50 MB",
        provenance_kind=ProvenanceKind.REASONED,
        reason="a won blobert run's film is a small part of this, so a longer finish still fits",
        change_condition="raise it only when a legitimate film is refused",
        rerun_after="server/tests/test_review_kit_video.py::test_a_video_is_stored_and_served_in_ranges",
        cannot_see="whether the film shows what its caption claims",
    ),
    _row(
        "EX_UNAVAILABLE",
        "sh:.lefthook/scripts/workspace-gates.sh:EX_UNAVAILABLE",
        unit="exit code",
        value_display="69",
        provenance_kind=ProvenanceKind.EXTERNAL_SOURCE,
        source_url="https://man.freebsd.org/cgi/man.cgi?query=sysexits",
        reason="",
        change_condition="never: sysexits defines it, and gate_runner reads it as"
        " GateOutcome.UNAVAILABLE",
        rerun_after="server/tests/test_workspace_gates_dispatcher.py::test_unavailable_alone_exits_unavailable",
        cannot_see="why the gate could not run, only that it could not",
    ),
    _row(
        "EXIT_QUEUE_STALLED",
        "sh:.lefthook/scripts/capacity-run.sh:EXIT_QUEUE_STALLED",
        unit="exit code",
        value_display="75",
        provenance_kind=ProvenanceKind.EXTERNAL_SOURCE,
        source_url="https://man.freebsd.org/cgi/man.cgi?query=sysexits",
        reason="",
        change_condition="never without changing every caller that reads it as"
        " 'the line stopped moving'",
        rerun_after="server/tests/test_capacity_run_wrapper.py::test_the_stall_timeout_is_passed_to_the_cli",
        cannot_see="whether the holder ahead is hung or merely slow",
    ),
    _row(
        "LOREGARDEN_PUSH_TEST_FILES",
        "sh:.lefthook/scripts/push-base.sh:LOREGARDEN_PUSH_TEST_FILES",
        unit="files",
        value_display="40",
        provenance_kind=ProvenanceKind.REASONED,
        reason="the nearest forty files fit inside the push budget on this machine",
        change_condition="raise it only together with the push budget it has to fit inside",
        rerun_after="server/tests/test_pytest_target_selection.py::test_mappable_change_is_narrowed",
        cannot_see="whether the files it chose are the ones the change can break",
    ),
    _row(
        "LOREGARDEN_LAND_TEST_FILES",
        "sh:.lefthook/scripts/push-base.sh:LOREGARDEN_LAND_TEST_FILES",
        unit="files",
        value_display="300",
        provenance_kind=ProvenanceKind.MEASURED,
        reason="measured 2026-11-27 over this machine's land runs: at their per-file cost"
        " this many files is about half the wall limit, beside jest and lint",
        change_condition="raise it only together with the wall limit it has to fit inside; the"
        " merge queue runs CI's full suite on what the cap leaves out",
        rerun_after="server/tests/test_pytest_target_selection.py::test_a_landing_takes_its_file_budget_from_the_environment_and_ignores_the_pushes",
        cannot_see="whether the files it left out are the ones the landing can break",
    ),
    _row(
        "LOREGARDEN_PUSH_BUDGET_SECONDS",
        "sh:.lefthook/scripts/server-tests.sh:LOREGARDEN_PUSH_BUDGET_SECONDS",
        unit="seconds",
        value_display="300",
        provenance_kind=ProvenanceKind.REASONED,
        reason="a push a person waits for, measured against the median hook run",
        change_condition="raise it only when the median push genuinely needs longer; it is a"
        " report, not a kill",
        rerun_after="server/tests/test_push_run_log.py::test_the_report_counts_fallbacks_and_the_median_over_the_window",
        cannot_see="whether the suite it ran was the one the diff reaches",
    ),
    _row(
        "LOREGARDEN_TEST_WALL_LIMIT_SECONDS",
        "sh:.lefthook/scripts/server-tests.sh:LOREGARDEN_TEST_WALL_LIMIT_SECONDS",
        unit="seconds",
        value_display="1800",
        provenance_kind=ProvenanceKind.REASONED,
        reason="a hook run past half an hour is hung or on a busy machine, so from here it must"
        " keep finishing tests to go on",
        change_condition="lower it when the suite gets faster; raising it lets a hang hold longer",
        rerun_after="server/tests/test_wall_limit.py::test_a_run_past_the_limit_is_stopped_and_names_its_slowest_files",
        cannot_see="whether a run under the limit was slow for a reason worth fixing",
    ),
    _row(
        "LOREGARDEN_TEST_STALL_SECONDS",
        "sh:.lefthook/scripts/server-tests.sh:LOREGARDEN_TEST_STALL_SECONDS",
        unit="seconds",
        value_display="600",
        provenance_kind=ProvenanceKind.REASONED,
        reason="twice as long as any one test may take, so past the limit a slow test is not a stall",
        change_condition="keep it above pytest's own per-test timeout",
        rerun_after="server/tests/test_wall_limit.py::test_a_run_still_finishing_tests_goes_past_the_limit_and_says_so",
        cannot_see="a run whose tests all finish but whose last teardown hangs until this passes",
    ),
    _row(
        "MAX_FILE_LINES",
        "ts:.lefthook/scripts/ts_organization_check.cjs:MAX_FILE_LINES",
        unit="lines",
        value_display="1200",
        provenance_kind=ProvenanceKind.REASONED,
        reason="a module past this has stopped being one thing, measured against this tree",
        change_condition="split the file instead; the gate exists to make that the cheaper move",
        rerun_after="server/tests/test_organization_file_length_gate.py::test_production_cap_is_unchanged",
        cannot_see="whether the lines under the cap are cohesive",
    ),
    _row(
        "CLAUDE_MD_BUDGET_BYTES",
        "python:.lefthook/scripts/agent_rules_budget_check.py:CLAUDE_MD_BUDGET_BYTES",
        unit="bytes",
        value_display="16000",
        provenance_kind=ProvenanceKind.REASONED,
        reason="what the file measured after its generated table and gate restatements left it, with"
        " room for a rule or two: every Claude run pays for it, so a new section displaces one",
        change_condition="lower it whenever a pass shrinks the file; raise it only for a rule that"
        " repeats and has no other home",
        rerun_after="server/tests/test_agent_rules_budget.py::test_this_repositorys_rules_files_fit_their_budgets",
        cannot_see="whether the rules under it are the ones worth the bytes",
    ),
    _row(
        "AGENTS_MD_BUDGET_BYTES",
        "python:.lefthook/scripts/agent_rules_budget_check.py:AGENTS_MD_BUDGET_BYTES",
        unit="bytes",
        value_display="26000",
        provenance_kind=ProvenanceKind.REASONED,
        reason="Codex stops adding project instructions at its project_doc_max_bytes, root and"
        " nested files together, so the root file leaves room for one nested file and a short"
        " global one",
        change_condition="raise it only together with a lower nested budget, or if Codex raises its"
        " default (https://developers.openai.com/codex/guides/agents-md)",
        rerun_after="server/tests/test_agent_rules_budget.py::test_a_root_and_a_nested_file_fit_codexs_limit_together",
        cannot_see="how much of the limit a person's own global AGENTS.md already takes",
    ),
    _row(
        "NESTED_RULES_BUDGET_BYTES",
        "python:.lefthook/scripts/agent_rules_budget_check.py:NESTED_RULES_BUDGET_BYTES",
        unit="bytes",
        value_display="5000",
        provenance_kind=ProvenanceKind.REASONED,
        reason="what the root file's budget leaves of the same Codex limit",
        change_condition="change it together with AGENTS_MD_BUDGET_BYTES, which it shares the limit"
        " with",
        rerun_after="server/tests/test_agent_rules_budget.py::test_a_root_and_a_nested_file_fit_codexs_limit_together",
        cannot_see="two nested files on one path, which share this budget's room",
    ),
    _row(
        "UI_DURATION_CEILING_MS",
        "ts:.lefthook/scripts/ts_motion_check.cjs:UI_DURATION_CEILING_MS",
        unit="ms",
        value_display="400",
        provenance_kind=ProvenanceKind.EXTERNAL_SOURCE,
        source_url="https://github.com/laazer/lore-eden/blob/main/packages/ui/tokens/specs.ts",
        reason="",
        change_condition="change the token set in @lore-eden/ui first; this mirrors it",
        rerun_after="server/tests/test_motion_gate.py::test_a_hardcoded_ui_duration_names_its_token",
        cannot_see="whether the motion under the ceiling reads as deliberate",
    ),
    _row(
        "REPEATED",
        "ts:client/src/lib/usabilityCheck.ts:REPEATED",
        unit="rows",
        value_display="12",
        provenance_kind=ProvenanceKind.REASONED,
        reason="the same sentence this many times is a wall, whatever varies inside it",
        change_condition="change it with the grouping rule in the UX surfaces asset, which quotes the same"
        " number",
        rerun_after='client/src/lib/__tests__/usabilityCheckRepeatedText.test.ts::"stays silent at the threshold, identical or not"',
        cannot_see="whether the rows under it are worth reading",
    ),
    _row(
        "LONG_LIST",
        "ts:client/src/lib/usabilityCheck.ts:LONG_LIST",
        unit="items",
        value_display="50",
        provenance_kind=ProvenanceKind.REASONED,
        reason="a list this long with no way to narrow it cannot be used, measured on the"
        " prod-shape scenario",
        change_condition="change it with the filter rule in the UX surfaces asset, which quotes the same"
        " number",
        rerun_after='client/src/lib/__tests__/usabilityCheck.test.ts::"flags a run of cards past the long-list threshold with no way to narrow it"',
        cannot_see="whether the filter a surface offers narrows by anything an operator asks for",
    ),
    _row(
        "TABULAR_ITEMS",
        "ts:client/src/lib/usabilityCheck.ts:TABULAR_ITEMS",
        unit="items",
        value_display="8",
        provenance_kind=ProvenanceKind.REASONED,
        reason="this many items sharing one shape are records, and records are rows",
        change_condition="change it with the list-versus-table rule in the UX surfaces asset, which quotes"
        " the same number",
        rerun_after='client/src/lib/__tests__/usabilityCheck.test.ts::"flags list items that all repeat a name and four attributes"',
        cannot_see="whether a table would answer the operator's question better than the list",
    ),
    _row(
        "TABULAR_FIELDS",
        "ts:client/src/lib/usabilityCheck.ts:TABULAR_FIELDS",
        unit="fields",
        value_display="5",
        provenance_kind=ProvenanceKind.REASONED,
        reason="a name and three short tags is still a list; a name and four attributes is a row",
        change_condition="change it with the list-versus-table rule in the UX surfaces asset, which quotes"
        " the same number",
        rerun_after='client/src/lib/__tests__/usabilityCheck.test.ts::"flags list items that all repeat a name and four attributes"',
        cannot_see="whether the fields it counted are the ones a reader compares across",
    ),
    _row(
        "FS_MICRO",
        "ts:client/src/index.css:--fs-micro",
        unit="px",
        value_display="11",
        provenance_kind=ProvenanceKind.MEASURED,
        reason="measured 2026-11-26 on this tree: tertiary text below this failed to read at all",
        change_condition="nothing goes below micro; change the scale in index.css, never a"
        " call site",
        rerun_after="server/tests/test_type_gate.py::test_the_token_definitions_themselves_pass",
        cannot_see="whether the text at this size is text anyone needs to read",
    ),
    _row(
        "FS_SMALL",
        "ts:client/src/index.css:--fs-small",
        unit="px",
        value_display="12",
        provenance_kind=ProvenanceKind.NOT_EVALUATED,
        change_condition="change the scale in index.css, never a call site",
        rerun_after="server/tests/test_type_gate.py::test_the_token_definitions_themselves_pass",
        cannot_see=NOT_EVALUATED_WORDS,
    ),
    _row(
        "FS_BODY",
        "ts:client/src/index.css:--fs-body",
        unit="px",
        value_display="13",
        provenance_kind=ProvenanceKind.NOT_EVALUATED,
        change_condition="change the scale in index.css, never a call site",
        rerun_after="server/tests/test_type_gate.py::test_the_token_definitions_themselves_pass",
        cannot_see=NOT_EVALUATED_WORDS,
    ),
    _row(
        "FS_LEAD",
        "ts:client/src/index.css:--fs-lead",
        unit="px",
        value_display="15",
        provenance_kind=ProvenanceKind.NOT_EVALUATED,
        change_condition="change the scale in index.css, never a call site",
        rerun_after="server/tests/test_type_gate.py::test_the_token_definitions_themselves_pass",
        cannot_see=NOT_EVALUATED_WORDS,
    ),
    _row(
        "FS_TITLE",
        "ts:client/src/index.css:--fs-title",
        unit="px",
        value_display="19",
        provenance_kind=ProvenanceKind.NOT_EVALUATED,
        change_condition="change the scale in index.css, never a call site",
        rerun_after="server/tests/test_type_gate.py::test_the_token_definitions_themselves_pass",
        cannot_see=NOT_EVALUATED_WORDS,
    ),
    _row(
        "FS_DISPLAY",
        "ts:client/src/index.css:--fs-display",
        unit="px",
        value_display="24",
        provenance_kind=ProvenanceKind.NOT_EVALUATED,
        change_condition="change the scale in index.css, never a call site",
        rerun_after="server/tests/test_type_gate.py::test_the_token_definitions_themselves_pass",
        cannot_see=NOT_EVALUATED_WORDS,
    ),
    # ----------------------------------------------------------------------
    # UNENFORCED — threshold-shaped numbers no constant in this tree enforces.
    # Registered with their provenance rather than invented a constant for.
    # ----------------------------------------------------------------------
    _row(
        "BASH_TOOL_TIMEOUT_MS",
        "none:the Bash tool's own ceiling is set by the agent harness, outside this repository",
        unit="ms",
        value_display="600000",
        provenance_kind=ProvenanceKind.EXTERNAL_SOURCE,
        source_url="https://docs.claude.com/en/docs/claude-code/settings",
        reason="",
        where="the Bash tool's settings, outside this repository",
        change_condition="it is not ours to change; a run that needs longer splits the command",
        rerun_after=_SCAN_TEST,
        cannot_see="whether a command that fits inside it was the right command",
    ),
    _row(
        "SKELETON_WAIT_MS",
        "none:no constant enforces it; it is the judgement a loading state is decided by",
        unit="ms",
        value_display="200",
        provenance_kind=ProvenanceKind.NOT_EVALUATED,
        where="nowhere in code: the UX surfaces asset states it as a judgement",
        change_condition="measure the wait on real data first; the number is a reading aid,"
        " not a gate",
        rerun_after=_SCAN_TEST,
        cannot_see=NOT_EVALUATED_WORDS,
    ),
    _row(
        "CARDS_AT_MOST",
        "none:no constant enforces it; the layout rule is read by a person, not a gate",
        unit="count",
        value_display="12",
        provenance_kind=ProvenanceKind.REASONED,
        reason="past a dozen summaries of equal weight the operator is reading a table",
        where="nowhere in code: the UX surfaces asset states it as a layout rule",
        change_condition="change it with the layout table in the UX surfaces asset, which is where it is read",
        rerun_after=_SCAN_TEST,
        cannot_see="whether the cards are summaries or records",
    ),
    _row(
        "ENTRANCE_DURATION_MS",
        "none:the range lives in @lore-eden/ui tokens/specs.ts, a different repository",
        unit="ms",
        value_display="600–800ms",
        provenance_kind=ProvenanceKind.NOT_EVALUATED,
        where="@lore-eden/ui tokens/specs.ts, outside this checkout",
        change_condition="change the token set in @lore-eden/ui; nothing here enforces the range",
        rerun_after=_SCAN_TEST,
        cannot_see=NOT_EVALUATED_WORDS,
    ),
    # The motion tokens. `client/src/index.css` declares them in SECONDS
    # (`--t-fast: 0.12s`) and every document quotes them in milliseconds, so
    # each row declares `ms` and the resolver converts through the registered
    # `("s", "ms")` pair in `resolve.SOURCE_UNIT_CONVERSIONS` — the same
    # declared-unit mechanism that matches `10 MB` against `10485760`. These
    # were `none:` rows until a resolver gap was mistaken for an absence: a
    # `var(--t-fast)` transition and `.lefthook/scripts/ts_motion_check.cjs`
    # both read the token, so a constant does enforce them, and holding the
    # value here let `--t-fast: 0.12s -> 0.5s` pass every check.
    _row(
        "T_FAST",
        "ts:client/src/index.css:--t-fast",
        unit="ms",
        value_display="120",
        provenance_kind=ProvenanceKind.EXTERNAL_SOURCE,
        source_url="https://github.com/laazer/lore-eden/blob/main/packages/ui/tokens/specs.ts",
        reason="",
        where="client/src/index.css --t-fast, mirrored from @lore-eden/ui tokens/specs.ts",
        change_condition="change the token set in @lore-eden/ui first; index.css mirrors it",
        rerun_after=_BLOCK_TEST,
        cannot_see="whether the motion at this duration reads as deliberate",
    ),
    _row(
        "T_MED",
        "ts:client/src/index.css:--t-med",
        unit="ms",
        value_display="200",
        provenance_kind=ProvenanceKind.EXTERNAL_SOURCE,
        source_url="https://github.com/laazer/lore-eden/blob/main/packages/ui/tokens/specs.ts",
        reason="",
        where="client/src/index.css --t-med, mirrored from @lore-eden/ui tokens/specs.ts",
        change_condition="change the token set in @lore-eden/ui first; index.css mirrors it",
        rerun_after=_BLOCK_TEST,
        cannot_see="whether the motion at this duration reads as deliberate",
    ),
    _row(
        "T_SLOW",
        "ts:client/src/index.css:--t-slow",
        unit="ms",
        value_display="300",
        provenance_kind=ProvenanceKind.EXTERNAL_SOURCE,
        source_url="https://github.com/laazer/lore-eden/blob/main/packages/ui/tokens/specs.ts",
        reason="",
        where="client/src/index.css --t-slow, mirrored from @lore-eden/ui tokens/specs.ts",
        change_condition="change the token set in @lore-eden/ui first; index.css mirrors it",
        rerun_after=_BLOCK_TEST,
        cannot_see="whether a panel needs the slowest step at all",
    ),
    _row(
        "T_STAGGER",
        "ts:client/src/index.css:--t-stagger",
        unit="ms",
        value_display="40",
        provenance_kind=ProvenanceKind.EXTERNAL_SOURCE,
        source_url="https://github.com/laazer/lore-eden/blob/main/packages/ui/tokens/specs.ts",
        reason="",
        where="client/src/index.css --t-stagger, mirrored from @lore-eden/ui tokens/specs.ts",
        change_condition="change the token set in @lore-eden/ui first; index.css mirrors it",
        rerun_after=_BLOCK_TEST,
        cannot_see="how long the whole sequence takes, which depends on the item count",
    ),
    _row(
        "STAGGER_SEQUENCE_MS",
        "none:no constant enforces the whole sequence's length; it is a judgement about the"
        " list, not a token",
        unit="ms",
        value_display="500",
        provenance_kind=ProvenanceKind.REASONED,
        reason="past this a list is animating rather than appearing",
        where="nowhere in code: the motion guidance states it as a judgement",
        change_condition="change it with the stagger token, since the two decide each other",
        rerun_after=_SCAN_TEST,
        cannot_see="how many items the list actually has",
    ),
    _row(
        "GIT_EXIT_CHECKOUT",
        "none:git's own exit code, not a constant of ours",
        unit="exit code",
        value_display="128",
        provenance_kind=ProvenanceKind.EXTERNAL_SOURCE,
        source_url="https://git-scm.com/docs/git#_exit_status",
        reason="",
        where="git itself, outside this repository",
        change_condition="never: git sets it",
        rerun_after=_SCAN_TEST,
        cannot_see="which of git's failures produced it",
    ),
    _row(
        "REVIEW_FINDING_BUDGET_PER_LANE",
        "python:server/loregarden/services/review_directive/catalog.py:FINDING_BUDGET",
        unit="count",
        value_display="5",
        provenance_kind=ProvenanceKind.MEASURED,
        reason="measured 2026-12-24 over 654 review-lane runs, from the `findings_recorded`"
        " payload on `domain_events` where type='OrchestratorDecision' (finding_bar.py:434)"
        " joined to agent_runs.agent_id: median/p90/max of 3/4/7 (architecture_reviewer,"
        " n=194), 2/3/5 (security_reviewer, n=180), 2/3/7 (visual_qa, n=175) and 1/2/5"
        " (static_qa, n=105), which puts five at or above p90 for every lane and binds 6 of"
        " the 654 runs (0.9%)",
        change_condition="raise it only against a measurement, taken the same way and dated,"
        " whose p90 is above it; lower it only when no lane's p90 reaches it. The unit is per"
        " lane per round, because review_relens re-runs a lens per round and a per-ticket"
        " budget could not be attributed to a lane",
        rerun_after="server/tests/test_review_directive_render.py::test_the_block_states_the_budget_as_a_number_once_resolved",
        cannot_see="findings_recorded counts findings that were RECORDED, not every finding a"
        " lane emitted — a lane that rejected outright is undercounted by this census",
    ),
)


def threshold_by_key(key: str) -> ThresholdSpec | None:
    """The row for ``key``, or None. One row per key; duplicates are a test failure."""
    return _BY_KEY.get(key)


_BY_KEY: dict[str, ThresholdSpec] = {spec.key: spec for spec in THRESHOLDS}


def locator_symbols() -> dict[str, str]:
    """``symbol -> key`` for every code locator, for attributing a quote to a row."""
    symbols: dict[str, str] = {}
    for spec in THRESHOLDS:
        if spec.locator.startswith("none:"):
            continue
        symbols[spec.locator.rsplit(":", 1)[-1]] = spec.key
    return symbols


def live_value(repo_root: Path, key: str):
    """The live value for ``key`` in its declared unit, resolved from the code."""
    from loregarden.services.thresholds.resolve import resolve_row

    spec = threshold_by_key(key)
    if spec is None:
        return None
    return resolve_row(Path(repo_root), spec)


__all__ = [
    "NOT_EVALUATED_WORDS",
    "THRESHOLDS",
    "ThresholdSpec",
    "live_value",
    "locator_symbols",
    "threshold_by_key",
]
