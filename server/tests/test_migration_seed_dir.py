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
import inspect
import os
import subprocess
import sys
from collections import Counter
from functools import cache
from importlib import import_module
from pathlib import Path

_FUNCTION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef)
from typing import Any, NamedTuple
from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.db.versions.person_judged_criteria import ROLES
from loregarden.db.versions.person_judgment_roles_again import m_person_judgment_roles_again
from loregarden.models.domain import StudioAgent
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT
from tests.role_refresh_helpers import seed_body, strip_role_marker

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
        inner = node.name if isinstance(node, _FUNCTION_NODES) else func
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

#: The one name a migration module exports its module-level role table under.
#: The behavioural map reads the rows from the table rather than restating the
#: markers.
#:
#: ONE name, and this narrowing lands AFTER the renames, never before: ordered
#: first it drops `REFRESHES`/`_ROLES` modules out of the map, and the floor
#: below then passes on nothing.
ROLE_TABLE_NAMES = ("ROLES",)

#: The two names this tree used to spell the table, which nothing may spell
#: again: a second name is a second shape, and a second shape is what put
#: `type_checks_at_the_boundary` outside the map while it exported a table.
RETIRED_ROLE_TABLE_NAMES = ("REFRESHES", "_ROLES")

#: Floors, so a walk that silently matches nothing cannot pass. Measured at
#: cdaf2e3bf plus `visual_qa_role_under_cap`, `verifier_settles_amended_only`,
#: `criteria_one_per_class`, `ticket_scoper_rules_merged`, `edited_roles_restored`,
#: `ticket_premises_and_survey_share`, `review_directive_in_roles`,
#: `stale_learning_and_debugger_roles`, `real_samples_and_listed_checks`,
#: `static_qa_into_architecture` and `late_findings_defer`: 39 seed-reading modules, 33
#: of them exporting a role table, and 33 modules calling
#: `refresh_role_from_seed`.
SEED_READING_MIGRATION_FLOOR = 39
ROLE_TABLE_MIGRATION_FLOOR = 33

#: How many modules call `refresh_role_from_seed`, measured as above. The
#: caller set itself is derived by AST below; this is the floor-and-ceiling that
#: makes a walk matching nothing, or matching a mention, fail.
REFRESH_CALLER_COUNT = 33

#: The module that DEFINES `refresh_role_from_seed`. It names the function on
#: every line of its own body and must not count itself as a caller.
ROLE_REFRESH_DEFINER = "migrations_role_refresh"

#: How many `(test module, migration)` pairs the behavioural map derives: EVERY
#: `refresh_role_from_seed` caller, with no exception.
#:
#: It was `REFRESH_CALLER_COUNT - 1` while `gatekeeper_rejects_on_criteria` had
#: no test module to hang `_seed` on. `tests/test_gatekeeper_rejects_on_criteria_migration.py`
#: is that module (lg-carry-product-3231 R2), so the one exception is gone and
#: the two numbers are the same number.
BEHAVIOURAL_PAIR_COUNT = REFRESH_CALLER_COUNT

#: `refresh_role_from_seed` callers the behavioural map deliberately does not
#: cover, with the reason and where it is fixed.
#:
#: EMPTY, and that is the claim: every one of the 22 callers has a pair. It is
#: kept rather than deleted because it is the only place a future exception
#: could be recorded with a reason, and
#: `test_no_refresh_caller_is_recorded_as_deliberately_uncovered` pins it empty
#: so an entry cannot arrive as the cheap way to make the coverage test green.
#:
#: HAND-WRITTEN, and nothing derives it: a module that drops out of coverage
#: cannot land in here by itself, so
#: `test_every_refresh_role_from_seed_caller_has_a_behavioural_pair` fails on it.
NO_BEHAVIOURAL_PAIR: dict[str, str] = {}

#: Seed-reading migrations that deliberately export NO role table, with the
#: reason. Also hand-written, for the same reason as above.
NO_FIXED_TABLE: dict[str, str] = {
    "migrations_block_kind_prompts": (
        "it does not call refresh_role_from_seed: it loops AGENTS.items() with its own "
        "_refresh_from_seed against one shared BLOCK_KIND_SENTENCE, so it has no fixed "
        "slug set, and a frozen slug list here would be a second source of truth for "
        "AGENTS that drifts the first time an agent is added"
    ),
}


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


@cache
def _parsed(source: str) -> ast.Module:
    """``source``'s AST, parsed once.

    The census asks every one of ~700 test sources about every one of 28
    migrations, so re-parsing per question put three tests over the per-test
    time ceiling. Sources are immutable strings read off disk, so caching on
    the text is caching on the file.
    """
    return ast.parse(source)


def _module_imports(source: str, stem: str) -> bool:
    """``source`` imports the MODULE ``stem``, not just a name out of it.

    `from loregarden.db.versions import surface_record_roles as roles_migration`
    counts; `from ...visual_lane_records_its_result import ROLES` does not. The
    module object is what the behavioural map needs, and importing it is what
    makes a test module that migration's own test rather than a module that
    borrowed one of its constants.
    """
    return stem in _modules_imported(source)


@cache
def _modules_imported(source: str) -> frozenset[str]:
    """Module stems ``source`` imports as MODULES, indexed once per source."""
    stems: set[str] = set()
    for node in ast.walk(_parsed(source)):
        if isinstance(node, ast.ImportFrom):
            stems |= {alias.name for alias in node.names}
        if isinstance(node, ast.Import):
            stems |= {alias.name.split(".")[-1] for alias in node.names}
    return frozenset(stems)


def _names_migration(source: str, stem: str) -> bool:
    """``source`` imports the migration module ``stem``, or a name out of it.

    AST, not a substring: `ui_roles_modal_and_hierarchy` is named in another
    module's DOCSTRING, and a docstring mention is not a test of its seed. The
    partition would otherwise record it as covered by a module that never reads
    its file.
    """
    return stem in _import_bindings(source)


def _defines(source: str, name: str) -> bool:
    return any(
        isinstance(node, ast.FunctionDef) and node.name == name for node in _parsed(source).body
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


@cache
def derived_behavioural_map() -> list[tuple[str, str]]:
    """`derive_behavioural_map` over this checkout, derived and never hand-written.

    At f5493b60d that is two pairs — `surface_record_roles` and
    `gatekeeper_findings_test_rule`; the ticket's description quoted one.
    Nothing is listed by hand, so a new table-exporting migration whose test
    module exposes `_seed` joins the map by existing.
    """
    tables = {stem for stem, table in seed_reading_migrations().items() if table}
    return derive_behavioural_map(_test_sources(), tables)


def _calls_refresh_role_from_seed(tree: ast.Module) -> bool:
    """``tree`` CALLS `refresh_role_from_seed`, rather than mentioning it.

    A mention is not a call: `ROLE_REFRESH_DEFINER` names the function in its
    own docstring and defines it, and several modules name it in prose. A
    substring or an `ast.Name` walk counts those, and a caller set inflated by
    prose makes the coverage assertion below fail on modules that refresh
    nothing — or, worse, pass once a prose mention is deleted.
    """
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Name) and func.id == "refresh_role_from_seed":
            return True
        if isinstance(func, ast.Attribute) and func.attr == "refresh_role_from_seed":
            return True
    return False


def discover_refresh_callers(paths: list[Path]) -> set[str]:
    """Module stems under ``paths`` that call `refresh_role_from_seed`.

    Driven over synthetic modules by
    `test_the_caller_walk_counts_a_call_and_never_a_mention`, so a derivation
    quietly replaced by a literal set of the right size cannot pass
    `REFRESH_CALLER_COUNT` and call itself discovery.
    """
    return {
        path.stem
        for path in paths
        if path.stem != ROLE_REFRESH_DEFINER
        and _calls_refresh_role_from_seed(ast.parse(path.read_text(encoding="utf-8")))
    }


@cache
def refresh_callers() -> set[str]:
    """Every migration module in this checkout that calls `refresh_role_from_seed`.

    Derived by walking the tree, never a hand-written list: a caller added
    without a role table or without a behavioural pair cannot hide by not being
    mentioned here.
    """
    return discover_refresh_callers(_migration_paths())


def _role_table(stem: str, table: str) -> dict[str, Any]:
    """The module-level role table ``table`` of migration module ``stem``.

    Typed `Any` on purpose: this reads a module the guard must not import at
    collection time, and the row's own contract is held by
    `tests/test_role_refresh_row.py` against `RoleRefresh` itself.
    """
    package = "loregarden.db" if stem.startswith("migrations_") else "loregarden.db.versions"
    return getattr(import_module(f"{package}.{stem}"), table)


def _role_entries(stem: str, table: str) -> list[tuple[str, str, str]]:
    """``(slug, role_file, marker)`` out of `ROLES`, one shape, no filter.

    `ROLES` is `dict[slug, RoleRefresh]` in every caller, so there is nothing to
    normalise and nothing to drop. BOTH of those are deliberate deletions:

    * the dict-versus-tuple branch encoded two shapes, and two shapes is how a
      third and a fourth arrived; and
    * the `isinstance(marker, str)` filter silently dropped every row whose
      marker was not text, which is precisely how `type_checks_at_the_boundary`
      exported a table and stayed out of the behavioural map. A row that cannot
      be read must now raise here, not vanish from a count.
    """
    return [(slug, row.role_file, row.marker) for slug, row in _role_table(stem, table).items()]


def test_the_migration_walk_finds_the_seed_readers_and_the_table_exporters():
    """Floors, so a glob that matches nothing cannot pass the derivation silently."""
    found = seed_reading_migrations()
    tables = {stem: table for stem, table in found.items() if table}

    assert len(found) >= SEED_READING_MIGRATION_FLOOR, sorted(found)
    assert len(tables) >= ROLE_TABLE_MIGRATION_FLOOR, tables


def _is_docstring(node: ast.stmt) -> bool:
    return isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)


def _coverage_failure(missing: set[str], unexpected: set[str]) -> str:
    """The count test's message, with both reasoned dicts spelled into it.

    The reasons live in exactly two places each — here and the module they are
    about — and `test_block_kind_prompts_is_the_different_case_in_both_places`
    holds the two copies together. A reason that existed only in the guard
    would leave the next reader of the migration asking why it has no table; a
    reason that existed only in the module would leave this failure message
    saying a module is missing without saying it is deliberate.
    """
    lines = [
        f"{len(missing)} refresh_role_from_seed caller(s) have no behavioural pair: "
        f"{sorted(missing)}.",
        "A caller leaves the behavioural map in exactly two ways: its migration module "
        "stops exporting ROLES, or its test module stops defining _seed (or stops "
        "importing the migration MODULE rather than a name out of it). Both are this "
        "failure, and neither is visible anywhere else.",
    ]
    if unexpected:
        lines.append(
            f"Recorded as having no pair but not a caller at all: {sorted(unexpected)}. "
            "A stale exception is a failure too."
        )
    if NO_BEHAVIOURAL_PAIR:
        lines.append("Deliberately uncovered:")
        lines += [f"  - {stem}: {reason}" for stem, reason in sorted(NO_BEHAVIOURAL_PAIR.items())]
    else:
        lines.append(
            "Nothing is recorded as deliberately uncovered: every refresh_role_from_seed "
            "caller is expected to have a behavioural pair."
        )
    lines.append("Deliberately exporting no role table:")
    lines += [f"  - {stem}: {reason}" for stem, reason in sorted(NO_FIXED_TABLE.items())]
    return "\n".join(lines)


def _floors_comment() -> str:
    """The `#:` block above the floors, read out of this module's own source."""
    source = Path(__file__).read_text(encoding="utf-8")
    _, _, after = source.partition("#: Floors, so a walk")
    comment, _, _ = after.partition("\nSEED_READING_MIGRATION_FLOOR")
    return comment


def test_the_floors_and_the_comment_above_them_say_what_is_true_at_this_commit():
    """AC4. Mutant: bump a floor and leave the comment quoting f5493b60d.

    The comment is the only record of WHEN the numbers were measured, and a
    stale one tells the next reader a census that is no longer the tree's. The
    numbers are asserted to appear in the comment, so they cannot be raised
    without restating them, and the superseded commit is asserted ABSENT rather
    than the new one merely present.
    """
    comment = _floors_comment()

    assert comment, "the `#:` comment above the floors is gone"
    assert "cdaf2e3bf" in comment, (
        f"the comment does not name the commit the floors were measured at: {comment!r}"
    )
    for superseded in ("f5493b60d", "0718aed0c"):
        assert superseded not in comment, (
            f"the comment still quotes {superseded}, whose census is wrong now"
        )
    for number in (SEED_READING_MIGRATION_FLOOR, ROLE_TABLE_MIGRATION_FLOOR, REFRESH_CALLER_COUNT):
        assert str(number) in comment, (
            f"the floors say {number} and the comment above them does not: {comment!r}"
        )
    assert ROLE_TABLE_NAMES == ("ROLES",), (
        f"the table has one name, and it is ROLES: {ROLE_TABLE_NAMES}"
    )


def test_every_refresh_role_from_seed_caller_exports_one_role_table():
    """AC2. One name, one shape, across all twenty-two callers.

    The caller set is DERIVED by AST over the migration globs — a call, not a
    mention, with the module that defines the function excluded — so a
    twenty-third caller added without a table fails here by existing. The row
    type is checked per VALUE and not per table: a module could export
    `ROLES = {}` or a dict of bare tuples and satisfy a name check.
    """
    from loregarden.db.migrations_role_refresh import RoleRefresh

    callers = refresh_callers()
    tables = seed_reading_migrations()

    assert len(callers) == REFRESH_CALLER_COUNT, (
        f"{len(callers)} modules call refresh_role_from_seed, not {REFRESH_CALLER_COUNT}: "
        f"{sorted(callers)}"
    )
    for stem in sorted(callers):
        assert tables.get(stem) == "ROLES", (
            f"{stem} calls refresh_role_from_seed and exports no ROLES table "
            f"(its table is {tables.get(stem)!r})"
        )
        rows = _role_table(stem, "ROLES")
        assert rows, f"{stem}.ROLES is empty, so it refreshes nothing the guard can read"
        for slug, row in rows.items():
            assert isinstance(row, RoleRefresh), (
                f"{stem}.ROLES[{slug!r}] is a {type(row).__name__}, not a RoleRefresh; "
                "a bare tuple is the shape the dropped normaliser existed to parse"
            )

    retired = {
        path.stem: name
        for path in _migration_paths()
        for node in ast.parse(path.read_text(encoding="utf-8")).body
        for target in (
            list(node.targets)
            if isinstance(node, ast.Assign)
            else [node.target]
            if isinstance(node, ast.AnnAssign)
            else []
        )
        if isinstance(target, ast.Name) and (name := target.id) in RETIRED_ROLE_TABLE_NAMES
    }
    assert retired == {}, (
        f"these modules still spell the table under a retired name: {retired}. "
        f"{RETIRED_ROLE_TABLE_NAMES} are gone, because a second name is a second shape"
    )


def test_the_caller_walk_counts_a_call_and_never_a_mention(tmp_path):
    """AC2 seam. Mutant: ask the caller question with `ast.Name` or a substring.

    Every module that calls the function also IMPORTS it by name, and the
    module that DEFINES it names it throughout its own body — so a name walk
    counts the definer, and a substring counts a docstring. Both inflate the
    caller set, and a caller set that holds a module refreshing nothing makes
    the coverage test below fail on work nobody can do.
    """
    (tmp_path / "calls_it.py").write_text(
        "from loregarden.db.migrations_role_refresh import refresh_role_from_seed\n\n\n"
        "def m(conn):\n"
        "    refresh_role_from_seed(conn, migration_id='x', slug='a', "
        "role_file='agents/a.md', marker='m')\n",
        encoding="utf-8",
    )
    (tmp_path / "calls_it_through_the_module.py").write_text(
        "from loregarden.db import migrations_role_refresh\n\n\n"
        "def m(conn):\n"
        "    migrations_role_refresh.refresh_role_from_seed(conn)\n",
        encoding="utf-8",
    )
    (tmp_path / "only_mentions_it.py").write_text(
        '"""Modelled on refresh_role_from_seed, but rolls its own copy."""\n\n'
        "from loregarden.db.migrations_role_refresh import refresh_role_from_seed\n\n"
        "HANDLER = refresh_role_from_seed\n\n\n"
        "def m(conn):\n"
        "    conn.execute('select 1')\n",
        encoding="utf-8",
    )
    (tmp_path / f"{ROLE_REFRESH_DEFINER}.py").write_text(
        "def refresh_role_from_seed(conn):\n"
        "    return refresh_role_from_seed\n\n\n"
        "def helper(conn):\n"
        "    refresh_role_from_seed(conn)\n",
        encoding="utf-8",
    )

    found = discover_refresh_callers(sorted(tmp_path.glob("*.py")))

    assert found == {"calls_it", "calls_it_through_the_module"}, found


def test_every_refresh_role_from_seed_caller_has_a_behavioural_pair():
    """AC5. A module cannot drop out of coverage silently.

    `covered | set(NO_BEHAVIOURAL_PAIR) == callers`, over an AST-derived caller
    set and a derived map. The exception dict is a hand-written literal nothing
    derives, so a module that stops exporting ROLES, or whose test module stops
    defining `_seed`, fails here and is named — which is the property the
    ticket asks for, and the one a count floor cannot give.

    Both directions are asserted: a caller with no pair fails, and a recorded
    exception that is no longer a caller fails as a stale claim.
    """
    callers = refresh_callers()
    covered = {stem for _test_module, stem in derived_behavioural_map()}

    missing = callers - covered - set(NO_BEHAVIOURAL_PAIR)
    unexpected = set(NO_BEHAVIOURAL_PAIR) - callers

    assert not missing, _coverage_failure(missing, unexpected)
    assert not unexpected, _coverage_failure(missing, unexpected)
    assert covered | set(NO_BEHAVIOURAL_PAIR) == callers, _coverage_failure(missing, unexpected)
    assert not (covered & set(NO_BEHAVIOURAL_PAIR)), (
        "a module is both covered and recorded as having no pair, so the exception is "
        f"dead and hides the next one: {sorted(covered & set(NO_BEHAVIOURAL_PAIR))}"
    )


def test_no_refresh_caller_is_recorded_as_deliberately_uncovered():
    """R11. Mutant: record an exception when a module drops out of the map.

    That is the cheap way to make the test above green, and it is the failure
    mode the exception dict exists to make visible. The dict is now EMPTY — the
    one entry it held was `gatekeeper_rejects_on_criteria`, whose reason was
    that it had no test module at all, and
    `tests/test_gatekeeper_rejects_on_criteria_migration.py` is that module —
    so pinning it empty means ANY entry is an edit a reviewer sees, with no
    'exactly one' to hide behind.

    The replaced version of this test asserted the entry's reason contained
    'no test module' and 'lg-carry-product-3231'. Both are now false, and
    neither could be made true by a wording change: the module exists, and this
    IS that ticket.
    """
    assert NO_BEHAVIOURAL_PAIR == {}, (
        f"the exception dict holds {sorted(NO_BEHAVIOURAL_PAIR)}. Every "
        "refresh_role_from_seed caller has a behavioural pair, so an entry here is a "
        "module that dropped out of coverage, not a module that never had it"
    )
    assert "Nothing is recorded as deliberately uncovered" in _coverage_failure({"x"}, set()), (
        "the failure message still promises a list of deliberate exceptions it cannot "
        "print, so a reader of a failure is told the dict explains something it does not"
    )


def test_a_caller_leaves_the_map_in_two_ways_and_the_count_test_names_it_either_way(tmp_path):
    """AC6, both paths, driven through the real derivation over a synthetic tree.

    The two ways a caller leaves the behavioural map are the two deletions the
    criterion asks to be proved: its migration module stops exporting `ROLES`
    (`no_table`), or its test module keeps `ROLES` and stops defining `_seed`
    (`no_seed`). A count floor cannot tell either from a module that was never
    there, and a single-path test would leave the other half unproved — which
    matters, because `no_seed` is the half that looks fine in the migration diff.
    """
    migration = (
        "from loregarden.db.migrations_role_refresh import refresh_role_from_seed\n\n"
        "ROLES = {{'{slug}': ('agents/{slug}.md', 'marker')}}\n\n\n"
        "def m(conn):\n"
        "    refresh_role_from_seed(conn, slug='{slug}')\n"
    )
    for stem in ("covered", "no_table", "no_seed"):
        (tmp_path / f"{stem}.py").write_text(migration.format(slug=stem), encoding="utf-8")
    # `no_table` is the first deletion: still a caller, no longer a table.
    (tmp_path / "no_table.py").write_text(
        "from loregarden.db.migrations_role_refresh import refresh_role_from_seed\n\n\n"
        "def m(conn):\n"
        "    refresh_role_from_seed(conn, slug='no_table')\n",
        encoding="utf-8",
    )

    test_module = (
        "from loregarden.db.versions import {stem} as m\n\n\n"
        "def _seed(role_file):\n"
        "    return seed_body(role_file)\n"
    )
    sources = {
        "test_covered.py": test_module.format(stem="covered"),
        "test_no_table.py": test_module.format(stem="no_table"),
        # The second deletion: the module import stays, `_seed` is gone.
        "test_no_seed.py": "from loregarden.db.versions import no_seed as m\n",
    }

    paths = sorted(tmp_path.glob("*.py"))
    callers = discover_refresh_callers(paths)
    tables = {stem for stem, table in discover_seed_reading_migrations(paths).items() if table}
    covered = {stem for _module, stem in derive_behavioural_map(sources, tables)}

    assert callers == {"covered", "no_table", "no_seed"}, callers
    assert covered == {"covered"}, covered

    missing = callers - covered
    assert missing == {"no_table", "no_seed"}, missing
    message = _coverage_failure(missing, set())
    assert "no_table" in message and "no_seed" in message, message
    assert "stops exporting ROLES" in message and "stops defining _seed" in message, (
        f"the failure does not say which of the two ways a module left the map: {message}"
    )


def test_the_behavioural_map_covers_every_refresh_caller_as_a_distinct_module():
    """AC7. Mutant: hang two pairs on one test module and call it coverage.

    The map is a list of pairs, so one test module naming two migrations is two
    entries — legitimately (`test_ux_answers_recorded_migration` owns both
    `ux_answers_recorded` and `ux_answers_required`). The count that matters is
    therefore DISTINCT MIGRATION MODULES, not pairs, and both are asserted:
    equal counts prove no migration is covered twice, which would otherwise let
    a missing module hide behind a duplicated one.
    """
    pairs = derived_behavioural_map()
    migrations = {stem for _test_module, stem in pairs}

    assert len(pairs) == BEHAVIOURAL_PAIR_COUNT, f"{len(pairs)} pairs: {sorted(pairs)}"
    assert len(migrations) == BEHAVIOURAL_PAIR_COUNT, (
        f"{len(pairs)} pairs over {len(migrations)} distinct migrations, so one is covered "
        f"twice and another is not covered at all: {sorted(pairs)}"
    )
    assert migrations == refresh_callers() - set(NO_BEHAVIOURAL_PAIR), (
        "the modules the map covers are not the callers minus the one recorded exception: "
        f"{sorted(migrations ^ (refresh_callers() - set(NO_BEHAVIOURAL_PAIR)))}"
    )

    sources = _test_sources()
    for test_module, stem in pairs:
        accessor = next(
            node
            for node in ast.parse(sources[f"{test_module}.py"]).body
            if isinstance(node, ast.FunctionDef) and node.name == "_seed"
        )
        body = "\n".join(ast.unparse(node) for node in accessor.body if not _is_docstring(node))
        assert "seed_body" in body, (
            f"{test_module}._seed (paired with {stem}) does not read through "
            f"tests.role_refresh_helpers.seed_body: {body!r}. A hand-rolled "
            "`settings.seed_context_dir / role_file` passes the behavioural test and "
            "leaves the rule's one accessor with nineteen private copies beside it"
        )


def test_the_role_entry_reader_has_no_shape_branch_and_no_marker_filter():
    """AC3. Mutant: keep the normaliser and converge only the table's NAME.

    This is the whole defect, and it is invisible to every count: `_role_entries`
    dropped rows whose marker was not text, so `type_checks_at_the_boundary`
    exported a table, joined `tables`, derived a pair, yielded zero readable
    rows — and the behavioural test's `assert entries` was the only thing
    standing between that and a silent pass. Reading the reader's own source is
    how a re-added branch fails, since a re-added branch changes no count.
    """
    definition = ast.parse(inspect.getsource(_role_entries)).body[0]
    assert isinstance(definition, ast.FunctionDef)
    # The CODE, with the docstring dropped: the docstring names the deleted
    # branch and the deleted filter on purpose, so a substring test over the
    # whole source could never pass and would have to be weakened to nothing.
    source = "\n".join(ast.unparse(node) for node in definition.body if not _is_docstring(node))

    assert "isinstance" not in source, (
        f"`_role_entries` filters rows again: {source}. A row the guard cannot read must "
        "raise, not vanish from a count"
    )
    assert "hasattr" not in source and ".items()" in source, (
        f"`_role_entries` branches on the container's shape again: {source}"
    )
    assert "row.role_file" in source and "row.marker" in source, (
        f"`_role_entries` no longer reads the row by field name: {source}"
    )


def test_type_checks_at_the_boundary_is_covered_with_both_its_slugs():
    """AC3. The module the normaliser was dropping is in the map, with both rows.

    Its marker is one shared module constant and its rows carried content
    hashes where every other module carried the marker — the exact shape
    `isinstance(marker, str)` discarded. So this asserts the two slugs are
    there, that each row's marker IS that constant rather than a copy of its
    text, and that the constant really is in both seed bodies: a row that named
    a marker absent from its seed would make the behavioural guard red on a
    seed gap rather than on this change.
    """
    from loregarden.db.versions import type_checks_at_the_boundary as migration

    covered = {stem for _test_module, stem in derived_behavioural_map()}
    entries = _role_entries("type_checks_at_the_boundary", "ROLES")

    assert "type_checks_at_the_boundary" in covered, (
        "the module the dropped filter excluded is still outside the behavioural map"
    )
    assert {slug for slug, _role_file, _marker in entries} == {"static_qa", "gatekeeper"}, entries
    for slug, role_file, marker in entries:
        assert marker == migration.MARKER, (
            f"{slug}'s row does not read the module's MARKER constant, so the string is "
            f"spelled twice: {marker!r} vs {migration.MARKER!r}"
        )
        assert marker in seed_body(role_file), (
            f"{role_file} does not carry {marker!r}, so letting this module into the map "
            "converges onto a seed that is already red"
        )
    assert inspect.getsource(migration).count(migration.MARKER) == 1, (
        "the marker string is spelled more than once in the module, so its rows hold a "
        "copy of it rather than reading the MARKER constant"
    )


def test_block_kind_prompts_is_the_different_case_in_both_places():
    """AC8. The reason is in the guard AND in the module, so neither copy is the only one.

    `migrations_block_kind_prompts` reads a seed, calls no
    `refresh_role_from_seed`, and gets no role table. A reader who finds only
    the guard's entry has to go looking for why; a reader of only the module
    cannot tell the guard knows. Mutant: delete either copy — the other still
    reads as complete, which is how the two drift. Whitespace is normalised
    because the module's copy is a wrapped docstring and the guard's is a
    wrapped string literal.
    """
    from loregarden.db import migrations_block_kind_prompts as module

    def flat(text: str) -> str:
        return " ".join(text.split())

    assert set(NO_FIXED_TABLE) == {"migrations_block_kind_prompts"}, sorted(NO_FIXED_TABLE)
    reason = NO_FIXED_TABLE["migrations_block_kind_prompts"]

    assert "migrations_block_kind_prompts" not in refresh_callers(), (
        "it is in the caller set, so it is one of the 22 and must have a table after all"
    )
    assert seed_reading_migrations().get("migrations_block_kind_prompts", "") is None, (
        "it exports a role table, which a module with no fixed slug set must not: a frozen "
        "list there is a second source of truth for AGENTS"
    )
    assert flat(reason) in flat(_coverage_failure({"x"}, set())), (
        "the guard's own failure message does not carry the reason, so a reader of a "
        "failure cannot tell this module is deliberate"
    )
    assert flat(reason) in flat(module.__doc__ or ""), (
        "the module's docstring does not carry the reason, so the guard's copy is the only "
        f"one. The docstring says: {flat(module.__doc__ or '')!r}"
    )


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

    assert len(pairs) == BEHAVIOURAL_PAIR_COUNT, (
        f"the map derives {len(pairs)} pairs, not {BEHAVIOURAL_PAIR_COUNT}. A floor of "
        f"'>= 2' passed here while twenty of the twenty-two callers were uncovered: "
        f"{pairs}"
    )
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


#: Names bound by `ast` to a node kind, so the census predicate below can ask
#: whether a sanctioned seed read and a name out of the migration share one
#: statement. A source-TEXT match cannot: this module's own synthetic sources
#: hold the pairing inside string literals, which is how the loose predicate
#: made the guard self-covering for both of its census members.
@cache
def _import_bindings(source: str) -> dict[str, frozenset[str]]:
    """Per module stem ``source`` imports from, the local names that import binds.

    `from ...migrations_ux_lanes import _UX_DESIGN_ROLE_FILE` binds that name
    under `migrations_ux_lanes`; `from loregarden.db import migrations_skills`
    and `import ...migrations_skills as skills_migration` bind the module
    itself, and `skills_migration.SKILL_SEED_SUBDIR` is as much a name out of
    the migration as a bare constant is.

    One walk per source, keyed by stem, because the census asks ~700 sources
    about 28 migrations and a walk per question is 19,600 of them.
    """
    bound: dict[str, set[str]] = {}
    for node in ast.walk(_parsed(source)):
        if isinstance(node, ast.ImportFrom):
            if node.module:
                stem = node.module.split(".")[-1]
                bound.setdefault(stem, set()).update(
                    alias.asname or alias.name for alias in node.names
                )
            for alias in node.names:
                bound.setdefault(alias.name, set()).add(alias.asname or alias.name)
        if isinstance(node, ast.Import):
            for alias in node.names:
                stem = alias.name.split(".")[-1]
                bound.setdefault(stem, set()).add(alias.asname or stem)
    return {stem: frozenset(names) for stem, names in bound.items()}


def _names_imported_from(source: str, stem: str) -> frozenset[str]:
    """Every local name ``source`` binds by importing from the migration ``stem``."""
    return _import_bindings(source).get(stem, frozenset())


def _is_a_sanctioned_read(node: ast.AST) -> bool:
    """``node`` READS one of the sanctioned accessors.

    Two shapes, because the two modules that already got this right use
    different ones: a bare `seed_path`/`seed_body` imported from
    `tests.role_refresh_helpers`, and `settings.seed_context_dir` named
    directly. A predicate matching only `ast.Call`s would pass every synthetic
    case while dropping the second shape, and the rule would do no work.

    `ctx` is what separates a read from a write. `cfg.seed_context_dir =
    REPO_ROOT / "agent_context"` (`test_role_body_cap.py:174`) is an
    `ast.Attribute` in STORE position: a mock being pointed at the redirectable
    root the migration's own rule exists to forbid, which cannot catch a seed
    shipping without the text its marker needs.
    """
    if isinstance(node, ast.Name):
        return node.id in SANCTIONED_SEED_READS and isinstance(node.ctx, ast.Load)
    if isinstance(node, ast.Attribute):
        return node.attr in SANCTIONED_SEED_READS and isinstance(node.ctx, ast.Load)
    return False


@cache
def _names_read_beside_a_seed_read(source: str) -> tuple[frozenset[str], ...]:
    """Per statement of ``source`` that READS a seed, the names it reads beside it.

    **The statement is the unit, and that is the whole of the tighten.** Taking
    a function body as one unit reads as tighter than a substring match and is
    not: it covers every test module that imports a migration and reads any
    seed anywhere in the same test, which is `test_role_body_cap.py`'s shape
    exactly. A statement is where a read and the migration's own constant are
    the SAME assertion.

    So each expression node is attributed to its NEAREST enclosing statement,
    in one pass over the tree, and a nested statement's nodes belong to the
    nested statement. Indexed once per source and asked 28 times: the index
    does not depend on which migration is being asked about, only the
    intersection in `_reads_the_migrations_seed` does.
    """
    beside: list[frozenset[str]] = []
    pending: list[tuple[ast.AST, ast.stmt | None]] = [(_parsed(source), None)]
    reads: dict[int, bool] = {}
    names: dict[int, set[str]] = {}
    while pending:
        node, holder = pending.pop()
        if isinstance(node, ast.stmt):
            holder = node
            reads.setdefault(id(node), False)
            names.setdefault(id(node), set())
        elif holder is not None:
            if _is_a_sanctioned_read(node):
                reads[id(holder)] = True
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                names[id(holder)].add(node.id)
        for child in ast.iter_child_nodes(node):
            pending.append((child, holder))
    beside = [frozenset(names[key]) for key, has_read in reads.items() if has_read]
    return tuple(beside)


def _reads_the_migrations_seed(source: str, stem: str) -> bool:
    """Some single statement of ``source`` reads a seed AND names ``stem``'s own symbol."""
    imported = _names_imported_from(source, stem)
    if not imported:
        return False
    return any(imported & beside for beside in _names_read_beside_a_seed_read(source))


def read_through_the_rule(sources: dict[str, str], stem: str) -> list[str]:
    """The test modules that cover migration ``stem`` by the census.

    Two conditions, and the second is this ticket's tighten (R7):

    (i) the module NAMES the migration — `_names_migration`, an AST walk, so a
        docstring mention is not coverage; and
    (ii) a sanctioned seed READ shares one `ast` statement with a name the
         module imported FROM that migration.

    The loose predicate was `any(name in source for name in
    SANCTIONED_SEED_READS)` anywhere in the file, which counted two things that
    are not seed tests: a mock WRITE of `settings.seed_context_dir` beside an
    unrelated import (`test_role_body_cap.py:174`), and THIS module, which
    cannot be written without naming the accessors it is about and so
    self-covered both of its own census members.
    """
    return [
        module
        for module, source in sorted(sources.items())
        if _could_name_both(source, stem)
        and _names_migration(source, stem)
        and _reads_the_migrations_seed(source, stem)
    ]


def _could_name_both(source: str, stem: str) -> bool:
    """A NECESSARY condition, asked before ``source`` is parsed — never the decision.

    This is the old loose predicate, demoted. An `ast` match needs both
    identifiers present as text, so a source holding neither cannot match and
    need not be parsed: asking 28 migrations about ~700 test sources otherwise
    parses the whole test tree, which put this module's partition over the
    per-test time ceiling.

    It is on purpose that this reads exactly like what R7 replaced: a substring
    hit is where the question STARTS now, and `_reads_the_migrations_seed` is
    what answers it. The seam test's `test_in_a_string.py` case passes this and
    is rejected there, which is what keeps the demotion honest.
    """
    return stem in source and any(name in source for name in SANCTIONED_SEED_READS)


#: Seed-reading migrations that need no test module reading the seed they copy,
#: with the reason. HAND-WRITTEN beside the partition, like `NO_BEHAVIOURAL_PAIR`
#: and `NO_FIXED_TABLE`, and nothing derives it: a module that loses its seed
#: test cannot land in here by itself.
#:
#: Exactly one module qualifies, and it qualifies structurally rather than by
#: anyone's judgement — the same ground on which it is already excluded as
#: `ROLE_REFRESH_DEFINER`.
NO_SEED_TEST_NEEDED: dict[str, str] = {
    "migrations_role_refresh": (
        "it DEFINES the shared refresh_role_from_seed and exports no role table of its "
        "own, so there is no seed of its own to read: its seed read is the one every "
        "behavioural pair exercises, 22 times over, through the caller's table"
    ),
}


def partition_seed_reading_migrations() -> tuple[list[str], list[str], list[str]]:
    """Every seed-reading migration in this checkout, in three buckets.

    `(by_map, by_census, untested)`. The map is computed FIRST and is derived
    from the migrations exporting a role table, so tightening the census cannot
    move it. At module level rather than inside the test below so the measured
    outcome can be asserted directly (R10).
    """
    found = seed_reading_migrations()
    mapped = {stem for _test_module, stem in derived_behavioural_map()}
    sources = _test_sources()

    by_map = sorted(stem for stem in found if stem in mapped)
    by_census = sorted(
        stem for stem in found if stem not in mapped and read_through_the_rule(sources, stem)
    )
    untested = sorted(set(found) - set(by_map) - set(by_census))
    return by_map, by_census, untested


def _unreasoned_failure(unreasoned: set[str]) -> str:
    """The partition's message, in `_coverage_failure`'s style.

    Both halves of the remedy, because either is correct and the difference is
    a judgement the next reader has to make: write the module a seed test, or
    record it with a reason. The reasons already recorded are spelled in, so a
    stale one is visible beside the failure it is hiding.
    """
    lines = [
        f"{len(unreasoned)} seed-reading migration(s) read a seed that no test module "
        f"naming them reads: {sorted(unreasoned)}.",
        f"A test module covers a migration by the census when a sanctioned read "
        f"({', '.join(SANCTIONED_SEED_READS)}) shares one ast statement with a name it "
        "imported FROM that migration. A read anywhere else in the same function is not "
        "coverage, and a sanctioned name in an assignment TARGET is a write, not a read.",
        "Give each one a test reading the seed it copies, or record it in "
        "NO_SEED_TEST_NEEDED with the reason it needs none.",
    ]
    if NO_SEED_TEST_NEEDED:
        lines.append("Recorded as needing no seed test:")
        lines += [f"  - {stem}: {reason}" for stem, reason in sorted(NO_SEED_TEST_NEEDED.items())]
    return "\n".join(lines)


def test_every_seed_reading_migration_is_covered_by_the_map_or_the_census():
    """One partition over every seed-reading migration module, in three buckets.

    This replaces the original criterion 2, which was unsatisfiable as written:
    'carries a role-refresh table' is 11 modules, 'any other whose migration
    calls refresh_role_from_seed' is 27, and it named `block_kind_prompts`,
    which is in neither — `migrations_block_kind_prompts` holds no table and
    uses its own inline `_refresh_from_seed`. Satisfying the literal union would
    mean hoisting thirteen migrations' inline markers into tables, which the
    ticket's out-of-scope forbids.

    The third bucket FAILS (lg-carry-product-3231 R10). lg-carry-product-3028
    left it report-only so it could land on a gap it did not create; this change
    closes that gap, so the reason has expired. The only way out of the bucket
    other than a real seed test is `NO_SEED_TEST_NEEDED`, which is hand-written
    and pinned to one module with a structural reason.
    """
    found = seed_reading_migrations()
    by_map, by_census, untested = partition_seed_reading_migrations()

    assert by_map, "the derived behavioural map covered nothing"
    assert set(by_map) | set(by_census) | set(untested) == set(found)
    assert not (set(by_map) & set(by_census)), "a module cannot be in two buckets"
    assert len(by_map) + len(by_census) + len(untested) == len(found), (
        "the three buckets overlap, so the partition proves nothing: "
        f"map={by_map} census={by_census} untested={untested}"
    )

    unreasoned = set(untested) - set(NO_SEED_TEST_NEEDED)
    assert not unreasoned, _unreasoned_failure(unreasoned)


# ---- the two tests this module started as -------------------------------------------


@pytest.mark.slow(
    reason="same shape and same cost as the census test above: both settings are "
    "resolved at import (config.py:464-467), so only a fresh interpreter started "
    "under the override can observe them, and that subprocess pays loregarden's "
    "whole import cost (sqlalchemy and models.domain, ~1s idle and several under "
    "load) before it prints the two paths this asserts on"
)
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
    # Reads the row by field, not by position: `(_, marker)` was the old
    # `dict[slug, (role_file, marker)]` shape, and under `RoleRefresh` it
    # unpacks three values into two.
    with Session(isolated_db) as session:
        for slug, row in ROLES.items():
            strip_role_marker(session, slug, row.marker)
    with mock.patch.object(settings, SETTING, tmp_path), isolated_db.begin() as conn:
        m_person_judgment_roles_again(conn)
    with Session(isolated_db) as session:
        for slug, row in ROLES.items():
            agent = session.exec(select(StudioAgent).where(StudioAgent.slug == slug)).one()
            assert row.marker in agent.role_body, slug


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
        "from loregarden.db.migrations_role_refresh import RoleRefresh\n\n"
        'ROLES = {"a": RoleRefresh("agents/a.md", "marker")}\n\n\n'
        "def m(conn):\n"
        "    (settings.seed_context_dir / ROLES['a'].role_file).read_text()\n",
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


# ---- lg-carry-product-3231: the tightened census, and the third bucket --------------

#: The census predicate and the partition, looked up by name rather than
#: referenced directly.
#:
#: Both are module-level seams the tightened census owes (R7, R10), and these
#: tests were written before them. A direct reference would be an undefined
#: name — which ruff rejects, so the whole module would stop linting — and a
#: stub would be a passing implementation of the thing under test. So they are
#: fetched, and a missing one fails with the signature it must have.
_REQUIRED_SEAMS = {
    "read_through_the_rule": (
        "read_through_the_rule(sources: dict[str, str], stem: str) -> list[str]: the test "
        "modules that cover migration `stem` by the census. R7 moves it out of the "
        "partition test's body so it can be driven over synthetic sources"
    ),
    "partition_seed_reading_migrations": (
        "partition_seed_reading_migrations() -> tuple[list[str], list[str], list[str]]: "
        "(by_map, by_census, untested) over this checkout. R10 moves the buckets out of "
        "the partition test's body so the measured outcome can be asserted"
    ),
}


def _seam(name: str):
    seam = globals().get(name)
    assert seam is not None, (
        f"{name} is not defined at module level. It must be: {_REQUIRED_SEAMS[name]}"
    )
    return seam


def test_the_no_seed_test_dict_holds_only_the_definer_and_says_why():
    """R9. Mutant: add an entry when a module loses its seed test.

    That is the cheap way to keep the partition green once the third bucket
    FAILS, and it is the failure this dict exists to make visible. The key set
    is pinned to exactly one module, and the reason is checked for the three
    things that make the exemption structural rather than a preference — it
    defines the shared function, it exports no table, and its read is covered by
    every pair — so the entry cannot decay into a bare name.

    Follows `NO_BEHAVIOURAL_PAIR` (:579) and `NO_FIXED_TABLE` (:590), which are
    pinned the same way for the same reason.
    """
    assert set(NO_SEED_TEST_NEEDED) == {ROLE_REFRESH_DEFINER}, (
        f"the dict holds {sorted(NO_SEED_TEST_NEEDED)}. Exactly one seed-reading migration "
        f"needs no seed test of its own — {ROLE_REFRESH_DEFINER}, which defines the shared "
        "read — and any other entry is a module whose seed test went away"
    )
    reason = NO_SEED_TEST_NEEDED[ROLE_REFRESH_DEFINER]

    assert "refresh_role_from_seed" in reason, (
        f"the reason does not name the function it defines: {reason!r}"
    )
    assert "no role table" in reason, (
        "the reason does not say it exports no table of its own, which is why it has no "
        f"seed to read: {reason!r}"
    )
    assert "behavioural pair" in reason, (
        f"the reason does not say what DOES exercise its seed read: {reason!r}"
    )
    assert ROLE_REFRESH_DEFINER not in {
        stem for stem, table in seed_reading_migrations().items() if table
    }, (
        f"{ROLE_REFRESH_DEFINER} exports a role table after all, so the reason is false and "
        "it has a seed of its own to read"
    )


def test_the_census_predicate_needs_the_read_and_the_migration_in_one_statement():
    """R8. The seam proving the predicate is TIGHTER and not merely different.

    The whole of this change can go green by making the predicate LOOSER — by
    matching a sanctioned read anywhere in the ENCLOSING FUNCTION, which reads
    as tighter than `any(name in source)` and is not: it covers every module
    that imports a migration and reads any seed anywhere in the same test. So
    the same-function-different-statement case is here, and it must NOT be
    covered. Without it, R7 is unproven.

    Five synthetic modules, one per way the question can be answered wrong:

    * `test_one_statement`     — the read and an imported name share a statement: COVERED
    * `test_same_function`     — both in one function, different statements: NOT covered
    * `test_write_not_read`    — a sanctioned name as an assignment TARGET: NOT covered
      (this is `test_role_body_cap.py:174`, the mock write that covered
      `migrations_role_refresh` under the old predicate, pointed at the
      redirectable root the migration's own rule exists to forbid)
    * `test_other_migration`   — a one-statement read, but of another migration's
      constant, and this migration is imported nowhere: NOT covered
    * `test_in_a_string`       — the pairing appears only inside a string literal:
      NOT covered (this module's own synthetic sources are full of them, and a
      source-text match makes the guard self-covering)
    * `test_direct_setting`    — `settings.seed_context_dir` read directly, not
      through a helper CALL: COVERED. Without this case a predicate that
      matched only `ast.Call`s would pass every assertion here while dropping
      the two modules that name the setting directly, and the target rule would
      be doing no work at all.
    """
    predicate = _seam("read_through_the_rule")
    sources = {
        "test_one_statement.py": (
            "from loregarden.db.pretend_migration import ROLE_FILE\n"
            "from tests.role_refresh_helpers import seed_body\n\n\n"
            "def test_it():\n"
            "    assert seed_body(ROLE_FILE).strip()\n"
        ),
        "test_same_function.py": (
            "from loregarden.db.pretend_migration import ROLE_FILE\n"
            "from tests.role_refresh_helpers import seed_body\n\n\n"
            "def test_it():\n"
            "    body = seed_body('agents/elsewhere.md')\n"
            "    assert ROLE_FILE.endswith('.md')\n"
            "    assert body\n"
        ),
        "test_write_not_read.py": (
            "from loregarden.db.pretend_migration import ROLE_FILE\n"
            "from tests.repo_paths import REPO_ROOT\n"
            "from unittest import mock\n\n\n"
            "def test_it():\n"
            "    with mock.patch('loregarden.db.pretend_migration.settings') as cfg:\n"
            "        cfg.seed_context_dir = REPO_ROOT / 'agent_context' / ROLE_FILE\n"
        ),
        "test_other_migration.py": (
            "from loregarden.db.versions.other_migration import ROLE_FILE\n"
            "from tests.role_refresh_helpers import seed_body\n\n\n"
            "def test_it():\n"
            "    assert seed_body(ROLE_FILE).strip()\n"
        ),
        "test_direct_setting.py": (
            "from loregarden.db.pretend_migration import ROLE_FILE\n"
            "from loregarden.config import settings\n\n\n"
            "def test_it():\n"
            "    assert (settings.seed_context_dir / ROLE_FILE).is_file()\n"
        ),
        "test_in_a_string.py": (
            "SOURCE = (\n"
            "    'from loregarden.db.pretend_migration import ROLE_FILE\\n'\n"
            "    'assert seed_body(ROLE_FILE)\\n'\n"
            ")\n"
        ),
    }

    covering = predicate(sources, "pretend_migration")

    assert sorted(covering) == ["test_direct_setting.py", "test_one_statement.py"], (
        "the census predicate does not require the sanctioned read and a name imported "
        f"from the migration to share one ast statement: it covers {sorted(covering)}"
    )


def test_the_tightened_predicate_drops_the_mock_write_and_keeps_the_real_read():
    """R8, measured over the real tree rather than synthetic sources.

    The two census members before this change were
    `migrations_block_kind_prompts` and `migrations_role_refresh`. One of them
    was covered by a real assertion — `test_block_kind_prompts_migration.py`
    puts `BLOCK_KIND_SENTENCE` and `seed_body` in one comprehension — and the
    other by a mock write plus an unrelated import. The tightened predicate must
    separate exactly those two, and the behavioural map, which is computed
    first, must be untouched by it.

    R8's "the census bucket becomes exactly {migrations_block_kind_prompts}"
    describes the predicate change ALONE, and is false once R3-R6 land in the
    same change: each of those four writes its migration a census test that
    satisfies the tightened predicate by construction, so each one joins this
    bucket rather than the map. Separating the kept member from the dropped one
    is what proves the predicate tighter; the bucket is pinned to the full
    measured five so a module silently falling out of it is a failure too.
    """
    by_map, by_census, untested = _seam("partition_seed_reading_migrations")()

    assert by_census == [
        "migrations_agent_grants",
        "migrations_block_kind_prompts",
        "migrations_human_verification",
        "migrations_skills",
        "migrations_ux_lanes",
    ], (
        f"the census bucket is {by_census}. The tightened predicate keeps "
        "migrations_block_kind_prompts, whose test puts the read and the migration's own "
        "constant in one statement, adds R3-R6's four new census tests, which do the same, "
        "and drops both migrations_role_refresh (a mock WRITE of settings.seed_context_dir) "
        "and this module's self-coverage of it"
    )
    assert "migrations_block_kind_prompts" in by_census, (
        "the one module the loose predicate covered for a real reason has left the census "
        "bucket, so the predicate is merely DIFFERENT and not tighter"
    )
    assert read_through_the_rule(_test_sources(), "migrations_block_kind_prompts") == [
        "test_block_kind_prompts_migration.py"
    ], (
        f"{RULE_OWNER} still covers migrations_block_kind_prompts by the census. It cannot "
        "be written without naming the accessors it is about, so under the loose predicate "
        "the guard was its own coverage for both census members"
    )
    assert ROLE_REFRESH_DEFINER in untested, (
        f"{ROLE_REFRESH_DEFINER} is not in the untested bucket ({untested}), so the "
        "predicate still counts test_role_body_cap.py:174's mock write as a seed read"
    )
    assert len(by_map) == BEHAVIOURAL_PAIR_COUNT, (
        f"the map bucket holds {len(by_map)} modules, not {BEHAVIOURAL_PAIR_COUNT}. It is "
        "computed before the predicate and tightening the census must not move it"
    )
    assert ROLE_REFRESH_DEFINER not in by_map and ROLE_REFRESH_DEFINER not in by_census, (
        "the definer is in another bucket, so the untested bucket is not where its "
        "exemption is read and NO_SEED_TEST_NEEDED is dead"
    )


def test_an_unreasoned_third_bucket_module_fails_rather_than_warns():
    """R10. The polarity, asserted rather than left to a warnings summary.

    lg-carry-product-3028 left the third bucket report-only so it could land on
    a gap it did not create. This change closes that gap, so the reason has
    expired: a seed-reading migration with no seed test and no recorded reason
    is now a FAILURE. Report-only afterwards means the next one arrives in a
    warnings summary nobody reads.

    Three things are asserted, because the flip can be faked:

    * the bucket minus the reasoned dict is empty — the property the partition
      now asserts for itself;
    * `SeedReadingMigrationHasNoTest` is gone, so no warn path survives beside
      the assert as a quiet fallback; and
    * the dict is actually consulted — every name in it is in the bucket, so an
      entry cannot be carried as a stale excuse for a module that is covered.
    """
    _by_map, _by_census, untested = _seam("partition_seed_reading_migrations")()

    unreasoned = set(untested) - set(NO_SEED_TEST_NEEDED)
    assert not unreasoned, (
        f"{sorted(unreasoned)} read a seed and no test module naming them reads it. Give "
        "each one a test, or record it in NO_SEED_TEST_NEEDED with a reason"
    )
    assert "SeedReadingMigrationHasNoTest" not in globals(), (
        "the warning class is still defined, so the third bucket can still be reported "
        "instead of failed and the polarity flip is only half done"
    )
    assert "EXPECTED_WARN_BUCKET" not in globals(), (
        "EXPECTED_WARN_BUCKET still pins the old five module names, which this change "
        "empties; a pinned bucket and an asserted-empty bucket cannot both be true"
    )
    stale = set(NO_SEED_TEST_NEEDED) - set(untested)
    assert not stale, (
        f"{sorted(stale)} are recorded as needing no seed test but are not in the untested "
        "bucket, so the reason is a stale claim that hides the next module"
    )
