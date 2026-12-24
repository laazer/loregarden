"""Send the tests that share one expensive build to one xdist worker.

``-n`` hands tests out one at a time (``--dist load``), so a session- or
module-scoped fixture is built on every worker that is handed one of its tests.
For the production-shaped scenario that meant: `test_observed_outcome` built its
module template on four workers for four tests (91 s of one CI run, 48884112460),
`test_prod_shape` its two on three, and the session template behind
`prod_shape_session` was built on seven workers across the four shards, 15-27 s
each. The scenario is the same database every time.

So under ``--dist load`` this plugin schedules with `SharedBuildScheduling`:
xdist's own scope scheduler (what ``--dist loadgroup`` uses), where every test
file named in `SHARED_BUILDS` is one unit, and every other test is a unit of its
own, exactly as ``load`` hands it out. A unit runs whole on one worker, so a shard
builds the scenario once, and the other workers never wait on it.

CI runs ``--dist loadgroup``, whose scheduler groups only tests marked
``xdist_group``, so there each item of a named file is given that mark with its
unit's name, before xdist's own collection hook turns the mark into the node-id
suffix the controller groups by. Without it every CI worker handed one of these
tests built its own scenario: 24 builds over 5 s, ~500 s, in one run (51113721390).
Any other ``--dist`` mode is left alone.

A file is named here rather than marked, because the scheduler runs in the
controller, which sees node ids and never the items. Collection keeps the list
honest: a test that asks for one of `PROD_SHAPE_FIXTURES` from a file not in it
fails collection, naming the file.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

import pytest
from xdist.scheduler import LoadScopeScheduling

#: The fixtures that build the production-shaped scenario, by name: the session
#: template in conftest.py and the module templates some files build for themselves.
PROD_SHAPE_FIXTURES = frozenset({"prod_shape_template", "seeded_prod_shape", "bare_prod_shape"})

#: Unit name -> the test files (node-id paths) that run as that one unit.
SHARED_BUILDS: Mapping[str, frozenset[str]] = {
    "prod-shape": frozenset(
        {
            "tests/test_cycle_accounting.py",
            "tests/test_friction_evidence_api.py",
            "tests/test_initiative_appetite.py",
            "tests/test_invariants.py",
            "tests/test_land_verification_invariant.py",
            "tests/test_migration_forks_commute.py",
            "tests/test_observed_outcome.py",
            "tests/test_polled_endpoint_query_counts.py",
            "tests/test_prior_work_basis.py",
            "tests/test_prod_shape.py",
            "tests/test_prod_shape_fixtures.py",
            "tests/test_reads_write_nothing.py",
        }
    ),
    # One file, so that its module template is built once per shard rather than
    # once per worker handed one of its tests. See `imported_here` there.
    "tinkercg-backlog-import": frozenset({"tests/test_tinkercg_backlog_import.py"}),
    # `_wiring` imports each entry point in a fresh interpreter, 5-7 s, cached per
    # process for the two checks that read it; spread across workers, the 8 cases
    # paid the import 8 times instead of 4 (CI run 51113721390).
    "service-layering-wiring": frozenset({"tests/test_service_layering.py"}),
}


def file_of(nodeid: str) -> str:
    return nodeid.split("::", 1)[0]


def _unit_of_file(groups: Mapping[str, Iterable[str]]) -> dict[str, str]:
    return {path: name for name, paths in groups.items() for path in paths}


def unlisted_builders(
    items: Iterable[pytest.Item],
    groups: Mapping[str, Iterable[str]],
    fixtures: frozenset[str] = PROD_SHAPE_FIXTURES,
) -> list[str]:
    """The files whose tests ask for one of `fixtures` and that no unit names."""
    listed = _unit_of_file(groups)
    return sorted(
        {
            file_of(item.nodeid)
            for item in items
            if fixtures & set(getattr(item, "fixturenames", ()))
            and file_of(item.nodeid) not in listed
        }
    )


def mark_units(items: Iterable[pytest.Item], groups: Mapping[str, Iterable[str]]) -> None:
    """Mark each item of a named file ``xdist_group(<unit>)``, for ``--dist loadgroup``."""
    unit_of = _unit_of_file(groups)
    for item in items:
        unit = unit_of.get(file_of(item.nodeid))
        if unit is not None:
            item.add_marker(pytest.mark.xdist_group(unit))


class SharedBuildScheduling(LoadScopeScheduling):
    """xdist's scope scheduler with a unit per named file group, else per test."""

    def __init__(self, config: pytest.Config, log=None, groups=SHARED_BUILDS) -> None:
        super().__init__(config, log)
        self._unit = _unit_of_file(groups)

    def _split_scope(self, nodeid: str) -> str:
        return self._unit.get(file_of(nodeid), nodeid)


class SharedBuilds:
    """The pytest plugin. Registered by conftest.py's `pytest_configure`."""

    def __init__(self, groups: Mapping[str, Iterable[str]]) -> None:
        self._groups = groups

    @pytest.hookimpl(optionalhook=True)
    def pytest_xdist_make_scheduler(self, config: pytest.Config, log):
        if config.getvalue("dist") != "load":
            return None
        return SharedBuildScheduling(config, log, groups=self._groups)

    @pytest.hookimpl(tryfirst=True)
    def pytest_collection_modifyitems(
        self, config: pytest.Config, items: list[pytest.Item]
    ) -> None:
        unlisted = unlisted_builders(items, self._groups)
        if unlisted:
            raise pytest.UsageError(
                "these files build the production-shaped scenario but are not in "
                "tests/shared_builds.py's SHARED_BUILDS, so every xdist worker that is "
                f"handed one of their tests builds its own: {', '.join(unlisted)}"
            )
        # A worker sees `dist` as "no"; xdist hands it the mode as `loadgroup`, and
        # reads the mark in its own collection hook, hence tryfirst.
        if getattr(config.option, "loadgroup", False):
            mark_units(items, self._groups)


def register(config: pytest.Config, groups: Mapping[str, Iterable[str]] = SHARED_BUILDS) -> None:
    config.pluginmanager.register(SharedBuilds(groups), "shared_builds")
