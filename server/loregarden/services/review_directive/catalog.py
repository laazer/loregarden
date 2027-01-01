"""What the review directive is allowed to say, declared once.

Every sentence a reviewer reads comes from a row here. Nothing in the renderer
writes prose about a gate, a severity tier or a risk class, so a gate that
changes meaning is edited in one place and the drift check (`inventory`) is what
notices when the repo's real gate list moves out from under it.

Three rules this file is shaped around:

- **A row that silences a lane must say what its gate cannot see.** `covers`
  and `does_not_cover` are both required. A row reading only
  "`py_silent_except_check.py` — swallowed exceptions" tells a reviewer not to
  report the swallow AND not to report a false `silent-ok:` reason, which
  `code_review_rules_v1.md` §*Waivers are claims* grades **Critical**. Every
  waiver-shape gate says so in its own `does_not_cover`.
- **Silence has two reasons and they are not interchangeable.** `COVERAGE` is
  "a machine already asserts this"; `SCOPE` is "someone else owns it". A scope
  exclusion read as a coverage claim is a gap nobody is looking at, so the
  reason is a required field and the two render under different headings.
- **The budget is a threshold row, not a literal.** `FINDING_BUDGET` is what
  `REVIEW_FINDING_BUDGET_PER_LANE` resolves to; the prose quotes it through the
  placeholder so there is one copy of the number.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

#: Findings one review lane is asked to spend per round. Measured off
#: `findings_recorded` on `domain_events` (`type='OrchestratorDecision'`) joined
#: to `agent_runs.agent_id` over 654 review-lane runs: five is at or above p90
#: for all four lanes and binds 6 of them. Registered as
#: `REVIEW_FINDING_BUDGET_PER_LANE`; quoted through the placeholder, never typed
#: into prose.
FINDING_BUDGET = 5


class GateOrigin(StrEnum):
    """Which gate list a row belongs to.

    `DISPATCHER` rows run in every workspace (`workspace-gates.sh`);
    `LOREGARDEN` rows are this repository's own pre-commit jobs. Rendering the
    second set into another workspace's directive would name gates it does not
    run.
    """

    DISPATCHER = "dispatcher"
    LOREGARDEN = "loregarden"


class SilenceReason(StrEnum):
    """Why a reviewer is asked not to report something."""

    #: A deterministic gate already asserts it.
    COVERAGE = "coverage"
    #: Someone else owns it. Not a claim that anything checks it.
    SCOPE = "scope"


@dataclass(frozen=True)
class GateCoverage:
    """One gate, what it asserts, and what it leaves to a person.

    `gate_key` is the name the gate is known by in its own list — a checker's
    filename for a dispatcher gate, a job name for a lefthook job — so the drift
    check and the enforcement follow-up can both join on it.
    """

    gate_key: str
    script: str
    origin: GateOrigin
    covers: str
    does_not_cover: str
    #: The review lanes at risk of spending a finding on what this gate asserts.
    #: Empty means no lane is: the gate still has a row, because the drift check
    #: compares the whole inventory, but no directive names it.
    lanes: tuple[str, ...] = ()


@dataclass(frozen=True)
class SeverityRow:
    """One tier of `code_review_rules_v1.md`, mapped onto the report shape.

    `blocking` and the field names are `stage_report.Finding`'s own vocabulary.
    There is no third severity scale: `finding_bar.admitted()` arbitrates on
    `blocking`, and a rival enum would be a second answer to one question.

    The RELATION between the fields is part of the row, not something a renderer
    can read off a flat tuple. `trigger`, `path` and `impact` are all required;
    `test` and `judgment` are one-of - `judgment` exists for the finding no test
    can show, so demanding both demands the impossible half the time. A renderer
    joining one tuple with commas prints five required parts, which is not what
    `code_review_rules_v1.md`'s own table says.
    """

    repo_tier: str
    reported: bool
    blocking: bool
    #: Every one of these is required on a finding of this tier.
    required_fields: tuple[str, ...]
    rule: str
    #: Exactly one of these is required. Empty for a tier with no choice to make.
    one_of_fields: tuple[str, ...] = ()

    @property
    def report_fields(self) -> tuple[str, ...]:
        """Every `Finding` field this tier names, the relation discarded.

        For the drift check that no tier names a field `Finding` does not have.
        Do not render from this: the flattening is what the relation exists to
        survive.
        """
        return self.required_fields + self.one_of_fields

    def describe_shape(self) -> str:
        """How this tier is reported, with the one-of relation kept."""
        if not self.reported:
            return "**not reported at all**"
        parts = ", ".join(f"`{name}`" for name in self.required_fields)
        if self.one_of_fields:
            choice = " or ".join(f"`{name}`" for name in self.one_of_fields)
            parts = f"{parts}, and {choice}" if parts else choice
        shape = f"`blocking: {str(self.blocking).lower()}`"
        return f"{shape} with {parts}" if parts else shape


@dataclass(frozen=True)
class ScopeExclusion:
    """Something a reviewer is asked not to report, and why.

    `reason` has no default on purpose: a `SilenceReason` with a default is one
    nobody ever sets, and the whole point of the field is that each silence is
    labelled.
    """

    subject: str
    reason: SilenceReason
    authority: str
    note: str = ""


@dataclass(frozen=True)
class RiskClass:
    """A risk the diff can carry, and the document that adjudicates it.

    `triggers` are repo-relative prefixes matched by
    `agent_scope.is_path_in_scope` — a path equal to a prefix or under it. No
    globs and no leading slash: either matches nothing, silently.
    """

    name: str
    triggers: tuple[str, ...]
    authority: str
    lanes: tuple[str, ...]
    why_a_machine_cannot_see_it: str


#: The one sentence every waiver-shape gate's `does_not_cover` ends with. A gate
#: can see that a marker is there and that its reason is a sentence; whether the
#: sentence is TRUE is the reviewer's, and `code_review_rules_v1.md` §*Waivers
#: are claims* grades a false `silent-ok:` Critical and a false `ux-ok:` High.
_WAIVER_BLIND = "its marker's shape, never whether the reason is true (§Waivers are claims)"

#: A pre-commit job that runs one of the nine dispatcher checkers. The row
#: exists because the drift check compares the whole inventory; it carries no
#: lane, because the dispatcher row for the same checker already says what it
#: asserts and two rows would spend the same characters twice.
#: What a Python-only gate leaves untouched, in the row's own words. Five rows
#: render into a lane from a `checks` job whose glob can only ever select
#: `*.py`; a language-neutral sentence on one of them tells the lane a
#: deterministic gate asserts a subject the gate never opens. Kept as a suffix
#: rather than a separate field so `does_not_cover` stays the one sentence the
#: renderer prints and R6's test keeps reading the text a reviewer sees.
_PY_ONLY = "and nothing outside Python (the glob selects `*.py`)"

_SAME_CHECKER_COVERS = "the dispatcher checker of the same name, on staged files"
_SAME_CHECKER_BLIND = (
    "nothing the dispatcher row above does not already leave to a person; one checker, two "
    "invocations"
)

ARCH = "architecture_reviewer"
SEC = "security_reviewer"
QA = "static_qa"
VIS = "visual_qa"

#: Gates whose verdict rests on a waiver a person wrote. Held as gate keys so
#: `test_review_directive_catalog.py` can prove every one is in the catalog.
WAIVER_SHAPE_GATES = frozenset(
    {
        "py_silent_except_check.py",
        "py_organization_check.py",
        "py_ceiling_marker_check.py",
        "ts_no_silent_failures_check.cjs",
        "ts_ux_states_check.cjs",
        "ts-theme",
        "ts-type",
        "ts-motion",
    }
)


def _dispatcher(
    gate_key: str, covers: str, does_not_cover: str, lanes: tuple[str, ...] = ()
) -> GateCoverage:
    return GateCoverage(
        gate_key=gate_key,
        script=gate_key,
        origin=GateOrigin.DISPATCHER,
        covers=covers,
        does_not_cover=does_not_cover,
        lanes=lanes,
    )


def _job(
    gate_key: str,
    script: str,
    covers: str,
    does_not_cover: str,
    lanes: tuple[str, ...] = (),
) -> GateCoverage:
    return GateCoverage(
        gate_key=gate_key,
        script=script,
        origin=GateOrigin.LOREGARDEN,
        covers=covers,
        does_not_cover=does_not_cover,
        lanes=lanes,
    )


#: Every gate the repo runs, in the order its own list names them: the nine
#: `workspace-gates.sh` checkers, then the pre-commit `checks` jobs. A job that
#: runs one of those nine checkers carries no lane — the dispatcher row above it
#: already tells the lane what it asserts, and two rows for one checker would
#: spend the same characters twice in the same block.
GATE_COVERAGE: tuple[GateCoverage, ...] = (
    _dispatcher(
        "py_organization_check.py",
        "file and class size, module placement, DRY",
        _WAIVER_BLIND,
        (ARCH,),
    ),
    _dispatcher(
        "py_silent_except_check.py",
        "swallowed exceptions and success-shaped returns",
        _WAIVER_BLIND,
        (ARCH,),
    ),
    _dispatcher(
        "py_ceiling_marker_check.py",
        "the shape of a `# ceiling:` marker and its upgrade",
        _WAIVER_BLIND,
        (ARCH,),
    ),
    _dispatcher(
        "py_clone_check.py",
        "Python copied from elsewhere in the source root (jscpd)",
        "a duplicate under six lines, or one idea implemented twice in different words",
        (ARCH,),
    ),
    _dispatcher(
        "md_report_check.py",
        "a new report-shaped `.md` outside the doc directories",
        "whether a report that belongs in an artifact was written at all",
        (QA,),
    ),
    _dispatcher(
        "ts_organization_check.cjs",
        "client file size, component placement, duplication",
        "whether a component belongs in this feature at all",
        (ARCH,),
    ),
    _dispatcher(
        "ts_no_silent_failures_check.cjs",
        "swallowed rejections and discarded results in the client",
        _WAIVER_BLIND,
        (ARCH,),
    ),
    _dispatcher(
        "ts_ux_states_check.cjs",
        "empty and error states (the shared ones), reachable controls, forms in a `ModalShell`, "
        "no log or raw failure text on the page",
        _WAIVER_BLIND,
        (VIS,),
    ),
    _dispatcher(
        "ts_duplicate_block_check.py",
        "a client block already in the block catalog",
        "a block duplicated in substance under a different name",
        (ARCH,),
    ),
    _job(
        "registry-checks",
        "registry-checks.sh",
        "whole-tree registration rules (a new X registered in Y)",
        "whether the thing registered is correct",
        (QA,),
    ),
    _job(
        "threshold-docs",
        "scripts/generate_threshold_docs.py --check",
        "generated threshold blocks are present, well-formed, and current",
        "whether the generated values are semantically correct",
        (QA,),
    ),
    _job(
        "py-review",
        "py-review.sh",
        "ruff lint and import order on staged Python",
        "anything ruff has no rule for",
        (QA,),
    ),
    _job(
        "py-pylint",
        "py-pylint.sh",
        "pylint too-many-statements on staged Python",
        "a short function that does several unrelated things",
        (QA,),
    ),
    _job(
        "py-complexity",
        "py-complexity.sh",
        "ruff C901 McCabe complexity",
        f"complexity spread across cooperating functions, {_PY_ONLY}",
        (ARCH,),
    ),
    _job(
        "py-organization",
        "py_organization_check.py",
        _SAME_CHECKER_COVERS,
        _SAME_CHECKER_BLIND,
    ),
    _job(
        "py-defensive-normalization",
        "detect-defensive-normalization.sh",
        "re-normalizing a value already normalized at the boundary",
        f"whether the boundary normalizes it at all, {_PY_ONLY}",
        (QA,),
    ),
    _job(
        "py-silent-except",
        "py_silent_except_check.py",
        _SAME_CHECKER_COVERS,
        _SAME_CHECKER_BLIND,
    ),
    _job(
        "py-ceiling-marker",
        "py_ceiling_marker_check.py",
        _SAME_CHECKER_COVERS,
        _SAME_CHECKER_BLIND,
    ),
    _job(
        "md-report",
        "md_report_check.py",
        _SAME_CHECKER_COVERS,
        _SAME_CHECKER_BLIND,
    ),
    _job(
        "agent-rules-budget",
        "agent_rules_budget_check.py",
        "CLAUDE.md and AGENTS.md against their byte budgets",
        "whether what the bytes say is worth them",
        (QA,),
    ),
    _job(
        "ticket-ids-in-filenames",
        "lefthook.yml glob",
        "a ticket id in a filename",
        "a ticket id in a module docstring or a symbol",
        (QA,),
    ),
    _job(
        "py-git-subprocess",
        "py_git_subprocess_check.py",
        "git invoked outside `services/git/git_subprocess.py`",
        "untrusted input reaching an argv that routes correctly; a git call in a shell hook, "
        "because the glob is Python and the checker parses with `ast`, so "
        "`.lefthook/scripts/*.sh` — where `GIT_DIR` is already bound — is invisible to it; "
        "and `env=os.environ`, which satisfies `_has_explicit_env` while keeping the very "
        "binding `run_git` exists to scrub",
        (SEC,),
    ),
    _job(
        "py-ref-writers",
        "py_ref_writers_check.py",
        "a branch move outside `integration_branch_moves`",
        f"whether the move that module makes is the right one, {_PY_ONLY}",
        (SEC,),
    ),
    _job(
        "py-one-home",
        "py_one_home_check.py",
        "a copy of a shared mechanism outside its one home",
        f"a second mechanism for one idea, written differently, {_PY_ONLY}",
        (ARCH,),
    ),
    _job(
        "py-ast-union-loop",
        "py_ast_union_loop_check.py",
        "Python AST node-type unions inside for, async-for, or while bodies",
        "Python AST unions outside loops, annotations, and non-AST unions",
        (QA,),
    ),
    _job(
        "py-clone",
        "py-clone.sh",
        _SAME_CHECKER_COVERS,
        _SAME_CHECKER_BLIND,
    ),
    _job(
        "py-mypy",
        "mypy-changed.sh",
        "mypy over the staged server Python",
        "a type that is declared and wrong",
        (QA,),
    ),
    _job(
        "client-lint",
        "client-lint.sh",
        "oxlint over staged client sources",
        "anything oxlint has no rule for",
        (QA,),
    ),
    _job(
        "client-dup",
        "client-dup-check.sh",
        "jscpd duplication across `client/src`",
        "two components solving one problem with different text",
        (ARCH,),
    ),
    _job(
        "ts-organization",
        "ts_organization_check.cjs",
        _SAME_CHECKER_COVERS,
        _SAME_CHECKER_BLIND,
    ),
    _job(
        "ts-silent-failures",
        "ts_no_silent_failures_check.cjs",
        _SAME_CHECKER_COVERS,
        _SAME_CHECKER_BLIND,
    ),
    _job(
        "ts-ux-states",
        "ts_ux_states_check.cjs",
        _SAME_CHECKER_COVERS,
        _SAME_CHECKER_BLIND,
    ),
    _job(
        "ts-theme",
        "ts_theme_check.cjs",
        "raw form controls, hardcoded colours, OS colour-scheme branches",
        _WAIVER_BLIND,
        (VIS,),
    ),
    _job(
        "ts-type",
        "ts_type_check.cjs",
        "font sizes off the `--fs-*` steps",
        _WAIVER_BLIND,
        (VIS,),
    ),
    _job(
        "ts-motion",
        "ts_motion_check.cjs",
        "layout-property animation and hardcoded durations",
        _WAIVER_BLIND,
        (VIS,),
    ),
    _job(
        "ts-text-overflow",
        "ts_text_overflow_check.cjs",
        "data in a box that cannot shrink or wrap, dead ellipsis",
        "whether the text that overflows was worth showing",
        (VIS,),
    ),
    _job(
        "ts-unreachable",
        "ts_unreachable_check.cjs",
        "a client module nothing imports and no `kept-for:` claims",
        "a module imported once by something itself unreachable",
        (ARCH,),
    ),
)


#: Severity, mapped onto the two vocabularies that exist: the tiers
#: `code_review_rules_v1.md` names, and `stage_report.Finding`'s `blocking` plus
#: `disposition`. Exactly one row is not reported, and its rule is printed in
#: words — "omit Low" alone is what the repo already said, and a Low re-framed
#: as a Medium walks straight through it.
SEVERITY_TABLE: tuple[SeverityRow, ...] = (
    SeverityRow(
        repo_tier="Critical",
        reported=True,
        blocking=True,
        required_fields=("trigger", "path", "impact"),
        one_of_fields=("test", "judgment"),
        rule="rejects the stage; name the unmet criterion",
    ),
    SeverityRow(
        repo_tier="High",
        reported=True,
        blocking=True,
        required_fields=("trigger", "path", "impact"),
        one_of_fields=("test", "judgment"),
        rule="rejects the stage, on the same parts",
    ),
    # `ticket` is not named here. It belongs to the one disposition that assigns
    # one, not to every Medium, and `code_review_rules_v1.md` - the table this
    # block points every reviewer at - says `disposition` alone. Two copies of
    # one rule, differing, is the defect this ticket exists to remove.
    SeverityRow(
        repo_tier="Medium",
        reported=True,
        blocking=False,
        required_fields=("disposition",),
        rule="recorded with a disposition; never rejects",
    ),
    SeverityRow(
        repo_tier="Low",
        reported=False,
        blocking=False,
        required_fields=(),
        rule=(
            "skip the whole item. Do not downgrade it, and do not report it under another wording"
        ),
    ),
)


#: Silence that is not a coverage claim. Every entry names who does own it,
#: because "not ours" with no owner reads to the next reader as "nobody checks
#: this" — the gap this distinction exists to close.
SCOPE_EXCLUSIONS: tuple[ScopeExclusion, ...] = (
    ScopeExclusion(
        subject="PR narrative quality",
        reason=SilenceReason.SCOPE,
        authority="the PR gates (`pr_ux_section_precheck.py`, `pr_fix_coverage_check.py`)",
        note="nothing reads a PR body at review time",
    ),
    ScopeExclusion(
        subject="pre-existing debt outside the diff",
        reason=SilenceReason.SCOPE,
        authority="a later ticket, filed and named in a passing report",
        note="every gate is diff-scoped and a review judges this diff",
    ),
)


#: Risk classes, each routed by the diff to the document that adjudicates it.
#: Nine, covering this repo's modules rather than cindy's count of eight.
RISK_CLASSES: tuple[RiskClass, ...] = (
    RiskClass(
        name="waiver truth",
        triggers=("server", "client", ".lefthook"),
        authority="agent_context/agents/common_assets/code_review_rules_v1.md",
        lanes=(ARCH, SEC, QA, VIS),
        why_a_machine_cannot_see_it="a gate reads the marker, never whether its reason is true",
    ),
    RiskClass(
        name="ceiling claims",
        triggers=("server/loregarden/services/asserted_not_proven",),
        authority=".lefthook/scripts/py_ceiling_marker_check.py",
        lanes=(ARCH,),
        why_a_machine_cannot_see_it="whether the stated quantity is the real one is a judgment",
    ),
    RiskClass(
        name="bad-state fix coverage",
        triggers=("server/loregarden/services/invariant_registry.py",),
        authority="docs/fixing-a-bad-state.md",
        lanes=(ARCH,),
        why_a_machine_cannot_see_it="repair, re-entry, prevention and learning are four jobs",
    ),
    RiskClass(
        name="migrations",
        triggers=("server/loregarden/db/versions",),
        authority="server/loregarden/db/shared_database_guard.py",
        lanes=(ARCH,),
        why_a_machine_cannot_see_it="whether the guard a migration writes covers its own rows",
    ),
    RiskClass(
        name="agent prompt and tool exposure",
        triggers=("server/loregarden/mcp", "server/loregarden/agents/executors"),
        authority="server/loregarden/agents/executors/tool_auto_approve.py",
        lanes=(SEC,),
        why_a_machine_cannot_see_it="what a newly auto-approved tool can reach is a judgment",
    ),
    RiskClass(
        name="untrusted input to git argv",
        triggers=("server/loregarden/services/git",),
        authority="server/loregarden/services/git/git_subprocess.py",
        lanes=(SEC,),
        why_a_machine_cannot_see_it="whether a value reaching argv is attacker-shaped is a judgment",
    ),
    RiskClass(
        name="capacity leases",
        triggers=("server/loregarden/services/capacity",),
        authority="AGENTS.md",
        lanes=(ARCH,),
        why_a_machine_cannot_see_it="a lease that names no container can be handed away mid-run",
    ),
    RiskClass(
        name="user-facing surface",
        triggers=("client/src/pages", "client/src/components"),
        authority="agent_context/agents/common_assets/ux_surfaces_v1.md",
        lanes=(VIS,),
        why_a_machine_cannot_see_it="the five states and the question the surface answers",
    ),
    RiskClass(
        name="gate scripts grading themselves",
        triggers=(".lefthook/scripts",),
        authority=".lefthook/scripts/workspace-gates.sh",
        lanes=(ARCH, QA),
        why_a_machine_cannot_see_it="a gate that examined nothing and exited 0 looks like a pass",
    ),
)


def gates_for_lane(lane: str) -> tuple[GateCoverage, ...]:
    """The gate rows whose coverage this lane is at risk of re-reporting."""
    return tuple(row for row in GATE_COVERAGE if lane in row.lanes)


def risks_for_lane(lane: str) -> tuple[RiskClass, ...]:
    """The risk classes this lane adjudicates."""
    return tuple(risk for risk in RISK_CLASSES if lane in risk.lanes)


__all__ = [
    "FINDING_BUDGET",
    "GATE_COVERAGE",
    "GateCoverage",
    "GateOrigin",
    "RISK_CLASSES",
    "RiskClass",
    "SCOPE_EXCLUSIONS",
    "SEVERITY_TABLE",
    "ScopeExclusion",
    "SeverityRow",
    "SilenceReason",
    "WAIVER_SHAPE_GATES",
    "gates_for_lane",
    "risks_for_lane",
]
