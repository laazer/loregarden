"""A migration reads the seed files that ship with it, wherever `repo_root` points.

The CLI points `repo_root` at the primary checkout to reach the shared database.
Run from a worktree, a migration that read seeds from there copied a primary
checkout's older files, or found none, and was recorded as applied anyway.

## Which setting a seed assertion reads — the rule, both arms

The question is never "which module is this test in". It is **which setting did
the code I am asserting ABOUT read the file through**. There are two answers,
and converting a site from one to the other breaks it:

**Arm (a) — a database migration.** An assertion about the content or existence
of a file under `agent_context/` that a MIGRATION reads — a role body named by
`AGENTS[slug]["role_file"]`, a `skills/<slug>/SKILL.md`, or an `agents/<MARKER>`
guide a refreshed role points at — reads that file through
`tests.role_refresh_helpers` (`seed_path`, `seed_body`), which resolve under
`settings.seed_context_dir`. That is the checkout the running code ships from
(`config.py:141`, resolved at `:356` from `_find_repo_root()`), and it has no
environment override, deliberately: `loregarden/db/migrations_role_refresh.py`
and every inline `_refresh_from_seed` read it, so the assertion must too.
Reading `settings.agent_context_dir` instead is two defects in one. It is
`repo_root / agent_context`, and `repo_root` IS overridden by
`LOREGARDEN_REPO_ROOT` (`config.py:355`) — so wherever the root is redirected,
which is exactly where a gate or a worktree-run CLI reruns the test, the
assertion reads a file the migration never touched and a correct change is
rejected. And even where the two settings coincide and it passes, it is
asserting about a DIFFERENT FILE than the migration copies, so it cannot catch
a seed shipping without the text its marker needs — the thing the test exists
to prove.

**Arm (b) — a boot seeder.** An assertion that compares a file against what a
BOOT SEEDER loaded KEEPS reading `settings.agent_context_dir`, and must NOT be
converted. `seed_builtin_agents` (`loregarden/services/studio_service.py:354,382`)
and `skill_seed_root` (`loregarden/services/skill_service.py:218`, used by
`seed_builtin_skills`, `get_skill` and `skill_search_dirs`) read
`settings.agent_context_dir`. A test comparing a `SKILL.md` or a role file
against what one of those loaded must read that file from the SAME setting, or
the comparison spans two different trees and fails under exactly the redirected
root this module is about. Converting arm (b) would fix 19 sites and break 6.

**Arm (c)** is neither: where the question genuinely is "what does the checkout
under `repo_root` hold", or where a test patches `agent_context_dir` to stand a
checkout up in a `tmp_path`, `agent_context_dir` is the right setting.

`test_no_test_asserts_about_a_migration_copied_seed_through_agent_context_dir`
below is the census that holds the rule over the whole tree: every
`settings.agent_context_dir` site under `server/tests/` is a failure unless it
is registered as arm (b) or arm (c) in `EXEMPT_SITES`.
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import warnings
from collections import Counter
from functools import cache
from importlib import import_module
from pathlib import Path
from typing import NamedTuple
from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.db.versions.person_judged_criteria import ROLES
from loregarden.db.versions.person_judgment_roles_again import m_person_judgment_roles_again
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.role_refresh_helpers import strip_role_marker

#: Where the subprocesses in this module are launched from, so the code they run
#: is THIS branch's.
#:
#: `OWN_CHECKOUT_ROOT`, never `REPO_ROOT`. `REPO_ROOT` follows
#: `LOREGARDEN_REPO_ROOT`, which the CLI points at the PRIMARY checkout — so a
#: `cwd` derived from it starts the subprocess inside a tree that does not hold
#: this branch's code, and the test either errors on an import that only exists
#: here or proves its claim about the wrong checkout. In a worktree with no
#: override the two coincide and it passes: this ticket's own vacuous green,
#: inside the guard that exists to stop it.
CODE_CHECKOUT = OWN_CHECKOUT_ROOT

#: The setting whose every use under `server/tests/` the census enumerates.
SETTING = "agent_context_dir"

#: The names an arm-(a) site reads its seed through. `seed_path` and `seed_body`
#: live in `tests.role_refresh_helpers` and resolve under `seed_context_dir`;
#: `seed_context_dir` itself is the setting they resolve under, which the two
#: modules that already got this right name directly.
SANCTIONED_SEED_READS = ("seed_path", "seed_body", "seed_context_dir")

#: This module owns the rule, so its own uses of `agent_context_dir` are exempt
#: BY THAT ROLE and not by appearing in a list of module names: the census
#: cannot be written without naming the setting it forbids, and
#: `test_a_role_refresh_ignores_an_agent_context_without_the_change` and the
#: behavioural map must patch it to prove a redirected root changes nothing.
RULE_OWNER = "test_migration_seed_dir.py"

# ---- AC3: the census over read sites ------------------------------------------------


class Site(NamedTuple):
    """One place under `server/tests/` that names `settings.agent_context_dir`."""

    module: str
    func: str
    kind: str  # "read" (an attribute read) or "patch" (a `patch.object` of it)
    line: int

    @property
    def key(self) -> tuple[str, str]:
        """What `EXEMPT_SITES` registers: the module and the function holding it.

        Not the line number, which every unrelated edit above it shifts. The
        count per key is registered with the reason, so a NEW site inside an
        already-exempt function is a failure too.
        """
        return (self.module, self.func)


#: **Polarity, and it is the opposite of an allowlist.** This table lists what
#: is EXEMPT from the rule in the module docstring. A site that is NOT here is a
#: FAILURE — the census fails closed, so a new `settings.agent_context_dir` use
#: anywhere under `server/tests/` must be argued for here by name, with the
#: boot seeder (arm b) or the `repo_root` question (arm c) it is about. Nothing
#: in this table lets drift pass; an entry is a claim a reviewer checks, and a
#: stale entry fails too.
EXEMPT_SITES: dict[tuple[str, str], tuple[int, str]] = {
    # ---- arm (b): compared against what a boot seeder loaded -------------------------
    ("test_adversarial_planning.py", "test_every_lane_skill_is_registered_and_fits_the_prompt"): (
        1,
        "arm (b): each lane's SKILL.md against `get_skill`, which resolves under "
        "`skill_seed_root` = settings.agent_context_dir (skill_service.py:218).",
    ),
    (
        "test_plan_artifact.py",
        "test_the_plan_skill_is_registered_without_frontmatter",
    ): (
        1,
        "arm (b): the plan SKILL.md against `get_skill`'s body, same setting "
        "`skill_seed_root` read it through (skill_service.py:218).",
    ),
    ("test_refactor_skill.py", "test_the_skill_reaches_an_agent_without_frontmatter"): (
        1,
        "arm (b): the refactor SKILL.md against `get_skill`'s body (skill_service.py:218).",
    ),
    (
        "test_merge_plan_and_test_lanes_migration.py",
        "test_the_skills_the_merged_stages_name_are_registered",
    ): (
        1,
        "arm (b): a SKILL.md against `get_skill` (skill_service.py:218). This module "
        "also NAMES migration modules, which is why the census scope is the read "
        "SITE and not the module — a module-level scope cannot separate the two.",
    ),
    (
        "test_blobert_verify_and_lanes_migration.py",
        "test_the_python_reviewer_is_seeded_with_a_role_scoped_to_blobert",
    ): (
        1,
        "arm (b): the python_reviewer role_file against the row "
        "`seed_builtin_agents` wrote, which read it through agent_context_dir "
        "(studio_service.py:354,382).",
    ),
    (
        "test_skill_failure_adversarial.py",
        "test_execute_marks_run_failed_when_declared_skill_is_missing",
    ): (
        1,
        "arm (b): asserts the error message names `skill_search_dirs`' default, "
        "which is settings.agent_context_dir / 'skills' (skill_service.py:218).",
    ),
    (
        "test_skill_name_reconciliation.py",
        "test_every_seeded_template_skill_resolves_under_chain",
    ): (
        2,
        "arm (b): passes the setting into `get_skill`/`skill_search_dirs` as the "
        "default root they themselves use (skill_service.py:218).",
    ),
    ("test_skill_search_chain.py", "test_skill_search_dirs_are_resolved_and_ordered"): (
        1,
        "arm (b): pins `skill_search_dirs`' own default, which IS "
        "settings.agent_context_dir / 'skills' (skill_service.py:218).",
    ),
    ("test_skill_search_chain.py", "test_skill_search_dirs_dedupes_workspace_matching_default"): (
        2,
        "arm (b): pins `skill_search_dirs`' own default (skill_service.py:218).",
    ),
    (
        "test_skill_search_chain.py",
        "test_skill_search_dirs_without_workspace_returns_default_only",
    ): (
        1,
        "arm (b): pins `skill_search_dirs`' own default (skill_service.py:218).",
    ),
    ("test_common_asset_caps.py", "<module>"): (
        1,
        "arm (b): measures the asset the loaders ship to agents, and "
        "`load_ui_primitives_doc` is handed agent_context_dir by its callers; a "
        "different tree would measure a different file than the one agents get. "
        "The second site went away when `load_memory_protocol_doc` stopped "
        "taking the dir (#1256) — which is the count arm of this census biting.",
    ),
    # ---- arm (c): the question really is what the checkout under repo_root holds -----
    ("test_registry_agents.py", "test_all_registry_agents_have_role_files"): (
        1,
        "arm (c): asks whether the checkout under repo_root holds every registry "
        "role file; no migration and no seeder is under test.",
    ),
    ("test_registry_agents.py", "test_all_registry_agents_reference_memory_protocol"): (
        1,
        "arm (c): reads the checkout's own role files as shipped prompts.",
    ),
    ("test_registry_agents.py", "test_no_role_file_repeats_its_own_prompt"): (
        2,
        "arm (c): walks the checkout's agent_context tree as a tree, not as a seed "
        "a migration copies.",
    ),
    ("test_registry_agents.py", "test_registry_role_paths_under_agent_context"): (
        2,
        "arm (c): the assertion IS about the agent_context dir's own boundary — "
        "that no registry path escapes it.",
    ),
    (
        "test_doctor_preflight_checks.py",
        "test_a_workspace_copy_of_the_section_warns_that_it_is_ignored",
    ): (
        1,
        "arm (c): asserts the doctor finding names the control plane's own "
        "agent_context dir, which is what the doctor reports.",
    ),
    ("test_doctor_preflight_checks.py", "no_shared_contract_fixture"): (
        1,
        "arm (c): patches the setting to stand a control plane with no contract up "
        "in tmp_path; the subject is the doctor check, not a seed file.",
    ),
    ("test_stage_report_contract_source.py", "shared_fixture"): (
        1,
        "arm (c): patches the setting to stand this control plane's agent_context "
        "up in tmp_path for the contract resolver.",
    ),
    (
        "test_stage_report_contract_source.py",
        "test_a_control_plane_without_the_section_gives_an_empty_contract",
    ): (
        1,
        "arm (c): patches the setting to an empty control plane; the subject is "
        "`resolve_stage_report_contract`, not a migration's seed.",
    ),
    (
        "test_stage_prompt_transport.py",
        "test_the_mcp_module_comes_from_the_control_plane_not_the_workspace",
    ): (
        1,
        "arm (c): patches the setting to a tmp control plane to prove the shared "
        "module comes from it rather than from the workspace.",
    ),
    (
        "test_control_plane_docs.py",
        "test_a_workspace_tree_gets_loregardens_docs_and_the_prompt_points_at_them",
    ): (
        1,
        "arm (c): compares the staged copy against the control plane's own "
        "agent_context tree, which is the tree `stage_control_plane_docs` copies "
        "FROM through this very setting (control_plane_docs.py:68).",
    ),
    ("test_control_plane_docs.py", "test_restaging_follows_loregardens_copy"): (
        1,
        "arm (c): patches the setting to stand a control plane's agent_context up "
        "in tmp_path; the subject is restaging, not a migration's seed.",
    ),
    (
        "test_control_plane_docs.py",
        "test_a_staging_failure_keeps_the_original_paths_and_says_why",
    ): (
        1,
        "arm (c): patches the setting to a missing root to prove staging fails "
        "soft and says why; the setting it reads is the one it patches.",
    ),
    (
        "test_studio_failure_surfacing.py",
        "test_a_root_with_no_agent_context_seeds_with_a_warning",
    ): (
        1,
        "arm (c): patches the setting to a missing root to prove the BOOT SEEDER "
        "warns; the setting under test is the one the seeder reads.",
    ),
}


def _settings_base(node: ast.expr) -> str | None:
    """The trailing name of ``node``, so `patch.object` and `getattr` are matched."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def _names_bound_to_the_setting(tree: ast.Module) -> set[str]:
    """Module-level constants whose value is the string `"agent_context_dir"`.

    Without this a module evades the census by spelling the setting once as a
    constant and using the name thereafter — `patch.object(settings, SETTING)`
    is not a string literal to `ast`. This module does exactly that, so the
    census would otherwise fail to find the rule owner it exempts, and the
    assertion that it DOES find it is what keeps this branch live.
    """
    bound: set[str] = set()
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and node.value.value == SETTING
        ):
            bound.update(t.id for t in node.targets if isinstance(t, ast.Name))
    return bound


def _is_the_setting(node: ast.expr, bound: set[str]) -> bool:
    """``node`` spells `"agent_context_dir"`, as a literal or via a bound name."""
    if isinstance(node, ast.Constant):
        return node.value == SETTING
    return isinstance(node, ast.Name) and node.id in bound


def _sites_in(source: str, module: str) -> list[Site]:
    tree = ast.parse(source)
    bound = _names_bound_to_the_setting(tree)
    found: list[Site] = []

    def walk(node: ast.AST, func: str) -> None:
        kind: str | None = None
        if isinstance(node, ast.Attribute) and node.attr == SETTING:
            # ANY `.agent_context_dir`, not only `settings.agent_context_dir`:
            # `from loregarden.config import settings as cfg` would otherwise
            # walk straight past the census. No test reads that attribute off
            # anything but a settings object, so this costs no false positives
            # and closes the alias hole. `test_an_aliased_settings_import_is_still_a_site`
            # is what keeps it closed.
            kind = "read"
        elif (
            isinstance(node, ast.Call)
            and _settings_base(node.func) in {"object", "getattr"}
            and len(node.args) >= 2
            and _is_the_setting(node.args[1], bound)
        ):
            kind = "patch" if _settings_base(node.func) == "object" else "read"
        if kind is not None:
            found.append(Site(module, func, kind, node.lineno))
        inner = node.name if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) else func
        for child in ast.iter_child_nodes(node):
            walk(child, inner)

    walk(tree, "<module>")
    return found


def own_tests_dir() -> Path:
    """This branch's own `server/tests/`.

    `OWN_CHECKOUT_ROOT`, never `REPO_ROOT`: `REPO_ROOT` follows
    `LOREGARDEN_REPO_ROOT`, which the CLI points at the PRIMARY checkout to
    reach the shared database. A census anchored there would grep that tree and
    report green on a branch that changed nothing — this module's own defect
    reproduced inside its own guard. See
    `test_the_census_reads_this_branchs_tree_not_the_redirected_root`.
    """
    return OWN_CHECKOUT_ROOT / "server" / "tests"


@cache
def _test_sources() -> dict[str, str]:
    """Every module under this branch's `server/tests/`, read once per process.

    A census that parsed all 1,000-odd of them would spend seconds no assertion
    needs; the callers filter on a substring first and parse only what can
    possibly match. The 5s per-test ceiling (`tests/slow_test_ceiling.py`) is
    what makes that mandatory rather than tidy.
    """
    return {
        path.name: path.read_text(encoding="utf-8")
        for path in sorted(own_tests_dir().rglob("*.py"))
    }


def agent_context_dir_sites() -> list[Site]:
    """Every `settings.agent_context_dir` read and patch under this branch's tests."""
    return [
        site
        for module, source in sorted(_test_sources().items())
        if SETTING in source
        for site in _sites_in(source, module)
    ]


def test_no_test_asserts_about_a_migration_copied_seed_through_agent_context_dir():
    """The rule in the module docstring, held over the tree rather than over edits.

    Four edits (or nineteen) prove nothing: the next module added drifts back.
    So the pattern is what is pinned. Every `settings.agent_context_dir` site
    under `server/tests/` must be registered in `EXEMPT_SITES` as arm (b) or
    arm (c), with a reason naming the boot seeder or the `repo_root` question it
    is about. An arm-(a) site — a seed a MIGRATION copies — has no entry and
    cannot be given one: it reads the file through `tests.role_refresh_helpers`
    instead.
    """
    sites = agent_context_dir_sites()

    assert len(sites) >= len(EXEMPT_SITES), (
        f"the walk of {own_tests_dir()} found only {len(sites)} sites, fewer than the "
        f"{len(EXEMPT_SITES)} already registered — a walk that silently matches "
        "nothing must not pass"
    )
    assert any(site.module == RULE_OWNER for site in sites), (
        f"{RULE_OWNER} names the setting in its own census and patches it in two "
        "tests; finding none of them means the walk or the matcher is broken"
    )

    counted = Counter(site.key for site in sites if site.module != RULE_OWNER)
    unregistered = sorted(key for key in counted if key not in EXEMPT_SITES)
    miscounted = sorted(
        (key, counted[key], EXEMPT_SITES[key][0])
        for key in counted
        if key in EXEMPT_SITES and counted[key] != EXEMPT_SITES[key][0]
    )
    stale = sorted(key for key in EXEMPT_SITES if key not in counted)

    assert not unregistered, (
        "these sites read or patch `settings.agent_context_dir` and are registered "
        "nowhere:\n"
        + "\n".join(f"  {module}::{func}" for module, func in unregistered)
        + "\n\nIf the assertion is about a file a DATABASE MIGRATION copies (arm a), "
        "read it through `tests.role_refresh_helpers.seed_path`/`seed_body`, which "
        "resolve under `settings.seed_context_dir` — the setting the migration reads "
        "and the one `LOREGARDEN_REPO_ROOT` does not redirect. If it compares a file "
        "against what a BOOT SEEDER loaded (arm b: `seed_builtin_agents`, "
        "`seed_builtin_skills`/`get_skill`/`skill_search_dirs`), or genuinely asks "
        "what the checkout under `repo_root` holds (arm c), leave it and register it "
        "in EXEMPT_SITES with that reason."
    )
    assert not miscounted, (
        "these registered functions gained or lost a site, so the reason on file no "
        "longer covers what is there:\n"
        + "\n".join(
            f"  {module}::{func}: found {found}, registered {expected}"
            for (module, func), found, expected in miscounted
        )
    )
    assert not stale, (
        "these EXEMPT_SITES entries name no site any more; drop them so the table "
        "stays a statement about the tree:\n"
        + "\n".join(f"  {module}::{func}" for module, func in stale)
    )


# ---- AC4: the census reads THIS branch, not whatever the root was redirected to -----


@pytest.mark.slow(
    reason="a fresh interpreter is the only thing that can tell OWN_CHECKOUT_ROOT "
    "from REPO_ROOT, since both are resolved at import; the subprocess pays "
    "loregarden's import cost (~3s) before the census runs at all"
)
def test_the_census_reads_this_branchs_tree_not_the_redirected_root(tmp_path):
    """Run under a redirected `LOREGARDEN_REPO_ROOT`, the census still reads here.

    This is the ticket's own defect turned on its own guard. `REPO_ROOT` follows
    the override, so a census anchored there would enumerate the PRIMARY
    checkout's tests — vacuously green on a branch that changed nothing, exactly
    where the gate runs it. A subprocess is what makes the check able to fail:
    both roots are resolved at import, so only a fresh interpreter started under
    the override can tell `OWN_CHECKOUT_ROOT` from `REPO_ROOT`.
    """
    decoy_root = tmp_path / "decoy-checkout"
    decoy_tests = decoy_root / "server" / "tests"
    decoy_tests.mkdir(parents=True)
    (decoy_root / "lefthook.yml").write_text("# a checkout, as far as repo_paths cares\n")
    (decoy_tests / "test_decoy_seed_site.py").write_text(
        "from loregarden.config import settings\n\n\n"
        "def test_decoy():\n"
        "    assert settings.agent_context_dir\n",
        encoding="utf-8",
    )

    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "from tests.repo_paths import OWN_CHECKOUT_ROOT, REPO_ROOT\n"
            "from tests.test_migration_seed_dir import agent_context_dir_sites\n"
            "sites = agent_context_dir_sites()\n"
            "print('REPO_ROOT', REPO_ROOT)\n"
            "print('OWN_CHECKOUT_ROOT', OWN_CHECKOUT_ROOT)\n"
            "print('COUNT', len(sites))\n"
            "print('MODULES', ' '.join(sorted({s.module for s in sites})))\n",
        ],
        env=os.environ | {"LOREGARDEN_REPO_ROOT": str(decoy_root)},
        capture_output=True,
        text=True,
        check=True,
        cwd=CODE_CHECKOUT / "server",
    )
    lines = dict(line.split(" ", 1) for line in out.stdout.splitlines())

    assert Path(lines["REPO_ROOT"]) == decoy_root, (
        "the override did not take, so this test could not have caught a census "
        f"anchored on REPO_ROOT: {out.stdout}"
    )
    assert Path(lines["OWN_CHECKOUT_ROOT"]) == OWN_CHECKOUT_ROOT
    assert "test_decoy_seed_site.py" not in lines["MODULES"], (
        "the census enumerated the redirected checkout's tests, not this branch's"
    )
    # A file this branch holds, whose site is arm (c) and stays after the fix.
    assert "test_registry_agents.py" in lines["MODULES"], out.stdout
    assert int(lines["COUNT"]) >= len(EXEMPT_SITES), out.stdout


# ---- AC5: the behavioural map and the partition, both derived ------------------------

#: Where a migration lives: a registered version, or one of the `db/migrations_*`
#: helpers the versions call into.
MIGRATION_GLOBS = (
    ("loregarden", "db", "versions", "*.py"),
    ("loregarden", "db", "migrations_*.py"),
)

#: The names a migration module exports a module-level role table under. The
#: behavioural map reads the markers from the table rather than restating them.
ROLE_TABLE_NAMES = ("REFRESHES", "ROLES", "_ROLES")

#: Floors, so a walk that silently matches nothing cannot pass. Measured at
#: f5493b60d: 27 seed-reading modules, 11 exporting a table.
SEED_READING_MIGRATION_FLOOR = 26
ROLE_TABLE_MIGRATION_FLOOR = 8


def _migration_paths() -> list[Path]:
    server = OWN_CHECKOUT_ROOT / "server"
    paths: list[Path] = []
    for parts in MIGRATION_GLOBS:
        parent = server.joinpath(*parts[:-1])
        paths.extend(p for p in sorted(parent.glob(parts[-1])) if p.stem != "__init__")
    return paths


def _reads_a_seed(tree: ast.Module) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr == "seed_context_dir":
            return True
        if isinstance(node, ast.Name) and node.id == "refresh_role_from_seed":
            return True
        if isinstance(node, ast.ImportFrom) and any(
            alias.name == "refresh_role_from_seed" for alias in node.names
        ):
            return True
    return False


def _role_table_name(tree: ast.Module) -> str | None:
    for node in tree.body:
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, ast.AnnAssign):
            targets = [node.target]
        for target in targets:
            if isinstance(target, ast.Name) and target.id in ROLE_TABLE_NAMES:
                return target.id
    return None


def discover_seed_reading_migrations(paths: list[Path]) -> dict[str, str | None]:
    """``{module stem: its role table's name or None}`` over ``paths``.

    The seam `test_the_migration_walk_answers_the_tree_it_is_given` drives with
    synthetic modules, so a derivation quietly replaced by a literal dict of the
    right size cannot pass the floors and call it discovery.
    """
    found: dict[str, str | None] = {}
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if _reads_a_seed(tree):
            found[path.stem] = _role_table_name(tree)
    return found


@cache
def seed_reading_migrations() -> dict[str, str | None]:
    """Every migration module in this checkout that reads a seed, and its table.

    Derived by walking the tree, never a hand-written list: a module added
    without a test cannot hide by not being mentioned here.
    """
    return discover_seed_reading_migrations(_migration_paths())


def _module_imports(source: str, stem: str) -> bool:
    """``source`` imports the MODULE ``stem``, not just a name out of it.

    `from loregarden.db.versions import surface_record_roles as roles_migration`
    counts; `from ...visual_lane_records_its_result import ROLES` does not. The
    module object is what the behavioural map needs, and importing it is what
    makes a test module that migration's own test rather than a module that
    borrowed one of its constants.
    """
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom) and any(alias.name == stem for alias in node.names):
            return True
        if isinstance(node, ast.Import) and any(
            alias.name.split(".")[-1] == stem for alias in node.names
        ):
            return True
    return False


def _names_migration(source: str, stem: str) -> bool:
    """``source`` imports the migration module ``stem``, or a name out of it.

    AST, not a substring: `ui_roles_modal_and_hierarchy` is named in another
    module's DOCSTRING, and a docstring mention is not a test of its seed. The
    partition would otherwise record it as covered by a module that never reads
    its file.
    """
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            if node.module and node.module.split(".")[-1] == stem:
                return True
            if any(alias.name == stem for alias in node.names):
                return True
        if isinstance(node, ast.Import) and any(
            alias.name.split(".")[-1] == stem for alias in node.names
        ):
            return True
    return False


def _defines(source: str, name: str) -> bool:
    return any(
        isinstance(node, ast.FunctionDef) and node.name == name for node in ast.parse(source).body
    )


def derive_behavioural_map(sources: dict[str, str], tables: set[str]) -> list[tuple[str, str]]:
    """`(test module stem, migration module stem)` pairs over the inputs given.

    A LIST OF PAIRS, not a dict keyed on the test module: one test module can
    name several migrations, and a dict silently kept whichever the iteration
    order reached last — so a matcher loosened from "imports the module" to
    "mentions it" produced the same two-entry map and nothing failed.

    A pair qualifies when the migration exports a module-level role table AND
    the test module imports that migration MODULE (not merely a constant out of
    it, which is how `visual_lane_records_its_result` is reached) AND exposes
    `_seed`, the accessor the map calls.
    """
    return [
        (module.removesuffix(".py"), stem)
        for module, source in sorted(sources.items())
        if module != RULE_OWNER and "def _seed(" in source and _defines(source, "_seed")
        for stem in sorted(tables)
        if _module_imports(source, stem)
    ]


def derived_behavioural_map() -> list[tuple[str, str]]:
    """`derive_behavioural_map` over this checkout, derived and never hand-written.

    At f5493b60d that is two pairs — `surface_record_roles` and
    `gatekeeper_findings_test_rule`; the ticket's description quoted one.
    Nothing is listed by hand, so a new table-exporting migration whose test
    module exposes `_seed` joins the map by existing.
    """
    tables = {stem for stem, table in seed_reading_migrations().items() if table}
    return derive_behavioural_map(_test_sources(), tables)


def _role_entries(stem: str, table: str) -> list[tuple[str, str, str]]:
    """``(slug, role_file, marker)`` out of either table shape.

    `REFRESHES`/`ROLES`/`_ROLES` is a tuple of triples in some modules and a
    dict of `slug -> (role_file, marker)` in others, so the shape is normalised
    rather than assumed. Rows whose marker is not text are dropped
    (`type_checks_at_the_boundary` pins content hashes): `marker in body` is not
    the assertion those make.
    """
    package = "loregarden.db" if stem.startswith("migrations_") else "loregarden.db.versions"
    value = getattr(import_module(f"{package}.{stem}"), table)
    rows = (
        [(slug, *rest) for slug, rest in value.items()]
        if hasattr(value, "items")
        else [tuple(row) for row in value]
    )
    return [
        (slug, role_file, marker)
        for slug, role_file, marker in rows
        if isinstance(role_file, str) and isinstance(marker, str)
    ]


class SeedReadingMigrationHasNoTest(UserWarning):
    """A seed-reading migration whose seed no test module reads.

    Reported rather than failed: a different defect from a test reading the
    wrong setting, and failing on it would make this ticket unlandable on a gap
    it did not create. pytest's warnings summary is where this shows up.
    """


def test_the_migration_walk_finds_the_seed_readers_and_the_table_exporters():
    """Floors, so a glob that matches nothing cannot pass the derivation silently."""
    found = seed_reading_migrations()
    tables = {stem: table for stem, table in found.items() if table}

    assert len(found) >= SEED_READING_MIGRATION_FLOOR, sorted(found)
    assert len(tables) >= ROLE_TABLE_MIGRATION_FLOOR, tables


def test_a_migrations_own_tests_read_the_seed_the_migration_reads(tmp_path):
    """A seed assertion must name `seed_context_dir`, the checkout the code ships
    from, not `agent_context_dir`, which `LOREGARDEN_REPO_ROOT` redirects.

    The behavioural half of the rule: with the redirected setting pointed at an
    empty directory, each paired test module's `_seed` still returns the body
    carrying the marker its migration looks for. The map is DERIVED from the
    migration modules exporting a role table, so a fix cannot land on one module
    and leave the rest.
    """
    tables = {stem: table for stem, table in seed_reading_migrations().items() if table}
    pairs = derived_behavioural_map()

    assert len(pairs) >= 2, pairs
    assert len(pairs) == len(set(pairs)), f"a pair is derived twice: {pairs}"
    with mock.patch.object(settings, SETTING, tmp_path / "elsewhere"):
        for module_name, stem in pairs:
            module = __import__(f"tests.{module_name}", fromlist=["_seed"])
            entries = _role_entries(stem, tables[stem])
            assert entries, f"{stem}.{tables[stem]} yielded no (slug, file, marker) rows"
            for _slug, role_file, marker in entries:
                # The patch is live and the read really does cross settings: a
                # `_seed` reading `agent_context_dir` would raise here, so
                # dropping the patch cannot leave this test quietly vacuous.
                assert not (settings.agent_context_dir / role_file).exists(), (
                    "the patched agent_context_dir holds the seed, so this test "
                    "would pass whichever setting `_seed` read"
                )
                body = module._seed(role_file)
                assert marker in body, (
                    f"{module_name}._seed({role_file!r}) must read "
                    f"settings.seed_context_dir, the checkout this code ships from. "
                    f"Reading agent_context_dir makes the assertion depend on where "
                    f"LOREGARDEN_REPO_ROOT points, and the gate points it elsewhere."
                )


def test_every_seed_reading_migration_is_covered_by_the_map_or_the_census():
    """One partition over every seed-reading migration module, in three buckets.

    This replaces the original criterion 2, which was unsatisfiable as written:
    'carries a role-refresh table' is 11 modules, 'any other whose migration
    calls refresh_role_from_seed' is 27, and it named `block_kind_prompts`,
    which is in neither — `migrations_block_kind_prompts` holds no table and
    uses its own inline `_refresh_from_seed`. Satisfying the literal union would
    mean hoisting thirteen migrations' inline markers into tables, which the
    ticket's out-of-scope forbids.

    The third bucket REPORTS AND PASSES. A seed-reading migration whose seed no
    test module reads is a different defect from a test reading the wrong
    setting, and failing on it would make this ticket unlandable on a gap it did
    not create. It is a follow-up ticket, named here so it cannot be forgotten.
    """
    found = seed_reading_migrations()
    mapped = {stem for _test_module, stem in derived_behavioural_map()}
    sources = _test_sources()

    def read_through_the_rule(stem: str) -> list[str]:
        return [
            module
            for module, source in sources.items()
            if any(name in source for name in SANCTIONED_SEED_READS)
            and _names_migration(source, stem)
        ]

    by_map = sorted(stem for stem in found if stem in mapped)
    by_census = sorted(stem for stem in found if stem not in mapped and read_through_the_rule(stem))
    untested = sorted(set(found) - set(by_map) - set(by_census))

    assert by_map, "the derived behavioural map covered nothing"
    assert set(by_map) | set(by_census) | set(untested) == set(found)
    assert not (set(by_map) & set(by_census)), "a module cannot be in two buckets"
    assert len(by_map) + len(by_census) + len(untested) == len(found), (
        "the three buckets overlap, so the partition proves nothing: "
        f"map={by_map} census={by_census} untested={untested}"
    )
    for stem in untested:
        warnings.warn(
            f"{stem} reads a seed, and no test module naming it reads that seed "
            f"through any of {SANCTIONED_SEED_READS}. Reported, not failed: a "
            "migration with no seed test is a follow-up ticket.",
            SeedReadingMigrationHasNoTest,
            stacklevel=1,
        )


# ---- the two tests this module started as -------------------------------------------


def test_seeds_come_from_the_running_code_not_repo_root(tmp_path):
    env = os.environ | {"LOREGARDEN_REPO_ROOT": str(tmp_path)}
    out = subprocess.run(
        [
            sys.executable,
            "-c",
            "from loregarden.config import settings; "
            "print(settings.agent_context_dir); print(settings.seed_context_dir)",
        ],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        cwd=CODE_CHECKOUT / "server",
    )
    agent_context, seed = out.stdout.split()
    assert Path(agent_context) == tmp_path / "agent_context"
    assert Path(seed) == CODE_CHECKOUT / "agent_context"


def test_a_role_refresh_ignores_an_agent_context_without_the_change(isolated_db, tmp_path):
    with Session(isolated_db) as session:
        for slug, (_, marker) in ROLES.items():
            strip_role_marker(session, slug, marker)
    with mock.patch.object(settings, SETTING, tmp_path), isolated_db.begin() as conn:
        m_person_judgment_roles_again(conn)
    with Session(isolated_db) as session:
        for slug, (_, marker) in ROLES.items():
            agent = session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()
            assert marker in agent.role_body, slug


# ---- the break pass: mutants that would otherwise survive ---------------------------
#
# Each test below names the smallest change to the guard above that would still
# pass everything else, and kills it. They are about the GUARD, not about the
# migrations: a census that cannot fail is worse than no census, because it
# reports green over exactly the drift it was written to stop.


def test_the_census_scope_is_the_read_site_not_the_module():
    """Mutant: key `EXEMPT_SITES` on the module alone.

    `test_merge_plan_and_test_lanes_migration.py` both NAMES migration modules
    and holds a correct arm-(b) read. Exempt by module and the arm-(a) site a
    future round adds to it is exempt too, silently — the one hole the census
    exists to close.
    """
    source = (
        "from loregarden.config import settings\n\n\n"
        "def test_arm_b_read():\n"
        "    assert settings.agent_context_dir\n\n\n"
        "def test_a_new_arm_a_read():\n"
        "    assert settings.agent_context_dir / 'agents/x.md'\n"
    )

    sites = _sites_in(source, "test_two_functions.py")

    assert {site.key for site in sites} == {
        ("test_two_functions.py", "test_arm_b_read"),
        ("test_two_functions.py", "test_a_new_arm_a_read"),
    }, sites


def test_a_second_site_in_an_exempt_function_is_counted_separately():
    """Mutant: register the key without the count.

    The reason on file covers the site that was argued for. A read ADDED to an
    already-exempt function is a new claim, so the census compares counts, not
    just keys.
    """
    source = (
        "from loregarden.config import settings\n\n\n"
        "def test_one_function():\n"
        "    a = settings.agent_context_dir\n"
        "    b = settings.agent_context_dir / 'agents/x.md'\n"
        "    return a, b\n"
    )

    sites = _sites_in(source, "test_one.py")

    assert len(sites) == 2, sites
    assert len({site.key for site in sites}) == 1, sites


def test_an_aliased_settings_import_is_still_a_site():
    """Mutant: require the attribute's base to be spelled `settings`.

    `from loregarden.config import settings as cfg` then reads
    `cfg.agent_context_dir`, which a base-name matcher walks straight past.
    """
    source = (
        "from loregarden.config import settings as cfg\n\n\n"
        "def test_aliased():\n"
        "    assert cfg.agent_context_dir\n"
    )

    sites = _sites_in(source, "test_aliased.py")

    assert [site.key for site in sites] == [("test_aliased.py", "test_aliased")], sites


def test_a_setting_named_through_a_constant_is_still_a_site():
    """Mutant: match only string literals.

    A module can spell the setting once as a constant and use the name after
    that — which is what THIS module does — and `patch.object(settings, NAME)`
    carries no literal for `ast` to see.
    """
    source = (
        "from unittest import mock\n\n"
        "from loregarden.config import settings\n\n"
        'WHICH = "agent_context_dir"\n\n\n'
        "def test_patches_through_a_constant(tmp_path):\n"
        "    with mock.patch.object(settings, WHICH, tmp_path):\n"
        "        pass\n"
    )

    sites = _sites_in(source, "test_constant.py")

    assert [(site.key, site.kind) for site in sites] == [
        (("test_constant.py", "test_patches_through_a_constant"), "patch")
    ], sites


def test_a_module_with_no_mention_of_the_setting_yields_no_sites():
    """The census must not fire on an unrelated module: a matcher that returned
    every attribute would make `EXEMPT_SITES` unmaintainable and the failure
    message meaningless."""
    source = "def test_unrelated():\n    assert True\n"

    assert _sites_in(source, "test_unrelated.py") == []


def test_the_migration_walk_answers_the_tree_it_is_given(tmp_path):
    """Mutant: replace the derivation with a literal dict of the right size.

    The floors only check a count, which a hand-written list satisfies forever.
    Driving the walk over synthetic modules is what proves it reads a tree.
    """
    (tmp_path / "reads_through_the_setting.py").write_text(
        "from loregarden.config import settings\n\n"
        'ROLES = (("a", "agents/a.md", "marker"),)\n\n\n'
        "def m(conn):\n"
        "    (settings.seed_context_dir / ROLES[0][1]).read_text()\n",
        encoding="utf-8",
    )
    (tmp_path / "calls_the_shared_refresh.py").write_text(
        "from loregarden.db.migrations_role_refresh import refresh_role_from_seed\n\n\n"
        "def m(conn):\n"
        '    refresh_role_from_seed(conn, "a", "agents/a.md", "marker")\n',
        encoding="utf-8",
    )
    (tmp_path / "touches_no_seed.py").write_text(
        'def m(conn):\n    conn.execute("select 1")\n', encoding="utf-8"
    )

    found = discover_seed_reading_migrations(sorted(tmp_path.glob("*.py")))

    assert found == {
        "reads_through_the_setting": "ROLES",
        "calls_the_shared_refresh": None,
    }, found


def test_the_behavioural_map_pairs_only_a_module_import_and_a_seed_accessor():
    """Mutant: pair on any mention of the migration, or skip the `_seed` check.

    Pairing on a mention makes `test_surface_record_roles_migration` the test of
    `visual_lane_records_its_result` too (it imports that module's ROLES as a
    constant) and of `ui_roles_modal_and_hierarchy` (named only in its
    docstring) — three entries where the behavioural map has one. Skipping the
    `_seed` check pairs modules the map then cannot call.
    """
    sources = {
        "test_pairs.py": (
            "from loregarden.db.versions import real_migration as m\n"
            "from loregarden.db.versions.constant_only import ROLES\n"
            "from loregarden.config import settings\n\n\n"
            '"""mentions mentioned_only in prose."""\n\n\n'
            "def _seed(role_file):\n"
            "    return (settings.seed_context_dir / role_file).read_text()\n"
        ),
        "test_no_accessor.py": ("from loregarden.db.versions import real_migration as m\n"),
        RULE_OWNER: (
            "from loregarden.db.versions import real_migration as m\n\n\n"
            "def _seed(role_file):\n    return role_file\n"
        ),
    }
    tables = {"real_migration", "constant_only", "mentioned_only"}

    assert derive_behavioural_map(sources, tables) == [("test_pairs", "real_migration")]


def test_a_docstring_mention_does_not_cover_a_migration_in_the_partition():
    """Mutant: ask the partition's coverage question with `stem in source`.

    Half this tree's modules name another migration in prose. A substring test
    records those as covered, so a migration whose seed nothing reads looks
    tested and the third bucket goes quiet.
    """
    prose_only = '"""Modelled on layout_by_question.ROLES."""\n\nseed_body = 1\n'
    imports_it = "from loregarden.db.versions.layout_by_question import ROLES\n"

    assert not _names_migration(prose_only, "layout_by_question")
    assert _names_migration(imports_it, "layout_by_question")


def test_both_arms_of_the_rule_are_written_down_where_the_guard_lives():
    """The rule is the deliverable, not the edits: an implementer who cannot read
    which setting to use reintroduces the defect in the next module. So the
    docstring must name both arms, both settings, the boot seeders, and why arm
    (b) must not be converted."""
    rule = __doc__ or ""

    for required in (
        "seed_context_dir",
        "agent_context_dir",
        "seed_path",
        "seed_body",
        "role_refresh_helpers",
        "seed_builtin_agents",
        "skill_seed_root",
        "LOREGARDEN_REPO_ROOT",
        "Arm (a)",
        "Arm (b)",
    ):
        assert required in rule, f"the module docstring never names {required!r}"
    assert "must NOT be\nconverted" in rule or "must NOT be converted" in rule, (
        "the docstring must say that arm (b) is not to be converted, not merely that it exists"
    )
