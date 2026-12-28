#!/usr/bin/env python3
"""CI's half of the suite-time gate: which runs' profiles count, and where they are kept.

    suite_timing.py collect  --profiles DIR --client-root DIR --out DIR
                             [--repo R --sha SHA --event E --ref REF]
    suite_timing.py baseline --repo R --run-id ID --current DIR --work DIR --out FILE
    suite_timing.py check    --repo R --current DIR --work DIR [--summary FILE]
    suite_timing.py ceiling  --profiles DIR [--minutes N] [--repo R --work DIR]
    suite_timing.py skips    --profiles DIR

Run under server/'s environment: the measuring, the median and the comparison are
`lore_eden.testing.profile_delta`, next to the `pytest_profile` plugin that writes
the server suite's profiles. This script only decides which runs those see.

`collect` gathers one run's profiles into one directory, uploaded as the
`suite-profiles` artifact on every run: each server shard's profile, and the
client's `jest --json` converted to the same schema. Main usually does not rerun
the server suite (tested_tree.py: the merge queue already ran it on the tree that
lands), so such a run carries the server profiles of the pull request run that
tested its tree, and main's record still only ever holds trees that landed on it.

`baseline`, on a push to main, takes main's newest `suite-profiles` artifacts until
every suite has `profile_delta.DEFAULT_RUNS` complete runs, and stores their median
as the `suite-timing-baseline` artifact. Only main's runs of this repository are
read, so a pull request cannot raise the bar it is measured against.

`check`, on a pull request, compares the run with main's newest stored baseline,
failing when a suite grew more than `profile_delta.DEFAULT_THRESHOLD` and naming
the files that grew most. The baseline is first scaled by the runner's speed
(`runner_speed`): GitHub's runners differ by a third, and main's own unchanged
runs swung 329-560s on the client, so an unscaled total failed pull requests that
changed nothing it measures. On the client, that speed is also held to what a
fixed benchmark run on the same runner allows (runner_calibration.py), so a
change that slows every file alike is not read as a slow runner.
It also names the server tests whose median on main nears the per-test
ceiling (near_ceiling.py), as warnings, before one fails a pull request.

`skips` is the only place either suite's skip count is reported: the server
total, the could-not-run subset (`unavailable_register`'s sidecar) and the
remainder, plus the client's pending count, each naming how many files it was
counted from. `server/tests/test_no_toolchain_skips.py` checks only skips
naming this checkout's REQUIRED toolchain and is not that number. A partial
read is never a total: a missing, unreadable or short-count shard exits
non-zero and prints no figure, because a sum over three of four shards looks
exactly like a smaller sum.

`ceiling` is a hard limit rather than a trend: each server shard's pytest wall
time, and all shards summed (about what one runner would take), must stay within
`CEILING_MINUTES`, each read at a fast runner's speed (server_ceiling.py). Per-test seconds cannot say this: under xdist they add up to
several times the wall clock, so each shard writes its own (`server-wall.json`).
"""

from __future__ import annotations

import argparse
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from lore_eden.testing import profile_delta

PROFILES_ARTIFACT = "suite-profiles"
BASELINE_ARTIFACT = "suite-timing-baseline"
BASELINE_FILE = "baseline.json"
MAIN_BRANCH = "main"
MAIN_REF = f"refs/heads/{MAIN_BRANCH}"
#: Artifact pages (100 each) searched for main's runs before giving up.
ARTIFACT_PAGES = 5
SERVER_PROFILE = "server.json"
JEST_RESULTS = "client-jest.json"
SERVER_WALL = "server-wall.json"
#: What could not run in a shard, written by `tests/unavailable_register.py`
#: whether or not anything did. Absent is UNKNOWN, present-and-empty is zero.
SIDECAR_FILE = "could-not-run.json"
#: The one word for a subset no shard recorded. Not 0: "none happened" and
#: "nobody measured" are the two answers this report exists to keep apart.
UNKNOWN = "UNKNOWN"
#: The hard ceiling on the server suite's wall time, per shard and summed.
CEILING_MINUTES = 30
#: Every suite CI records; main's history is read until each has a full baseline.
SUITES = ("server", "client")
#: The runner speeds main's own runs showed, widened: measured 2026-11-28 over 20
#: runs as 0.79-1.37 (client and server). A run outside it is clamped, so a
#: slowdown no runner explains still counts as growth. Within it, a slower runner
#: and code that slowed every file alike read the same: the runner benchmark
#: holds the second, on the client here and on each server shard in the 30-minute
#: `ceiling`, once main's runs show it tracking the runner (runner_calibration.py).
RUNNER_SPEED = (0.75, 1.5)
#: The server suite's tests, whose ceiling and exemptions `near_ceiling` reads.
SERVER_TESTS = Path(__file__).resolve().parents[2] / "server" / "tests"

#: An unreadable server partition is a hard error: a sum over part of it reads
#: exactly like a smaller sum, which is the defect this report exists to close.
PARTIAL_READ_MESSAGE = (
    "::error title=Suite skips::the server skip count was not printed: {n} of "
    "{total} shard(s) read. Re-run the suite and read the detail below."
)
#: A shard whose profile arrived without its could-not-run sidecar: the subset
#: cannot be split out, and defaulting it to 0 would say nothing could not run.
UNKNOWN_SUBSET_WARNING = (
    "::warning title=Suite skips::{n} shard(s) recorded no sidecar, so the "
    "optional-tool subset is UNKNOWN; re-run them to count it."
)
#: Nothing to read is not a clean suite: a reused tree, or an upload that never
#: happened, must be said rather than counted as zero.
NO_SHARDS_MESSAGE = (
    "::error title=Suite skips::no server profile shard was downloaded; re-run "
    "the server suite before reading a skip count.\nLooked under {path}."
)
#: The report itself. The denominators go on the second line rather than the
#: first: D7's own shape runs past the 140-character row with UNKNOWN in both
#: slots, and AC5 says the budget wins over a decision's example.
SKIPS_TOTAL_SUMMARY = (
    "tests skipped: {total} server ({told} optional host tool, {other} other), "
    "{client}; see what each number was counted from below.\n"
    "Counted from {profiles} server profile(s) and {jest} jest result file(s)."
)
#: D8: 0 jest skips is the true figure today, so an unmeasured client suite must
#: not print the same thing a measured zero does.
UNMEASURED_CLIENT_WARNING = (
    "::warning title=Suite skips::client not measured: no {file} was downloaded; "
    "re-run the client suite to count its skips."
)

Reader = Callable[[str], Any]
Fetcher = Callable[[str, int], bytes]


def _sibling(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _check_outcome() -> Any:
    """The one could-not-run vocabulary, loaded by path from `.lefthook/scripts`."""
    source = Path(__file__).resolve().parents[1] / "scripts" / "check_outcome.py"
    source = (
        source
        if source.is_file()
        else Path(__file__).resolve().parents[2] / ".lefthook" / "scripts" / "check_outcome.py"
    )
    spec = importlib.util.spec_from_file_location("check_outcome", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CHECK_OUTCOME = _check_outcome()
COULD_NOT_RUN = CHECK_OUTCOME.CheckOutcome.COULD_NOT_RUN.value

tested_tree = _sibling("tested_tree")
calibration = _sibling("runner_calibration")
near_ceiling = _sibling("near_ceiling")
server_ceiling = _sibling("server_ceiling")
CannotTell = tested_tree.CannotTell
read_api = tested_tree.read_api


# -- GitHub ---------------------------------------------------------------------


def fetch_zip(repo: str, artifact_id: int) -> bytes:
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE")}
    path = f"repos/{repo}/actions/artifacts/{artifact_id}/zip"
    try:
        proc = subprocess.run(
            ["gh", "api", path], capture_output=True, timeout=120, check=False, env=env
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CannotTell(f"gh api {path}: {exc}") from exc
    if proc.returncode != 0:
        raise CannotTell(f"gh api {path}: {proc.stderr.decode(errors='replace').strip()}")
    return proc.stdout


def artifacts(repo: str, name: str, read: Reader) -> list[dict]:
    """Unexpired artifacts called `name` from this repository's own runs, newest first."""
    found = []
    for page in range(1, ARTIFACT_PAGES + 1):
        batch = read(f"repos/{repo}/actions/artifacts?name={name}&per_page=100&page={page}")
        for artifact in batch["artifacts"]:
            run = artifact["workflow_run"]
            if not artifact["expired"] and run["head_repository_id"] == run["repository_id"]:
                found.append(artifact)
        if len(batch["artifacts"]) < 100:
            break
    return sorted(found, key=lambda a: a["created_at"], reverse=True)


def main_artifacts(repo: str, name: str, read: Reader) -> list[dict]:
    return [
        a for a in artifacts(repo, name, read) if a["workflow_run"]["head_branch"] == MAIN_BRANCH
    ]


def extract(blob: bytes, into: Path) -> Path:
    try:
        with zipfile.ZipFile(io.BytesIO(blob)) as archive:
            archive.extractall(into)
    except zipfile.BadZipFile as exc:
        raise profile_delta.ProfileError(f"artifact for {into.name}: {exc}") from exc
    return into


# -- collecting a run -----------------------------------------------------------


def tested_server(
    repo: str,
    sha: str,
    read: Reader,
    fetch: Fetcher,
    work: Path,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[list[Path], str]:
    """The server profiles of the pull request run that tested the tree `sha` landed."""
    pulls = tested_tree.landed_by(repo, sha, read, sleep)
    if len(pulls) != 1:
        return [], f"{len(pulls)} merged pull requests produced {sha[:12]}, not one"
    number, head = pulls[0]["number"], pulls[0]["head"]["sha"]
    for artifact in artifacts(repo, PROFILES_ARTIFACT, read):
        run = artifact["workflow_run"]
        if run["head_sha"] != head:
            continue
        got = extract(fetch(repo, artifact["id"]), work / f"tested-{run['id']}")
        server = sorted(got.glob("server-*.json"))
        measured = profile_delta.measure(profile_delta.load_run(got)).get("server")
        if server and measured is not None and measured.complete:
            return server, f"carried from run {run['id']} on #{number} at {head[:12]}"
    return [], f"no complete server profiles recorded for #{number} at {head[:12]}"


def record_shard_bench(shard: Path, profile_at: Path) -> None:
    """Put the shard's runner benchmark into its collected profile, or say why not."""
    reading = calibration.reading(shard / server_ceiling.SHARD_BENCH_FILE)
    if type(reading) is not dict:
        print(f"::warning title=Server timing::{shard.name}: {reading}")
        return
    profile = json.loads(profile_at.read_text(encoding="utf-8"))
    profile[server_ceiling.SHARD_RUNNER] = reading
    profile_at.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")


def _collect(args: argparse.Namespace) -> int:
    args.out.mkdir(parents=True, exist_ok=True)
    shards = sorted(args.profiles.glob(f"profile-server-*/{SERVER_PROFILE}"))
    if not shards and args.event == "push" and args.ref == MAIN_REF:
        try:
            shards, why = tested_server(args.repo, args.sha, read_api, fetch_zip, args.out.parent)
        except (CannotTell, profile_delta.ProfileError, KeyError, TypeError) as exc:
            shards, why = [], f"could not read the tested run's profiles: {exc}"
        print(f"::notice title=Server timing::{why}")
    elif not shards:
        print(f"::warning title=Server timing::no server profiles under {args.profiles}")
    fresh = shards and shards[0].is_relative_to(args.profiles)
    for n, shard in enumerate(shards, start=1):
        shutil.copyfile(shard, args.out / f"server-{n}.json")
        if fresh:
            record_shard_bench(shard.parent, args.out / f"server-{n}.json")
    jest = args.profiles / "profile-client" / JEST_RESULTS
    if jest.is_file():
        results = json.loads(jest.read_text(encoding="utf-8"))
        client = profile_delta.from_jest(results, str(args.client_root))
        bench = args.profiles / "profile-client" / calibration.BENCH_FILE
        reading = calibration.reading(bench)
        if type(reading) is dict:
            client["runner"] = reading
        else:
            print(f"::warning title=Client timing::{reading}")
        (args.out / "client.json").write_text(json.dumps(client, indent=2) + "\n", encoding="utf-8")
    else:
        print(f"::warning title=Client timing::no jest results at {jest}")
    if not any(args.out.glob("*.json")):
        print("::error title=Suite timing::this run recorded no profiles at all")
        return 1
    for name, measured in profile_delta.measure(profile_delta.load_run(args.out)).items():
        state = "complete" if measured.complete else "incomplete"
        print(f"{name}: {measured.total_seconds:.0f}s over {len(measured.files)} files, {state}")
    return 0


# -- main's baseline ------------------------------------------------------------


def main_runs(
    repo: str, read: Reader, fetch: Fetcher, work: Path, skip_run: int, want: int
) -> list[Path]:
    """Main's recorded runs, newest first, until every suite has `want` complete ones."""
    runs: list[Path] = []
    seen = {skip_run}
    complete: dict[str, int] = {}
    for artifact in main_artifacts(repo, PROFILES_ARTIFACT, read):
        run_id = artifact["workflow_run"]["id"]
        if run_id in seen:
            continue
        seen.add(run_id)
        run = extract(fetch(repo, artifact["id"]), work / f"main-{run_id}")
        runs.append(run)
        for name, measured in profile_delta.measure(profile_delta.load_run(run)).items():
            complete[name] = complete.get(name, 0) + measured.complete
        if all(complete.get(name, 0) >= want for name in SUITES):
            break
    return runs


def _baseline(args: argparse.Namespace) -> int:
    try:
        runs = [args.current] + main_runs(
            args.repo,
            read_api,
            fetch_zip,
            args.work,
            args.run_id,
            profile_delta.DEFAULT_RUNS,
        )
    except (CannotTell, profile_delta.ProfileError, KeyError, TypeError) as exc:
        print(f"::error title=Suite time baseline::could not read main's profiles: {exc}")
        return 1
    argv = ["baseline", "--out", str(args.out)]
    for run in runs:
        argv += ["--run", str(run)]
    code = profile_delta.main(argv)
    if code == 0:
        by_name = {run.name: run for run in runs}
        calibrate(args.out, by_name)
        record_near_ceiling(args.out, by_name)
        record_fast_files(args.out, by_name)
    return code


def record_near_ceiling(stored_at: Path, runs: dict[str, Path]) -> None:
    """Add to the stored baseline the server tests whose median nears the per-test ceiling."""
    stored = json.loads(stored_at.read_text(encoding="utf-8"))
    server = stored["suites"].get(near_ceiling.SERVER)
    if server is None:
        return
    times = near_ceiling.medians([profile_delta.load_run(runs[label]) for label in server["runs"]])
    found = near_ceiling.near(times, near_ceiling.ceiling_seconds(SERVER_TESTS))
    server["near_ceiling"] = found
    print(f"server: {len(found)} tests at {near_ceiling.NEAR:.0%} of the per-test ceiling or more")
    stored_at.write_text(json.dumps(stored, indent=2) + "\n", encoding="utf-8")


def record_fast_files(stored_at: Path, runs: dict[str, Path]) -> None:
    """Add to the stored baseline each server file's fast-runner time, and the shards' benchmark."""
    stored = json.loads(stored_at.read_text(encoding="utf-8"))
    server = stored["suites"].get("server")
    if server is None:
        return
    profiles = [profile_delta.load_run(runs[label]) for label in server["runs"]]
    server["fast_files"] = server_ceiling.fast_files(profiles)
    found = calibration.calibrate(server["fast_files"], server_ceiling.shard_readings(profiles))
    if found is not None:
        server[server_ceiling.SHARD_RUNNER] = found
    print(
        f"server: fast-runner time for {len(server['fast_files'])} files; "
        f"{len(found['ratios']) if found else 0} shards' benchmark calibrated"
    )
    stored_at.write_text(json.dumps(stored, indent=2) + "\n", encoding="utf-8")


def near_ceiling_report(base: dict) -> tuple[list[str], str]:
    """Annotations and a summary section for main's tests near the per-test ceiling."""
    server = base["suites"].get(near_ceiling.SERVER)
    if server is None:
        return [], ""
    if "near_ceiling" not in server:
        return [], (
            "### Near the per-test ceiling\n\nNot read: main's stored baseline predates it.\n"
        )
    ceiling = near_ceiling.ceiling_seconds(SERVER_TESTS)
    return near_ceiling.report(near_ceiling.unexempt(server["near_ceiling"], SERVER_TESTS), ceiling)


def calibrate(stored_at: Path, runs: dict[str, Path]) -> None:
    """Add to the stored baseline, per suite, how its runs' benchmark tracked their files."""
    stored = json.loads(stored_at.read_text(encoding="utf-8"))
    for name, suite in stored["suites"].items():
        readings = []
        for label in suite["runs"]:
            profiles = profile_delta.load_run(runs[label])
            readings.append(
                (
                    profile_delta.measure(profiles)[name].files,
                    calibration.runners_of(profiles).get(name),
                )
            )
        found = calibration.calibrate(suite["files"], readings)
        if found is not None:
            suite["runner"] = found
            print(
                f"{name}: runner benchmark {found['bench_ms']:.0f}ms, "
                f"{len(found['ratios'])} runs calibrated (version {found['version']})"
            )
    stored_at.write_text(json.dumps(stored, indent=2) + "\n", encoding="utf-8")


def runner_speed(before: dict, now: profile_delta.Measurement) -> tuple[float, int] | None:
    """How fast this runner ran main's files: the median of each file's now/baseline.

    A median over a suite's files is the runner, not the change: a pull request
    that slows a few of the client's ~70 files or the server's ~450 barely moves it.
    Returns (clamped speed, files read), or None when too few files to tell.
    """
    read = calibration.files_speed(before["files"], now.files)
    if read is None:
        return None
    low, high = RUNNER_SPEED
    return min(max(read[0], low), high), read[1]


def at_runner_speed(
    base: dict,
    current: dict[str, profile_delta.Measurement],
    runners: dict[str, dict] | None = None,
) -> tuple[dict, list[str]]:
    """`base` with each suite scaled to this runner's speed, and a line per suite saying so.

    `runners` holds this run's benchmark reading per suite; a suite with one, or
    whose baseline holds a calibration, has its speed held to what it allows.
    """
    runners = runners or {}
    try:
        suites = base["suites"]
        scaled = {**base, "suites": dict(suites)}
        notes = []
        for name, before in suites.items():
            now = current.get(name)
            if now is None:
                continue
            read = runner_speed(before, now)
            if read is None:
                notes.append(
                    f"- {name}: compared unscaled; fewer than {calibration.SPEED_MIN_FILES} "
                    f"files of {calibration.SPEED_FILE_SECONDS:.0f}s or more to read the "
                    "runner's speed from"
                )
                continue
            speed, files = read
            benched = None
            if name in runners or "runner" in before:
                speed_files = speed
                speed, benched = calibration.cap(before.get("runner"), speed, runners.get(name))
            scaled["suites"][name] = {
                **before,
                "total_seconds": before["total_seconds"] * speed,
                "files": {path: s * speed for path, s in before["files"].items()},
            }
            low, high = RUNNER_SPEED
            if benched is None:
                clamped = " (clamped to the range runners show)" if speed in (low, high) else ""
                notes.append(
                    f"- {name}: this runner took {speed:.2f}x main's median time per file "
                    f"(median over {files} files){clamped}; the baseline above is scaled by it"
                )
            else:
                clamped = (
                    " (clamped to the range runners show)" if speed_files in (low, high) else ""
                )
                notes.append(
                    f"- {name}: files took {speed_files:.2f}x main's median time per file "
                    f"(median over {files} files){clamped}; {benched}; the baseline above "
                    f"is scaled by {speed:.2f}x"
                )
    except (KeyError, TypeError, AttributeError) as exc:
        raise profile_delta.ProfileError(f"not a baseline: {exc!r}") from exc
    return scaled, notes


def _check(args: argparse.Namespace) -> int:
    try:
        stored = main_artifacts(args.repo, BASELINE_ARTIFACT, read_api)
        if stored:
            extract(fetch_zip(args.repo, stored[0]["id"]), args.work / "baseline")
    except (CannotTell, profile_delta.ProfileError, KeyError, TypeError) as exc:
        print(f"::error title=Suite time::could not read main's baseline: {exc}")
        return 1
    if not stored:
        # Not a pass on the evidence: main has stored none yet (the first runs
        # after this landed), or every one expired. Said where the PR shows it.
        print("::warning title=Suite time::main has stored no baseline yet; not compared")
        return 0
    base = json.loads((args.work / "baseline" / BASELINE_FILE).read_text(encoding="utf-8"))
    profiles = profile_delta.load_run(args.current)
    current = profile_delta.measure(profiles)
    scaled, notes = at_runner_speed(base, current, calibration.runners_of(profiles))
    verdicts = profile_delta.compare(scaled, current)
    annotations, near_text = near_ceiling_report(base)
    text = profile_delta.report(verdicts) + "\n### Runner speed\n\n" + "\n".join(notes) + "\n"
    text += f"\n{near_text}" if near_text else ""
    print(text)
    for annotation in annotations:
        print(annotation)
    if args.summary is not None:
        with args.summary.open("a", encoding="utf-8") as summary:
            summary.write(text)
    if all(verdict.passed for verdict in verdicts):
        return 0
    print(
        "::error title=Suite time::a suite grew more than 20% over main at this runner's "
        "speed; see the summary"
    )
    return 1


# -- the wall-time ceiling ---------------------------------------------------------


def _walls(shards: list[Path]) -> tuple[dict[str, float], str]:
    """Each shard's pytest wall seconds, and why one cannot be read ("" when all can)."""
    walls: dict[str, float] = {}
    for shard in shards:
        path = shard / SERVER_WALL
        try:
            walls[shard.name] = float(json.loads(path.read_text(encoding="utf-8"))["wall_seconds"])
        except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            return walls, f"{shard.name} has no readable {SERVER_WALL}: {exc}"
    return walls, ""


def _server_baseline(repo: str, work: Path | None) -> tuple[dict | None, str]:
    """Main's stored server baseline with fast-runner times, or None and why there is none."""
    if not repo or work is None:
        return None, "no repository given to read main's baseline from"
    try:
        stored = main_artifacts(repo, BASELINE_ARTIFACT, read_api)
        if not stored:
            return None, "main has stored no baseline yet"
        extract(fetch_zip(repo, stored[0]["id"]), work / "baseline")
        base = json.loads((work / "baseline" / BASELINE_FILE).read_text(encoding="utf-8"))
    except (
        CannotTell,
        profile_delta.ProfileError,
        OSError,
        json.JSONDecodeError,
    ) as exc:
        return None, f"could not read main's baseline: {exc}"
    try:
        server = base["suites"]["server"]
        server["fast_files"]
    except (KeyError, TypeError):
        return None, "main's stored baseline predates fast-runner times"
    return server, ""


def _at_fast_runner(
    shards: list[Path], walls: dict[str, float], server: dict | None, why: str
) -> dict[str, float]:
    """Each shard's wall time at a fast runner's speed, printing how each was read."""
    if server is None:
        print(f"::warning title=Server wall time::held as they ran: {why}")
        return dict(walls)
    adjusted = {}
    for shard in shards:
        files, bench, missing = server_ceiling.shard_inputs(shard, calibration.reading)
        if missing is not None:
            speed, note = 1.0, f"held as it ran: {missing}"
        else:
            speed, note = server_ceiling.shard_speed(calibration, server, files, bench)
        adjusted[shard.name] = walls[shard.name] / speed
        print(
            f"{shard.name}: {walls[shard.name] / 60:.1f} min as it ran, "
            f"{adjusted[shard.name] / 60:.1f} at a fast runner ({note})"
        )
    return adjusted


def _ceiling(args: argparse.Namespace) -> int:
    shards = sorted(args.profiles.glob("profile-server-*"))
    if not shards:
        print("::notice title=Server wall time::no server shard ran here (a reused tree)")
        return 0
    walls, unreadable = _walls(shards)
    if unreadable:
        print(f"::error title=Server wall time::{unreadable}")
        return 1
    server, why = _server_baseline(args.repo, args.work)
    held = _at_fast_runner(shards, walls, server, why)
    limit = args.minutes * 60
    total = sum(held.values())
    label = "at a fast runner" if server is not None else "as they ran"
    print(f"all {len(held)} shards: {total / 60:.1f} min {label} (ceiling {args.minutes} min)")
    over = [f"{name} took {s / 60:.1f} min" for name, s in held.items() if s > limit]
    if total > limit:
        over.append(f"the whole suite took {total / 60:.1f} min over {len(held)} shards")
    if over:
        print(f"::error title=Server wall time::{'; '.join(over)} {label}: over {args.minutes} min")
        return 1
    return 0


# -- how many tests either suite skipped ----------------------------------------


def _shard_skips(directory: Path) -> tuple[int | None, str]:
    """`(skipped tests, problem)` for one shard — exactly one is meaningful.

    A short count is a problem, not a smaller number: a profile holding fewer
    tests than its own collection recorded measured part of the shard, and
    summing it reads exactly like a shard that skipped less.
    """
    path = directory / SERVER_PROFILE
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
        tests = profile["tests"]
        collected = (profile.get("scope") or {}).get("collected")
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
        return None, f"{directory.name}: {SERVER_PROFILE} could not be read ({exc})"
    if type(collected) is int and len(tests) < collected:
        return None, (
            f"{directory.name}: {SERVER_PROFILE} holds {len(tests)} test(s) of "
            f"{collected} collected, so it measured only part of the shard"
        )
    return sum(1 for test in tests if test.get("outcome") == "skipped"), ""


def _shard_could_not_run(directory: Path) -> tuple[int | None, int | None, str]:
    """`(could-not-run count, the run's shard count, problem)` from a shard's sidecars.

    A count of None means no sidecar arrived, which is UNKNOWN and never zero.
    Under xdist each worker writes its own, so every one in the directory counts.
    """
    stem, suffix = SIDECAR_FILE.rsplit(".", 1)
    found = sorted(directory.glob(f"{stem}*.{suffix}"))
    if not found:
        return None, None, ""
    total = 0
    shards = None
    for path in found:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            records = payload["records"]
        except (OSError, json.JSONDecodeError, KeyError, TypeError) as exc:
            return (
                None,
                None,
                f"{directory.name}: {path.name} could not be read ({exc})",
            )
        total += sum(1 for record in records if record.get("outcome") == COULD_NOT_RUN)
        if type(payload.get("of")) is int and payload["of"] > 0:
            shards = payload["of"]
    return total, shards, ""


def _client_skips(profiles: Path) -> tuple[int, int] | None:
    """`(pending, todo)` from jest's own run, or None when the client was not measured."""
    try:
        results = json.loads((profiles / "profile-client" / JEST_RESULTS).read_text("utf-8"))
        return int(results["numPendingTests"]), int(results.get("numTodoTests", 0))
    except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None


def _server_skips(
    directories: list[Path],
) -> tuple[int, int, list[str], int, list[str]]:
    """`(skipped, could-not-run, shards with no sidecar, shards read, problems)`."""
    skipped = subset = read = 0
    unknown: list[str] = []
    problems: list[str] = []
    expected: int | None = None
    for directory in directories:
        count, problem = _shard_skips(directory)
        if problem:
            problems.append(problem)
        else:
            skipped += count
            read += 1
        recorded, shards, sidecar_problem = _shard_could_not_run(directory)
        expected = shards or expected
        if sidecar_problem:
            problems.append(sidecar_problem)
        elif recorded is None:
            unknown.append(directory.name)
        else:
            subset += recorded
    if expected is None:
        problems.append(
            "no shard recorded a could-not-run sidecar, so the number of shards this "
            "run had cannot be read and the partition cannot be shown to be whole"
        )
    elif len(directories) != expected:
        problems.append(
            f"{len(directories)} shard(s) were downloaded, of the {expected} this run had"
        )
    return skipped, subset, unknown, read, problems


def _skips(args: argparse.Namespace) -> int:
    """Report what either suite skipped, or say why no figure can be printed."""
    directories = sorted(args.profiles.glob("profile-server-*"))
    if not directories:
        print(NO_SHARDS_MESSAGE.format(path=args.profiles))
        return 1
    skipped, subset, unknown, read, problems = _server_skips(directories)
    if unknown:
        print(
            UNKNOWN_SUBSET_WARNING.format(n=len(unknown))
            + f"\nWithout a sidecar: {', '.join(unknown)}."
        )
    client = _client_skips(args.profiles)
    if client is None:
        print(
            UNMEASURED_CLIENT_WARNING.format(file=JEST_RESULTS)
            + f"\nLooked in {args.profiles / 'profile-client' / JEST_RESULTS}."
        )
    if problems:
        # No total over a partition read in part: a sum of three of four shards
        # looks exactly like a smaller sum, which is the whole defect here.
        print(
            PARTIAL_READ_MESSAGE.format(n=read, total=len(directories))
            + "".join(f"\n  {problem}" for problem in problems)
        )
        return 1
    told = UNKNOWN if unknown else str(subset)
    other = UNKNOWN if unknown else str(skipped - subset)
    counted = "client not measured" if client is None else f"{client[0]} client ({client[1]} todo)"
    print(
        SKIPS_TOTAL_SUMMARY.format(
            total=skipped,
            told=told,
            other=other,
            client=counted,
            profiles=len(directories),
            jest=0 if client is None else 1,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(dest="command", required=True)

    collect = commands.add_parser("collect")
    collect.add_argument("--profiles", type=Path, required=True)
    collect.add_argument("--client-root", type=Path, required=True)
    collect.add_argument("--out", type=Path, required=True)
    collect.add_argument("--repo", default="")
    collect.add_argument("--sha", default="")
    collect.add_argument("--event", default="")
    collect.add_argument("--ref", default="")
    collect.set_defaults(handler=_collect)

    base = commands.add_parser("baseline")
    base.add_argument("--repo", required=True)
    base.add_argument("--run-id", type=int, required=True)
    base.add_argument("--current", type=Path, required=True)
    base.add_argument("--work", type=Path, required=True)
    base.add_argument("--out", type=Path, required=True)
    base.set_defaults(handler=_baseline)

    check = commands.add_parser("check")
    check.add_argument("--repo", required=True)
    check.add_argument("--current", type=Path, required=True)
    check.add_argument("--work", type=Path, required=True)
    check.add_argument("--summary", type=Path)
    check.set_defaults(handler=_check)

    ceiling = commands.add_parser("ceiling")
    ceiling.add_argument("--profiles", type=Path, required=True)
    ceiling.add_argument("--minutes", type=float, default=CEILING_MINUTES)
    ceiling.add_argument("--repo", default="")
    ceiling.add_argument("--work", type=Path)
    ceiling.set_defaults(handler=_ceiling)

    skips = commands.add_parser("skips")
    skips.add_argument("--profiles", type=Path, required=True)
    skips.set_defaults(handler=_skips)

    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (profile_delta.ProfileError, json.JSONDecodeError, OSError) as exc:
        print(f"::error title=Suite timing::{exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
