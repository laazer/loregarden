"""Skip a workspace's nightly canary when it could only repeat its last pass.

The rule, for one workspace and tonight's fingerprint (`canary_fingerprint`):

- The latest canary that reached a verdict (passed or failed; a missed or
  skipped night is no verdict) must have **passed**. After a failure the canary
  runs every night until one passes, whatever changed.
- That pass must carry a fingerprint equal to tonight's. A row written before
  fingerprints, or one whose inputs could not be read, carries none and is
  never a reason to skip.
- It must be fewer than `nightly_canary_max_skip_days` nights old. An
  unchanged workspace still runs that often, because the fingerprint cannot
  see everything (its module docstring lists what it misses).

A skipped night is a row like any other, status SKIPPED, with the pass it rests
on in its cause and no cost, so the history and the doctor show it accounted
for rather than missed.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

from loregarden.config import settings
from loregarden.models.domain import CanaryStatus, Workspace, WorkspaceCanaryRun
from loregarden.services.canary_fingerprint import (
    FingerprintUnavailable,
    changed_inputs,
    pipeline_fingerprint,
)
from loregarden.services.orchestration_profile import OrchestrationProfile
from sqlmodel import Session, col, select

logger = logging.getLogger(__name__)

#: Outcomes that say whether the workspace's pipeline worked.
_VERDICTS = (CanaryStatus.PASSED, CanaryStatus.FAILED)


def last_verdict(session: Session, workspace: Workspace, night: str) -> WorkspaceCanaryRun | None:
    """The workspace's latest passed or failed canary before ``night``."""
    return session.exec(
        select(WorkspaceCanaryRun)
        .where(
            WorkspaceCanaryRun.workspace_id == workspace.id,
            col(WorkspaceCanaryRun.status).in_(_VERDICTS),
            WorkspaceCanaryRun.night < night,
        )
        .order_by(col(WorkspaceCanaryRun.night).desc())
    ).first()


def skip_reason(session: Session, workspace: Workspace, night: str, fingerprint: str) -> str:
    """Why ``night`` need not run, or "" when it must."""
    last = last_verdict(session, workspace, night)
    if last is None or last.status is not CanaryStatus.PASSED or not last.input_fingerprint:
        return ""
    limit = settings.nightly_canary_max_skip_days
    passed_on = date.fromisoformat(last.night)
    if (date.fromisoformat(night) - passed_on).days >= limit:
        return ""
    if changed_inputs(last.input_fingerprint, fingerprint):
        return ""
    return (
        f"Not run: {workspace.slug}'s pipeline inputs (build, workspace settings, profile, "
        f"workflow, agents, skills, gate scripts, common assets, canary model) are unchanged "
        f"since the {last.night} canary passed. It runs on "
        f"{(passed_on + timedelta(days=limit)).isoformat()} at the latest, or sooner if one changes."
    )


def skip_if_unchanged(
    session: Session, workspace: Workspace, profile: OrchestrationProfile, run: WorkspaceCanaryRun
) -> bool:
    """Stamp ``run`` with tonight's fingerprint; record it SKIPPED and return True when it may be.

    False means run the canary: its inputs changed, the last verdict was not a
    recent pass, or the inputs could not be read (logged, and the row keeps no
    fingerprint, so it is never a reason to skip a later night either).
    """
    try:
        fingerprint = pipeline_fingerprint(session, workspace, profile)
    except FingerprintUnavailable as exc:
        logger.warning(
            "Nightly canary for %s runs in full: its inputs could not be fingerprinted: %s",
            workspace.slug,
            exc,
        )
        return False
    run.input_fingerprint = fingerprint
    reason = skip_reason(session, workspace, run.night, fingerprint)
    if reason:
        run.status = CanaryStatus.SKIPPED
        run.cause = reason
        run.finished_at = run.started_at
        run.total_tokens = 0
        run.wall_seconds = 0.0
    session.add(run)
    session.commit()
    if reason:
        logger.info("Nightly canary for %s skipped (%s): %s", workspace.slug, run.night, reason)
        return True
    last = last_verdict(session, workspace, run.night)
    if last is not None and last.input_fingerprint:
        logger.info(
            "Nightly canary for %s runs (%s); changed since %s: %s",
            workspace.slug,
            run.night,
            last.night,
            ", ".join(changed_inputs(last.input_fingerprint, fingerprint))
            or f"nothing, but that canary {last.status.value} or is past the skip bound",
        )
    return False


__all__ = ["last_verdict", "skip_if_unchanged", "skip_reason"]
