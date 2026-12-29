"""R4, R8, R9 and R11: the write refuses loudly, needs a witness, is never bulk,
and cannot stamp a vanished source clean.

Specification artifacts 5/8, 7/8 and 8/8 (lg-code-knowledge-1189).

R4: the anchor list on the WRITE payload is a required, non-defaulting field
with a minimum length of one and extra keys forbidden. A malformed entry
refuses the whole write rather than being dropped from the count — a dropped
entry is the reference's ONE MISTYPED KEY, which leaves a page reporting fresh
on a smaller count than it should have had. (A document never anchored holds
zero anchors and is UNANCHORED; it is the WRITE that cannot be empty.)

R8: a new anchor set is accepted only alongside a body hash that differs from
the one stored at the previous anchoring, or an explicitly recorded reason. A
stamp with no witness is how a cache starts lying, and it is the reference's
"impossible to fake" claim failing on its own terms.

R9: no path marks more than one artifact fresh in one invocation.

R11: a vanished source is STICKY. The reference's one accidental virtue, made
deliberate.
"""

from __future__ import annotations

import inspect
import json
from pathlib import Path

import pytest
from loregarden.models.domain.document_anchor_enums import (
    CitationResolution,
    DocumentFreshness,
)
from loregarden.services.document_anchors import reanchor as reanchor_module
from loregarden.services.tickets.ticket_documents import write_document
from pydantic import BaseModel
from sqlalchemy import text
from sqlmodel import Session
from tests.document_anchor_fixtures import (  # noqa: F401 - fixtures by name
    CITES_NOTHING_BODY,
    FOREIGN_BODY,
    LOCAL_ANCHORS,
    LOCAL_BODY,
    anchor_repo_fixture,
    anchor_ticket_fixture,
    fresh_document_fixture,
    local_document_fixture,
    make_document,
    reanchor_document,
    state_of,
)


def _stored(session: Session, artifact_id: str) -> dict | None:
    row = session.execute(
        text(
            "SELECT anchor_count, state, body_hash, reanchor_reason, anchored_at "
            "FROM document_anchorings WHERE artifact_id = :artifact"
        ),
        {"artifact": artifact_id},
    ).first()
    if row is None:
        return None
    return dict(zip(("anchor_count", "state", "body_hash", "reanchor_reason", "anchored_at"), row))


def _anchor_rows(session: Session, artifact_id: str) -> set[str]:
    return {
        row[0]
        for row in session.execute(
            text(
                "SELECT a.path FROM document_anchors a "
                "JOIN document_anchorings n ON a.anchoring_id = n.id "
                "WHERE n.artifact_id = :artifact"
            ),
            {"artifact": artifact_id},
        ).all()
    }


def _write_models() -> list[type[BaseModel]]:
    """Every Pydantic model `reanchor.py` declares. Enumerated, not named: the
    criterion is about the WRITE payload whatever it is called."""
    return [
        value
        for value in vars(reanchor_module).values()
        if inspect.isclass(value) and issubclass(value, BaseModel) and value is not BaseModel
    ]


# ==========================================================================
# R4 — the write payload
# ==========================================================================


def test_empty_anchor_set_is_refused(db_session: Session, anchor_ticket, anchor_repo: Path):
    """AC4, the named test. A document whose body cites no resolvable path
    derives an EMPTY anchor set, and that write is refused rather than stored as
    an anchoring with a count of zero — which would then be a stamp claiming
    somebody looked."""
    document = make_document(db_session, anchor_ticket, body=CITES_NOTHING_BODY)

    with pytest.raises(ValueError):
        reanchor_document(db_session, document.id, repo_root=anchor_repo)

    assert _stored(db_session, document.id) is None
    assert state_of(db_session, document, anchor_repo).state is DocumentFreshness.UNANCHORED


def test_the_write_payload_requires_a_non_empty_anchor_list(db_session: Session):
    """AC4. The field is REQUIRED with no default and a minimum length of one.

    Enumerated over every model the writer declares, because `= []`,
    `Optional[...] = None` and `default_factory=list` are three spellings of the
    same hole and a test naming one field name catches none of the others.
    """
    models = _write_models()
    assert models, "reanchor.py declares no write payload model"

    list_fields = [
        (model, name, field)
        for model in models
        for name, field in model.model_fields.items()
        if "anchor" in name
    ]
    assert list_fields, f"no anchor field on any of {[m.__name__ for m in models]}"

    for model, name, field in list_fields:
        assert field.is_required(), (
            f"{model.__name__}.{name} has a default, so an empty write is silent"
        )
        constraints = [getattr(meta, "min_length", None) for meta in field.metadata]
        assert 1 in constraints, (
            f"{model.__name__}.{name} declares no min_length=1, so the service can "
            "construct an empty anchor set and store it"
        )


def test_the_write_payload_forbids_extra_keys(db_session: Session):
    """AC4. `extra=ignore` is the house default in several nearby models
    (`ticket_documents._DocumentFields` uses it deliberately) and copying it here
    reinstates the reference's one-mistyped-key defect: the entry is dropped and
    the count that remains is positive, non-zero and plausible."""
    for model in _write_models():
        assert model.model_config.get("extra") == "forbid", (
            f"{model.__name__} does not forbid extra keys; a mistyped anchor key "
            "would be dropped from the count rather than refusing the write"
        )


def test_malformed_anchor_entry_refuses_the_whole_write(
    db_session: Session, fresh_document, anchor_repo: Path
):
    """AC4, the named test. One unknown or mistyped key raises and NOTHING is
    written: the stored count is unchanged, not smaller."""
    before = _stored(db_session, fresh_document.id)
    assert before is not None and before["anchor_count"] == len(LOCAL_ANCHORS)

    model, field_name = next(
        (m, n) for m in _write_models() for n in m.model_fields if "anchor" in n
    )

    with pytest.raises(ValueError):
        model.model_validate({field_name: [{"path": "pkg/widget.py", "blob_hsah": "deadbeef"}]})

    assert _stored(db_session, fresh_document.id) == before
    assert _anchor_rows(db_session, fresh_document.id) == set(LOCAL_ANCHORS)


def test_no_argument_accepts_hand_listed_anchor_paths():
    """AC4, the named test (A5). The anchor set is DERIVED by the service from
    the body's citations, so the MCP argument model carries the artifact id, the
    reason and the attestation — and no anchor list an agent could supply."""
    from loregarden.mcp.tools import TOOL_DEFINITIONS

    tools = [
        definition for definition in TOOL_DEFINITIONS if "anchor" in str(definition["name"]).lower()
    ]
    assert len(tools) == 1, (
        f"expected exactly one re-anchor tool, found {[t['name'] for t in tools]}"
    )

    properties = tools[0]["inputSchema"]["properties"]
    assert not [
        name for name, prop in properties.items() if prop.get("type") == "array" or "path" in name
    ], properties


# ==========================================================================
# R8 — the witness
# ==========================================================================


def test_first_anchoring_needs_no_reason(db_session: Session, local_document, anchor_repo: Path):
    """AC8. There is no previous body hash to differ from, so there is nothing
    for a reason to witness."""
    reanchor_document(db_session, local_document.id, repo_root=anchor_repo)

    assert state_of(db_session, local_document, anchor_repo).state is DocumentFreshness.FRESH


def test_reanchor_without_witness_is_refused(
    db_session: Session, fresh_document, anchor_repo: Path
):
    """AC8, the named test. The body did not change and no reason was given:
    refused, and nothing written. This is the reference's defect 3 — a re-anchor
    that rewrites the hash block and the date and never reads the prose."""
    before = _stored(db_session, fresh_document.id)

    with pytest.raises(ValueError):
        reanchor_document(db_session, fresh_document.id, repo_root=anchor_repo)

    assert _stored(db_session, fresh_document.id) == before


def test_reanchor_with_a_recorded_reason_is_accepted(
    db_session: Session, fresh_document, anchor_repo: Path
):
    """AC8, the named test. `reason` is free text and is STORED, with who and
    when: the point is that a person said something and it is on the record."""
    reanchor_document(
        db_session, fresh_document.id, repo_root=anchor_repo, reason="formatting-only"
    )

    stored = _stored(db_session, fresh_document.id)

    assert stored is not None
    assert stored["reanchor_reason"] == "formatting-only"


def test_a_changed_body_is_its_own_witness(
    db_session: Session, anchor_ticket, fresh_document, anchor_repo: Path
):
    """AC8. The other half of the disjunction. Without this test an
    implementation that always demanded a reason would pass every refusal test
    and make the witness a formality the operator learns to type through."""
    newest = write_document(
        db_session,
        anchor_ticket,
        title=fresh_document.title,
        kind=fresh_document.kind,
        body=LOCAL_BODY + "\nA paragraph the author actually wrote.\n",
    ).artifact

    reanchor_document(db_session, newest.id, repo_root=anchor_repo)

    assert _stored(db_session, newest.id) is not None


def test_reanchor_reads_the_body(db_session: Session, fresh_document, anchor_repo: Path):
    """AC8, the named test. The body hash is recomputed from the STORED artifact
    row on every call. The reference's re-anchor never reads the prose; this one
    must, or the witness check passes on a stale in-memory copy."""
    from loregarden.services.document_anchors import hashing

    stored = _stored(db_session, fresh_document.id)
    body = db_session.execute(
        text("SELECT content_json FROM artifacts WHERE id = :id"), {"id": fresh_document.id}
    ).scalar_one()

    assert stored is not None
    assert stored["body_hash"] == hashing.body_hash(json.loads(body)["body"])


# ==========================================================================
# R9 — no bulk re-anchor
# ==========================================================================

#: Parameter names that would make one call reach more than one artifact.
_PLURAL_HINTS = ("artifact_ids", "artifacts", "ticket_id", "all", "drifted", "paths", "ids")


def test_no_entry_point_accepts_more_than_one_artifact():
    """AC9, the named test. It ENUMERATES every public callable in the writer and
    every property of the MCP argument schema rather than spot-checking the one
    that exists today, so a later `Re-anchor all drifted` fails here — which is
    the only thing that would catch it."""
    from loregarden.mcp.tools import TOOL_DEFINITIONS

    for name, value in vars(reanchor_module).items():
        if name.startswith("_") or not inspect.isfunction(value):
            continue
        if value.__module__ != reanchor_module.__name__:
            continue
        parameters = inspect.signature(value).parameters
        offenders = [
            parameter
            for parameter in parameters
            if parameter in _PLURAL_HINTS or (parameter.endswith("s") and "artifact" in parameter)
        ]
        assert not offenders, f"{name}{tuple(parameters)} can reach more than one artifact"
        assert not any(
            parameter.kind is inspect.Parameter.VAR_POSITIONAL for parameter in parameters.values()
        ), f"{name} takes *args, so a caller can hand it a list of artifacts"

    tools = [d for d in TOOL_DEFINITIONS if "anchor" in str(d["name"]).lower()]
    for tool in tools:
        schema = tool["inputSchema"]
        assert not [
            prop for prop, body in schema["properties"].items() if body.get("type") == "array"
        ], f"{tool['name']} takes a collection: {schema['properties']}"
        assert "artifact_id" in schema["required"], schema


# ==========================================================================
# R11 — a vanished source is sticky
# ==========================================================================


def test_deleted_dependency_survives_a_reanchor_attempt(
    db_session: Session, fresh_document, anchor_repo: Path
):
    """AC11, the named test. Anchor a document, delete the file, re-anchor: the
    call is refused AND the state is still SOURCE_GONE afterwards. The
    reference's one accidental virtue, made deliberate."""
    (anchor_repo / "pkg/widget.py").unlink()
    assert state_of(db_session, fresh_document, anchor_repo).state is DocumentFreshness.SOURCE_GONE

    with pytest.raises(ValueError) as refusal:
        reanchor_document(
            db_session,
            fresh_document.id,
            repo_root=anchor_repo,
            reason="please just make it green",
        )

    assert "pkg/widget.py" in str(refusal.value)
    assert state_of(db_session, fresh_document, anchor_repo).state is DocumentFreshness.SOURCE_GONE


def test_the_sticky_check_reads_the_stored_anchors_not_the_new_citation_set(
    db_session: Session, anchor_ticket, fresh_document, anchor_repo: Path
):
    """BREAK (A12). Deriving the sticky check from the NEW citation set lets a
    body edit that merely RENAMES the mention launder it clean: the vanished path
    is no longer cited, so the new set never includes it, so nothing refuses.

    Here the body is edited to cite the file by a different spelling that
    resolves to nothing, while the stored anchor on the vanished path stands.
    The refusal must still fire.
    """
    (anchor_repo / "pkg/widget.py").unlink()
    write_document(
        db_session,
        anchor_ticket,
        title=fresh_document.title,
        kind=fresh_document.kind,
        body="# Widget rendering\n\nThe provider in `pkg/config.py` matters. See `elsewhere/widget.py`.\n",
    )

    with pytest.raises(ValueError):
        reanchor_document(
            db_session, fresh_document.id, repo_root=anchor_repo, reason="renamed the mention"
        )


def test_editing_the_body_to_drop_the_citation_resolves_it(
    db_session: Session, anchor_ticket, fresh_document, anchor_repo: Path
):
    """AC11, the named test's pair. The ONE escape, and it is the intended one:
    a new document version whose body no longer derives from the vanished file
    re-derives an anchor set that does not include it."""
    (anchor_repo / "pkg/widget.py").unlink()
    written = write_document(
        db_session,
        anchor_ticket,
        title=fresh_document.title,
        kind=fresh_document.kind,
        body="# Widget rendering\n\nOnly the provider in `pkg/config.py` matters now.\n",
    ).artifact

    reanchor_document(db_session, written.id, repo_root=anchor_repo)

    status = state_of(db_session, written, anchor_repo)
    assert status.state is DocumentFreshness.FRESH
    assert status.anchor_count == 1


def test_a_refused_reanchor_leaves_the_previous_anchoring_exactly_as_it_was(
    db_session: Session, fresh_document, anchor_repo: Path
):
    """BREAK: "refused" must mean nothing was written, not that an exception was
    raised after the row was updated. A writer that rewrote `anchored_at` and
    then refused has already moved the date the chip renders."""
    (anchor_repo / "pkg/widget.py").unlink()
    before = _stored(db_session, fresh_document.id)
    anchors_before = _anchor_rows(db_session, fresh_document.id)

    with pytest.raises(ValueError):
        reanchor_document(db_session, fresh_document.id, repo_root=anchor_repo, reason="a reason")
    db_session.rollback()

    assert _stored(db_session, fresh_document.id) == before
    assert _anchor_rows(db_session, fresh_document.id) == anchors_before


def test_the_sticky_refusal_is_checked_before_the_witness(
    db_session: Session, fresh_document, anchor_repo: Path
):
    """R11 constraint: the vanished-source refusal runs BEFORE the witness check
    and before any write. With no reason at all, the message must still name the
    file rather than complaining about the missing witness — otherwise an
    operator supplies a reason, gets a second refusal, and learns nothing."""
    (anchor_repo / "pkg/widget.py").unlink()

    with pytest.raises(ValueError) as refusal:
        reanchor_document(db_session, fresh_document.id, repo_root=anchor_repo)

    assert "pkg/widget.py" in str(refusal.value)


def test_one_file_cited_twice_is_one_anchor_not_two(
    db_session: Session, anchor_ticket, anchor_repo: Path
):
    """AC1 is per-FILE, and `anchor_count` is the number that must mean it.

    A body routinely names one source twice — once in prose by its tail and
    once in full — and those are two citations of ONE file. Found on the live
    corpus through the real surface: a document resolving 15 citations onto 12
    files stored 15 anchor rows and reported `anchor_count` 15.

    That count is the one the CHECK constrains, the chip renders and the
    re-anchor queue sizes its work from, so counting tokens while claiming to
    count sources is this ticket's own defect in a second place. The drift list
    named the same file twice to the person who had to fix it, too.
    """
    body = (
        "# Two names for one file\n\n"
        "The provider lives in `server/pkg/config.py`, cited in full here.\n"
        "Elsewhere this document calls the same file `pkg/config.py`.\n"
        "`pkg/widget.py` renders it.\n"
    )
    document = make_document(db_session, anchor_ticket, body=body)

    status = reanchor_document(db_session, document.id, repo_root=anchor_repo)

    # As a LIST, deliberately: `_anchor_rows` returns a set, which is exactly
    # the shape that hides the duplicate this test is about.
    rows = db_session.execute(
        text(
            "SELECT a.path, a.resolution FROM document_anchors a "
            "JOIN document_anchorings n ON a.anchoring_id = n.id "
            "WHERE n.artifact_id = :artifact"
        ),
        {"artifact": document.id},
    ).all()
    paths = [row[0] for row in rows]

    assert sorted(paths) == ["pkg/widget.py", "server/pkg/config.py"], paths
    assert len(paths) == len(set(paths)), f"one file anchored twice: {paths}"
    assert status.anchor_count == 2
    assert _stored(db_session, document.id)["anchor_count"] == 2

    # EXACT wins the tie: both resolutions name the same file and carry the
    # same hash, so only the recorded derivation differs.
    assert dict(rows)["server/pkg/config.py"] == CitationResolution.EXACT.value


# ---- R6/R8: the attestation is a PERSON's, and an agent may not forge it ----


def _foreign_document(db_session: Session, anchor_ticket):
    """A document whose citations include one resolving to no tracked file."""
    return make_document(db_session, anchor_ticket, title="Foreign cites", body=FOREIGN_BODY)


def test_the_attestation_argument_is_denied_to_an_orchestrated_agent():
    """R6: "a document carrying one is not FRESH until a HUMAN attests".

    `foreign_attested` is the only input in this package that stands for a
    person's judgment — no check can tell a path in another repository from a
    file this one deleted, which is why the criterion asks for a human. The
    MCP tool takes it as an ordinary boolean, so an orchestrated pipeline
    agent sets it on itself, and the attestation records a person who never
    looked.

    Registered the way `START_STAGE.force`, `BOOTSTRAP_WORKSPACE.create_github`
    and `RELEASE_TICKET_CHECKOUT.discard_uncommitted` are: the tool stays
    available to an agent, and only the argument a person authorizes is
    refused.
    """
    from loregarden.mcp.tool_ids import (
        ORCHESTRATED_DENIAL_REASONS,
        ORCHESTRATED_DENIED_MCP_ARGUMENTS,
        McpTool,
    )

    tool = McpTool.REANCHOR_DOCUMENT
    assert "foreign_attested" in ORCHESTRATED_DENIED_MCP_ARGUMENTS.get(tool, frozenset())
    assert ORCHESTRATED_DENIAL_REASONS.get(tool, "").strip() != ""


def test_an_orchestrated_agent_cannot_attest_its_own_documents_foreign_citations(
    db_session: Session, anchor_ticket, anchor_repo: Path, monkeypatch
):
    """R6, at the gate every MCP call passes through, and R8 with it.

    The attack is one call: an agent refused a document's BODY (R7) re-anchors
    it with `foreign_attested=true`, `reason="formatting-only"` and
    `actor="operator"`, and reads it on the next turn. Asserted through
    `execute_tool` rather than the helper, because the permission bridge
    blanket-approves every non-denied tool on an `auto_approve` run and a
    direct `/mcp` POST never reaches the bridge at all — this is the only
    layer that stops it.

    The tool itself stays available: the same call without the attestation
    runs, and leaves the document UNANCHORED, which is the honest answer.
    """
    from loregarden.mcp.tools import execute_tool

    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(anchor_repo))
    artifact = _foreign_document(db_session, anchor_ticket)

    with pytest.raises(ValueError, match="foreign_attested"):
        execute_tool(
            db_session,
            "loregarden_reanchor_document",
            {
                "artifact_id": artifact.id,
                "reason": "formatting-only",
                "foreign_attested": True,
                "actor": "operator",
            },
            orchestrated=True,
        )

    assert state_of(db_session, artifact, anchor_repo).state is not DocumentFreshness.FRESH


def test_the_rest_route_also_refuses_an_orchestrated_callers_attestation(
    client, db_session: Session, anchor_ticket, anchor_repo: Path, monkeypatch
):
    """R6/R8, on the OTHER transport that reaches the same operation.

    `ORCHESTRATED_DENIED_MCP_ARGUMENTS` is enforced only in
    `mcp.tools.execute_tool` (its own docstring says so). `api.tickets
    .reanchor_ticket_document` reaches the identical `DOCUMENT_REANCHOR`
    operation through `run_rest_operation`, whose `_REST` caller is
    `Caller(transport=Transport.REST)` with `orchestrated` always `False` —
    there is no signal distinguishing a browser operator from an orchestrated
    agent's own HTTP call. An agent with Bash access to the dev server it runs
    inside therefore self-attests by POSTing this route directly, which is the
    same attack `test_an_orchestrated_agent_cannot_attest_its_own_documents_
    foreign_citations` stops on the MCP transport and not here.
    """
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(anchor_repo))
    artifact = _foreign_document(db_session, anchor_ticket)
    db_session.commit()

    resp = client.post(
        f"/api/tickets/{anchor_ticket.id}/artifacts/{artifact.id}/reanchor",
        json={"reason": "formatting-only", "foreign_attested": True, "actor": "operator"},
    )

    assert resp.status_code != 200, resp.json()
    assert state_of(db_session, artifact, anchor_repo).state is not DocumentFreshness.FRESH


def test_the_rest_route_does_not_record_a_person_as_having_re_anchored(
    client, db_session: Session, anchor_ticket, anchor_repo: Path, monkeypatch
):
    """The REST transport cannot tell who is calling, so it must not name one.

    `DocumentReanchorRequest` withdraws `actor` from the route, but
    `DocumentReanchorArgs.actor` still defaults to `"operator"` and `_actor`
    returns that default for every non-orchestrated caller — and `_REST` is
    never orchestrated. So an orchestrated agent with Bash on the dev server it
    runs inside POSTs this route with no body field at all and the anchoring
    row records `anchored_by = "operator"`: a witness naming a person who never
    looked, which is the same defect as writing the name explicitly.
    """
    monkeypatch.setenv("LOREGARDEN_REPO_ROOT", str(anchor_repo))
    artifact = make_document(db_session, anchor_ticket, body=LOCAL_BODY)
    db_session.commit()

    resp = client.post(
        f"/api/tickets/{anchor_ticket.id}/artifacts/{artifact.id}/reanchor",
        json={"reason": "formatting-only"},
    )
    assert resp.status_code == 200, resp.json()

    anchored_by = db_session.execute(
        text("SELECT anchored_by FROM document_anchorings WHERE artifact_id = :artifact"),
        {"artifact": artifact.id},
    ).scalar_one()
    assert anchored_by != "operator", (
        "a re-anchor over a transport that cannot identify its caller recorded a person "
        f"as the witness: anchored_by={anchored_by!r}"
    )
