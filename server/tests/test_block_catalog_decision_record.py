"""C11: the block an agent chose is recorded with the decision, by one function.

The trap on this ticket lives here, and the spec says so: 194 `ux_answers` rows
are stored, the model is `extra="forbid"`, and `latest_ux_answers` RAISES on a
row that no longer validates. The natural implementation — add a validated
required field so the old free text cannot pass — turns every one of those rows
into a raise: a NEEDS_REWORK on every `ui-design` stage of every ticket, AND a
jammed `publish_tree` -> `tree_ux_section`, which reads the record and cannot
re-record.

So the shape of this module is deliberate:

- every "is held" assertion goes through `missing_ux_answers`, never through the
  model, because the refusal must live at the stage-pass check;
- every write goes through the REAL `record_ux_answers` operation, never a
  hand-built `Artifact` row. A hand-built row bypasses the writer's own read and
  PASSES UNDER THE DEFECT — an inherited learning this fleet has already paid
  for once (lg-carry-product-3026).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from block_catalog_fixtures import (
    LIBRARY_WORKSPACE_SLUG,
    STANDARD_MODULES,
    catalog_module,
    kit_subdir,
    symbol,
    write_kit,
)
from loregarden.agents.registry import UI_DESIGN_AGENT_ID
from loregarden.mcp.tools import execute_tool
from loregarden.models.domain import Ticket, Workspace
from loregarden.services.ux_answers import (
    latest_ux_answers,
    missing_ux_answers,
    next_ux_revision,
)
from sqlmodel import Session
from tests.factories import make_ticket, make_workspace
from tests.repo_paths import OWN_CHECKOUT_ROOT

RECORD_TOOL = "loregarden_record_ux_answers"
SERVER_PACKAGE = Path(__file__).resolve().parents[1] / "loregarden"

FIVE_STATES = ("loading", "empty", "error", "in_flight", "keyboard")

THREE_ANSWERS = {
    "question": "Which blocks does this surface reuse, and which did it have to write?",
    "action": "Open the block the lane names and read its usage contract",
    "real_data": "4 blocks resolved against 99 modules on the fixture kit",
}


def _none_applied_prefix() -> str:
    """The sentinel an explicit "no block applied" entry carries.

    Read off the implementation so the spelling is the code's to choose; these
    tests only hold that ONE spelling exists and that it needs a reason after
    it. A free-text "none" with no reason is the silence C11's second clause
    exists to refuse.
    """
    return getattr(catalog_module(), "NONE_APPLIED_PREFIX", "none applied:")


def _state(state: str) -> dict:
    return {"state": state, "copy": f"Waiting… ({state})", "live_controls": ["Cancel"]}


def _operate_output(components: list[str], **overrides) -> dict:
    """A complete `operate` design output, which is the only mode that owes the field.

    Complete on every OTHER axis on purpose: a half-filled output is held for a
    dozen reasons, and a test asserting "it is held" would pass without this
    ticket's change at all.
    """
    payload = {
        **THREE_ANSWERS,
        "primary_target": "client/src/pages/Review.tsx",
        "mode": "operate",
        "signature_move": ["the lane strip's severity gradient down the left gutter"],
        "standard_components": components,
        "global_system_effect": "scoped_adaptation",
        "global_system_note": (
            "Approved by the product owner against revision 11; reaches the review page only."
        ),
        "state_copy": [_state(state) for state in FIVE_STATES],
        "error_state": {
            "draft_survives": True,
            "retry_offered": True,
            "dismissible": True,
            "recovery_destination": "the Review page for this workspace",
        },
        "thresholds": [
            {
                "name": "desktop viewport width",
                "value": "1280 CSS px",
                "rejected_alternative": "1440, the laptop default",
                "why": "1280 is the narrowest width the sidebar still fits at",
            }
        ],
    }
    payload.update(overrides)
    return payload


def _record(session: Session, ticket: Ticket, **payload) -> dict:
    """Write through the REAL operation. See the module docstring for why."""
    return execute_tool(session, RECORD_TOOL, {"ticket_id": ticket.external_id, **payload})


def _held(session: Session, ticket: Ticket) -> str:
    return missing_ux_answers(session, ticket, agent_id=UI_DESIGN_AGENT_ID)


def _register_library(session: Session, repo: Path) -> Workspace:
    subdir = kit_subdir()
    kit = repo / subdir if subdir else repo
    kit.mkdir(parents=True, exist_ok=True)
    write_kit(kit, modules=STANDARD_MODULES)
    workspace = Workspace(slug=LIBRARY_WORKSPACE_SLUG, name="lore-eden", repo_path=str(repo))
    session.add(workspace)
    session.commit()
    return workspace


@pytest.fixture(name="ticket")
def ticket_fixture(db_session: Session, tmp_path) -> Ticket:
    """A ticket in an ordinary workspace, with the library registered beside it.

    Two workspaces, because that is production: the ticket is loregarden's and
    the catalog is lore-eden's. A fixture that put the kit in the ticket's own
    workspace would never exercise the cross-workspace resolution C7 is about.
    """
    _register_library(db_session, tmp_path / "lore-eden")
    workspace = make_workspace(db_session, slug="blocks-decision")
    return make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="lg-blocks-decide-1",
        title="Review page: show each lane's captures",
    )


# ---- C11.1: an unresolvable component name is sent back, WITH THE NAME -----------------


def test_an_unresolvable_component_name_is_sent_back_with_the_name_in_the_message(
    db_session, ticket
):
    """C11, first clause.

    KILLS: a hold that says "standard_components names a component the catalog
    does not provide". That message is true, actionable by nobody, and the exact
    half-success the spec names — the record reads as catalog-backed while the
    name in it resolves to nothing. The name is what makes the hold fixable.
    """
    _record(db_session, ticket, **_operate_output(["DeleteTicketConfirmModal"]))

    held = _held(db_session, ticket)

    assert held, "an operate surface naming a component the catalog does not have is not backed"
    assert "DeleteTicketConfirmModal" in held, (
        f"the hold must name the unresolvable entry; got {held!r}"
    )


def test_a_resolvable_component_name_passes(db_session, ticket):
    """C11's positive control, without which the assertion above proves nothing:
    a hold that refuses EVERY operate surface also names the unresolvable one.
    """
    _record(db_session, ticket, **_operate_output(["ConfirmDialog"]))

    assert _held(db_session, ticket) == "", (
        "ConfirmDialog is in the fixture catalog, so this output is backed and must pass"
    )


def test_one_unresolvable_name_among_several_is_still_caught_and_named(db_session, ticket):
    """C11 — the realistic shape: three real blocks and one invented one.

    KILLS: `if any(name in catalog)`, which passes as soon as one entry resolves
    and lets the invented one through beside it.
    """
    _record(
        db_session,
        ticket,
        **_operate_output(["ConfirmDialog", "SplitPane", "DeleteTicketConfirmModal"]),
    )

    held = _held(db_session, ticket)

    assert "DeleteTicketConfirmModal" in held, (
        f"one bad name among three good ones went unnamed; got {held!r}"
    )


# ---- C11.2: an explicit none-applied entry, with its reason ---------------------------


def test_an_explicit_none_applied_entry_with_its_reason_passes(db_session, ticket):
    """C11, second clause — the finding that nothing applied is a real answer.

    This is the mechanism the prior art names: "her model writes only what no
    part here does". An agent that looked and found nothing must be able to SAY
    so; a check that only accepts catalog names forces it to invent one.
    """
    reason = (
        f"{_none_applied_prefix()} the catalog has no pane splitter with a persisted seam "
        "position, and this surface is one"
    )

    _record(db_session, ticket, **_operate_output([reason]))

    assert _held(db_session, ticket) == "", (
        f"an explicit none-applied entry with its reason must pass; got {_held(db_session, ticket)!r}"
    )


def test_a_none_applied_entry_with_no_reason_is_held(db_session, ticket):
    """C11, second clause's other half — "with its reason".

    KILLS: accepting the bare sentinel. Without this, the cheapest way past the
    check is to write "none applied:" on every surface, which is the placeholder
    failure the three free-text answers already had once
    (`services/ux_answers.py` docstring) and converts the whole record back into
    a form.
    """
    _record(db_session, ticket, **_operate_output([_none_applied_prefix()]))

    held = _held(db_session, ticket)

    assert held, "a none-applied entry carrying no reason states nothing and must be held"


# ---- C11.3: a surfaceless record owes nothing -----------------------------------------


def test_a_record_carrying_no_change_reason_is_not_held_to_the_field(db_session, ticket):
    """C11, third clause, and the one that would otherwise fire on THIS ticket.

    `_undecided` returns `[]` for an output carrying `no_change_reason`, and
    `ux_answers.py:392-406` scopes the existing component refusal to
    `SurfaceMode.OPERATE`. A new refusal scoped any wider holds every
    surfaceless ticket in the fleet — including this one, whose own ui-design
    stage recorded exactly this.
    """
    _record(
        db_session,
        ticket,
        no_change_reason=(
            "Control-plane only: no client/src/pages or components file gains a field"
        ),
    )

    assert _held(db_session, ticket) == ""


@pytest.mark.parametrize("mode", ["persuade", "read", "experience"])
def test_a_surface_that_is_not_operate_is_not_held_to_the_field(db_session, ticket, mode):
    """C11, third clause widened to the existing rule's own scope.

    KILLS: a refusal keyed on "the record has a mode" rather than on
    `SurfaceMode.OPERATE`. The restraint is Operate's alone — the existing
    `standard_components` refusal is scoped that way — and a new one that is not
    asks a persuade surface for a component list nobody owes.
    """
    _record(
        db_session,
        ticket,
        **_operate_output([], mode=mode, signature_move=[]),
    )

    held = _held(db_session, ticket)

    assert "catalog" not in held.lower(), (
        f"a {mode} surface was held to the block catalog; got {held!r}"
    )


# ---- C11.4: history keeps loading, through the real write path ------------------------


def test_a_row_with_free_text_components_still_loads_through_both_readers(db_session, ticket):
    """C11, fourth clause — the highest-cost risk on this ticket.

    The row is written through the REAL `record_ux_answers` operation, because a
    hand-built `Artifact` bypasses the writer's own read and passes under the
    defect. `next_ux_revision` is asserted alongside `latest_ux_answers` for the
    reason the module docstring gives: `_record` computes its next revision
    THROUGH that read, so a reader that raises also disarms the one remedy the
    hold's message names ("re-record the design answers, then report pass again").

    KILLS: a required field, a model validator, or any refusal on `UxAnswers`
    itself. Each turns all 194 stored rows into a raise.
    """
    _record(db_session, ticket, **_operate_output(["DeleteTicketConfirmModal"]))

    answers = latest_ux_answers(db_session, ticket)

    assert answers is not None
    assert answers.standard_components == ["DeleteTicketConfirmModal"], (
        "the stored free text must read back verbatim; the refusal is at the stage check"
    )
    assert next_ux_revision(db_session, ticket) == 1, (
        "next_ux_revision must not raise on a row whose components resolve to nothing — "
        "it is the re-record path the hold's own message tells the stage to take"
    )


def test_the_hold_can_be_cleared_by_re_recording(db_session, ticket):
    """C11, fourth clause as a REMEDY rather than as a read.

    The inherited learning's second rule: before claiming a fix restores a
    remedy a message names, drive that remedy. A hold whose stated cure is
    refused by the record tool is a permanent hold.
    """
    _record(db_session, ticket, **_operate_output(["DeleteTicketConfirmModal"]))
    assert _held(db_session, ticket), "precondition: the first record is held"

    _record(db_session, ticket, **_operate_output(["ConfirmDialog"]))

    assert _held(db_session, ticket) == "", (
        "re-recording with a resolvable component did not clear the hold, so the act the "
        "hold's own message names does not work"
    )


def test_no_new_field_became_required_on_the_model():
    """C11, fourth clause, asserted as the model's own contract.

    Fails before any of the row tests even run, which is the point: it names the
    destructive decision directly rather than letting it surface as a raise
    three readers downstream.
    """
    from loregarden.services.ux_answers import UxAnswers

    required = {name for name, field in UxAnswers.model_fields.items() if field.is_required()}

    assert required == set(), (
        f"these fields became required on UxAnswers: {sorted(required)} — every one of the "
        "194 stored rows now raises through latest_ux_answers"
    )


# ---- an unreadable catalog must not be reported as an unresolvable name ----------------


def test_a_catalog_that_could_not_be_read_does_not_claim_the_name_is_unresolvable(
    db_session, tmp_path
):
    """The empty-vs-unreadable collapse, pointed at this ticket's OWN hold.

    C11 does not say what the hold does when the catalog cannot be read, and the
    obvious implementation — `if name not in catalog_names` — reports every name
    as unresolvable for a library nobody could open. That is this ticket's
    defect reproduced inside its own fix: the stage is sent back to rename a
    component that exists.

    The reading this test pins, recorded as a spec gap in the stage artifact: an
    unreadable catalog does NOT hold the stage, and the hold never says a name
    is unresolvable when nothing was read.
    """
    workspace = make_workspace(db_session, slug="blocks-no-library")
    ticket = make_ticket(
        db_session,
        workspace_id=workspace.id,
        external_id="lg-blocks-decide-2",
        title="Review page with no library registered",
    )
    _record(db_session, ticket, **_operate_output(["ConfirmDialog"]))

    held = _held(db_session, ticket)

    assert "ConfirmDialog" not in held, (
        "the library workspace row is absent, so NOTHING was read; naming ConfirmDialog as "
        f"unresolvable is the confident denial this ticket exists against. Got {held!r}"
    )
    assert held == "", (
        "a catalog that could not be read must not hold the stage — an agent cannot fix a "
        f"library it cannot see. Got {held!r}"
    )


# ---- C11.5: one resolver, and a second one is visible as a diff -------------------------


def test_the_component_set_is_resolved_by_one_function():
    """C11, fifth clause — "a test asserts no second resolver of a surface's
    component set exists".

    Scanned over the server package rather than asserted on an import, because
    the failure is a SECOND implementation, and a second implementation imports
    nothing from the first. This is AC8's own subject applied to itself: the six
    scattered frozensets this ticket's siblings delete are what a declaration
    away from its subject looks like at rest.
    """
    resolver = symbol(catalog_module(), "resolve_components", "R4/R5")

    # Parsing the whole package is what makes this slow; only these files can match.
    names_component = re.compile(r"\bdef\s+\w*component")
    definitions: list[str] = []
    for path in SERVER_PACKAGE.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        source = path.read_text(encoding="utf-8")
        if not names_component.search(source):
            continue
        try:
            tree = ast.parse(source)
        except SyntaxError:  # pragma: no cover - a module that does not parse is not a resolver
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            name = node.name.lstrip("_")
            if "component" in name and ("resolve" in name or "lookup" in name):
                definitions.append(f"{path.relative_to(SERVER_PACKAGE)}::{node.name}")

    assert len(definitions) == 1, (
        f"a surface's component set must be resolved by one function; found {definitions}"
    )
    assert resolver.__name__ == "resolve_components"


def test_the_ux_answers_hold_calls_the_shared_resolver_rather_than_its_own_membership_test():
    """C11, fifth clause's enforcement half.

    KILLS: `if name not in {e.name for e in build_catalog(root)}` inlined into
    `ux_answers.py`. That is one function nowhere, passes the scan above, and
    cannot carry C12's prerequisite skips — so the two criteria would be
    satisfied by two different pieces of code answering the same question.
    """
    source = (SERVER_PACKAGE / "services" / "ux_answers.py").read_text(encoding="utf-8")

    assert "resolve_components" in source, (
        "services/ux_answers.py does not call `resolve_components`, so the hold resolves the "
        "component set some other way and C11's one-function clause is unmet"
    )
    assert "build_catalog" not in source, (
        "services/ux_answers.py calls `build_catalog` directly, so it reads the library past "
        "the adapter that owns the no-match-versus-could-not-look contract"
    )


# ---- C11.4: the stored rows survive the change, the HOLD included ---------------------

#: The platform components this repository publishes itself, read off
#: `client/src/components/ui`. `client/package.json` declares no
#: `@lore-eden/ui` dependency, so the shared library publishes no counterpart
#: for any of these and never will until someone writes one there — naming them
#: on an operate surface is the honest answer, not an unresolvable name.
#: Measured on the live control-plane database 2026-12-15 (read-only): 55 of the
#: 59 stored `operate` rows name at least one of this kind, 310 of 354 names in
#: total.
THIS_REPOSITORYS_OWN_PLATFORM_COMPONENTS = (
    "ModalShell",
    "Input",
    "Textarea",
    "StatusChip",
    "StaleReadNotice",
)

CLIENT_UI = OWN_CHECKOUT_ROOT / "client" / "src" / "components" / "ui"


@pytest.mark.parametrize("component", THIS_REPOSITORYS_OWN_PLATFORM_COMPONENTS)
def test_a_platform_component_this_repository_publishes_is_not_held_as_unresolvable(
    db_session, ticket, component
):
    """C11, fourth clause: a stored row still passes the stage it passed before.

    The spec guards the RAISE — `latest_ux_answers` on a row that no longer
    validates — and this is the same outage through the other door. The hold
    resolves `standard_components` against `@lore-eden/ui` alone, while the
    field records "the platform components it is built from" and this
    repository's platform is its own `client/src/components/ui`, which
    `client/package.json` does not source from that library at all. So every
    operate surface naming `ModalShell` is sent back and told to "name the entry
    `loregarden_list_blocks` returns" — an instruction no agent can satisfy
    truthfully, because the entry does not exist and writing
    "none applied: …" beside a component that plainly did apply is a lie the
    record then carries.

    KILLS: resolving a consuming repository's own component set against a
    library that repository does not consume. Any resolution universe that
    admits this platform passes — scoping the hold to workspaces that depend on
    the kit, resolving against the consuming workspace's components beside the
    kit's, or reporting rather than holding.

    Parametrized over five names rather than one: the defect is the resolution
    universe, so a fix that special-cases `ModalShell` leaves the other four.
    """
    assert (CLIENT_UI / f"{component}.tsx").is_file(), (
        f"{component} is no longer a component this repository publishes; re-measure the "
        "names this test is grounded in before changing it"
    )

    _record(db_session, ticket, **_operate_output([component]))

    assert _held(db_session, ticket) == "", (
        f"{component} is this repository's own platform component and the shared library "
        f"publishes no counterpart, yet the operate surface naming it is sent back: "
        f"{_held(db_session, ticket)!r}"
    )
