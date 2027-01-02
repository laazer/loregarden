"""Transition-gate and CI vocabularies: how a gate ended, whose fault a failure
is, what tried to fix it first, and why a handoff went unjudged."""

from enum import Enum, StrEnum


class GateFaultAttribution(StrEnum):
    """Whose problem a failing transition gate describes.

    The orchestrator's only vocabulary for a stage that did not advance was
    "the agent needs rework", which sent eight of nine faults on the blobert
    milestone 14 run to the participant least able to fix them. The clearest
    case: a worktree-scoped gate failed on a file belonging to a different
    ticket that had never been committed, and the implementer was rerouted
    three times to explain it could not act.

    UNKNOWN is not a failure of the classifier, it is the honest answer most of
    the time — 91% of succeeded runs record no changed paths, so the ticket's
    own side of the comparison is frequently empty. It routes exactly as today,
    which keeps a failure to classify costing nothing beyond the status quo.
    """

    #: The gate named at least one path this ticket's runs touched.
    TICKET = "ticket"
    #: The gate named paths, none of them this ticket's. Somebody else's code.
    FOREIGN = "foreign"
    #: Not enough information to say — no recorded paths for the ticket, or no
    #: paths extractable from the gate output.
    UNKNOWN = "unknown"


class GateOutcome(str, Enum):
    """How a transition-gate evaluation ended.

    ``UNAVAILABLE`` is the one that earns its keep. A gate that timed out or
    whose command is not on PATH used to be reported as ``FAILED``, which is
    what the orchestrator hands to the stage's own agent to fix — so a hung
    `npx` in a worktree with no node_modules cost 300s, then an autofix pass,
    then a whole agent re-run of a stage that had already passed, and round
    again. No agent can install a toolchain it cannot see. "Could not run" is a
    fact about the machine and goes straight to a human.

    The same four states, spelled for the hooks and CI scripts that cannot
    import this module, are `.lefthook/scripts/check_outcome.py`
    (``CheckOutcome`` plus ``EX_UNAVAILABLE``). A pointer, not a copy: this
    enum is the richer vocabulary and stays the one the control plane stores.
    """

    PASSED = "passed"
    SKIPPED = "skipped"
    DISABLED = "disabled"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"
    #: Ran past its timeout. Like UNAVAILABLE it reached no verdict and goes to
    #: a person, not an agent; unlike it, the tool exists and may only be slow
    #: on a loaded host, so the runner retries it once and names the load.
    TIMEOUT = "timeout"

    @property
    def reached_no_verdict(self) -> bool:
        """The gate could not say pass or fail: it never ran, or never finished."""
        return self in (GateOutcome.UNAVAILABLE, GateOutcome.TIMEOUT)


class TransitionScriptVerdict(str, Enum):
    """What a workspace's transition-gate script said about one stage edge.

    `UNMODELED` is the one that matters: the script rejected the edge's *name*
    ("invalid choice", "unknown transition"), so none of its gates ran for that
    edge and the evaluation passes anyway. A stage renamed or added in the
    workflow builder turns every edge the script keys by name into this, which
    is how blob-sprite-studio-185's lint gate stopped running with nothing
    saying so (lg-milestone-that-2831). It is recorded on the gate evaluation
    rather than only logged, so the edge stays findable and the builder can warn.
    """

    #: The workspace has no transition script.
    NOT_CONFIGURED = "not_configured"
    #: The script accepted the edge and ran its gates (passed or failed).
    MODELED = "modeled"
    #: The script rejected the edge's name; none of its gates ran.
    UNMODELED = "unmodeled"


class GateFixTier(str, Enum):
    """What, if anything, had already tried to fix a gate before it was evaluated.

    Without this, a passing gate cannot say why it passed. The recovery path has
    two tiers — mechanical fixers, then a bounded agent retry — and an evaluation
    recorded no differently from a first-time pass makes both unmeasurable: you
    cannot tell whether `autofix_commands` earns its keep, and "failed once and
    got fixed" reads the same as "passed on the first try"
    (lg-workflow-integrity-683).

    ``NONE`` is the honest default for an evaluation that ran before any fixer,
    which is most of them. It does not mean "nothing could have fixed it".
    """

    #: The first evaluation of this transition — nothing has tried yet.
    NONE = "none"
    #: Re-evaluated after `profile.gates.autofix_commands` ran. No agent involved.
    MECHANICAL = "mechanical"
    #: Re-evaluated after the stage's own agent was handed the failure.
    AGENT = "agent"


class CIStatus(str, Enum):
    PENDING = "pending"
    PASSING = "passing"
    FAILING = "failing"
    PARTIAL = "partial"
    SKIPPED = "skipped"
    #: GitHub refused to run the jobs: every failing check completed with no
    #: steps and a failure-level annotation saying why (`ci_never_started`).
    #: Not evidence about the code, and not a flake either — no retry can pass
    #: it, so every retry path refuses it rather than cutting again.
    NEVER_STARTED = "never_started"


class AutoFixStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    #: Not dispatched, and why is in `result_summary`. Not charged to the budget.
    REFUSED = "refused"


class HandoffGateSkip(StrEnum):
    """Why a handoff was not judged by the workspace's gate.

    The distinction is whether the absence is *structural* or *operational*.
    A workspace with no gate module has no catalog to violate, so a handoff
    there is legitimately unvalidated and stands. A gate that timed out,
    crashed, or printed something unreadable is a gate that was supposed to
    judge this handoff and did not — and storing it anyway makes "nobody
    checked" indistinguishable from "checked and fine", which is the shape
    every vacuous pass in this repo has.

    Collapsing the four into one permissive result is what 134 filed.
    """

    #: No gate module in this workspace. Structural: stays permissive.
    ABSENT = "absent"
    #: The gate ran past its timeout. Operational: fails closed.
    TIMED_OUT = "timed_out"
    #: The gate exited 0 but printed something that is not its result.
    UNPARSEABLE = "unparseable"
    #: The gate exited non-zero, or printed nothing at all.
    ERRORED = "errored"
