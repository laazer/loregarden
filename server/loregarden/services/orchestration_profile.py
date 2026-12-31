"""Load workspace orchestration profiles from agent_context/orchestration/*.yaml.

Orchestration profiles are loregarden's own configuration for how it drives a
workspace (gates, driver, orchestrator skill) — not something that lives in
the target repo being orchestrated. They're always resolved from loregarden's
own repo tree, keyed by workspace slug, the same way workflow templates are
already synced from loregarden's own agent_context/workflows/*.yaml regardless
of which workspace uses them.
"""

from __future__ import annotations

import functools
import io
from pathlib import Path

from loregarden.config import settings
from loregarden.models.domain import (
    AUTO_FIXABLE_CONDITIONS,
    DockerFootprint,
    MonitorCondition,
    MonitorMode,
    OrchestrationDriver,
    Workspace,
)
from pydantic import (
    BaseModel,
    Field,
    PositiveInt,
    ValidationError,
    field_validator,
    model_validator,
)
from ruamel.yaml import YAML
from ruamel.yaml.error import YAMLError


class ProfileUnreadableError(RuntimeError):
    """The bytes at ``path`` are not an orchestration profile.

    Every reader of a workspace's profile funnels through
    ``load_profile_from_path``, and a half-written file reached each of them as
    whichever exception the library it tripped happened to raise: a truncated
    document as ``ruamel``'s ``ParserError``, a tab-indented one as its
    ``ScannerError``, a schema-invalid one as pydantic's ``ValidationError``, a
    non-UTF-8 one as ``UnicodeDecodeError``. Only two of those are a
    ``ValueError``, so the guards downstream — all spelled ``except
    ValueError`` — covered two shapes of the same failure and let the rest out
    as a 500 (lg-milestone-that-1215).

    ``RuntimeError``, matching ``TargetBranchError`` (target_branch.py:61),
    deliberately **not** ``ValueError``. A ``ValueError`` base would have made
    the migration free and the guarantee worthless: every ``except
    ValueError`` in the tree would catch this silently, and the day
    lg-milestone-that-975 narrows ``describe_handoff_failure``'s ``ValueError``
    arm the 500 comes back. As a ``RuntimeError`` the sites that handle an
    unreadable profile are exactly the sites that named it, and ``grep -rn
    ProfileUnreadableError`` enumerates them.

    ``path`` is **absolute**, not ``_repo_relative``'s repo-relative form: the
    operator reading the 400 detail or the failed run's ``stderr`` is standing
    in a worktree, and ``agent_context/orchestration/default.yaml`` is not a
    path they can open from there. Callers name the file from the attribute
    rather than by parsing the sentence.
    """

    def __init__(self, path: Path | str, reason: str) -> None:
        self.path = Path(path).resolve()
        self.reason = reason
        super().__init__(f"{self.path} could not be read as an orchestration profile: {reason}")


class OrchestratorConfig(BaseModel):
    skill: str = "autopilot"


class CriterionTestCommand(BaseModel):
    """How to rerun the tests a ticket named as proof of its criteria (`criterion_gate`).

    A test id is repo-relative, ``path::name``: a pytest node id, or a jest file
    and the test's exact name in quotes. The first entry whose ``prefix`` the id
    starts with runs it, with ``prefix`` stripped when ``strip_prefix`` is set.
    ``{tests}`` becomes the ids and ``{files}`` the distinct files, each shell
    quoted. The command runs with no shell, from the ticket's checkout root.
    """

    prefix: str
    command: str
    strip_prefix: bool = True


#: How long a gate command may run when its profile names no timeout for it.
DEFAULT_GATE_TIMEOUT_SECONDS = 300


class GatesConfig(BaseModel):
    enabled: bool = False
    commands: list[str] = Field(default_factory=list)
    # Seconds a command may run before it is a TIMEOUT, keyed by the command
    # exactly as `commands` spells it; a command not named here gets
    # DEFAULT_GATE_TIMEOUT_SECONDS. One global budget fit nothing: a suite
    # needs minutes, a probe answers in milliseconds idle and was refused at 5s
    # under load 30 (lg-milestone-that-2487).
    command_timeouts: dict[str, PositiveInt] = Field(default_factory=dict)
    transition_script: str = ""
    # When a transition gate (lint/format/typecheck) fails, try to repair it
    # automatically before pulling in a human. `autofix_commands` are mechanical
    # fixers (e.g. `ruff check --fix server/`, `ruff format server/`,
    # `oxlint --fix client/`) run best-effort in the workspace root; the gate is
    # then re-run. If it still fails and `autofix_agent_fallback` is on, the
    # stage is rerouted back to its own agent — with the gate errors in its
    # context — for up to `autofix_max_agent_attempts` inline retries before
    # falling back to blocking for a human.
    autofix_commands: list[str] = Field(default_factory=list)
    autofix_agent_fallback: bool = True
    autofix_max_agent_attempts: int = 3
    # The host capacity a transition's gate commands hold while they run, so
    # gates across agents and workspaces queue instead of piling onto the
    # machine (services/gates/gate_capacity.py). `service`, sized to what the gates
    # are: static analysis, no tests in any shipped profile. Measured
    # 2026-10-09, loregarden's set took 7s wall and 6.3 CPU-seconds, 85 MB peak.
    # At `heavy` they held no more than that but queued behind test suites for
    # it — 6.5, 7.5 and 9.8 minutes on lg-durable-remote-336 for 10 seconds of
    # work. A profile that adds a test suite to its gates sets `heavy` itself;
    # `none` runs them unreserved.
    capacity_footprint: DockerFootprint = DockerFootprint.SERVICE
    # The run-scoped parent lease a whole orchestration holds, from which every
    # transition gate draws a child (services/orchestration_capacity.py). A
    # ticket then queues for host capacity once per run instead of once per
    # transition — lg-reference-sources-1912 spent 29 of its 57 minutes in the
    # line, across two gates, with the pool never actually short.
    #
    # `light` (0.5 cpu / 512 MB), measured 2026-11-02 against a 7.0-cpu host
    # ceiling at `queue_settings.lane_count` 6: 6 x 0.5 standing + 6 x 0.25
    # agent-run leases + 1.0 for one gate is 5.5 of 7.0. A `service` parent is
    # 6 x 1.0 + 6 x 0.25 = 7.5, which oversubscribes the pool before a gate
    # command runs and leaves the last lanes unable to get their own 0.25 while
    # holding parents only their own forward progress can release — a holder
    # that waits. It is config rather than code so retuning at a different lane
    # count costs no change here; redo that arithmetic before raising it.
    #
    # `none` means this run takes no parent and its gates claim top-level
    # leases, exactly as they did before lg-machine-resource-1923. It is still
    # metered; it just pays the line per transition.
    parent_capacity_footprint: DockerFootprint = DockerFootprint.LIGHT
    # How the check before a ticket's gate reruns the tests each acceptance
    # criterion names as its proof. Empty means those tests are only checked to
    # exist, and the check says so on the ticket's history rather than passing
    # them as rerun.
    criterion_test_commands: list[CriterionTestCommand] = Field(default_factory=list)
    # Whether a ticket's gate signs itself off when its criteria check answered
    # for every criterion at the ticket's HEAD (`criteria_sign_off`). Off keeps
    # the sign-off a person's in this workspace.
    sign_off_when_criteria_checked: bool = True

    @model_validator(mode="after")
    def _timeouts_name_commands(self) -> GatesConfig:
        # A key that matches no command would be a timeout that applies to
        # nothing, and the command it was meant for would run on the default.
        stray = sorted(set(self.command_timeouts) - set(self.commands))
        if stray:
            raise ValueError(
                f"command_timeouts names commands not in gates.commands: {stray}. "
                "Spell each key exactly as its command is listed."
            )
        return self

    def timeout_for(self, command: str) -> int:
        """Seconds the command (as `commands` spells it) may run."""
        return self.command_timeouts.get(command, DEFAULT_GATE_TIMEOUT_SECONDS)


class GitAutomationConfig(BaseModel):
    """What a run is allowed to do with git once its work is done.

    Each step is its own switch because each one is a different amount of
    trust. The pipeline runs them in the order below and stops at the first
    switch that is off — pushing without committing is meaningless, and
    merging without a PR has nothing to merge — so turning off an early step
    disables everything after it regardless of its own flag.

    ``worktree`` is separate from the rest: it isolates the run's checkout so
    parallel runs stop fighting over one working tree. Everything else is
    about what happens to that work afterwards.
    """

    #: Run in a dedicated git worktree instead of the shared workspace root.
    worktree: bool = True
    commit: bool = False
    push: bool = False
    open_pr: bool = False
    #: `gh pr merge --auto`, so the PR lands when its checks pass.
    auto_merge: bool = False
    #: `open_pr` and `auto_merge` for `publish_tree` alone: a root's work (a
    #: tree's integration branch, after every landing on it, or a standalone
    #: ticket's own branch) gets a PR and merges on green, while chat turns,
    #: which use the two above, stay push-only. Either switch being on is
    #: enough; the chain still stops at the first earlier step that is off.
    tree_open_pr: bool = False
    tree_auto_merge: bool = False
    #: On a merge conflict, hand the conflicted files to an implementer agent
    #: rather than blocking. Independent of auto_merge: a conflict can surface
    #: from the pre-merge check even when nothing is auto-merging.
    #:
    #: On by default: a landing conflict is usually two sibling tickets editing
    #: one file on their shared integration branch, and blocking a ticket whose
    #: every stage passed for a person to do the merge stalled whole trees
    #: (lg-durable-remote-336). The attempt cap below still hands a conflict the
    #: resolver cannot settle to a person.
    auto_resolve_conflicts: bool = True
    #: How many times the resolver agent may try before the ticket blocks.
    max_conflict_resolve_attempts: int = 2
    #: Branch PRs target, and the branch a worktree is cut from. Read it through
    #: `git_automation_config.base_branch`: a profile that leaves it unset means
    #: the repository's own default branch, and only that accessor resolves it.
    #: The `"main"` here is what an unreadable repository falls back to.
    base_branch: str = "main"
    #: Commands that must pass against the merge a land would publish, before
    #: its ref moves (lg-milestone-that-1238). Run in a detached worktree cut at
    #: the candidate merge commit, in order, under a capacity lease; the first
    #: one that fails or cannot run refuses the land and blocks the ticket.
    #:
    #: Empty is off, and it is the default, because the commands are a property
    #: of the workspace — this control plane is workspace-agnostic, and nothing
    #: here is pytest. There is deliberately NO boolean beside this: a switch
    #: that can be turned off is a per-workspace way to let a red tree land,
    #: which is the silent pass the guard exists to stop. An unconfigured
    #: workspace lands exactly as it did before BUT the result says that nothing
    #: checked it, because "nothing ran" and "it passed" are different facts.
    land_verify_commands: list[str] = Field(default_factory=list)
    #: The host capacity those commands hold while they run. `heavy`, not the
    #: gates' `service`: a land verification is a test suite on the
    #: orchestration thread, and it queues behind the other suites on this
    #: machine rather than piling onto them. `none` runs them unreserved.
    land_verify_capacity_footprint: DockerFootprint = DockerFootprint.HEAVY
    #: Delete a chat thread's branch — its worktree, its local ref, and the
    #: remote ref it was pushed to — once its content is in `base_branch`.
    #:
    #: Separate from the publish chain above rather than another link in it,
    #: because it is not a further step in landing work: it is the reverse, and
    #: it runs long afterwards. Off by default, and deliberately not implied by
    #: `push`: a workspace can want its threads published without wanting this
    #: control plane deleting refs from its remote unattended.
    prune_landed_chat_branches: bool = False


class BoundaryConfig(BaseModel):
    """Whether a boundary mismatch stops a stage or is merely recorded.

    Off by default, and deliberately so for its first milestone. The verdict is
    written for every dispatch either way, so switching this on later is a
    decision made against a measured mismatch rate rather than a guess. Turning a
    brand-new precondition into a hard stop across every stage in every workspace
    on the day it ships converts a diagnostic into an outage.
    """

    enforce: bool = False


class RetryBudgetConfig(BaseModel):
    """Two bounds on re-running one stage, counting different things.

    ``max_attempts_per_stage`` is the runaway backstop — the last thing standing
    between a stage that can never pass and an unbounded spend. It is deliberately
    wide, because every narrower cap in the pipeline sits inside it: gate recovery
    re-dispatches the stage up to ``GatesConfig.autofix_max_agent_attempts`` times
    and the rework loop up to ``MAX_REWORK_REROUTES``, and each of those
    re-dispatches charges here. A backstop set at either of their scales would fire
    first and take the blame for a loop it was not measuring — so it is set above
    their sum plus headroom, and only a stage genuinely cycling reaches it. It was
    5 until the counting was fixed, where it could not fire: measured across every
    dispatch marker ever written, the breaker blocked nothing while stages ran 28
    and 46 times.

    ``max_transient_retries`` counts the opposite thing: re-dispatches after a run
    that never got to attempt the work — a server reload, a CLI that could not
    authenticate, a clean exit with no stage report. Those are not charged to the
    backstop above (they are not attempts) and have their own, separate counter per
    (ticket, stage). Before it existed nothing retried them at all: 82 of 179
    failed runs died with "interrupted before completion (server reload or worker
    stopped)" and each one parked its ticket for a human, under a message that
    said to re-run the stage. See `services.stages.stage_transient_retry`.
    """

    enabled: bool = True
    max_attempts_per_stage: int = 12
    #: Automatic re-dispatches allowed per (ticket, stage) after an
    #: infrastructure or protocol failure. 0 disables them.
    max_transient_retries: int = 5


class MonitorConfig(BaseModel):
    """How much the workflow monitor may do about what it notices.

    `report` is the default and the only safe one: repairing workflow state
    unattended is a decision, and the report costs nothing. Turning a
    brand-new repair loose across every ticket in every workspace on the day it
    ships converts a diagnostic into an outage — the same reasoning
    `BoundaryConfig.enforce` records.

    A condition named in `autofix` that is not auto-fixable is an error at load,
    not a silent no-op. A config that quietly does nothing is worse than one that
    refuses to start: it reads, to the person who wrote it, exactly like a config
    that works.
    """

    enabled: bool = True
    mode: MonitorMode = MonitorMode.REPORT
    autofix: list[MonitorCondition] = Field(default_factory=list)
    #: A stage is thrashing at this multiple of the observed baseline.
    thrash_multiple: float = 2.0

    @field_validator("autofix")
    @classmethod
    def _only_auto_fixable(cls, value: list[MonitorCondition]) -> list[MonitorCondition]:
        unfixable = sorted(item.value for item in value if item not in AUTO_FIXABLE_CONDITIONS)
        if unfixable:
            raise ValueError(
                f"Conditions cannot be auto-fixed: {', '.join(unfixable)}. "
                f"Auto-fixable: {', '.join(sorted(c.value for c in AUTO_FIXABLE_CONDITIONS))}."
            )
        return value


class CanaryConfig(BaseModel):
    """The nightly canary (`services.nightly_canary`) for a workspace on this profile.

    On by default: the canary exists to find a broken workspace before a real
    ticket does, and a check every workspace must opt into is one the broken
    workspace never got. `enabled: false` is the per-workspace off switch; a
    workspace with no profile of its own gets one by copying `default.yaml`.
    """

    enabled: bool = True


class SubagentsConfig(BaseModel):
    spawn_via: str = "cli"


class CallbacksConfig(BaseModel):
    mode: str = "api"


class ApprovalPolicyConfig(BaseModel):
    """What a stage run may do without stopping for a person.

    Measured on the live inbox (lg-workflow-integrity-107): 279 tool-permission
    requests, ONE rejected. 98 workflow-gate requests, 13 rejected. The prompts
    that stop a run are not the ones carrying judgement, and the median response
    to a tool prompt was 8.3 seconds — reflexive — while a gate waited 58 minutes
    on average and once 9.8 hours.

    `safe_commands` defaults ON because that is the finding. `file_writes`
    defaults OFF because it is NOT: `CHAT_WORKSPACE_CLI_TOOLS` already lets an
    interactive chat turn write, and deliberately does not extend that to stage
    runs — a pipeline agent writing the repo is a different bar from an operator
    talking to Baxter. A workspace that wants it can say so; nothing decides it
    on that workspace's behalf.
    """

    #: Run tests and linters unattended, subject to `services.command_allowlist`,
    #: which reads the whole command rather than its leading verb.
    safe_commands: bool = True
    #: This workspace's own commands to allow beside those, each as its opening
    #: words up to a space. Read by the same rules: no chaining, no redirects.
    #: Nothing when `safe_commands` is off.
    commands: list[str] = Field(default_factory=list)
    #: Let Write/Edit through on stage runs. Off by default; see above.
    file_writes: bool = False


class OrchestrationProfile(BaseModel):
    slug: str
    name: str = ""
    driver: OrchestrationDriver = OrchestrationDriver.BUILTIN_AUTOPILOT
    workflow_template: str = "loregarden-tdd"
    orchestrator: OrchestratorConfig = Field(default_factory=OrchestratorConfig)
    gates: GatesConfig = Field(default_factory=GatesConfig)
    git: GitAutomationConfig = Field(default_factory=GitAutomationConfig)
    boundary: BoundaryConfig = Field(default_factory=BoundaryConfig)
    retry_budget: RetryBudgetConfig = Field(default_factory=RetryBudgetConfig)
    monitor: MonitorConfig = Field(default_factory=MonitorConfig)
    canary: CanaryConfig = Field(default_factory=CanaryConfig)
    approvals: ApprovalPolicyConfig = Field(default_factory=ApprovalPolicyConfig)
    subagents: SubagentsConfig = Field(default_factory=SubagentsConfig)
    #: Where this profile was read from, repo-relative POSIX — stamped by
    #: `load_profile_from_path`, never taken from the YAML; None for the
    #: built-in fallback that no file stores (lg-gate-studio-863).
    source_path: str | None = None
    callbacks: CallbacksConfig = Field(default_factory=CallbacksConfig)
    max_stages_per_run: int = 0
    # Subtree-wide cap on stages completed across a top-level auto_approve run
    # AND every descendant it recurses into (ticket 164) — unlike
    # max_stages_per_run, which resets per nested execute() call and so cannot
    # bound a whole unattended subtree run. 0 = unlimited, same convention.
    max_subtree_stages_per_run: int = 0

    @property
    def unattended_driver(self) -> OrchestrationDriver:
        """The driver for a start that names none.

        Never `EXTERNAL_MCP`. That driver spawns nothing here: it waits for a
        terminal agent, and one that is there opens its own run and says so
        (`driver` or `external_harness`). A start that names no driver came from
        an approval, a lane, initiative autopilot or the Run button, so a profile
        naming `external_mcp` used to open a run nobody drove. It read "Running"
        until its lease expired, and autopilot then opened the next one
        (lmkr-execution-leaves-11: 14 of them on 2026-11-20).
        """
        if self.driver is OrchestrationDriver.EXTERNAL_MCP:
            return OrchestrationDriver.BUILTIN_AUTOPILOT
        return self.driver


def orchestration_dir() -> Path:
    return settings.repo_root / "agent_context" / "orchestration"


def _round_trip_yaml() -> YAML:
    """A loader that keeps comments and formatting attached to the parsed data.

    PyYAML's loader produces a plain dict, so the comments never survive to the
    dumper — saving a profile from the UI erased the prose explaining why its
    gate policy is what it is. The indent settings match the hand-written files
    so a save is not also a whitespace reflow of every list in them.
    """
    yaml_rt = YAML()
    yaml_rt.preserve_quotes = True
    yaml_rt.indent(mapping=2, sequence=4, offset=2)
    return yaml_rt


def _load_yaml(path: Path) -> dict:
    with path.open(encoding="utf-8") as f:
        return _round_trip_yaml().load(f) or {}


def load_profile_from_path(path: Path) -> OrchestrationProfile:
    """The profile in ``path``, parsed once per version of the file.

    Every stage transition resolves its workspace's profile, and the
    comment-preserving loader that writes need costs tens of milliseconds a
    parse. Keyed on the file's inode, mtime and size: a write here is an atomic
    replace, which gives the file a new inode, and an edit in place moves the
    mtime. Each caller gets its own copy, so one mutating it cannot reach another.
    """
    stat = path.stat()
    # Around the parse only. `path.stat()`'s `OSError` stays an `OSError`:
    # "there is no profile here" and "the profile here will not parse" are two
    # different answers, `resolve_orchestration_profile` already asks the first
    # one with `is_file()`, and collapsing them would send an operator to fix a
    # file that does not exist. `TypeError` is in the tuple for the same reason
    # inverted — a `TypeError` from inside a validator we wrote is a bug in our
    # code, and relabelling it "the profile could not be read" would hand the
    # operator a configuration problem they do not have.
    try:
        profile = _parse_profile(path, stat.st_ino, stat.st_mtime_ns, stat.st_size)
    except (YAMLError, UnicodeDecodeError, ValidationError) as exc:
        raise ProfileUnreadableError(path, str(exc)) from exc
    return profile.model_copy(deep=True)


@functools.lru_cache(maxsize=64)
def _parse_profile(path: Path, _inode: int, _mtime_ns: int, _size: int) -> OrchestrationProfile:
    raw = _load_yaml(path)
    # In front of the indexing rather than catching the `TypeError` it raises:
    # a sequence refuses `"slug" not in raw` and a scalar refuses the
    # assignment, and catching `TypeError` here would also swallow one raised
    # inside `OrchestrationProfile`'s own validators. Duck-typed because the
    # `py-organization` gate refuses `isinstance`, and it has to hold for every
    # kind of document a stray line can be — a date, an int, a bool are all
    # scalars and none of them is a `str`. The word matters: "not a mapping" is
    # a riddle to an operator looking at a file with lines in it.
    if not hasattr(raw, "keys"):
        kind = "sequence" if hasattr(raw, "append") else "scalar"
        raise ProfileUnreadableError(path, f"the document is a {kind}, not a mapping")
    if "slug" not in raw:
        raw["slug"] = path.stem
    # Stamped from where it was actually read: a file cannot claim another.
    raw.pop("source_path", None)
    profile = OrchestrationProfile.model_validate(raw)
    profile.source_path = _repo_relative(path)
    return profile


def _repo_relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(settings.repo_root.resolve()).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def resolve_orchestration_profile(workspace: Workspace) -> OrchestrationProfile:
    root = orchestration_dir()
    candidates: list[Path] = []
    if workspace.orchestration_profile_slug:
        candidates.append(root / f"{workspace.orchestration_profile_slug}.yaml")
    candidates.append(root / f"{workspace.slug}.yaml")
    candidates.append(root / "default.yaml")

    for path in candidates:
        if path.is_file():
            return load_profile_from_path(path)

    return OrchestrationProfile(slug="default", name="Default Builtin Autopilot")


def default_gate_commands() -> list[str]:
    """The workspace-agnostic checks the fallback profile ships with — what the
    Gates editor offers as one-click additions. Empty when there is no default."""
    path = orchestration_dir() / "default.yaml"
    if not path.is_file():
        return []
    return list(load_profile_from_path(path).gates.commands)


def list_profiles(workspace: Workspace) -> list[OrchestrationProfile]:
    root = orchestration_dir()
    profiles: list[OrchestrationProfile] = []
    if root.is_dir():
        for path in sorted(root.glob("*.yaml")):
            profiles.append(load_profile_from_path(path))
    if not profiles:
        profiles.append(resolve_orchestration_profile(workspace))
    return profiles


def _profile_path_for_write(workspace: Workspace) -> Path:
    """The file a write should target — the same file resolve_orchestration_profile
    would have read, or a sensible default slug if none exists yet."""
    root = orchestration_dir()
    # Named rather than indexed so the types say what was always true: the
    # slug-derived path may not exist, the workspace-derived one always does.
    # As a list of `Path | None` the final fallback read as possibly-None, and
    # this function promises a Path.
    preferred = (
        root / f"{workspace.orchestration_profile_slug}.yaml"
        if workspace.orchestration_profile_slug
        else None
    )
    fallback = root / f"{workspace.slug}.yaml"
    for path in (preferred, fallback):
        if path and path.is_file():
            return path
    return preferred or fallback


def _profile_to_edit(workspace: Workspace, path: Path) -> dict:
    """What a save edits: the workspace's own file, or `default.yaml` when it has none.

    A workspace's own file replaces the default whole (`resolve_orchestration_profile`),
    so a first save that wrote only its own block turned off everything the
    workspace had been running on the default, its gates included.
    """
    slug = workspace.orchestration_profile_slug or workspace.slug
    if path.is_file():
        raw = _load_yaml(path)
        raw.setdefault("slug", slug)
        return raw
    default = orchestration_dir() / "default.yaml"
    raw = _load_yaml(default) if default.is_file() else {}
    raw["slug"] = slug
    raw["name"] = workspace.name
    return raw


def _write_yaml_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    buffer = io.StringIO()
    _round_trip_yaml().dump(data, buffer)
    tmp.write_text(buffer.getvalue(), encoding="utf-8")
    tmp.replace(path)


def _merge_block(raw: dict, key: str, values: dict) -> None:
    """Update `raw[key]`'s entries in place, rather than replacing the block.

    This is the half of comment preservation that the loader cannot do for you.
    ruamel attaches each comment to the node it precedes, so assigning
    ``raw["gates"] = {...}`` throws that node away and takes every comment
    inside the block with it — round-trip loader or not. Updating the existing
    mapping's keys leaves the nodes, and their comments, in place.
    """
    block = raw.get(key)
    # isinstance: ruamel node, mutated in place to keep comments
    if not isinstance(block, dict):  # py-org: allow-isinstance
        raw[key] = dict(values)
        return
    for name, value in values.items():
        block[name] = value


AUTOFIX_GATE_KEYS = frozenset(
    {"autofix_commands", "autofix_agent_fallback", "autofix_max_agent_attempts"}
)
#: Keys a gates editor that does not send them must not overwrite: the autofix
#: policy, and the gate lease size — both usually hand-set in the YAML, and
#: neither shown by the editor that saves enabled/commands/transition_script.
PRESERVED_GATE_KEYS = AUTOFIX_GATE_KEYS | {
    "capacity_footprint",
    "command_timeouts",
    "criterion_test_commands",
    "sign_off_when_criteria_checked",
}


def update_gates_config(
    workspace: Workspace,
    gates: GatesConfig,
    *,
    preserve: frozenset[str] = PRESERVED_GATE_KEYS,
) -> OrchestrationProfile:
    """Persist `gates` into the workspace's orchestration profile YAML, leaving
    every other field in that file untouched (or starting one from
    `default.yaml` if none existed yet).

    Keys in `preserve` keep whatever the file already holds — by default the
    autofix_* settings, so a caller that edits only enabled/commands/
    transition_script doesn't silently wipe a hand-configured self-fix policy.
    """
    path = _profile_path_for_write(workspace)
    raw = _profile_to_edit(workspace, path)
    existing_gates = raw.get("gates") or {}
    new_gates = gates.model_dump(mode="json")
    for key in preserve:
        if key in existing_gates:
            new_gates[key] = existing_gates[key]
    # A kept timeout for a command the editor just removed would make the file
    # refuse to load; it goes with its command.
    new_gates["command_timeouts"] = {
        command: seconds
        for command, seconds in dict(new_gates.get("command_timeouts") or {}).items()
        if command in new_gates["commands"]
    }
    _merge_block(raw, "gates", new_gates)
    _write_yaml_atomic(path, raw)
    return load_profile_from_path(path)


#: Keys a git editor that does not send them must not overwrite. Every one is a
#: `GitAutomationConfig` field that `GitAutomationView` — the body the queue's
#: automation panel PUTs — does not carry, so `model_validate` fills it with a
#: default and the save writes that default over whatever the YAML held.
#:
#: `land_verify_commands` is why this list exists. The panel sends its whole
#: view on every toggle, so one click on "push" wrote `land_verify_commands: []`
#: over a configured list and left the land guard reporting that no
#: verification was configured — indistinguishable from never having configured
#: one, which is exactly the silent pass the guard exists to stop
#: (lg-milestone-that-1238). The other four were the same defect already in the
#: tree, waiting for someone to notice a reset toggle.
PRESERVED_GIT_KEYS = frozenset(
    {
        "land_verify_commands",
        "land_verify_capacity_footprint",
        "tree_open_pr",
        "tree_auto_merge",
        "prune_landed_chat_branches",
    }
)


def update_git_config(
    workspace: Workspace,
    git: GitAutomationConfig,
    *,
    preserve: frozenset[str] = PRESERVED_GIT_KEYS,
) -> OrchestrationProfile:
    """Persist `git` into the workspace's orchestration profile YAML, leaving
    every other field in that file untouched.

    Keys in `preserve` keep whatever the file already holds, so a caller that
    edits only the toggles its own view carries doesn't silently reset the
    fields it never showed. A caller that genuinely owns the whole block passes
    `preserve=frozenset()`.
    """
    path = _profile_path_for_write(workspace)
    raw = _profile_to_edit(workspace, path)
    existing_git = raw.get("git") or {}
    new_git = git.model_dump(mode="json")
    for key in preserve:
        if key in existing_git:
            new_git[key] = existing_git[key]
    _merge_block(raw, "git", new_git)
    _write_yaml_atomic(path, raw)
    return load_profile_from_path(path)
