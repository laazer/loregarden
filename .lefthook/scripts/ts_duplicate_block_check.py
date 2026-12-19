#!/usr/bin/env python3
"""Report a newly declared component the shared UI kit already ships.

`lor-what-new-67` records 40-odd hand-written modals. This tree holds 32
`*Modal.tsx` under `client/src/components`, seven of them confirm dialogs
`@lore-eden/ui`'s `ConfirmDialog` covers. Forty agents each solved a solved
problem and nothing told any of them it was solved; this is the thing that tells
them, at the moment the duplicate is declared.

**One parser.** The export-map reader and the coverage resolver are
`lg-carry-product-897`'s, imported, never restated: `build_catalog` and
`blocks_covering_name`, plus `block_catalog.EXPORT_NAME`, the one regex in this
fleet that knows what a TypeScript export declaration looks like. Two parsers
for one argument is a hole, and they diverge on exactly the exports that matter —
the gate passing a duplicate the MCP tool would have named, or failing one it
would not. `EXPORT_NAME` was private to that module and is public now for
this one caller: a copy of its pattern here is the second reader the criterion
exists to refuse, and the organization gate refuses reaching for a private one.

**Two arms, and the dependency arm decides severity.** A finding is actionable
only where the repository can actually import the kit, so:

  * any non-`node_modules` `package.json` under `--repo` declares the kit ->
    the finding **fails** (exit 1), naming the entry and the manifest;
  * nothing declares it -> the finding **prints on stdout and exits 0**.

The arm is decided BEFORE the catalog is read, and it decides what an unreadable
catalog means: `lefthook.yml`'s `ci-gates` runs this dispatcher on a runner with
no `lore-eden` checkout, where 69 fails the job. Without the precedence every PR
that adds one `.tsx` reddens CI.

**"Could not run" is 69, never 0** (`EX_UNAVAILABLE`, which `gate_runner` reads
as `GateOutcome.UNAVAILABLE` and routes to a person). Exit 0 means two different
things here — "reported, not actionable" and "clean" — which is why the
`examined N file(s)` line is printed on every path, including that one. The
catalog is read only after the scope preamble, and only when a candidate exists:
the ordering is what keeps the count on the 69 path.

**The live tree is silent by design.** `lore-eden/ts` declares zero `@covers`
tags and `blocks_covering_name` counts declared coverage only, so this gate names
nothing against the real kit until the library declares coverage. That is 897's
decision, not a defect here: derived coverage was measured producing `Input`
"covered by" `Button`.

Waiver: `block-ok: <reason>` on the declaration line or in the comment block
directly above it — `gate_waivers.cjs`'s own scope — with a reason of at least
12 characters. A marker with a thinner reason is itself
a finding, and it fails in BOTH arms — writing a reason needs no dependency on
the kit, so it is actionable in every repository.

Usage: ts_duplicate_block_check.py [--kit <root>] [files... | --repo <root> --scope <scope>]
"""

import json
import os
import subprocess
import sys
from pathlib import Path

_LEFTHOOK_SCRIPTS = Path(__file__).resolve().parent
if str(_LEFTHOOK_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_LEFTHOOK_SCRIPTS))

# Before any sibling import: on an interpreter older than 3.11 the gates raise at
# import time and exit 1, which reads as a finding. Refuse with EX_UNAVAILABLE.
from gate_python_guard import require_supported_python  # noqa: E402 - path set just above

require_supported_python(Path(__file__).name)

from precommit_git_diff import (  # noqa: E402 - sys.path is set up just above
    GateInvocation,
    UnexaminableError,
    parse_gate_argv,
    read_source_text,
    repo_relative_posix,
    resolve_gate_scope,
    scrubbed_git_env,
)

#: sysexits EX_UNAVAILABLE. `workspace-gates.sh` and `gate_runner` both read it
#: as "this gate could not run" and route it to a person, not to the agent.
EX_UNAVAILABLE = 69

try:
    # `block_catalog` alone, never `block_catalog_lookup`: the lookup is the
    # database-side reader and imports the whole domain model, which cost this
    # gate 1.7s of startup on every call, empty diffs included (2026-12-19).
    from loregarden.services.block_catalog import (  # noqa: E402 - after the version guard
        EXPORT_NAME,
        KIT_SUBDIR,
        CatalogUnreadable,
        blocks_covering_name,
        build_catalog,
    )
except ImportError as exc:  # pragma: no cover - exercised by a workspace with no server env
    # The generator is this gate's only reader. Without it there is no verdict to
    # give, and exiting 1 would send an agent after a duplicate nobody looked for.
    print(f"gate: no verdict — loregarden's block catalog could not be imported: {exc}")
    raise SystemExit(EX_UNAVAILABLE) from exc

#: The shared kit, as a `package.json` dependency name. Declaring it is what
#: makes a finding actionable in the repository being graded.
KIT_PACKAGE = "@lore-eden/ui"

#: Where a repository may declare it. All three count: a kit used only in tests
#: is still a kit the repository can import.
DEPENDENCY_FIELDS = ("dependencies", "devDependencies", "peerDependencies")

#: Pointed somewhere else without touching this gate.
KIT_ENV_VAR = "LOREGARDEN_BLOCK_KIT"

#: The sibling checkout the kit lives in, beside whichever checkout resolves.
KIT_CHECKOUT = "lore-eden"

WAIVER_MARKER = "block-ok:"
#: The same floor `gate_waivers.cjs:10` and `md_report_check.py` set: a reason a
#: reviewer can check. Restated rather than imported — a constant, not a parser.
MIN_WAIVER_REASON_CHARS = 12

_GRADED_SUFFIXES = (".ts", ".tsx")
#: Directories whose `package.json` files describe somebody else's dependencies.
_SKIPPED_DIRS = frozenset({"node_modules", ".git"})
_COMMENT_PREFIXES = ("//", "/*", "*", "*/")


# --------------------------------------------------------------------------- #
# The shared kit
# --------------------------------------------------------------------------- #


def catalog_entries(kit_root):
    """Every block the kit at ``kit_root`` publishes, from 897's generator.

    A named seam rather than a call at the use site, because the tests assert the
    gate and the block-catalog MCP tool resolve the same entry keys from one tree
    and need something to call.
    """
    return build_catalog(kit_root)


def pop_kit_flag(argv):
    """``(argv without --kit, the kit root it named or None)``.

    `parse_gate_argv` keeps only the arguments that end in its suffix, so an
    un-popped `--kit` and its value vanish in silence and the gate falls back to
    convention: a flag that looks accepted and does nothing. The shared parser
    serves every gate and is not taught about this one's flag.
    """
    rest = []
    kit = None
    index = 0
    while index < len(argv):
        if argv[index] == "--kit" and index + 1 < len(argv):
            kit = argv[index + 1]
            index += 2
            continue
        rest.append(argv[index])
        index += 1
    return rest, kit


def _git_common_checkout(scripts):
    """The checkout holding the git directory ``scripts`` belongs to, or None.

    A linked worktree runs the WORKTREE's own copy of this script, whose sibling
    (`<worktree>/../lore-eden`) does not exist, while `--git-common-dir` still
    points at the primary checkout — whose sibling is the kit. Every orchestrated
    run's pre-commit is in a worktree, so without this step the gate is
    unavailable in all of them.
    """
    result = subprocess.run(
        ["git", "-C", str(scripts), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
        check=False,
        env=scrubbed_git_env(),
    )
    if result.returncode != 0:
        # Not a git checkout at all. Reported by the caller as an unresolved
        # kit, which is a `CatalogUnreadable` naming the path it tried.
        return None
    common = result.stdout.strip()
    return Path(common).parent if common else None


def resolve_kit_root(flag=None, *, environ=None, scripts=None):
    """Where the shared kit is, in the order a caller can predict.

    ``--kit``, then ``$LOREGARDEN_BLOCK_KIT``, then the sibling of this script's
    own checkout, then the sibling of the checkout `--git-common-dir` names. The
    first two are taken as given; the last two are the convention, and the kit
    lives under `KIT_SUBDIR` inside that checkout.

    Resolved from this script's location and never from ``--repo``: every
    workspace the dispatcher reaches gets loregarden's own answer, so a
    consuming workspace needs no sibling checkout of its own. The last candidate
    is returned even when it is not a directory, so the caller's
    `CatalogUnreadable` names a path rather than nothing.
    """
    environ = os.environ if environ is None else environ
    if flag:
        return Path(flag)
    from_env = (environ.get(KIT_ENV_VAR) or "").strip()
    if from_env:
        return Path(from_env)
    scripts = _LEFTHOOK_SCRIPTS if scripts is None else Path(scripts)
    checkouts = [scripts.parent.parent, _git_common_checkout(scripts)]
    candidate = None
    for checkout in checkouts:
        if checkout is None:
            continue
        candidate = checkout.parent / KIT_CHECKOUT / KIT_SUBDIR
        if candidate.is_dir():
            return candidate
    return candidate if candidate is not None else scripts / KIT_CHECKOUT


# --------------------------------------------------------------------------- #
# Which arm this repository is in
# --------------------------------------------------------------------------- #


class KitDependency:
    """How the graded repository relates to the kit, and what it could not read.

    ``declared_in`` being non-empty is the whole severity decision: a finding is
    worth blocking a commit on only where the repository can act on it.
    """

    def __init__(self, declared_in, unreadable):
        self.declared_in = tuple(declared_in)
        self.unreadable = tuple(unreadable)

    @property
    def actionable(self):
        return bool(self.declared_in)


def _manifests(repo):
    """Every `package.json` under ``repo`` that describes ``repo``'s own deps.

    `node_modules` is full of manifests that depend on everything; reading them
    turns the report-only arm into the failing arm in every installed repository.
    """
    found = []
    for path in sorted(repo.rglob("package.json")):
        relative = path.relative_to(repo)
        if _SKIPPED_DIRS.isdisjoint(relative.parts):
            found.append(path)
    return found


def kit_dependency(repo):
    """Whether anything under ``repo`` declares the kit, and what would not parse."""
    if repo is None:
        return KitDependency((), ())
    declared_in = []
    unreadable = []
    for path in _manifests(repo):
        relative = path.relative_to(repo).as_posix()
        try:
            manifest = json.loads(read_source_text(path, repo=repo))
            # `.keys()`, not bare `in`: a dependency section that is a string
            # would substring-match and read a dependency the manifest never
            # declares, where `.keys()` raises and lands it in `unreadable`.
            fields = [
                field
                for field in DEPENDENCY_FIELDS
                if KIT_PACKAGE in (manifest.get(field) or {}).keys()
            ]
        except (OSError, ValueError, AttributeError, TypeError, UnexaminableError) as exc:
            # Treated as "does not declare the kit", and SAID so: swallowing it
            # silently downgrades the failing arm to report-only. A manifest whose
            # top level or dependency section is not an object lands here too — it
            # is a file this gate could not read, not a file that declares nothing.
            # The read goes through `read_source_text` like every other read here:
            # `_manifests` rglobs the WORKING TREE, so a FIFO `package.json` would
            # block it forever with no verdict printed, and one symlinked outside
            # `--repo` would decide the severity arm from a file the repository
            # does not contain.
            unreadable.append(f"{relative}: {exc}")
            continue
        if fields:
            declared_in.append(f"{relative} ({fields[0]})")
    return KitDependency(declared_in, unreadable)


# --------------------------------------------------------------------------- #
# Candidates and waivers
# --------------------------------------------------------------------------- #


def declarations(source):
    """``(name, line)`` for every export declaration in ``source``.

    897's reader, so the gate and the catalog agree on what a declaration is.
    """
    return [
        (match.group(1), source.count("\n", 0, match.start()) + 1)
        for match in EXPORT_NAME.finditer(source)
    ]


def waiver_reason(line):
    """The reason written on ``line``'s marker, or None when it carries none."""
    if WAIVER_MARKER not in line:
        return None
    return line.split(WAIVER_MARKER, 1)[1].strip(" -:*/\t")


def _is_comment(line):
    return line.lstrip().startswith(_COMMENT_PREFIXES)


def suppressed(lines, declaration_line):
    """Whether a substantive reason covers the declaration on ``declaration_line``.

    The declaration's own line, or the comment block DIRECTLY above it — which is
    `gate_waivers.cjs`'s `startOf(start)`: walk up only while the previous line is
    still a comment, and stop at the first line that is not. Scoped to the whole
    file instead, one reason written once suppresses every covered component that
    file ever declares, including ones a later change adds, and `thin_waivers` is
    diff-scoped so nothing ever re-examines it.
    """
    above = []
    index = declaration_line - 2
    while index >= 0 and _is_comment(lines[index]):
        above.append(lines[index])
        index -= 1
    for text in [lines[declaration_line - 1], *above]:
        reason = waiver_reason(text)
        if reason is not None and len(reason) >= MIN_WAIVER_REASON_CHARS:
            return True
    return False


def thin_waivers(lines, touched, rel):
    """Findings for every marker on a touched line that writes no real reason.

    The marker is a claim someone thought about the case; an unexamined claim is
    a finding whether or not the catalog had an answer, which is why this does
    not consult the catalog at all.
    """
    findings = []
    for number, text in enumerate(lines, start=1):
        if touched is not None and number not in touched:
            continue
        reason = waiver_reason(text)
        if reason is None or len(reason) >= MIN_WAIVER_REASON_CHARS:
            continue
        findings.append(
            (
                rel,
                number,
                f"{rel}:{number}: the {WAIVER_MARKER} waiver needs a reason of at least "
                f"{MIN_WAIVER_REASON_CHARS} characters saying why the kit's block does not fit",
            )
        )
    return findings


class Candidate:
    """One component this run newly declared, and where it was declared."""

    def __init__(self, rel, line, name, lines):
        self.rel = rel
        self.line = line
        self.name = name
        self.lines = lines


def candidates_in(run, path):
    """The declarations in ``path`` whose own line this run added."""
    rel = repo_relative_posix(path, run.repo)
    source = read_source_text(path, repo=run.repo)
    lines = source.splitlines()
    touched = run.touched_lines(path)
    found = []
    for name, line in declarations(source):
        if touched is not None and line not in touched:
            # Editing the body of an existing component is not declaring one:
            # the 32 modals already here must not block every commit touching one.
            continue
        found.append(Candidate(rel, line, name, lines))
    return rel, lines, touched, found


# --------------------------------------------------------------------------- #
# The run
# --------------------------------------------------------------------------- #


def _graded_files(repo, candidates, discovered):
    del repo, discovered  # Any `.ts`/`.tsx` this change touched is in scope.
    return [path for path in candidates if path.suffix in _GRADED_SUFFIXES]


def _coverage_findings(candidates, entries):
    """One finding per candidate the kit covers, naming what to use instead."""
    by_name = {}
    for entry in entries:
        by_name.setdefault(entry.name, entry)
    findings = []
    for candidate in candidates:
        if suppressed(candidate.lines, candidate.line):
            continue
        for covering in blocks_covering_name(entries, candidate.name):
            entry = by_name.get(covering)
            if entry is None:  # pragma: no cover - the resolver answers from `entries`
                continue
            findings.append(
                (
                    candidate.rel,
                    candidate.line,
                    f"{candidate.rel}:{candidate.line}: {candidate.name} rewrites "
                    f"{entry.name}, which {entry.import_from} already ships — "
                    f'import {{ {entry.name} }} from "{entry.import_from}"',
                )
            )
    return findings


def _print(findings):
    for _, _, text in sorted(findings):
        print(f" - {text}")


def _invocation(argv) -> GateInvocation:
    """The shared parser, asked once per suffix this gate grades.

    `parse_gate_argv` keeps the arguments ending in ONE suffix, and this gate
    grades two: asked only for `.tsx` it drops every `.ts` lefthook staged, and
    asked only for `.ts` it drops every `.tsx` — the vacuous pass, one suffix
    over. Two calls to the shared parser rather than a file list parsed here.
    """
    graded = parse_gate_argv(argv, suffix=_GRADED_SUFFIXES[0])
    files = dict.fromkeys(graded.files)
    for suffix in _GRADED_SUFFIXES[1:]:
        files.update(dict.fromkeys(parse_gate_argv(argv, suffix=suffix).files))
    return GateInvocation(
        sorted(files, key=str),
        graded.repo,
        graded.diff_scope,
        graded.base_ref,
        graded.label,
    )


def main(argv):
    rest, kit_flag = pop_kit_flag(list(argv))
    invocation = _invocation(rest)
    try:
        return _check(invocation, kit_flag)
    except UnexaminableError as exc:
        # A scope this run could not resolve, or a file it could not read, is not clean.
        print(f"{invocation.label}: cannot determine what to examine: {exc}")
        return 1


def _check(invocation: GateInvocation, kit_flag) -> int:
    run = resolve_gate_scope(
        label=invocation.label,
        repo=invocation.repo,
        diff_scope=invocation.diff_scope,
        base_ref=invocation.base_ref,
        explicit_files=invocation.files,
        select=_graded_files,
    )
    if not run.files:
        print(f"{invocation.label}: duplicate-block check passed.")
        return 0

    waivers = []
    candidates = []
    for path in run.files:
        rel, lines, touched, found = candidates_in(run, path)
        waivers.extend(thin_waivers(lines, touched, rel))
        candidates.extend(found)

    if not candidates:
        return _verdict(invocation.label, [], waivers, dependency=None)

    # The dependency arm is decided BEFORE the catalog is read, because it is
    # what an unreadable catalog means: 69 where the repository could act on a
    # finding, a printed reason and exit 0 where it could not.
    dependency = kit_dependency(run.repo)
    kit_root = resolve_kit_root(kit_flag)
    try:
        entries = catalog_entries(kit_root)
    except CatalogUnreadable as exc:
        return _unreadable(invocation.label, waivers, dependency, exc)

    return _verdict(
        invocation.label,
        _coverage_findings(candidates, entries),
        waivers,
        dependency=dependency,
    )


def _unreadable(label, waivers, dependency, exc) -> int:
    """The catalog could not be read, and the arm says what that costs."""
    if waivers:
        # Writing a reason needs no catalog and no kit: these are findings
        # wherever they are read, and they outrank a verdict nobody could reach.
        print(f"❌ A {WAIVER_MARKER} waiver with no reason anyone can check:")
        _print(waivers)
        print(f"{label}: the shared kit's catalog was not read: {exc}")
        return 1
    if dependency is not None and dependency.actionable:
        print(f"{label}: no verdict — the shared kit's catalog could not be read: {exc}")
        print(
            f"{label}: this repository declares {KIT_PACKAGE} "
            f"({', '.join(dependency.declared_in)}), so a duplicate here is actionable and "
            "an unread catalog is not a pass."
        )
        return EX_UNAVAILABLE
    print(
        f"{label}: no package.json here declares {KIT_PACKAGE}, so nothing in this "
        "repository could import the shared kit and a duplicate would not be actionable; "
        f"the catalog was not read either: {exc}"
    )
    return 0


def _verdict(label, coverage, waivers, dependency) -> int:
    """Print what was found, and exit by the arm the dependency decided."""
    if dependency is not None:
        for note in dependency.unreadable:
            print(f"{label}: could not read {note} — treated as not declaring {KIT_PACKAGE}")
    if waivers:
        print(f"❌ A {WAIVER_MARKER} waiver with no reason anyone can check:")
        _print(waivers)
    if coverage and dependency is not None and dependency.actionable:
        print(
            f"❌ This change rewrites blocks {KIT_PACKAGE} already ships, and "
            f"{', '.join(dependency.declared_in)} declares it, so they can be imported:"
        )
        _print(coverage)
        return 1
    if coverage:
        print(
            f"ℹ️  This change rewrites blocks the shared kit already ships. No package.json "
            f"here declares {KIT_PACKAGE}, so this is a report, not a refusal:"
        )
        _print(coverage)
    if waivers:
        return 1
    if not coverage:
        print(f"{label}: duplicate-block check passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
