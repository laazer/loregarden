"""A workspace slug that cannot be a directory name is refused at creation.

lg-carry-product-2951, pieces B and C. `services/memory_scope.require_bare_segment`
already held the rule, but only where the slug was USED — inside
`graph_path_for_workspace`, at the first memory write, as a `ValueError` raised
at a caller who had not supplied the slug. The row was written long before.

So the rule is asked at the WRITE boundary, which is one place:
`WorkspaceCreateRequest` (`services/operations/workspace_operations.py`). All
three transports validate against that one model, and
`WorkflowService.create_workspace` is the only writer of a `workspaces` row
from a caller-supplied slug — a census this module asserts rather than assumes,
because "one guard covers the class" is only true while that stays true.

Three things are easy to get wrong here and each has its own test:

- The boundary must CALL `require_bare_segment`, not re-derive the pattern or
  copy it into `Field(pattern=…)`. Two spellings of one rule drift.
- The words a caller reads must be in `msg`. `api/operation_routes.py` answers
  with `exc.errors(include_url=False, include_context=False)`, so a validator's
  own `ValueError` does not ride along in `ctx` — a test that asserted on the
  raised exception would pass while the HTTP answer said something else.
- `''` and a whitespace-only slug are already refused, by `min_length=1` and
  `str_strip_whitespace=True`. Neither of those two refusals may change, and
  neither may start coming from the new validator.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from loregarden.models.domain import InvariantReentry, Workspace
from loregarden.services.invariant_registry import INVARIANTS
from loregarden.services.invariants import Invariant, run_invariant
from loregarden.services.memory_scope import require_bare_segment
from loregarden.services.operations import OperationId
from loregarden.services.operations.call import run_operation
from loregarden.services.operations.spec import Caller, Transport
from loregarden.services.operations.workspace_operations import WorkspaceCreateRequest
from loregarden.services.reconciliation import PERIODIC_STEPS
from pydantic import ValidationError
from sqlmodel import Session, select
from tests.repo_paths import OWN_CHECKOUT_ROOT

INVARIANT_NAME = "workspace_slugs_are_bare_path_segments"

#: The forms criterion 3 names. Each is a slug that cannot be one directory
#: name, so it cannot be a workspace's graph directory either.
REFUSED_SLUGS = {
    "separator": "a/b",
    "traversal": "../other",
    "dotdot": "..",
    "dot": ".",
    "newline": "we\nird",
    "leading_dash": "-lead",
    "leading_dot": ".lead",
    "nul": "nul\x00byte",
}

#: Every slug shape in live use, measured read-only against the control-plane
#: database when this ticket was specified (11 rows, 0 refused), plus one with
#: an interior `.`, which `_BARE_SEGMENT` allows and a stricter pattern would
#: not. The new rule must refuse nothing here (criterion 5, R5).
LIVE_SLUG_SHAPES = (
    "loregarden",
    "lore-eden",
    "other-tenant",
    "real929b",
    "fc1384",
    "ws",
    "site.local",
)


def _slugs(session: Session) -> set[str]:
    return set(session.exec(select(Workspace.slug)).all())


def _errors(response) -> list[dict]:
    """A 422's field errors, as `run_rest_operation` hands them over."""
    detail = response.json()["detail"]
    assert isinstance(detail, list), f"expected the field-error list, got {detail!r}"
    return detail


def _invariant() -> Invariant:
    found = next((item for item in INVARIANTS if item.name == INVARIANT_NAME), None)
    assert found is not None, (
        f"{INVARIANT_NAME} is not registered in services/invariant_registry.INVARIANTS; "
        "a persisted bad state needs its re-entry detector (criterion 6)"
    )
    return found


# ---------------------------------------------------------------------------
# Criterion 3 — refused at the boundary, and no row written
# ---------------------------------------------------------------------------


def _rest_create(client, slug: str):
    return client.post("/api/workspaces", json={"slug": slug, "name": "probe", "repo_path": "."})


@pytest.mark.parametrize("transport", [Transport.MCP, Transport.CLI], ids=lambda t: t.value)
@pytest.mark.parametrize("label", sorted(REFUSED_SLUGS), ids=lambda label: label)
def test_every_writer_of_a_workspace_row_refuses_a_non_bare_slug(
    client, db_session: Session, label, transport
):
    """The prevention test criterion 6's `prevented_by` names.

    A census, not one path: every transport reaches the same args model, and the
    REST surface is checked in the same test so a validator that fired only on
    the agent transports could not pass. `no workspaces row is written` is the
    assertion that matters — the original defect wrote the row and refused later.
    """
    slug = REFUSED_SLUGS[label]
    before = _slugs(db_session)

    with pytest.raises(ValidationError):
        run_operation(
            db_session,
            OperationId.WORKSPACE_CREATE,
            {"slug": slug, "name": "probe", "repo_path": "."},
            Caller(transport=transport),
        )
    db_session.rollback()

    response = _rest_create(client, slug)
    assert response.status_code == 422, response.text

    assert _slugs(db_session) == before, f"{slug!r} reached the workspaces table"


def test_the_boundary_asks_the_one_existing_rule_rather_than_a_second_pattern():
    """R2. `require_bare_segment` is the rule; the boundary CALLS it.

    A `Field(pattern=…)` or a fresh regex at the boundary is a second spelling
    of one hazard, and the two drift — which is also how the 422's wording stops
    matching the refusal `graph_path_for_workspace` still makes downstream. So
    the two are checked to agree on every form this module exercises, in both
    directions, and the source is checked not to carry a pattern of its own.
    """
    for slug in list(REFUSED_SLUGS.values()):
        with pytest.raises(ValueError):
            require_bare_segment(slug)
        with pytest.raises(ValidationError):
            WorkspaceCreateRequest(slug=slug, name="probe")

    for slug in LIVE_SLUG_SHAPES:
        assert require_bare_segment(slug) == slug
        assert WorkspaceCreateRequest(slug=slug, name="probe").slug == slug

    # OWN_CHECKOUT_ROOT, not REPO_ROOT: the boundary this reads is a file THIS
    # branch changed, so the question is about this tree. REPO_ROOT follows
    # LOREGARDEN_REPO_ROOT, which the pre-gate criteria check points at the
    # primary checkout while cwd is the ticket worktree — reading the validator
    # through it asks a tree that does not have it yet.
    source = Path(
        OWN_CHECKOUT_ROOT, "server/loregarden/services/operations/workspace_operations.py"
    ).read_text()
    assert "require_bare_segment" in source, "the boundary must call the one rule"
    assert not re.search(r"pattern\s*=", source), (
        "a pattern at the boundary is a second rule for one hazard (out of scope)"
    )
    assert "re.compile" not in source, "the boundary must not re-derive the pattern"


def test_the_operation_is_the_only_caller_of_the_one_workspace_row_writer():
    """Why ONE validator covers the class (plan assumption A1).

    `WorkflowService.create_workspace` writes the row; `workspace_operations`
    is its only non-test caller, so the guard at that operation's args model is
    the guard at every production writer. A second guard on the service would
    only be a second place to get the message wrong — and a NEW caller of the
    service would be a hole, which is what this fails on.
    """
    # OWN_CHECKOUT_ROOT for the same reason as above, and it matters MORE here:
    # under the override this census would be taken over another checkout's
    # package and still pass, because that tree happens to carry the same single
    # caller. A green census over the wrong tree says nothing about this branch.
    callers = sorted(
        path.relative_to(OWN_CHECKOUT_ROOT).as_posix()
        for path in Path(OWN_CHECKOUT_ROOT, "server/loregarden").rglob("*.py")
        if re.search(r"\.create_workspace\(", path.read_text())
    )
    assert callers == ["server/loregarden/services/operations/workspace_operations.py"], (
        "a new caller of WorkflowService.create_workspace bypasses the boundary's slug "
        f"validator; guard it or route it through the operation. Callers: {callers}"
    )


# ---------------------------------------------------------------------------
# Criterion 4 — what the caller reads
# ---------------------------------------------------------------------------


def test_the_refusal_a_caller_reads_names_the_value_and_the_rule(client):
    """Criterion 4, on a real 422 body (R4).

    `api/operation_routes.py` strips the error context deliberately — a
    validator's own `ValueError` cannot be JSON-encoded and turned a 422 into a
    500 — so every required word has to be in `msg` itself. Pydantic v2 prefixes
    a `field_validator`'s `ValueError` with `Value error, `, hence substrings
    rather than equality (R3).
    """
    response = _rest_create(client, "../other")
    assert response.status_code == 422, response.text

    slug_errors = [e for e in _errors(response) if "slug" in e["loc"]]
    assert len(slug_errors) == 1, _errors(response)
    message = slug_errors[0]["msg"]
    # Backticks are the repo's own way of quoting a character class; the words
    # are what is pinned, not whether they are marked up.
    plain = message.replace("`", "")

    for required in (
        "../other",  # the value it refused
        "single path segment",  # the rule
        "letters",
        "digits",
        "_",
        ".",
        "-",
        "must start with a letter, digit or _",
        "..",  # and that `.` and `..` are refused
    ):
        assert required in plain, f"{required!r} is not in the 422's msg: {message!r}"

    # R3: the boundary supplies its own words. `require_bare_segment`'s message
    # argues about relocating a LIVE workspace's graph file, which has not
    # happened at creation time and would tell the caller something false.
    assert "different graph file" not in plain
    assert "silently point this workspace" not in plain


def test_the_refusal_reaches_the_agent_transports_in_the_same_words(db_session: Session):
    """The 422 is REST's wording of the same `ValidationError` MCP and the CLI
    raise, so the words cannot be true on one transport and absent on another."""
    with pytest.raises(ValidationError) as raised:
        run_operation(
            db_session,
            OperationId.WORKSPACE_CREATE,
            {"slug": "../other", "name": "probe"},
            Caller(transport=Transport.MCP),
        )
    message = raised.value.errors(include_url=False, include_context=False)[0]["msg"]
    assert "../other" in message
    assert "single path segment" in message


# ---------------------------------------------------------------------------
# Criterion 5 — the rule refuses nothing that already works
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("slug", LIVE_SLUG_SHAPES)
def test_every_slug_shape_in_live_use_is_still_accepted(client, db_session: Session, slug):
    """R5. A stricter pattern than `_BARE_SEGMENT` would turn a live slug
    (`lore-eden`, `other-tenant`, `real929b`) into a landmine for any later
    re-registration, and nothing else in the suite would notice.

    `loregarden` is seeded in this database, so it answers 400 "already exists":
    that is the duplicate check, which runs AFTER validation, so reaching it is
    itself proof the slug was accepted. Asserting `!= 422` alone would pass
    under a validator that refused everything with a 400.
    """
    already_there = slug in _slugs(db_session)

    response = _rest_create(client, slug)

    if already_there:
        assert response.status_code == 400, response.text
        assert "already exists" in response.json()["detail"]
        return
    assert response.status_code == 201, response.text
    db_session.rollback()
    assert slug in _slugs(db_session)


@pytest.mark.parametrize(("label", "slug"), [("empty", ""), ("whitespace", "   "), ("tab", "\t")])
def test_the_two_existing_refusals_are_unchanged(client, db_session: Session, label, slug):
    """Criterion 5's second half, and constraint 4.

    `''` means "the shared base file" to `require_bare_segment`, which RETURNS
    it rather than raising. It is refused here by `min_length=1`, and a
    whitespace-only slug by `str_strip_whitespace=True` stripping it to `''`
    first. Both refusals predate this ticket and neither may start coming from
    the new validator — so the error's own `type` is asserted, not just that
    something was refused.
    """
    assert require_bare_segment("") == "", "`''` keeps its downstream meaning"

    before = _slugs(db_session)
    response = _rest_create(client, slug)
    assert response.status_code == 422, response.text

    slug_errors = [e for e in _errors(response) if "slug" in e["loc"]]
    assert len(slug_errors) == 1, _errors(response)
    assert slug_errors[0]["type"] == "string_too_short", slug_errors[0]
    assert "single path segment" not in slug_errors[0]["msg"], (
        "the length rule still refuses this one; the new validator must not need to fire"
    )
    assert _slugs(db_session) == before


# ---------------------------------------------------------------------------
# Criterion 6 — the bad state's re-entry detector
# ---------------------------------------------------------------------------


def test_the_slug_invariant_is_registered_as_this_ticket_declares_it():
    """The registration is the contract `fix_coverage` and the PR check resolve
    against, so its decided fields are pinned rather than left to drift."""
    invariant = _invariant()
    assert invariant.ticket == "lg-carry-product-2951"
    assert invariant.reentry is InvariantReentry.DEFECT
    assert invariant.since == date(2026, 12, 7)
    assert invariant.prevented_by == (
        "server/tests/test_workspace_create_slug.py"
        "::test_every_writer_of_a_workspace_row_refuses_a_non_bare_slug"
    )
    # Report-only: a rename here would relocate a live workspace's graph file,
    # which is the silent relocation `require_bare_segment` exists to refuse.
    assert invariant.repair is None, "only a person can move a memory graph directory"
    assert invariant.unrepaired_action, "report-only must say what a person does"

    scheduled = [step.name for step in PERIODIC_STEPS]
    assert scheduled.count(INVARIANT_NAME) == 1, (
        f"{INVARIANT_NAME} is registered but scheduled {scheduled.count(INVARIANT_NAME)} "
        "times; add `_invariant(...)` to reconciliation.PERIODIC_STEPS"
    )


@pytest.mark.parametrize("label", sorted(REFUSED_SLUGS), ids=lambda label: label)
def test_a_row_that_got_past_the_boundary_is_detected(db_session: Session, label):
    """Every form the boundary refuses is a form the detector finds.

    Written through the ORM, which is how such a row exists at all: the guard is
    at the operation, so nothing stops a direct write, and a row predating the
    guard was written exactly this way.
    """
    invariant = _invariant()
    assert list(invariant.detect(db_session)) == [], "the seeded slugs are all bare"

    workspace = Workspace(slug=REFUSED_SLUGS[label], name="probe", repo_path=".")
    db_session.add(workspace)
    db_session.commit()

    violations = list(invariant.detect(db_session))
    assert [v.subject_id for v in violations] == [workspace.id]
    assert violations[0].ticket_id is None
    assert violations[0].entered_at == workspace.created_at
    # The detail is what a person reads in the finding, so it has to name the
    # slug. Either spelling counts: a newline or a NUL is reasonably escaped.
    slug = REFUSED_SLUGS[label]
    detail = violations[0].detail
    assert slug in detail or repr(slug)[1:-1] in detail, (
        f"the detail must name the slug {slug!r}: {detail!r}"
    )


def test_an_archived_workspace_with_a_bad_slug_is_still_detected(db_session: Session):
    """Restoring a workspace clears `archived_at`, and the slug is a directory
    name either way — so a detector that filtered archived rows would go quiet
    on a row that is one click from being live again."""
    invariant = _invariant()
    workspace = Workspace(
        slug="../other",
        name="probe",
        repo_path=".",
        archived_at=datetime.now(timezone.utc).replace(tzinfo=None),
    )
    db_session.add(workspace)
    db_session.commit()

    assert [v.subject_id for v in invariant.detect(db_session)] == [workspace.id]


def test_a_bare_slug_is_not_a_violation(db_session: Session):
    """The other direction: the detector must not fire on the rows that exist.

    A detector that refused `lore-eden` or an interior `.` would report every
    pass forever, as backlog nobody can clear, because `repair=None`.
    """
    invariant = _invariant()
    for index, slug in enumerate(LIVE_SLUG_SHAPES):
        if slug in _slugs(db_session):
            continue
        db_session.add(Workspace(slug=slug, name=f"probe-{index}", repo_path="."))
    db_session.commit()

    assert list(invariant.detect(db_session)) == []


def test_the_pass_reports_every_violation_and_repairs_none(db_session: Session):
    """Report-only semantics, on both sides of `since`.

    A row that entered after the guard landed is a re-entry (a writer got past
    the boundary); one that predates it is backlog. `repair=None` means neither
    is ever cleared by the reconciler, so BOTH have to be reported on every
    pass or a violation goes unmentioned — which is the quiet sweep the registry
    exists to replace.
    """
    invariant = _invariant()
    backlog = Workspace(slug="../old", name="old", repo_path=".")
    reentered = Workspace(slug="../new", name="new", repo_path=".")
    db_session.add(backlog)
    db_session.add(reentered)
    db_session.commit()
    backlog.created_at = datetime(2026, 12, 7, tzinfo=timezone.utc).replace(
        tzinfo=None
    ) - timedelta(days=30)
    db_session.add(backlog)
    db_session.commit()

    check = run_invariant(db_session, invariant)

    assert check.found == 2, check
    assert check.repaired == 0, "a rename would be the silent relocation the rule refuses"
    assert check.reentered == 1, check
    assert check.unrepaired == 1, check
    # Nothing was quietly fixed behind the report.
    assert len(list(invariant.detect(db_session))) == 2
