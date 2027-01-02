"""A job GitHub refused to run, and the one string that says why.

A GitHub Actions job that **never started** reports the same `conclusion:
FAILURE` as a job whose tests failed. `gh run view --job <id> --log-failed`
answers `log not found: <job id>` for it, so every reader saw FAILURE, found no
log, and cut again. The reason GitHub actually gives lives in the check run's
**annotations**, which nothing here ever read (laazer/loremaker PR #86, run
52408863062, 2026-12-28: *"The job was not started because recent account
payments have failed or your spending limit needs to be increased."*).

**Three conjuncts, each load-bearing.** A refusal is a job with no steps AND no
readable log AND at least one failure-level annotation. None of the three is
enough on its own, and each was checked against live GitHub on 2027-01-01:

* *No steps* is not the discriminator. `ActionsJob.died` already documents zero
  steps as a runner that never reached step 1, and #946 was ejected on exactly
  that and then landed with the same tree. Keying on it would spend that guard's
  single re-run (`merge_queue_failures.rerun_lost_checks`).
* *A failure-level annotation* is not the discriminator either. An ordinary
  pytest failure carries one of its own — `Process completed with exit code 1.`
  on loregarden check run 164609908741, fifteen steps and a readable log.
* *No readable log* is not the discriminator: five merge-queue ejections carry
  `run N is still in progress` and nothing else, on jobs that ran.

**The level, never the words.** The ticket records two distinct never-started
causes — ENOSPC on the scratch volume, and billing — so the verdict reads
`annotation_level`, never the message text. Only the inbox card's copy names
Billing & plans (`ci_refused_cards`).

**WARNING and NOTICE are dropped.** Three *passing* loregarden check runs carry
2, 1 and 11 annotations at those levels (Node 20 deprecation, an oxlint rule,
`Server tests reused`), so an unfiltered read would put lint warnings into every
CI brief.

**A failed read is silence, not a verdict.** `failure_annotations` raises rather
than returning `[]`, so "GitHub published none" and "GitHub could not be asked"
stay distinguishable. Turning a GitHub hiccup into a never-started verdict would
turn it into a verdict no path retries.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path

from loregarden.services.actions_jobs import ActionsJob
from loregarden.services.github_pr_listing import GitHubReadError, read_gh
from pydantic import BaseModel, ConfigDict, TypeAdapter, ValidationError

logger = logging.getLogger(__name__)

#: Same budget as every other `gh` read on the CI path.
GH_TIMEOUT_SECONDS = 30
#: The only annotation level this module reads. GitHub's own word for "this is
#: why the check is red", as against its advice (WARNING) and its notes (NOTICE).
FAILURE_LEVEL = "failure"


class GhAnnotation(BaseModel):
    """One check-run annotation, as far as reading GitHub's reason needs it."""

    model_config = ConfigDict(extra="ignore")

    #: `failure`, `warning` or `notice`. Required: an answer that does not carry
    #: it is not an annotations page, and defaulting it would read as a level.
    annotation_level: str
    message: str = ""


_ANNOTATIONS = TypeAdapter(list[GhAnnotation])


def failure_annotations(repo_root: Path, job_id: str) -> list[str]:
    """The failure-level annotation messages GitHub published for a check run.

    One REST read of the first page only: the refusal is a single annotation and
    the failure-level set is tiny, so pagination would buy nothing and cost a
    read per failing commit.

    The check-run id the annotations endpoint wants is the job id the check's
    `details_url` already names (`ci_checks.actions_job_id`) — verified against
    this endpoint and six check runs in two repositories, which is why no second
    source for it is selected in GraphQL.

    Raises `GitHubReadError` when GitHub could not be asked or did not answer
    with a list of annotations.
    """
    raw = read_gh(
        repo_root,
        ["api", f"repos/{{owner}}/{{repo}}/check-runs/{job_id}/annotations"],
        GH_TIMEOUT_SECONDS,
    )
    try:
        annotations = _ANNOTATIONS.validate_json(raw or "[]")
    except ValidationError as exc:
        raise GitHubReadError(f"unreadable annotations for job {job_id}: {exc}") from exc
    return [
        annotation.message.strip()
        for annotation in annotations
        if annotation.annotation_level == FAILURE_LEVEL and annotation.message.strip()
    ]


def actions_job(repo_root: Path, job_id: str) -> ActionsJob:
    """The Actions job GitHub reports for ``job_id``.

    One reader for this endpoint: `merge_queue_github.failed_job` and
    `ci_checks.refused_checks` both need the steps, and two parsers of one
    payload is two things to keep agreeing.

    Raises `GitHubReadError` when GitHub could not be asked or answered with
    something this cannot read.
    """
    raw = read_gh(
        repo_root,
        ["api", f"repos/{{owner}}/{{repo}}/actions/jobs/{job_id}"],
        GH_TIMEOUT_SECONDS,
    )
    try:
        return ActionsJob.model_validate_json(raw)
    except ValidationError as exc:
        raise GitHubReadError(f"unreadable job {job_id}: {exc}") from exc


def refused_by_github(job: ActionsJob | None, *, log: str, messages: Sequence[str]) -> bool:
    """Whether GitHub refused to run ``job``, rather than running it and failing.

    All three conjuncts, each with a test of its own (see the module docstring).
    ``job`` is None for a check with no Actions job at all, which decides
    nothing. Reads its arguments and consumes none of them.
    """
    if job is None:
        return False
    if job.steps:
        return False
    if log.strip():
        # Contradictory input: believe the log. Something ran and said something.
        return False
    return any(message.strip() for message in messages)


def owner_is_organization(repo_root: Path, owner: str, repo: str) -> bool:
    """Whether ``owner/repo`` is owned by an organization, for the billing link.

    A user's Actions billing lives at /settings/billing and an organization's at
    /organizations/<owner>/settings/billing, so the card cannot name the right
    page without asking. One read per never-started verdict, not per poll.

    False when GitHub cannot be asked: the card then links the user form and
    names the owner, which is wrong for an org but still reaches a page that
    says where to go. Silence here must not cost the card its link.
    """
    try:
        raw = read_gh(
            repo_root,
            ["api", f"repos/{owner}/{repo}", "--jq", ".owner.type"],
            GH_TIMEOUT_SECONDS,
        )
    except GitHubReadError as exc:
        logger.warning(
            "Could not read whether %s/%s is an organization; linking the user billing page "
            "and naming the owner instead: %s",
            owner,
            repo,
            exc,
        )
        return False
    return raw.strip().strip('"') == "Organization"
