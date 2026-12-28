"""The total skipped-test count across both suites, with its denominators named.

R2 of the spec (artifact d9a500b4, A2.1-A2.6). `test_no_toolchain_skips.py`
checks only skips naming THIS checkout's required toolchain; nothing anywhere
reports how many tests either suite skipped. `suite_timing.py skips` is that
report, read by one CI step.

Most of this file is the failure cases, and that is deliberate. The defect this
report exists to close — a gate that examined nothing printing a number that
reads as a clean result — is the defect the report itself is most likely to
reproduce: four shards' profiles summed when only three arrived is a smaller
total that looks exactly like a smaller total. So every unreadable input must
exit non-zero AND print no figure as if it were complete, and a present shard
whose sidecar is missing must read UNKNOWN rather than zero.
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from tests.repo_paths import OWN_CHECKOUT_ROOT

SCRIPTS = OWN_CHECKOUT_ROOT / ".github" / "scripts"
CI = OWN_CHECKOUT_ROOT / ".github" / "workflows" / "ci.yml"
SHARDS = 4


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(name="timing", scope="module")
def timing_fixture() -> ModuleType:
    return _load("suite_timing")


def _profile(skipped: int, passed: int = 3) -> dict:
    """One shard's lore-eden profile: `outcome` per node, which is what a skip is here."""
    tests = [
        {
            "nodeid": f"tests/test_m.py::test_pass_{n}",
            "outcome": "passed",
            "metrics": {"total_seconds": 0.1, "setup_seconds": 0.0, "call_seconds": 0.1},
        }
        for n in range(passed)
    ]
    tests += [
        {
            "nodeid": f"tests/test_m.py::test_skip_{n}",
            "outcome": "skipped",
            "metrics": {"total_seconds": 0.0, "setup_seconds": 0.0, "call_seconds": 0.0},
        }
        for n in range(skipped)
    ]
    return {
        "schema_version": 1,
        "suite": "server",
        "scope": {
            "kind": "full",
            "requested": [],
            "collected": len(tests),
            "measured": len(tests),
        },
        "tests": tests,
    }


def _sidecar(shard: int, could_not_run: int, of: int = SHARDS) -> dict:
    """One shard's could-not-run sidecar, written even when empty.

    It carries `of` so the reader learns the run's shard count from the run
    rather than from a constant that drifts when the matrix changes.
    """
    return {
        "schema_version": 1,
        "shard": str(shard),
        "of": of,
        "total": could_not_run,
        "records": [
            {
                "nodeid": f"tests/test_m.py::test_skip_{n}",
                "tool": "tmux",
                "feature": "tmux sessions",
                "outcome": "could_not_run",
            }
            for n in range(could_not_run)
        ],
    }


@pytest.fixture(name="profiles")
def profiles_fixture(tmp_path: Path, timing) -> Path:
    """What the skips step downloads: four server shards with sidecars, and the client.

    Four shards skipping 3, 2, 2 and 1, of which 2, 1, 0 and 0 could not run:
    8 skipped, 3 could-not-run, 5 other. Built in the fixture, not the test
    body, so a broken fixture is an error rather than a healthy-looking red.
    """
    root = tmp_path / "dl"
    for shard, (skipped, cnr) in enumerate([(3, 2), (2, 1), (2, 0), (1, 0)], start=1):
        directory = root / f"profile-server-{shard}"
        directory.mkdir(parents=True)
        (directory / timing.SERVER_PROFILE).write_text(json.dumps(_profile(skipped)))
        (directory / timing.SIDECAR_FILE).write_text(json.dumps(_sidecar(shard, cnr)))
    client = root / "profile-client"
    client.mkdir(parents=True)
    (client / timing.JEST_RESULTS).write_text(
        json.dumps({"numPendingTests": 0, "numTodoTests": 0, "numTotalTests": 40})
    )
    return root


def _skips(timing, profiles: Path, capsys) -> tuple[int, str]:
    code = timing.main(["skips", "--profiles", str(profiles)])
    return code, capsys.readouterr().out


#: Any figure that claims to be a server total. A failure case must print none.
TOTAL_CLAIM = re.compile(r"tests skipped:\s*\d+\s*server", re.I)


# -- A2.4: the three numbers and their denominators ----------------------------------


def test_the_report_prints_three_server_numbers_and_the_client_count(timing, profiles, capsys):
    """D7's shape. One total cannot survive the escalation being switched on; three can."""
    code, out = _skips(timing, profiles, capsys)

    assert code == 0, out
    assert "tests skipped: 8 server (3 optional host tool, 5 other), 0 client" in out


def test_the_report_names_how_many_files_each_number_came_from(timing, profiles, capsys):
    """Naming the denominators is what makes a zero legible; a bare number is not a measurement."""
    _code, out = _skips(timing, profiles, capsys)

    assert "4 server profile(s)" in out
    assert "1 jest result file(s)" in out


def test_the_subset_and_the_remainder_add_up_to_the_total(timing, profiles, capsys):
    """Kills a remainder printed as its own independent count rather than as total minus subset."""
    _code, out = _skips(timing, profiles, capsys)
    [(total, subset, other)] = re.findall(
        r"tests skipped: (\d+) server \((\d+) optional host tool, (\d+) other\)", out
    )

    assert int(subset) + int(other) == int(total)


def test_a_suite_with_no_skips_at_all_reports_zeroes_and_passes(timing, tmp_path, capsys):
    """The happy end state this ticket is aiming at: measured, and measured as zero."""
    root = tmp_path / "dl"
    for shard in range(1, SHARDS + 1):
        directory = root / f"profile-server-{shard}"
        directory.mkdir(parents=True)
        (directory / timing.SERVER_PROFILE).write_text(json.dumps(_profile(0)))
        (directory / timing.SIDECAR_FILE).write_text(json.dumps(_sidecar(shard, 0)))
    client = root / "profile-client"
    client.mkdir(parents=True)
    (client / timing.JEST_RESULTS).write_text(json.dumps({"numPendingTests": 0, "numTodoTests": 0}))

    code, out = _skips(timing, root, capsys)

    assert code == 0
    assert "tests skipped: 0 server (0 optional host tool, 0 other), 0 client" in out


def test_client_pending_and_todo_are_reported_apart(timing, profiles, capsys):
    """Jest's `numTodoTests` and `numPendingTests` are different facts; summing them hides one."""
    client = profiles / "profile-client" / timing.JEST_RESULTS
    client.write_text(json.dumps({"numPendingTests": 2, "numTodoTests": 5, "numTotalTests": 40}))

    _code, out = _skips(timing, profiles, capsys)

    assert "2 client" in out
    assert "5" in out and "todo" in out.lower()


# -- A2.1-A2.2: a partial read is never a total --------------------------------------


def test_a_missing_shard_fails_and_prints_no_total(timing, profiles, capsys):
    """The exact failure this report exists to close, reproduced inside the fix."""
    (profiles / "profile-server-3" / timing.SERVER_PROFILE).unlink()

    code, out = _skips(timing, profiles, capsys)

    assert code != 0
    assert not TOTAL_CLAIM.search(out), f"a total was printed over a partial read: {out}"
    assert "profile-server-3" in out


def test_an_unreadable_shard_fails_and_prints_no_total(timing, profiles, capsys):
    (profiles / "profile-server-2" / timing.SERVER_PROFILE).write_text("{not json")

    code, out = _skips(timing, profiles, capsys)

    assert code != 0
    assert not TOTAL_CLAIM.search(out)


def test_a_shard_whose_profile_measured_nothing_fails_and_prints_no_total(timing, profiles, capsys):
    """A short count: the file is there and readable, and holds fewer tests than it collected."""
    short = _profile(0, passed=0)
    short["scope"]["collected"] = 400
    (profiles / "profile-server-1" / timing.SERVER_PROFILE).write_text(json.dumps(short))

    code, out = _skips(timing, profiles, capsys)

    assert code != 0
    assert not TOTAL_CLAIM.search(out)


def test_fewer_shards_than_the_run_had_fails_and_prints_no_total(timing, profiles, capsys):
    """A partition read in part is a silently smaller sum: pytest_shard deals files `[n-1::of]`."""
    for leftover in (profiles / "profile-server-4").iterdir():
        leftover.unlink()
    (profiles / "profile-server-4").rmdir()

    code, out = _skips(timing, profiles, capsys)

    assert code != 0
    assert not TOTAL_CLAIM.search(out)
    assert "4" in out and "3" in out, "it must say how many it expected and how many it read"


def test_no_server_shards_at_all_fails_rather_than_reporting_zero(timing, tmp_path, capsys):
    """Nothing to read is not a clean suite. A reused tree is said, not counted as zero."""
    empty = tmp_path / "dl"
    empty.mkdir()

    code, out = _skips(timing, empty, capsys)

    assert code != 0
    assert not TOTAL_CLAIM.search(out)


# -- A2.3: an absent sidecar is UNKNOWN, never zero -----------------------------------


def test_a_shard_with_a_profile_but_no_sidecar_reports_unknown(timing, profiles, capsys):
    """Three trees must agree on one word; a missing one must not read as "none happened"."""
    (profiles / "profile-server-2" / timing.SIDECAR_FILE).unlink()

    _code, out = _skips(timing, profiles, capsys)

    assert "UNKNOWN optional host tool" in out
    assert "profile-server-2" in out, "it must say which shard it could not account for"


def test_an_unknown_subset_is_not_printed_as_a_number(timing, profiles, capsys):
    """The mutation: default a missing sidecar to 0, which keeps every other test here green."""
    for shard in range(1, SHARDS + 1):
        (profiles / f"profile-server-{shard}" / timing.SIDECAR_FILE).unlink()

    code, out = _skips(timing, profiles, capsys)

    assert "0 optional host tool" not in out
    assert "UNKNOWN" in out
    # No sidecar at all also means the run's own shard count is unreadable, so
    # the partition cannot be shown to be whole: no total may be printed.
    assert code != 0
    assert not TOTAL_CLAIM.search(out)


def test_an_empty_sidecar_is_a_measured_zero_and_differs_from_a_missing_one(
    timing, profiles, capsys
):
    """The pair that makes the word mean something: present-and-empty is 0, absent is UNKNOWN."""
    for shard in range(1, SHARDS + 1):
        path = profiles / f"profile-server-{shard}" / timing.SIDECAR_FILE
        path.write_text(json.dumps(_sidecar(shard, 0)))
    _code, measured = _skips(timing, profiles, capsys)

    for shard in range(1, SHARDS + 1):
        (profiles / f"profile-server-{shard}" / timing.SIDECAR_FILE).unlink()
    _code, absent = _skips(timing, profiles, capsys)

    assert "0 optional host tool" in measured
    assert measured != absent


# -- A2.1 / D8: an unmeasured client suite is not a measured zero ----------------------


def test_an_absent_client_result_is_not_reported_as_zero(timing, profiles, capsys):
    """D8. 0 jest skips is the true figure today, so the two must not print the same thing."""
    (profiles / "profile-client" / timing.JEST_RESULTS).unlink()

    _code, out = _skips(timing, profiles, capsys)

    assert "client not measured" in out
    assert "0 client" not in out


def test_an_unreadable_client_result_is_not_reported_as_zero(timing, profiles, capsys):
    (profiles / "profile-client" / timing.JEST_RESULTS).write_text("{nope")

    _code, out = _skips(timing, profiles, capsys)

    assert "0 client" not in out


def test_the_unmeasured_client_warning_names_the_path_it_looked_at(timing, profiles, capsys):
    """A warning that does not say where it looked cannot be acted on."""
    (profiles / "profile-client" / timing.JEST_RESULTS).unlink()

    _code, out = _skips(timing, profiles, capsys)

    assert "::warning title=Suite skips::" in out
    assert timing.JEST_RESULTS in out


def test_an_unmeasured_client_suite_does_not_fail_the_step(timing, profiles, capsys):
    """The client figure is information; only an unreadable SERVER partition is a hard error.

    Recorded as a decision rather than an omission: the server count is the one
    whose partial read is indistinguishable from a smaller number.
    """
    (profiles / "profile-client" / timing.JEST_RESULTS).unlink()

    code, _out = _skips(timing, profiles, capsys)

    assert code == 0


# -- A2.5-A2.6: the step that runs it, and the check that is not it --------------------


def test_ci_runs_the_skip_report(timing):
    """A2.5, in the style test_suite_timing.py already uses for `suite_timing.py ceiling`."""
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    job = jobs["suite-timing"]
    [step] = [s for s in job["steps"] if "suite_timing.py skips" in (s.get("run") or "")]

    assert step["if"] == "${{ !cancelled() }}"


def _globs_a_hidden_directory(path: str) -> bool:
    """Whether upload-artifact would start its walk at a dot-directory for `path`."""
    parts = path.split("/")
    first_glob = next((i for i, part in enumerate(parts) if re.search(r"[*?\[]", part)), None)
    return bool(first_glob) and parts[first_glob - 1].startswith(".")


def test_an_upload_that_globs_a_hidden_directory_includes_hidden_files():
    """upload-artifact walks from the last literal directory before a glob and
    skips it when its name starts with a dot, so the step finds no files at all.
    PR #1625: four shards passed pytest and failed here, five runs in a row."""
    globbed = []
    for workflow in sorted(CI.parent.glob("*.yml")):
        for job in yaml.safe_load(workflow.read_text())["jobs"].values():
            for step in job.get("steps", []):
                if not step.get("uses", "").startswith("actions/upload-artifact@"):
                    continue
                if any(map(_globs_a_hidden_directory, step["with"]["path"].split())):
                    globbed.append((workflow.name, step["name"], step["with"]))
    assert globbed, "no upload globs a hidden directory; the sidecar glob in ci.yml should"
    missing = [
        (name, step) for name, step, args in globbed if args.get("include-hidden-files") is not True
    ]
    assert not missing


def test_the_required_toolchain_check_says_it_is_not_the_whole_count():
    """A2.6. Two gates, one question: the narrow one must point at the one that answers it."""
    docstring = (
        (OWN_CHECKOUT_ROOT / "server" / "tests" / "test_no_toolchain_skips.py")
        .read_text(encoding="utf-8")
        .split('"""')[1]
    )

    assert "suite_timing.py skips" in docstring
    assert "not" in docstring.lower() and "total" in docstring.lower()
