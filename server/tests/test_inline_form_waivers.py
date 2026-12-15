"""The five forms lg-carry-product-3299 waives, checked against the real tree.

The ticket's whole implementation is five `// ux-ok:` line comments, so the only
way to grade it is over this checkout's own `client/src` — which makes two
failure modes very easy to hit and very hard to see:

1. **A gate that examined nothing passes.** `--scope branch --base main` prints
   "user-experience checks passed" on an untouched tree because no span is
   touched. Every run here is therefore paired with a control: the same file
   with its waiver block removed must report the finding again, at the line the
   acceptance criteria name. A test that only asserts a pass is not evidence.
2. **A waiver that clears the gate but says nothing true.** `ux-ok: keeping it`
   is twelve characters and satisfies `gate_waivers.cjs`; it tells a reviewer
   nothing. Each waiver is checked for the surface its decision rests on, and
   each named wrapper is checked to really be a `ModalShell`.

`test_ux_states_gate.py` already pins the gate's own mechanics (a waiver clears
a finding, a short reason is itself a finding, a JSX comment block applies).
Nothing here re-tests those; these are claims about this tree.

Read against `OWN_CHECKOUT_ROOT`, not `REPO_ROOT`: the waivers under test are
this branch's own change, and following `LOREGARDEN_REPO_ROOT` to the primary
checkout would grade a tree that does not have them (`tests/repo_paths.py`).
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT, existing_base_ref, find_repo_root
from tests.toolchain import NPM_CI, require_commands, require_path

_ROOT = OWN_CHECKOUT_ROOT

#: The checkout THIS file is in, found from this file rather than from whichever
#: `tests.repo_paths` got imported. Run from the repo root instead of `server/`,
#: `tests` resolves out of the primary checkout's installed package, so
#: `OWN_CHECKOUT_ROOT` names that tree while this file is collected from the
#: worktree: every waiver reads as absent and the suite reports sixteen failures
#: indistinguishable from real ones. Checked below as one error naming the fix.
_THIS_CHECKOUT = find_repo_root(Path(__file__).parent, environ={})
_GATE = _ROOT / ".lefthook" / "scripts" / "ts_ux_states_check.cjs"
_WAIVERS = _ROOT / ".lefthook" / "scripts" / "gate_waivers.cjs"
_ESTREE = _ROOT / "client" / "node_modules" / "@typescript-eslint" / "typescript-estree"
_SRC = _ROOT / "client" / "src"

#: The observable string. `inline_form_must_be_modal` is the audit artifact's
#: family label and appears nowhere in `.lefthook/scripts/` — a check grepping
#: for it passes on a tree where all five findings are still live.
FINDING = "laid out on the page"

#: What the gate prints when it finished and found nothing. Asserted alongside
#: the absence of findings so "examined nothing" and "found nothing" differ.
PASSED = "user-experience checks passed."

#: What `inlineFormErrors` reads as "this file opens a dialog" (its
#: DIALOG_PATTERNS), tested against the whole file TEXT — comments included.
#: A reason carrying the bare word `ModalShell` therefore clears the finding
#: before the waiver is ever consulted, which is why the control run below
#: breaks the marker rather than deleting the comment.
DIALOG_IN_FILE = (
    re.compile(r"\bModalShell\b"),
    re.compile(r"""role=["']dialog["']"""),
    re.compile(r"<dialog\b"),
)

#: How the control run breaks a waiver without touching anything else in it.
BROKEN_MARKER = "ux-void:"


@dataclass(frozen=True)
class Waived:
    """One flagged form: where it is, and what its reason has to name."""

    path: str
    #: The line the criteria name, which is the line the form sits on BEFORE the
    #: waiver is inserted above it. Checked by removing the waiver again.
    flagged_line: int
    fields: int
    #: Identifiers the reason must carry for a reviewer to be able to check it.
    names: tuple[str, ...]


FORMS = (
    Waived(
        "components/LocalInstanceLaunchForm.tsx",
        98,
        2,
        ("LocalInstancesModal", "InstancesTab"),
    ),
    Waived(
        "components/initiatives/CreateInitiativeForm.tsx",
        21,
        2,
        ("InitiativesPage", "milestone"),
    ),
    Waived(
        "components/instances/TemplateEditor.tsx",
        135,
        16,
        ("WorkspaceSetupDialog", "WorkspaceTemplatesPanel"),
    ),
    Waived("components/mcp/McpServerForm.tsx", 71, 9, ("McpServerModal",)),
    Waived("components/views/PaneSettingsEditor.tsx", 145, 2, ("PaneSettingsModal",)),
)

FORM_IDS = [f.path.rsplit("/", 1)[-1] for f in FORMS]

#: Every file a waiver names as the `ModalShell` that already wraps its form,
#: and what it must hold for that claim to be true.
WRAPPERS = {
    "components/LocalInstancesModal.tsx": "LocalInstanceLaunchForm",
    "components/mcp/McpServerModal.tsx": "McpServerForm",
    "components/PaneSettingsModal.tsx": "PaneSettingsEditor",
    "components/workspaces/WorkspaceSetupDialog.tsx": "WorkspaceTemplatesPanel",
}


@pytest.fixture(autouse=True)
def _toolchain() -> None:
    require_commands("node")
    require_path(_ESTREE, NPM_CI)
    assert _ROOT == _THIS_CHECKOUT, (
        f"this file is in {_THIS_CHECKOUT} but is grading {_ROOT}, so every assertion below "
        "is about a tree that does not hold the change; run pytest from `server/`, not the "
        "repo root, or unset LOREGARDEN_REPO_ROOT"
    )


def _min_reason_chars() -> int:
    """The gate's own threshold, read from its source rather than restated.

    A shape test with its own copy of `12` passes while the gate enforces
    something else; this file's threshold and the gate's are the same number by
    construction.
    """
    source = _WAIVERS.read_text()
    match = re.search(r"MIN_WAIVER_REASON_CHARS\s*=\s*(\d+)", source)
    assert match, f"{_WAIVERS} no longer defines MIN_WAIVER_REASON_CHARS"
    return int(match.group(1))


def _reason(line: str) -> str | None:
    """The reason text the gate would read off ``line``, or None.

    Mirrors `reasonOn` in gate_waivers.cjs: everything after the marker, with
    trailing `*/`, `}` and whitespace stripped.
    """
    at = line.find("ux-ok:")
    if at == -1:
        return None
    return re.sub(r"(?:\*/|\}|\s)*$", "", line[at + len("ux-ok:") :]).strip()


def _form_line(lines: list[str]) -> int:
    """1-based line of the file's sole `<form`, which is the flagged element.

    Asserted to be sole rather than assumed: a second form in one of these five
    files would make every assertion below silently about the wrong element.
    """
    hits = [i + 1 for i, line in enumerate(lines) if "<form" in line]
    assert len(hits) == 1, f"expected exactly one <form, found {len(hits)} at {hits}"
    return hits[0]


def _waiver_block(lines: list[str], form_line: int) -> list[int]:
    """1-based lines of the contiguous `//` comment run directly above the form.

    The criteria ask for the marker on the line immediately above the `<form`;
    read here as the contiguous comment block ending there, which is what the
    gate walks (`gate_waivers.cjs:58-62`) and what a two-line reason needs.
    """
    block: list[int] = []
    cursor = form_line - 1
    while cursor >= 1 and lines[cursor - 1].strip().startswith("//"):
        block.append(cursor)
        cursor -= 1
    return sorted(block)


def _importers_of(symbol: str) -> list[str]:
    """Non-test files under `client/src` whose IMPORT statements name ``symbol``.

    Matched on the import line, not anywhere in the text: a waiver reason names
    the file it renders inside, and a plain `grep -rl` counted the waived form
    itself as its own importer — which is how this test first passed while
    saying something false.
    """
    pattern = re.compile(rf"^\s*import\b[^;]*\b{re.escape(symbol)}\b", re.MULTILINE)
    found = []
    for path in sorted(_SRC.rglob("*.tsx")):
        if "__tests__" in path.parts or path.stem == symbol:
            continue
        if pattern.search(path.read_text()):
            found.append(path.relative_to(_SRC).as_posix())
    return found


def _gate(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["node", str(_GATE), "--repo", str(repo), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _inline_form_findings(result: subprocess.CompletedProcess[str]) -> list[str]:
    return [line for line in result.stderr.splitlines() if FINDING in line]


@pytest.mark.parametrize("form", FORMS, ids=FORM_IDS)
def test_the_flagged_form_carries_a_line_comment_waiver_with_a_substantive_reason(
    form: Waived,
) -> None:
    """AC1's shape, which is fixed and therefore checkable.

    Exposes two ways a waiver passes the gate and still fails the ticket: a JSX
    `{/* ux-ok: … */}` block, which `gate_waivers.cjs` honours but which does not
    compile where these five forms sit (inside `return (`); and a reason under
    the gate's own threshold, which is itself a reported finding.
    """
    lines = (_SRC / form.path).read_text().split("\n")
    block = _waiver_block(lines, _form_line(lines))
    assert block, (
        f"{form.path}: no `//` comment on the line immediately above the flagged <form>; "
        "a JSX {/* … */} comment satisfies the gate but will not compile inside `return (`"
    )
    reasons = [r for r in (_reason(lines[n - 1]) for n in block) if r is not None]
    assert reasons, f"{form.path}: the comment block above the <form> carries no `ux-ok:` marker"
    floor = _min_reason_chars()
    assert max(len(r) for r in reasons) >= floor, (
        f"{form.path}: the longest `ux-ok:` reason is {max(len(r) for r in reasons)} "
        f"characters after the gate's own stripping, under its {floor}-character floor, "
        "so the gate reports the marker itself as the finding"
    )


@pytest.mark.parametrize("form", FORMS, ids=FORM_IDS)
def test_the_waiver_names_the_surface_its_decision_rests_on(form: Waived) -> None:
    """AC5, AC6 and AC7: each decision is stated, not merely marked.

    Exposes the smallest change that passes the shape test and the gate while
    deciding nothing — `// ux-ok: this form stays inline`. A false `ux-ok:` is a
    High finding at review, so the reason has to carry what a reviewer opens.
    """
    lines = (_SRC / form.path).read_text().split("\n")
    block = _waiver_block(lines, _form_line(lines))
    text = "\n".join(lines[n - 1] for n in block)
    missing = [name for name in form.names if name.lower() not in text.lower()]
    assert not missing, (
        f"{form.path}: its waiver names none of {missing}; the criteria require the reason to "
        f"name the call site(s) and wrapper a reviewer checks it against. Reason read: {text!r}"
    )


@pytest.mark.parametrize("form", FORMS, ids=FORM_IDS)
def test_the_form_file_renders_no_dialog_of_its_own(form: Waived) -> None:
    """AC1: none of the five moves into a `ModalShell`.

    Read off the code rather than the file text, because the waiver's own reason
    legitimately talks about dialogs. Exposes the migration the criteria rule
    out — a `ModalShell` relocated into the form file, which clears the gate and
    leaves every other assertion here passing.
    """
    content = (_SRC / form.path).read_text()
    rendered = [
        token
        for token in ("<ModalShell", 'role="dialog"', "role='dialog'", "<dialog")
        if token in content
    ]
    assert not rendered, (
        f"{form.path} now renders {rendered}; the criteria keep all five forms in the layout "
        "they have, cleared by a waiver rather than by a relocated dialog"
    )


@pytest.mark.parametrize("wrapper,renders", sorted(WRAPPERS.items()), ids=sorted(WRAPPERS))
def test_the_wrapper_a_waiver_names_is_really_a_modal_shell(wrapper: str, renders: str) -> None:
    """AC3 and AC6/AC7: the dialog behaviour the waivers lean on exists.

    Exposes a waiver whose claim decays after it is written: the named wrapper
    stops rendering `ModalShell`, or stops rendering the form, and the reason
    becomes false while the gate stays silent because the waiver is still there.
    """
    content = (_SRC / wrapper).read_text()
    assert "ModalShell" in content, f"{wrapper} no longer renders a ModalShell"
    assert renders in content, f"{wrapper} no longer renders {renders}"


def test_the_template_editor_chain_still_reaches_a_modal_shell() -> None:
    """AC7: the wrapper is two files up, which is the whole of its argument.

    Exposes the premise triage and plan both got wrong by stopping one file
    short — `WorkspaceTemplatesPanel` is not the end of the chain. If its only
    non-test importer stops being a dialog, TemplateEditor's waiver is false.
    """
    panel = (_SRC / "components/instances/WorkspaceTemplatesPanel.tsx").read_text()
    assert "TemplateEditor" in panel, "WorkspaceTemplatesPanel no longer renders TemplateEditor"
    outside = _importers_of("WorkspaceTemplatesPanel")
    assert outside == ["components/workspaces/WorkspaceSetupDialog.tsx"], (
        "TemplateEditor's waiver names WorkspaceSetupDialog as the ModalShell it renders "
        f"inside; the panel is now reached from {outside} instead"
    )
    dialog = (_SRC / "components/workspaces/WorkspaceSetupDialog.tsx").read_text()
    assert "ModalShell" in dialog and 'labelledBy="workspace-setup-title"' in dialog


def test_modal_shell_is_what_holds_and_returns_focus() -> None:
    """AC3, settled vacuously: no new focus machinery, because none is needed.

    The criterion is met by three existing wrappers rather than by anything this
    ticket writes, so what it actually pins is that `ModalShell` still installs
    the trap. Exposes the case where that moves and three waivers quietly
    inherit nothing.
    """
    shell = (_SRC / "components/ui/ModalShell.tsx").read_text()
    assert "useDialogFocusTrap" in shell
    assert (_SRC / "hooks/useDialogFocusTrap.ts").exists()


@pytest.mark.parametrize("form", FORMS, ids=FORM_IDS)
def test_the_marker_is_what_clears_the_finding_and_not_a_word_in_its_reason(
    form: Waived, tmp_path: Path
) -> None:
    """The control for AC2, and the sharpest mutation this ticket has.

    `inlineFormErrors` short-circuits on `DIALOG_PATTERNS.some(re =>
    re.test(content))` over the whole file TEXT, comments included, before it
    looks at a single form. So a reason reading "already wraps this in a
    ModalShell" clears the finding by its own prose: the gate passes with the
    `ux-ok:` marker misspelt, with a four-character reason, with no waiver
    semantics at all. Measured on this tree, not reasoned — with that wording in
    place the gate passed on `ux-NOPE:` too.

    The file is therefore graded three ways: as it stands (silent); with the
    marker alone broken and every other character identical (must report again);
    and with the waiver block deleted (must report at the line the criteria
    name). The middle run is the one that cannot be satisfied by an accident.
    """
    lines = (_SRC / form.path).read_text().split("\n")
    form_line = _form_line(lines)
    block = _waiver_block(lines, form_line)
    assert block, f"{form.path}: nothing to break — see the shape test"

    src = tmp_path / "client" / "src"
    src.mkdir(parents=True)
    target = src / "Flagged.tsx"

    # The gate's scope resolver runs `git diff --cached` against `--repo` even
    # for an explicit-file `--all` run (resolve_gate_scope always asks it when
    # `files` is non-empty). Outside any git repository that command falls into
    # `--no-index` mode and refuses `--cached` outright, so a bare `tmp_path`
    # cannot be examined at all — not "no findings", but "could not determine
    # what to examine". An empty `git init` is enough: `--cached` against no
    # commits and nothing staged diffs clean.
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)

    def graded(body: list[str]) -> subprocess.CompletedProcess[str]:
        target.write_text("\n".join(body))
        return _gate(tmp_path, "--all", str(target))

    as_it_stands = graded(lines)
    assert _inline_form_findings(as_it_stands) == [], (
        f"{form.path}: still reported with its waiver in place: {as_it_stands.stderr}"
    )
    assert PASSED in as_it_stands.stdout, (
        "the gate printed no verdict for the one file it was handed, so this run is not "
        f"evidence that it examined it: {as_it_stands.stdout!r} {as_it_stands.stderr!r}"
    )

    broken = list(lines)
    for number in block:
        broken[number - 1] = broken[number - 1].replace("ux-ok:", BROKEN_MARKER)
    assert broken != lines, f"{form.path}: the block above the <form> carries no `ux-ok:` marker"
    without_marker = graded(broken)
    assert _inline_form_findings(without_marker), (
        f"{form.path}: the gate still passes with the `ux-ok:` marker replaced by "
        f"{BROKEN_MARKER!r} and nothing else changed, so the marker is not what clears the "
        "finding. Its reason carries one of "
        f"{[p.pattern for p in DIALOG_IN_FILE if p.search(chr(10).join(broken))]}, which "
        "short-circuits inlineFormErrors on the file's text before any form is examined — "
        "write the reason without that literal token (name the wrapper file, e.g. "
        "`McpServerModal.tsx`, rather than the component it renders)"
    )

    kept = [line for number, line in enumerate(lines, start=1) if number not in set(block)]
    findings = _inline_form_findings(graded(kept))
    assert len(findings) == 1, (
        f"{form.path}: deleting the waiver should report exactly one form finding; got {findings}"
    )
    assert f"Flagged.tsx:{form.flagged_line}:" in findings[0], (
        f"{form.path}: the criteria name line {form.flagged_line} as where the flagged <form> "
        f"sits with no waiver above it; the gate reports {findings[0]}"
    )
    assert f"a form with {form.fields} fields" in findings[0], (
        f"{form.path}: the criteria name {form.fields} fields; the gate counts a different "
        f"number, so the form itself changed: {findings[0]}"
    )


@pytest.mark.slow(
    reason="AC2 is two whole-tree gate runs, and the pair is the assertion: a narrower "
    "scope would make RUN 1 vacuous, which the docstring below is entirely about. "
    "7.4s locally, over the 5s ceiling on a quiet machine."
)
def test_ac2_is_verified_as_a_pair_of_runs_over_the_real_tree() -> None:
    """AC2's two runs, in one test so the vacuous one can never stand alone.

    RUN 1 (`--scope branch --base main`) is the committed command, and `exit 0`
    is the ONLY thing assertable about it. AC2 says so itself: it is touched-line
    scoped, so it passes over a tree where no span is touched. An earlier
    revision of this test also asserted its verdict line, and added a
    `--scope worktree` leg — both encode commit state rather than the change.
    `worktree` selects uncommitted work, so that leg was green on the
    implementer's dirty tree and red at HEAD the moment the orchestrator
    committed the stage; the same is true of the verdict line here once this
    lands on main and `main...HEAD` selects nothing. A test that needs the tree
    to be dirty, or the branch to be unmerged, is testing neither.

    So RUN 1 asserts only that the gate reports no finding at branch scope, and
    the sufficiency AC2 demands comes from two places that cannot go vacuous:
    RUN 3 below, and the per-file control
    (`test_the_marker_is_what_clears_the_finding_and_not_a_word_in_its_reason`),
    which builds its own tree and grades each file with and without its waiver.

    RUN 2 (`--all`) is the run that can fail. Asserted per file, never on the
    exit code: it reports findings from other families in files this ticket does
    not own, so it exits non-zero before and after.

    RUN 3 is RUN 2 narrowed to the five named files — the same `--all` scope
    with an explicit list. Not a third criterion run; the evidence that RUN 2's
    silence about these five is a pass and not an absence. `--all` ignores diff
    scoping entirely (`scanAll` makes the touched-line set null), so this run
    grades all five whatever the tree's commit state, on a branch or on main.
    """
    require_commands("git")
    # The base ref this checkout holds: CI's clone has only `origin/main`, and a hardcoded
    # `main` dies with "cannot determine what to examine" — the gate's refusal message,
    # reading as a finding about the tree rather than about the ref.
    run1 = _gate(_ROOT, "--scope", "branch", "--base", existing_base_ref(_ROOT))
    assert run1.returncode == 0, f"RUN 1 reported a finding: {run1.stdout}{run1.stderr}"

    run2 = _gate(_ROOT, "--all")
    offenders = sorted(
        {
            form.path
            for form in FORMS
            for line in _inline_form_findings(run2)
            if f"client/src/{form.path}:" in line
        }
    )
    assert not offenders, (
        "the --all run still reports a form-laid-out-on-the-page finding in "
        f"{offenders}:\n" + "\n".join(_inline_form_findings(run2))
    )

    run3 = _gate(_ROOT, "--all", *(str(_SRC / form.path) for form in FORMS))
    assert PASSED in run3.stdout, (
        "the gate printed no verdict over the five files it was handed by name, so RUN 2's "
        f"silence about them is not evidence it read them: {run3.stdout!r} {run3.stderr!r}"
    )
    assert run3.returncode == 0, f"RUN 3 over the five named files failed: {run3.stderr}"


def test_the_audit_family_label_is_not_a_string_the_gates_print() -> None:
    """AC2's correction, kept true rather than remembered.

    `inline_form_must_be_modal` is the audit artifact's own family label. A
    check grepping the gate's output for it passes on a tree where all five
    findings are live — the exact shape of "a gate that examined nothing".
    Exposes a future verification written against the wrong string.
    """
    hits = subprocess.run(
        ["grep", "-rl", "inline_form_must_be_modal", str(_ROOT / ".lefthook" / "scripts")],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.split()
    assert not hits, (
        f"{hits} now contain the audit's family label; if a gate really prints it, this file's "
        f"FINDING constant ({FINDING!r}) is no longer the observable string"
    )


def test_no_template_editor_modal_was_added_and_the_panel_keeps_its_guard() -> None:
    """AC7's explicit "NO NEW COMPONENT" list.

    Exposes the implementation this ticket's own earlier revisions asked for and
    then withdrew: a nested dialog at 720px inside an 880px panel, covering the
    table its Save refreshes. Writing it would pass the gate and every waiver
    test above while contradicting the decision.
    """
    assert not list(_SRC.rglob("TemplateEditorModal*")), (
        "TemplateEditor keeps its layout (AC7); no TemplateEditorModal is written"
    )
    panel = (_SRC / "components/instances/WorkspaceTemplatesPanel.tsx").read_text()
    # Both halves, verbatim: the row's half carries `!entry.spec` too (AC7), and a
    # substring test for the shorter one matches inside the longer, so each is pinned.
    for guard in ("disabled={editing !== null}", "disabled={!entry.spec || editing !== null}"):
        assert guard in panel, f"the panel's `{guard}` guard stays (AC7)"
    assert "instances-editor" in (_SRC / "components/instances/TemplateEditor.tsx").read_text()
