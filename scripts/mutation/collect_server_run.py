#!/usr/bin/env python3
"""Collect the three on-disk mutmut documents into the one the reducer reads.

No single mutmut file holds a run. This script gathers them, verbatim, each
under its own key:

    meta          `mutants/<path>.meta` per mutated source file, written by
                  SourceFileMutationData.save(). `exit_code_by_key` is mutmut's
                  whole per-mutant verdict. It is a MAPPING of source file to
                  block — reading only its first key drops a whole file's
                  mutants and reports a score higher than the run measured.
    mutant_index  file / line / operator per mutant. mutmut persists NEITHER
                  the operator nor the original-source line anywhere, so this
                  is derived here, by re-running mutmut's own generation pass
                  with its operators wrapped (see `_derive_index`).
    kill_matrix   the AC-6 plugin's rows, one JSON file per mutant, merged.

This lives beside `kill_matrix.py` and not inside it on purpose: the reducer
is pure by contract — no subprocess, no filesystem beyond the report it is
handed — and a collector is all filesystem. Keeping them apart is what lets
the reducer's rules be tested in milliseconds against checked-in fixtures.

A gap in the derivation is reported, never blanked: an unmatched mutant is
simply absent from `mutant_index`, and the reducer lists it under
`unindexed_mutants` rather than printing an empty operator cell, which a
reader of a review list takes as "no operator reached this".
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from libcst.metadata import MetadataWrapper, PositionProvider
from mutmut.mutation import file_mutation
from mutmut.mutation.file_mutation import create_mutations, mutate_file_contents

_MUTANT_SUFFIX = re.compile(r"^(?P<base>.+)__mutmut_(?P<index>\d+)$")
_SEPARATOR = "ǁ"  # mutmut's class/method separator in a mutant name


def _module_prefix(source_path: Path) -> str:
    """`loregarden/services/queue_lanes.py` -> `loregarden.services.queue_lanes.`"""
    return ".".join(source_path.with_suffix("").parts) + "."


def _function_of(mutant_name: str) -> str | None:
    """The source function a mutant name belongs to.

    `x_classify__mutmut_3`          -> `classify`
    `xǁBudgetǁspend__mutmut_2`      -> `spend`
    """
    match = _MUTANT_SUFFIX.match(mutant_name)
    if not match:
        return None
    base = match.group("base")
    if _SEPARATOR in base:
        return base.split(_SEPARATOR)[-1]
    return base[2:] if base.startswith("x_") else None


def _index_of(mutant_name: str) -> int | None:
    match = _MUTANT_SUFFIX.match(mutant_name)
    return int(match.group("index")) if match else None


def _mutations_by_function(source_path: Path, code: str):
    """mutmut's own generation pass, with every operator wrapped to say its name.

    `Mutation` records the nodes but not the operator that produced them, and
    the operator is exactly what AC-9 requires the report to carry. Wrapping
    the registry is the only place that fact exists.
    """
    produced: list[str] = []
    original = file_mutation.mutation_operators
    wrapped = [(node_type, _tagging(operator, produced)) for node_type, operator in original]

    file_mutation.mutation_operators = wrapped
    try:
        module, mutations, _, _ = create_mutations(str(source_path), code)
    finally:
        file_mutation.mutation_operators = original

    positions = MetadataWrapper(module, unsafe_skip_copy=True).resolve(PositionProvider)

    by_function: dict[str, list[dict]] = {}
    for mutation, operator_name in zip(mutations, produced, strict=False):
        function = mutation.contained_by_top_level_function
        if function is None:
            continue
        position = positions.get(mutation.original_node)
        by_function.setdefault(function.name.value, []).append(
            {
                "line": position.start.line if position else None,
                "operator": operator_name,
            }
        )
    return by_function


def _tagging(operator, produced: list[str]):
    """Wrap one operator so every mutation it yields records its name, in order."""

    def tagged(node):
        for mutated in operator(node):
            produced.append(operator.__name__)
            yield mutated

    tagged.__name__ = operator.__name__
    return tagged


def _derive_index(source_path: Path, repo_relative: str) -> dict[str, dict]:
    """file / line / operator for every mutant mutmut will generate for one file."""
    code = source_path.read_text(encoding="utf-8")
    mutant_names = list(mutate_file_contents(str(source_path), code).mutant_names)
    by_function = _mutations_by_function(source_path, code)

    # A function name that is ambiguous (the same method name mutated on two
    # classes) cannot be matched by name, and a guess here would put a wrong
    # operator beside a real mutant in a review list. Leave those out; the
    # reducer reports them as unindexed, which is the honest answer.
    counts: dict[str, int] = {}
    for mutant_name in mutant_names:
        function = _function_of(mutant_name)
        if function:
            counts[function] = counts.get(function, 0) + 1
    ambiguous = {name for name, count in counts.items() if count != len(by_function.get(name, []))}

    prefix = _module_prefix(Path(repo_relative))
    index = {}
    for mutant_name in mutant_names:
        function = _function_of(mutant_name)
        position = _index_of(mutant_name)
        if not function or position is None or function in ambiguous:
            continue
        entries = by_function.get(function) or []
        if not 1 <= position <= len(entries):
            continue
        entry = entries[position - 1]
        index[prefix + mutant_name] = {
            "file": repo_relative,
            "line": entry["line"],
            "operator": entry["operator"],
        }
    return index


def _operators_in_play() -> list[str]:
    """The operators that were actually registered for this run (AC-9).

    Required, not optional: without it a zero-kill verdict is unreadable,
    because some tests here guard concurrency, migration order and prompt
    shape that no operator can reach.
    """
    return sorted({operator.__name__ for _, operator in file_mutation.mutation_operators})


def _merge_kill_matrix(kill_matrix_dir: Path, mutant_names: set[str]) -> dict[str, dict]:
    """Merge the plugin's per-mutant rows, keeping only rows that ARE mutants.

    mutmut drives its own phases through MUTANT_UNDER_TEST too — "fail" for
    the baseline check and "stats" while collecting coverage, among others
    (`mutmut/__main__.py`). The plugin already declines to write those, but
    this is the half that cannot be fooled by a stale row left in the output
    directory by an older build: `mutant_names` comes from mutmut's own .meta,
    so anything outside it is not a mutant of this run.

    Dropped rows are returned, not swallowed: a row this function discards in
    silence is a test result that vanished between the run and the report.
    """
    rows = {}
    dropped = []
    for path in sorted(kill_matrix_dir.glob("*.json")):
        row = json.loads(path.read_text(encoding="utf-8"))
        name = row["mutant"]
        if name not in mutant_names:
            dropped.append(name)
            continue
        rows[name] = {
            bucket: row.get(bucket, []) for bucket in ("failing", "passed", "skipped", "timed_out")
        }
    return rows, dropped


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--server-root", required=True, help="the `server/` directory mutmut ran in"
    )
    parser.add_argument(
        "--source", required=True, action="append", help="pilot source, relative to --server-root"
    )
    parser.add_argument("--kill-matrix-dir", required=True)
    parser.add_argument("--wall-clock-seconds", type=float, required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    server_root = Path(args.server_root).resolve()
    meta = {}
    mutant_index = {}
    for relative in args.source:
        meta_path = server_root / "mutants" / (relative + ".meta")
        if not meta_path.exists():
            # Loudly, not as an empty block: a missing .meta means mutmut never
            # recorded that file, and a run document quietly short of one file
            # is a score reported over the remainder.
            raise SystemExit(f"no mutmut .meta for {relative} at {meta_path} — did the run finish?")
        meta[relative] = json.loads(meta_path.read_text(encoding="utf-8"))
        mutant_index.update(_derive_index(server_root / relative, relative))

    mutant_names = {key for block in meta.values() for key in block.get("exit_code_by_key", {})}
    kill_matrix, dropped_rows = _merge_kill_matrix(Path(args.kill_matrix_dir), mutant_names)
    if dropped_rows:
        # Named, not counted: "3 rows dropped" tells a reader nothing about
        # whether they were mutmut's own phases or real mutants the .meta is
        # missing, and those two want opposite responses.
        print(f"ignored {len(dropped_rows)} kill-matrix row(s) that are not mutants of this run:")
        for name in sorted(dropped_rows):
            print(f"  {name}")
    if not kill_matrix:
        raise SystemExit(
            "the kill matrix is empty: `-p mutmut_killers` wrote no rows. mutmut still "
            "scores every mutant from its exit code, so this fails silently — the only "
            "symptom is a review list with nothing in it. Check also_copy and "
            "MUTMUT_KILL_MATRIX_DIR before trusting any number from this run."
        )

    document = {
        "side": "server",
        "tool": "mutmut",
        "tool_version": _mutmut_version(),
        "wall_clock_seconds": args.wall_clock_seconds,
        "pilot_module": args.source[0],
        "operators_in_play": _operators_in_play(),
        "meta": meta,
        "mutant_index": mutant_index,
        "kill_matrix": kill_matrix,
    }
    Path(args.out).write_text(json.dumps(document, indent=1), encoding="utf-8")
    print(
        f"wrote {args.out}: {sum(len(b['exit_code_by_key']) for b in meta.values())} mutants, "
        f"{len(mutant_index)} indexed, {len(kill_matrix)} kill-matrix rows"
    )
    return 0


def _mutmut_version():
    from importlib.metadata import version

    return version("mutmut")


if __name__ == "__main__":
    sys.exit(main())
