"""What `lefthook.yml` *declares* — who runs each hook, and in whose shell.

Three rules nothing asserted before this ticket (lg-carry-product-831):

1. **Every hook has an invoker.** A hook git never installs, which CI also never
   calls, enforces nothing while still appearing in the config, and a crashed or
   absent gate reads as zero findings. This lands before the CI-only hook is
   created; it is the whole reason creating one is safe (C4).
2. **Every `run:` block is POSIX `sh`.** lefthook runs a job under `/bin/sh`,
   which is dash on most Linux CI runners, where a `[[` is `sh: 1: [[: not
   found` — an exit code that reads exactly like a gate finding (C11a). The same
   rule covers the block loregarden installs into blobert, lore-eden and
   loremaker, where the first symptom of a bashism is somebody else's broken
   commit (C11b).
3. **The declarations say what they are for.** The CI-only hook names its
   invoker and the manual equivalent (C3c); the one fix-capable job says why it
   restages (C10a); and the install-race hazard this repository does not have is
   recorded as an accurate negative rather than as a `piped: true` (C10b).

The predicates here are functions, not inline assertions, so each is exercised
twice: once against the real tree, where it must be green, and once against a
planted copy, where it must go red. A config check that cannot go red is worse
than none.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml
from loregarden.testing import lefthook_config
from loregarden.testing.lefthook_config import hook_jobs
from tests.repo_paths import OWN_CHECKOUT_ROOT

# A registry check: runs on pre-commit (.lefthook/scripts/registry-checks.sh).
pytestmark = pytest.mark.registry


LEFTHOOK = OWN_CHECKOUT_ROOT / "lefthook.yml"
WORKFLOWS = OWN_CHECKOUT_ROOT / ".github" / "workflows"
SCRIPTS = OWN_CHECKOUT_ROOT / ".lefthook" / "scripts"
DISPATCHER = "workspace-gates.sh"

#: The hooks git itself defines, which `lefthook install` writes into .git/hooks.
#: A top-level section named anything else is reachable only by `lefthook run`.
GIT_HOOKS = frozenset(
    {
        "applypatch-msg",
        "pre-applypatch",
        "post-applypatch",
        "pre-commit",
        "pre-merge-commit",
        "prepare-commit-msg",
        "commit-msg",
        "post-commit",
        "pre-rebase",
        "post-checkout",
        "post-merge",
        "pre-push",
        "pre-receive",
        "update",
        "post-receive",
        "post-update",
        "reference-transaction",
        "push-to-checkout",
        "pre-auto-gc",
        "post-rewrite",
        "sendemail-validate",
        "fsmonitor-watchman",
        "p4-changelist",
        "p4-prepare-changelist",
        "p4-post-changelist",
        "p4-pre-submit",
        "post-index-change",
    }
)

#: Constructs `/bin/sh` does not have. Each is a real failure mode, not a style
#: rule: dash answers `[[` with `sh: 1: [[: not found` and exits non-zero, which
#: lefthook reports as the job failing — indistinguishable from a finding.
BASHISMS = (
    ("[[", "`[[` is a bash keyword; dash has only `[`"),
    ("((", "`((` is bash arithmetic; use `$(( ))` inside `test`, or expr"),
    ("[@]", "`${a[@]}` is a bash array; sh has no arrays"),
    ("source ", "`source` is bash; sh spells it `.`"),
    ("function ", "`function f()` is bash; sh spells it `f()`"),
)

#: Commands that install a toolchain. No hook job in this repository runs one
#: (C10b), and the comment recording that negative is only honest while it holds.
INSTALL_COMMANDS = ("npm ci", "npm install", "uv sync", "pip install")


def _config(path: Path = LEFTHOOK) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def declared_hooks(path: Path = LEFTHOOK) -> list[str]:
    """Every top-level section that is a hook — one holding `commands` or `jobs`.

    Read by shape rather than by a list of names, so a new hook cannot be added
    without this file seeing it. `output:` and `glob_matcher:` are neither.
    """
    return [
        name
        for name, section in _config(path).items()
        if isinstance(section, dict) and ("commands" in section or "jobs" in section)
    ]


def _workflow_steps(workflows: Path) -> list[tuple[str, dict]]:
    """Every step of every workflow, as (workflow filename, step mapping)."""
    found = []
    for workflow in sorted(workflows.glob("*.yml")):
        config = yaml.safe_load(workflow.read_text(encoding="utf-8"))
        for job in (config.get("jobs") or {}).values():
            for step in job.get("steps") or []:
                found.append((workflow.name, step))
    return found


def workflow_steps_naming(hook: str, workflows: Path = WORKFLOWS) -> list[str]:
    """The workflows whose steps *run* ``hook`` by name.

    Only a step's `run:` and `with:` values count. A hook named in a YAML comment
    or in a step's own `name:` is a hook nobody invokes with a label that says
    otherwise, which is the failure this is here to catch.
    """
    pattern = re.compile(rf"(?<![\w-]){re.escape(hook)}(?![\w-])")
    named = []
    for filename, step in _workflow_steps(workflows):
        text = (
            str(step.get("run", "")) + "\n" + "\n".join(map(str, (step.get("with") or {}).values()))
        )
        if pattern.search(text):
            named.append(filename)
    return named


def hooks_without_an_invoker(path: Path = LEFTHOOK, workflows: Path = WORKFLOWS) -> list[str]:
    """Hooks neither git installs nor any workflow step runs."""
    return [
        hook
        for hook in declared_hooks(path)
        if hook not in GIT_HOOKS and not workflow_steps_naming(hook, workflows)
    ]


def bashisms_in(blocks: list[str]) -> list[str]:
    """Each `run:` block that reaches for something `/bin/sh` does not have."""
    return [
        f"{token!r} in {block!r}: {why}"
        for block in blocks
        for token, why in BASHISMS
        if token in block
    ]


def _hook_comment(hook: str, path: Path = LEFTHOOK) -> str:
    """The contiguous comment block written immediately above a top-level key."""
    lines = path.read_text(encoding="utf-8").splitlines()
    index = next(i for i, line in enumerate(lines) if line.startswith(f"{hook}:"))
    comment = []
    for line in reversed(lines[:index]):
        if not line.startswith("#"):
            break
        comment.append(line)
    return "\n".join(reversed(comment))


def _installed_block() -> list[str]:
    """What `install_workspace_hooks.render_block` writes into another workspace."""
    import importlib.util

    source = OWN_CHECKOUT_ROOT / "scripts" / "install_workspace_hooks.py"
    spec = importlib.util.spec_from_file_location("install_workspace_hooks", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.render_block(OWN_CHECKOUT_ROOT, "    ")


def _gate_scripts() -> list[str]:
    """The gates, from the one list of them."""
    listed = subprocess.run(
        ["bash", str(SCRIPTS / DISPATCHER), "--list"],
        capture_output=True,
        text=True,
        check=True,
    )
    return listed.stdout.split()


@pytest.fixture(name="planted")
def planted_fixture(tmp_path: Path):
    """A copy of lefthook.yml with one line changed, to prove a check goes red."""

    def plant(extra: str) -> Path:
        copy = tmp_path / "lefthook.yml"
        copy.write_text(LEFTHOOK.read_text(encoding="utf-8") + extra, encoding="utf-8")
        return copy

    return plant


# --------------------------------------------------------------------------- #
# C4 — every hook has an invoker
# --------------------------------------------------------------------------- #


def test_every_hook_is_installed_by_git_or_invoked_by_a_workflow_step():
    """C4. A hook nobody runs enforces nothing and still looks like a gate."""
    assert hooks_without_an_invoker() == []


def test_the_search_for_hooks_finds_the_ones_we_know_about():
    """C4. The check above passes vacuously if nothing reads as a hook."""
    assert {"pre-commit", "pre-push", "commit-msg", "post-merge"} <= set(declared_hooks())


def test_a_hook_with_no_invoker_is_reported(planted):
    """C4. Red when a hook nobody calls is added — the mutation this exists for."""
    copy = planted("\nnobody-runs-this:\n  commands:\n    noop:\n      run: true\n")

    assert hooks_without_an_invoker(copy) == ["nobody-runs-this"]


def test_a_hook_named_only_in_a_comment_or_a_step_label_has_no_invoker(tmp_path, planted):
    """C4. "Named in a workflow" must mean *run* there.

    A substring search over the workflow file would count a comment, so a hook
    could be documented into looking invoked. Kills that mutation.
    """
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    # The real CI-only hook is invoked here for real, so the one hook this
    # reports is the planted one and not simply every hook the stub forgot.
    (ci_only,) = ci_only_hooks()
    (workflows / "ci.yml").write_text(
        "jobs:\n"
        "  gates:\n"
        "    steps:\n"
        "      # nobody-runs-this is the hook this job is about\n"
        "      - name: lefthook run nobody-runs-this\n"
        f"        run: lefthook run {ci_only}\n",
        encoding="utf-8",
    )
    copy = planted("\nnobody-runs-this:\n  commands:\n    noop:\n      run: true\n")

    assert hooks_without_an_invoker(copy, workflows) == ["nobody-runs-this"]


# --------------------------------------------------------------------------- #
# C11 — every run: block is POSIX sh
# --------------------------------------------------------------------------- #


def test_no_run_block_reaches_for_a_bash_only_construct():
    """C11a. lefthook runs a job under /bin/sh — dash on most Linux runners."""
    assert bashisms_in(lefthook_config.run_blocks(LEFTHOOK)) == []


def test_run_blocks_are_read_through_the_same_parse_as_the_jobs():
    """C11a. A second YAML reader is a second answer that can drift.

    Every job `hook_jobs` reports must have its `run:` in `run_blocks`, so the
    POSIX check cannot be passing because it read a smaller config.
    """
    blocks = lefthook_config.run_blocks(LEFTHOOK)
    for hook in declared_hooks():
        for name, job in hook_jobs(LEFTHOOK, hook).items():
            assert job["run"] in blocks, (
                f"{hook}/{name}'s run: is not in lefthook_config.run_blocks()"
            )


def test_a_planted_bashism_is_reported(planted):
    """C11a. Red when a `[[` is planted — the mutation this exists for."""
    copy = planted(
        '\nplanted:\n  commands:\n    noop:\n      run: if [[ -n "$X" ]]; then true; fi\n'
    )

    assert bashisms_in(lefthook_config.run_blocks(copy))


@pytest.mark.parametrize(
    "body",
    [
        "run: for f in $(ls); do echo $f; done   # fine",
        "run: if (( 1 > 0 )); then true; fi",
        "run: source ./helper.sh",
        "run: function check() { true; }",
        'run: echo "${files[@]}"',
    ],
)
def test_each_bash_only_construct_is_caught_on_its_own(body, tmp_path):
    """C11a. One token's detection must not depend on another's being present."""
    copy = tmp_path / "lefthook.yml"
    copy.write_text(f"planted:\n  commands:\n    noop:\n      {body}\n", encoding="utf-8")

    reported = bashisms_in(lefthook_config.run_blocks(copy))

    assert bool(reported) is ("# fine" not in body), reported


def test_the_block_installed_into_other_workspaces_is_posix_too():
    """C11b. It runs on machines whose shell we do not choose."""
    runs = [line.split("run:", 1)[1] for line in _installed_block() if "run:" in line]

    assert bashisms_in(runs) == []


def test_the_installed_block_is_still_one_line_that_delegates():
    """C11b. It names no gate and defers to the one list of them.

    Growing it is the edit whose first symptom is somebody else's broken commit,
    and a reinstall in three repositories to undo.
    """
    runs = [line for line in _installed_block() if "run:" in line]

    assert len(runs) == 1, _installed_block()
    assert DISPATCHER in runs[0]
    for gate in _gate_scripts():
        assert gate not in runs[0], f"the installed block names {gate}; it must name none"


# --------------------------------------------------------------------------- #
# C3 — the CI-only hook
# --------------------------------------------------------------------------- #


def ci_only_hooks() -> list[str]:
    return [hook for hook in declared_hooks() if hook not in GIT_HOOKS]


def test_one_hook_exists_that_git_never_installs():
    """C3a. The gate jobs a server-only checkout has no other reason to install."""
    assert len(ci_only_hooks()) == 1, ci_only_hooks()


def test_the_ci_only_hook_runs_a_node_dependent_gate_and_moves_no_script():
    """C3a. It holds the node-dependent gates; it does not rewrite them."""
    (hook,) = ci_only_hooks()
    runs = " ".join(job["run"] for job in hook_jobs(LEFTHOOK, hook).values())

    assert DISPATCHER in runs or any(
        gate.endswith(".cjs") and gate in runs for gate in _gate_scripts()
    )
    # No gate script moved or rewritten: every gate is still where the one list
    # says it is, and every path the hook names is a file that exists.
    for gate in _gate_scripts():
        assert (SCRIPTS / gate).is_file(), f"{gate} is listed as a gate but is not in {SCRIPTS}"
    for token in runs.split():
        if token.startswith(".lefthook/scripts/"):
            assert (OWN_CHECKOUT_ROOT / token).is_file(), (
                f"the hook names {token}, which does not exist"
            )


def test_the_ci_only_hooks_jobs_are_read_by_name_in_written_order():
    """C3b. Through the existing seam, not a second parse."""
    (hook,) = ci_only_hooks()
    section = _config()[hook]

    assert "jobs" in section, "a `commands` map would run in name order, not written order"
    assert list(hook_jobs(LEFTHOOK, hook)) == [job["name"] for job in section["jobs"]]


def test_the_ci_only_hook_says_who_runs_it_and_how_to_run_it_by_hand():
    """C3c. Three claims on the declaration: CI-only, which step, the manual path."""
    (hook,) = ci_only_hooks()
    comment = _hook_comment(hook)

    # (a) only CI invokes it.
    assert re.search(r"only\b.*\bCI\b|\bCI\b.*\bonly\b", comment), comment
    # (b) which workflow step invokes it by name — cross-checked against the
    # workflows, so the comment cannot name a step that does not run it.
    named = workflow_steps_naming(hook)
    assert named, f"{hook} is named in no workflow step"
    assert any(workflow in comment for workflow in named), comment
    # (c) the manual equivalent, verbatim.
    assert "cd client && npm ci" in comment, comment
    assert f"bash .lefthook/scripts/{DISPATCHER} --repo . --scope worktree" in comment, comment


# --------------------------------------------------------------------------- #
# C6 — one job list, check-only decided inline
# --------------------------------------------------------------------------- #


def fix_capable_jobs() -> dict[str, dict]:
    """Jobs that can change the working tree: they fix, or they restage."""
    found = {}
    for hook in declared_hooks():
        for name, job in hook_jobs(LEFTHOOK, hook).items():
            if "--fix" in job["run"] or job.get("stage_fixed"):
                found[f"{hook}/{name}"] = job
    return found


def test_the_formatter_is_still_the_fix_capable_job_this_is_about():
    """C6. The check below says nothing if nothing reads as fix-capable."""
    assert "pre-commit/format-staged" in fix_capable_jobs()


def test_every_fix_capable_job_branches_on_check_only_in_its_own_run_block():
    """C6. Inline, per job — not a second job list and not a second script."""
    for label, job in fix_capable_jobs().items():
        assert "LEFTHOOK_CHECK_ONLY" in job["run"], f"{label} applies its fix unconditionally"


def test_there_is_no_second_job_list_and_no_check_only_script():
    """C6. The failure mode is two lists that drift, which is what AC4 forbids."""
    names = [label.split("/", 1)[1] for label in fix_capable_jobs()]

    assert not [name for name in names if "check-only" in name or "checkonly" in name], names
    assert not list(SCRIPTS.glob("*check-only*")), "a check-only script is a second code path"
    assert not list(SCRIPTS.glob("*check_only*")), "a check-only script is a second code path"


# --------------------------------------------------------------------------- #
# C10 — the declarations carry their reasons, and the negative is accurate
# --------------------------------------------------------------------------- #


def test_stage_fixed_carries_its_reason_on_the_line():
    """C10a. Why it batches the `git add`: the index lock, under `parallel: true`."""
    line = next(
        line
        for line in LEFTHOOK.read_text(encoding="utf-8").splitlines()
        if line.strip().startswith("stage_fixed:")
    )
    _, _, comment = line.partition("#")

    assert comment.strip(), f"no reason on the line: {line!r}"
    assert "git add" in comment
    assert "lock" in comment
    assert "parallel" in comment


def test_the_install_race_is_recorded_as_a_negative_with_its_evidence():
    """C10b. An accurate negative beats a `piped: true` for a hazard we lack."""
    text = LEFTHOOK.read_text(encoding="utf-8")
    comments = "\n".join(line for line in text.splitlines() if line.strip().startswith("#"))

    assert "worktree-bootstrap.lock" in comments, comments
    assert "test-prerequisites.sh" in comments


def test_no_hook_job_runs_an_install_so_the_negative_stays_true():
    """C10b. The comment is only honest while this holds; this is what checks it."""
    for hook in declared_hooks():
        for name, job in hook_jobs(LEFTHOOK, hook).items():
            for command in INSTALL_COMMANDS:
                assert command not in job["run"], (
                    f"{hook}/{name} runs `{command}`: lefthook.yml's install-race "
                    "negative is now false, and two parallel jobs can race it"
                )


def test_piped_is_declared_only_where_it_was_already_earned():
    """C10b. No `piped: true` is added for a hazard this repository does not have.

    pre-push has it for a different, measured reason (a push already refused by
    server-tests queued 40 minutes for client-tests). Anywhere else it would
    serialise jobs for nothing.
    """
    piped = [
        hook
        for hook, section in _config().items()
        if isinstance(section, dict) and section.get("piped")
    ]

    assert piped == ["pre-push"], piped


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split("."))


def test_a_lefthook_that_opens_a_pty_per_job_is_refused():
    """Before 2.1.6, parallel jobs raced `open("/dev/ptmx")` on macOS even with
    no terminal: 5 of 600 runs of 24 no-op jobs failed with `errno -6`, before
    the check itself ran. CI's pin has to clear the same floor.
    """
    floor = _version(_config()["min_version"])
    pins = re.findall(r"lefthook@([\d.]+)", (WORKFLOWS / "ci.yml").read_text(encoding="utf-8"))

    assert floor >= (2, 1, 6)
    assert pins
    assert all(_version(pin) >= floor for pin in pins), pins
