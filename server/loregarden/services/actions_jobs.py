"""What GitHub reports about one Actions job and the run it belongs to.

These three shapes are read by everything that judges a failed check: the merge
queue (`merge_queue_failures`, `merge_queue_github`, `merge_queue_gate`) and the
never-started classifier (`ci_never_started`). They live here, with no imports
of their own, so both of those can read a job without importing each other.
"""

from __future__ import annotations

from pydantic import BaseModel

#: The step of a job that only gathers other jobs' results, in our workflows.
GATHER_STEP = "All required jobs passed"


class JobStep(BaseModel):
    name: str
    status: str
    #: Null until the step ends.
    conclusion: str | None = None


class ActionsJob(BaseModel):
    """One GitHub Actions job, as far as judging its failure needs it."""

    run_id: int
    run_attempt: int
    steps: list[JobStep]

    @property
    def died(self) -> bool:
        """Whether the job ended with a step still open: nothing reported its end.

        A step that fails, is skipped or is cancelled is COMPLETED either way,
        so an open one in a finished job means the runner went away under it.
        No steps at all is a job that never reached a runner's first step.

        True of both never-started sub-cases: a runner that died before step 1
        and a job GitHub refused outright. What separates those is the
        failure-level annotation, not this (`ci_never_started`).
        """
        return not self.steps or any(
            step.status != "completed"  # py-org: allow-string
            for step in self.steps
        )

    @property
    def gathers(self) -> bool:
        """Whether all that failed here is the step reporting other jobs' results."""
        failed = {
            step.name
            for step in self.steps
            if step.conclusion == "failure"  # py-org: allow-string
        }
        return failed == {GATHER_STEP}


class ActionsRun(BaseModel):
    """One GitHub Actions run: which attempt it is on, and whether that has ended."""

    run_attempt: int
    status: str

    @property
    def finished(self) -> bool:
        return self.status == "completed"  # py-org: allow-string
