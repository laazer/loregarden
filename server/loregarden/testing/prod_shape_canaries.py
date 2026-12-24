"""The scenario's nightly canaries: the Workspaces table's Canary column and a dashboard's Canary section.

**Measured 2026-12-09 (live, read-only):** 21 rows over 4 nights (12-06 to
12-09), one per active workspace per night plus one archived workspace's. Of
the 20 active, 9 passed and 11 failed: 5 at a named stage (review, implement,
verify, ac_gate twice), 5 by timeout at a person's gate (`gate`, `ui-design`),
1 at the readiness check. A failure's cause ran 39-199 characters; a pass has
none. Runs per canary 0-19, tokens 1.7M-12.0M (none recorded for a readiness
refusal), wall time 23 min to 9 h 8 min. No canary was running and none was
missed. Every failed night's ticket had been purged by hand that afternoon, and
every pass purges its own, so live links none; the scenario keeps loregarden's
latest failure's ticket, the state the code leaves it in, so the link is drawn.

The scenario models four of those workspaces (loregarden, blobert, lore-eden,
loremaker) and draws their 4 measured nights as measured; tinkercg is left
out, since an empty extra workspace adds monitor findings production does not
have, and its readiness refusal is covered by the column's own tests. loregarden alone also carries the
26 nights before them, so the dashboard's 30-night read and the table's
7-night cap both meet more rows than they show; those repeat the measured
nights' mix in order. Re-measure once a month of real nights exists.

Split from `prod_shape` (near its size cap); `build_prod_shape` calls it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime, timedelta

from sqlmodel import Session

from loregarden.models.domain import (
    CanaryFailurePoint,
    CanaryStatus,
    WorkspaceCanaryRun,
)

MEASURED = "2026-12-09"
#: The last measured night; the scenario's nights end here, so recordings are stable.
LAST_NIGHT = date(2026, 12, 9)
#: Nights before the measured four, on the busy workspace only.
EARLIER_NIGHTS = 26
#: The UTC hour the canary starts (the default `nightly_canary_utc_hour`).
START_HOUR = 7

_PASS = (CanaryStatus.PASSED, CanaryFailurePoint.NONE, "", "")
_GATE_TIMEOUT = (
    CanaryStatus.FAILED,
    CanaryFailurePoint.TIMEOUT,
    "gate",
    "still awaiting at `gate` after 8 hours.",
)

#: (status, failed_at, failed_stage, cause, runs, tokens, wall seconds), oldest night first.
Night = tuple[CanaryStatus, CanaryFailurePoint, str, str, int, int | None, int]

MEASURED_NIGHTS: dict[str, list[Night]] = {
    "loregarden": [
        (
            CanaryStatus.FAILED,
            CanaryFailurePoint.STAGE,
            "review",
            "Two reviewers passed and the security reviewer rejected on a criterion the canary "
            "ticket does not carry; the stage blocked with no unmet criterion named, so it did "
            "not reroute.",
            12,
            10_287_978,
            1394,
        ),
        (*_PASS, 13, 12_019_653, 8255),
        (*_PASS, 12, 5_356_018, 5887),
        (
            CanaryStatus.FAILED,
            CanaryFailurePoint.STAGE,
            "implement",
            "Implementation is complete and verified (two files, exactly the lines the spec "
            "names), but the handoff gate refused work left for the orchestrator's commit, so "
            "the stage blocked.",
            8,
            11_636_086,
            1740,
        ),
    ],
    "blobert": [
        (
            CanaryStatus.FAILED,
            CanaryFailurePoint.STAGE,
            "verify",
            "The verifier found no evidence artifact for the second criterion.",
            16,
            6_348_571,
            1460,
        ),
        (
            CanaryStatus.FAILED,
            CanaryFailurePoint.TIMEOUT,
            "ui-design",
            "still awaiting at `ui-design` after 8 hours.",
            4,
            1_720_142,
            32859,
        ),
        (
            CanaryStatus.FAILED,
            CanaryFailurePoint.STAGE,
            "ac_gate",
            "Both criteria validate independently at the commit, but the Loregarden CLI cannot "
            "write the database from this run's sandbox: every gate write failed with 'attempt "
            "to write a readonly database'.",
            19,
            8_136_580,
            5887,
        ),
        (
            CanaryStatus.FAILED,
            CanaryFailurePoint.STAGE,
            "ac_gate",
            "All product criteria have local evidence, but the Loregarden control plane is read "
            "only from this run: the criterion settlements could not be recorded, so the gate "
            "cannot pass.",
            16,
            8_097_305,
            1674,
        ),
    ],
    "lore-eden": [
        (*_PASS, 9, 8_336_949, 1802),
        (*_PASS, 9, 6_024_671, 1478),
        (*_PASS, 9, 9_035_635, 15057),
        (*_PASS, 10, 8_986_134, 1543),
    ],
    "loremaker": [
        (*_PASS, 12, 3_742_161, 16495),
        (*_GATE_TIMEOUT, 12, 5_852_071, 32858),
        (*_PASS, 12, 3_596_570, 19853),
        (*_GATE_TIMEOUT, 12, 4_245_619, 28829),
    ],
}

#: The workspace whose latest failure keeps its ticket, so the link is drawn.
KEPT_TICKET_WORKSPACE = "loregarden"


def _night_dates(count: int) -> list[date]:
    return [LAST_NIGHT - timedelta(days=count - 1 - i) for i in range(count)]


def add_canary_shape(
    session: Session,
    workspace_ids: dict[str, str],
    kept_ticket: tuple[str, str],
    shape_id: Callable[[str, int | str], str],
) -> int:
    """Write each workspace's canary nights. ``kept_ticket`` is (id, external id) of
    a live scenario ticket that loregarden's latest failure keeps. Returns rows written."""
    written = 0
    for slug, measured in MEASURED_NIGHTS.items():
        nights = measured
        if slug == KEPT_TICKET_WORKSPACE:
            nights = [measured[i % len(measured)] for i in range(EARLIER_NIGHTS)] + measured
        dates = _night_dates(len(nights))
        latest_failure = max(
            (i for i, n in enumerate(nights) if n[0] is CanaryStatus.FAILED), default=None
        )
        for i, (night, values) in enumerate(zip(dates, nights, strict=True)):
            status, failed_at, stage, cause, runs, tokens, wall = values
            started = datetime(night.year, night.month, night.day, START_HOUR)
            keeps = slug == KEPT_TICKET_WORKSPACE and i == latest_failure
            # A merge on the shape's fixed id: building twice updates, never duplicates.
            session.merge(
                WorkspaceCanaryRun(
                    id=shape_id(f"canary-{slug}", i),
                    workspace_id=workspace_ids[slug],
                    night=night.isoformat(),
                    status=status,
                    failed_at=failed_at,
                    failed_stage=stage,
                    cause=cause,
                    # A purged ticket's id names nothing; a kept one names a live ticket.
                    canary_ticket_id=kept_ticket[0]
                    if keeps
                    else shape_id(f"canary-ticket-{slug}", i),
                    canary_ticket_external_id=(
                        kept_ticket[1] if keeps else f"{slug}-nightly-canary-{i + 1}"
                    ),
                    runs=runs,
                    measured_runs=runs if tokens is not None else 0,
                    total_tokens=tokens,
                    wall_seconds=float(wall),
                    started_at=started,
                    finished_at=started + timedelta(seconds=wall),
                    purged_at=None if keeps else started + timedelta(seconds=wall, hours=1),
                )
            )
            written += 1
    session.commit()
    return written
