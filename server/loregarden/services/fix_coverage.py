"""How a bug ticket's fix covers the whole bad state, recorded before the work starts.

A fix has four jobs: repair the rows already in the state, catch rows that
enter it anyway, prevent entry, and say why the state was reachable
(`services.invariants`). The PR's "Fix coverage" section asks for all four
(`.github/scripts/pr_fix_coverage_check.py`), but a check that runs on the PR
finds out after the work is done, which is when an answer costs the most to change.

So the spec stage decides them for a bug ticket, as acceptance criteria and as
this record, and its pass is sent back without one (`missing_fix_coverage`).
The record is validated by the PR check's own shape rules when it is written.
Two of the PR check's rules are *not* applied here, on purpose: at spec time the
invariant and the prevention test are planned, not written, so the record names
them and the ticket's landing proves they exist, running the PR check against
the tree it lands (`fix_coverage_proof`).

The learning is written to the memory graph by the same call
(`services.operations.fix_coverage_operations`), so a recorded fix always
leaves one.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType

from loregarden.agents.registry import SPEC_AGENT_ID
from loregarden.models.domain import Artifact, ArtifactKind, Ticket, WorkItemType
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlmodel import Session, col, select

# Mirrors `.github/scripts/pr_fix_coverage_check.py`, which cannot be imported
# from here (it runs from the repository in CI, with no loregarden install); a
# test runs both on the same cases so the two cannot drift.
MIN_ANSWER = 10
MIN_WAIVER = 20
NO_DETECTOR = "no detector:"
_BACKTICKED = re.compile(r"`([a-z][a-z0-9_]*)`")

RECORD_TOOL = "loregarden_record_fix_coverage"

#: What a checkout root holds, as `tests/repo_paths.py` finds it. The root is
#: never a count of `.parent` steps on `__file__`: mutmut runs the suite from a
#: copy at `server/mutants/`, where a depth-based root names `server/`.
_ROOT_MARKERS = (".git", "lefthook.yml")
#: The accepted shape of a Prevention reference, shared with the PR check rather
#: than mirrored a second time (lg-carry-product-1384). It lives under
#: `.github/scripts/` because that is the only directory the toolchain holds to
#: py39/stdlib, which the CI script needs and this package does not.
_REFS_RELATIVE = Path(".github") / "scripts" / "fix_coverage_refs.py"
#: The name `pr_fix_coverage_check.py` imports it under. Registered here
#: unconditionally on every load that reaches `exec_module` below, so a foreign
#: entry under this name (seeded before this module ever imported) is replaced
#: rather than kept: `setdefault` would be a no-op in exactly the branch that has
#: just rejected that entry as loaded from elsewhere.
_REFS_MODULE = "fix_coverage_refs"


def find_checkout_root(start: Path) -> Path:
    """The checkout holding ``start``, found by what a root holds."""
    start = Path(start).resolve()
    for candidate in (start, *start.parents):
        if any((candidate / marker).exists() for marker in _ROOT_MARKERS):
            return candidate
    raise RuntimeError(
        f"no checkout above {start} holds any of {', '.join(_ROOT_MARKERS)}, "
        f"so {_REFS_RELATIVE} cannot be found"
    )


def load_refs(start: Path) -> ModuleType:
    """The shared Prevention-shape parser for the checkout holding ``start``.

    Loaded by file path, the way `tests/test_fix_coverage.py` already loads the
    PR check, because `.github/scripts/` is not importable from the installed
    package. An absent or unloadable module raises naming the path it looked
    for: falling back to a python-only pattern is this ticket's own defect, and
    accepting everything is worse than refusing loudly.
    """
    path = find_checkout_root(start) / _REFS_RELATIVE
    cached = sys.modules.get(_REFS_MODULE)
    # `vars(...)`, not `getattr(...)`: a module registered under this name but loaded
    # from somewhere else is a second instance, and reusing it is the drift this
    # removes. Only the one loaded from `path` is the object the PR check holds.
    if cached is not None and vars(cached).get("__file__") == str(path):
        return cached
    spec = importlib.util.spec_from_file_location(_REFS_MODULE, path)
    if not path.is_file() or spec is None or spec.loader is None:
        raise RuntimeError(f"the shared Prevention-shape parser is missing: {path}")
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except SyntaxError as exc:
        raise RuntimeError(f"{path} could not be loaded: {exc}") from exc
    sys.modules[_REFS_MODULE] = module
    return module


_REFS = load_refs(Path(__file__))
#: The one wording naming both accepted spellings, so the refusals a person meets
#: and the field description an agent reads before writing cannot teach different
#: things (lg-carry-product-1384 AC10/AC11).
PREVENTION_SHAPE: str = _REFS.PREVENTION_SHAPE

#: The shared shapes themselves, re-exported so a second consumer reaches them
#: through this module's one `load_refs` instance rather than loading the file
#: again (lg-carry-product-3010 R7: `asserted_not_proven/schemas.py` is that
#: consumer). Both are `.search` patterns at source — a consumer that needs a
#: whole-string pointer anchors them itself.
PY_TEST_REF = _REFS.PY_TEST_REF
JEST_TEST_REF = _REFS.JEST_TEST_REF


def _answered(value: str, minimum: int) -> bool:
    return len(value) >= minimum and not value.startswith("<")


class FixCoverage(BaseModel):
    """The four answers, or why the fix leaves no state behind. One line each:
    the PR section reads a field to the end of its line."""

    #: `use_attribute_docstrings`: the field prose below is what the recording
    #: tool's generated schema advertises to the spec stage, so a field's
    #: existence and its meaning are written in one place. It goes HERE, on the
    #: model that declares the fields, because the config on a subclass (the
    #: tool's `Call`, `services/operations/fix_coverage_operations.py`) does not
    #: reach a parent's fields. A `#:` comment is invisible to pydantic.
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, use_attribute_docstrings=True
    )

    existing: str = ""
    """How rows already in the bad state are found and repaired, or the query
    and count showing there are none."""
    reentry: str = ""
    """The invariant name, in backticks, that catches the state coming back; or
    'no detector: <reason>'."""
    # `Field(description=...)` rather than an attribute docstring, because the
    # one wording naming both accepted spellings is computed above: the refusals
    # a person meets and the prose an agent reads before writing cannot teach
    # different things (lg-carry-product-1384 AC10/AC11).
    prevention: str = Field(
        default="",
        description=(
            "The test proving the state cannot be entered, given "
            f"{PREVENTION_SHAPE}. A server guard is a pytest test; a client guard "
            "is a jest test, named by the exact string it was given."
        ),
    )
    learning: str = ""
    """Why the state was reachable, as a reusable rule."""
    not_a_state_bug: str = ""
    """Instead of the four: why this fix leaves no state behind (20+ characters)."""

    @model_validator(mode="after")
    def _as_the_check_reads_them(self) -> FixCoverage:
        answers = {
            "existing": self.existing,
            "reentry": self.reentry,
            "prevention": self.prevention,
            "learning": self.learning,
        }
        if any("\n" in value for value in (*answers.values(), self.not_a_state_bug)):
            raise ValueError(
                "each answer is one line; the PR section reads a field to its line end"
            )
        if self.not_a_state_bug:
            if any(answers.values()):
                raise ValueError("give either the four answers or not_a_state_bug, not both")
            if not _answered(self.not_a_state_bug, MIN_WAIVER):
                raise ValueError(
                    f"not_a_state_bug needs a real reason ({MIN_WAIVER}+ characters, "
                    "not a placeholder)"
                )
            return self
        for name, value in answers.items():
            if not _answered(value, MIN_ANSWER):
                raise ValueError(
                    f"{name} is missing or a placeholder ({MIN_ANSWER}+ characters); "
                    "or give not_a_state_bug instead of all four"
                )
        self._check_reentry()
        if not PY_TEST_REF.search(self.prevention) and not JEST_TEST_REF.search(self.prevention):
            raise ValueError(f"prevention names no test: give it {PREVENTION_SHAPE}")
        return self

    def _check_reentry(self) -> None:
        if self.reentry.lower().startswith(NO_DETECTOR):
            if not _answered(self.reentry[len(NO_DETECTOR) :].strip(), MIN_WAIVER):
                raise ValueError(
                    f"reentry '{NO_DETECTOR}' needs a real reason ({MIN_WAIVER}+ characters)"
                )
            return
        if not _BACKTICKED.search(self.reentry):
            raise ValueError(
                "reentry names no invariant: put its name (as it is or will be registered in "
                f"services/invariant_registry.py) in backticks, or write '{NO_DETECTOR} <reason>'"
            )

    @property
    def invariants(self) -> list[str]:
        """The invariant names the re-entry answer gives."""
        return _BACKTICKED.findall(self.reentry)

    @property
    def lines(self) -> list[str]:
        """The answers as the PR section's field lines."""
        if self.not_a_state_bug:
            return [f"- **Not a state bug:** {self.not_a_state_bug}"]
        return [
            f"- **Existing:** {self.existing}",
            f"- **Re-entry:** {self.reentry}",
            f"- **Prevention:** {self.prevention}",
            f"- **Learning:** {self.learning}",
        ]


def parse_fix_coverage(values: dict[str, str]) -> FixCoverage:
    """Validate answers, raising ``ValueError`` naming every reason they were refused."""
    try:
        return FixCoverage.model_validate(values)
    except ValidationError as exc:
        reasons = "; ".join(str(error["msg"]) for error in exc.errors())
        raise ValueError(reasons) from exc


def needs_fix_coverage(ticket: Ticket) -> bool:
    return ticket.work_item_type is WorkItemType.BUG


def missing_fix_coverage(session: Session, ticket: Ticket, *, agent_id: str) -> str:
    """Why a passing run of ``agent_id`` cannot pass ``ticket`` yet, or "".

    The spec stage is where a bug's acceptance criteria are written, so it is
    where the four answers are decided. A pass that recorded none is sent back
    to the stage with this as the reason.
    """
    if agent_id != SPEC_AGENT_ID or not needs_fix_coverage(ticket):
        return ""
    try:
        if latest_fix_coverage(session, ticket) is not None:
            return ""
        problem = f"No fix coverage is recorded for bug {ticket.external_id}"
    except ValueError as exc:
        problem = str(exc)
    return (
        f"{problem}, and this stage cannot pass without it. Decide how the fix covers the "
        "whole state: existing (how rows already in it are found and repaired, or the query "
        "showing none), reentry (the invariant that will catch it coming back, in backticks), "
        f"prevention (the test proving it cannot be entered, given {PREVENTION_SHAPE}) and "
        "learning (why it was reachable). Write each as an acceptance criterion, call "
        f"`{RECORD_TOOL}` with them (or with not_a_state_bug when the fix leaves no state "
        "behind), then report pass again."
    )


def latest_fix_coverage(session: Session, ticket: Ticket) -> FixCoverage | None:
    """The answers last recorded for ``ticket``, or None when it has none.

    A recorded artifact that no longer validates raises ``ValueError`` naming
    it: this module wrote it, so a row that fails is a defect, not an answer.
    """
    artifact = session.exec(
        select(Artifact)
        .where(Artifact.ticket_id == ticket.id, Artifact.kind == ArtifactKind.FIX_COVERAGE)
        .order_by(col(Artifact.created_at).desc())
    ).first()
    if artifact is None:
        return None
    try:
        return FixCoverage.model_validate(json.loads(artifact.content_json or "{}"))
    except (ValidationError, ValueError) as exc:
        raise ValueError(
            f"{ticket.external_id}'s recorded fix coverage ({artifact.id}) no longer validates: "
            f"{exc}"
        ) from exc
