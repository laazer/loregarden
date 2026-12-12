"""Asserted-not-proven, adversarially: the corners the happy-path suites leave.

Spec `6d686e57`. These do not restate R1–R12; they attack the places where an
implementation can satisfy every assertion in `test_asserted_not_proven.py` and
`test_asserted_not_proven_listing.py` and still be wrong in the one direction
this class cannot survive — **a count that lies**.

Why each group exists, in one line:

- **Anchoring.** the shared `PY_TEST_REF` and `JEST_TEST_REF`
  (`.github/scripts/fix_coverage_refs.py`, reached through `fix_coverage.load_refs`)
  are both `.search` patterns at their source. A validator that inherits that habit
  accepts prose with a pointer buried in it, and AC12(b)'s refusal — the bar the
  whole enumeration rests on — silently stops holding. Both branches are anchored,
  or the hole reopens on whichever spelling was left alone.
- **Escaping the checkout.** `closable` is computed by opening the owed pointer
  under `repo_root`. A pointer with `..` or a leading `/` reads a file outside the
  tree, so a claim can be made `closable` by a file nobody reviewed.
- **Boundaries.** "Exceeded by measured load" is a strict comparison. Equal-to,
  zero, negative and non-finite are the four values that close a ceiling for free
  under the three most likely mis-codings.
- **Identity.** The count is over distinct claim identities, and identity is a
  slug. Two distinct statements that slug alike, or two long statements truncated
  to the same prefix, silently become one member — the count lies downward.
- **Counting under amendment.** Every count is over identities, never rows. A
  reader that applies the cap to *rows* passes the 250-unamended-claims test and
  under-reports the moment anything is amended.
- **Ordering before the cap.** `closable` first is the answer to the question.
  Sorting after a `LIMIT` drops exactly the members the operator came for.
- **Double-fire.** AC12(g) names the write *and* the close tool as idempotent.
  Only the write is pinned next door.
- **Determinism.** A count that is the feature must be the same count twice.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest import mock

import pytest
from loregarden.models.domain import (
    AssertedClaimStatus,
    AssertedNotProvenKind,
    ClaimOutcome,
    Ticket,
    TicketState,
)
from loregarden.services.asserted_not_proven import listing
from loregarden.services.asserted_not_proven.listing import open_claims, owed_test_resolves
from loregarden.services.asserted_not_proven.record import (
    amend_claim,
    claim_slug,
    close_claim,
    record_measurement,
    register_claim,
)
from loregarden.services.asserted_not_proven.schemas import parse_claim
from loregarden.services.tickets.ticket_documents import MAX_ARTIFACT_LIST_LIMIT
from sqlmodel import Session
from tests.asserted_not_proven_helpers import (
    BEHAVIOUR_CLAIM,
    CODE_SITE_CLAIM,
    DOCUMENT_DEFECT_CLAIM,
    DRAFTED_DEFAULT_CLAIM,
    JEST_OWED,
    claim_values,
    git,
    jest_pointer,
    land_owed_jest_test,
    land_owed_test,
    listed_members,
    make_ticket,
    # Fixtures, discovered by pytest once they are in this namespace. They live
    # in the helpers so the suites cannot drift apart on the checkout their
    # answers are measured against.
    repo_fixture,  # noqa: F401
    ticket_fixture,  # noqa: F401
    workspace_fixture,  # noqa: F401
)


def _list(db_session, workspace, repo, **kwargs) -> dict:
    return open_claims(db_session, workspace_slug=workspace.slug, repo_root=repo, **kwargs)


def _refusal(values: dict) -> str:
    with pytest.raises(ValueError) as excinfo:
        parse_claim(values)
    return str(excinfo.value)


# =========================================================================== #
# ANCHORING — a pointer buried in prose is still prose (R2.3, AC12(b))
# =========================================================================== #


@pytest.mark.parametrize(
    "owed",
    [
        "a test proving the lock holds: server/tests/test_x.py::test_y, eventually",
        "server/tests/test_x.py::test_y is what this owes",
        "TODO server/tests/test_x.py::test_y",
        "see server/tests/test_x.py::test_y (once someone writes it)",
    ],
    ids=["trailing-prose", "leading-pointer", "todo-prefix", "parenthesised"],
)
def test_prose_with_a_pointer_buried_in_it_is_still_prose(owed):
    """The shared `PY_TEST_REF` is a `.search` pattern at its source.

    A validator that reuses it verbatim with `.search` — the literal instruction
    in R2 was "reuse `FC._TEST_REF` verbatim", a symbol lg-carry-product-3010
    deleted in favour of the shared patterns — accepts every string here, and
    AC12(b)'s refusal stops holding without a single assertion going red. The
    pattern must be anchored at the service boundary, on both spellings.
    """
    assert _refusal(claim_values(owed_artifact=owed))


@pytest.mark.parametrize(
    "owed",
    [
        "the hot path is at server/loregarden/services/foo.py:412",
        "server/loregarden/services/foo.py:412 and also :500",
    ],
    ids=["leading-prose", "two-pointers"],
)
def test_the_code_site_form_is_anchored_too(owed):
    """R2.2's other half: the same hole, on the form a CODE_SITE member owes."""
    assert _refusal(claim_values(CODE_SITE_CLAIM, owed_artifact=owed))


@pytest.mark.parametrize(
    ("base", "owed"),
    [
        (BEHAVIOUR_CLAIM, "server/tests/test_x.py::test_y::test_z"),
        (BEHAVIOUR_CLAIM, "server/tests/test_x.txt::test_y"),
        (BEHAVIOUR_CLAIM, "server/tests/test_x.py::helper_y"),
        (BEHAVIOUR_CLAIM, "server/tests/test_x.py::"),
        (BEHAVIOUR_CLAIM, "::test_y"),
        (CODE_SITE_CLAIM, "server/loregarden/services/foo.py:412:9"),
        (CODE_SITE_CLAIM, "server/loregarden/services/foo.py:+5"),
        (CODE_SITE_CLAIM, "server/loregarden/services/foo.py: 5"),
        (CODE_SITE_CLAIM, "server/loregarden/services/foo.py:"),
        (CODE_SITE_CLAIM, "server/loregarden/services/foo.py:4.5"),
    ],
    ids=[
        "double-separator",
        "not-a-python-file",
        "not-a-test-name",
        "empty-test-name",
        "empty-path",
        "line-and-column",
        "signed-line",
        "spaced-line",
        "empty-line-number",
        "fractional-line",
    ],
)
def test_a_pointer_that_only_looks_resolvable_is_refused(base, owed):
    """R2.4's principle generalised: a pointer that resolves to nothing only
    looks resolvable, and the enumeration cannot act on it either way."""
    assert _refusal(claim_values(base, owed_artifact=owed))


@pytest.mark.parametrize(
    ("base", "owed"),
    [
        (BEHAVIOUR_CLAIM, "../../../other-repo/tests/test_x.py::test_y"),
        (BEHAVIOUR_CLAIM, "/tmp/evil/tests/test_x.py::test_y"),
        (BEHAVIOUR_CLAIM, "server/tests/../../../etc/test_x.py::test_y"),
        (CODE_SITE_CLAIM, "../../../etc/secrets.py:1"),
        (CODE_SITE_CLAIM, "/etc/secrets.py:1"),
    ],
    ids=["relative-escape", "absolute", "embedded-escape", "code-site-escape", "code-site-abs"],
)
def test_a_pointer_that_leaves_the_checkout_is_refused(base, owed):
    """`closable` is computed by opening the owed pointer under `repo_root`.

    A pointer carrying `..` or a leading `/` reads a file outside the tree, so a
    member can be made `closable` by a file nobody reviewed and no checkout
    contains. The pointer is resolvable *in this checkout* or it is not a
    pointer (R2, R5's checkout-dependence note).
    """
    assert _refusal(claim_values(base, owed_artifact=owed))


def test_surrounding_whitespace_is_stripped_not_refused():
    """`str_strip_whitespace=True` is on (R10's idempotency note depends on it),
    so a pasted pointer must normalise rather than fail the author."""
    claim = parse_claim(claim_values(owed_artifact="  server/tests/test_x.py::test_y  "))
    assert claim.owed_artifact == "server/tests/test_x.py::test_y"


# =========================================================================== #
# THE FALLBACK SUBSTRING, at its boundary (R3)
# =========================================================================== #


@pytest.mark.parametrize(
    "fallback",
    ["refuse every removal and report the cost — notbuilt", "not_built, fall back to the lock"],
    ids=["no-space", "underscored"],
)
def test_a_near_miss_of_the_not_built_literal_is_refused(fallback):
    """R3's check is a literal substring. A near miss must fail rather than
    pass: a reader scanning for "not built" would miss these too."""
    assert _refusal(claim_values(fallback=fallback))


def test_the_not_built_literal_alone_is_under_the_answer_floor():
    """R3.1 + `MIN_ANSWER`: "not built" is nine characters and names no
    alternative, so satisfying the substring must not satisfy the field."""
    assert _refusal(claim_values(fallback="not built"))


# =========================================================================== #
# THE CEILING COMPARISON, at its boundary (R5, R10.7)
# =========================================================================== #


def _code_site_with_measurement(db_session, ticket, value, unit="artifacts"):
    claim = parse_claim(claim_values(CODE_SITE_CLAIM))
    register_claim(db_session, ticket, claim)
    slug = claim_slug(claim.claim)
    record_measurement(db_session, ticket, slug, value=value, unit=unit)
    return slug


@pytest.mark.parametrize(
    "value", [500.0, 499.999, 0.0, -1.0], ids=["equal", "just-under", "zero", "negative"]
)
def test_a_measurement_that_does_not_exceed_the_ceiling_cannot_close_it(db_session, ticket, value):
    """R5: the rule is *exceeds* `ceiling_quantity`, a strict comparison.

    Equal-to is the value that separates `>` from `>=`, and zero and negative
    are what a failed or unstarted measurement produces. All four close the
    member for free under the three most likely mis-codings.
    """
    slug = _code_site_with_measurement(db_session, ticket, value)
    with pytest.raises(ValueError):
        close_claim(
            db_session,
            ticket,
            slug,
            outcome=ClaimOutcome.CEILING_REACHED,
            evidence="",
            dependent_document_answers={},
            evidence_exists=False,
        )


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
def test_a_non_finite_measurement_is_refused(db_session, ticket, value):
    """`nan > 500` is False and `inf > 500` is True, so one of these silently
    never closes and the other closes everything. Neither is a measurement."""
    claim = parse_claim(claim_values(CODE_SITE_CLAIM))
    register_claim(db_session, ticket, claim)
    with pytest.raises(ValueError):
        record_measurement(
            db_session, ticket, claim_slug(claim.claim), value=value, unit="artifacts"
        )


def test_a_nan_measurement_never_reads_as_closable(db_session, workspace, repo, ticket):
    """Belt and braces on the listing side: whatever the writer accepts, a
    member a reader cannot compare must stay `open`, never `closable`."""
    claim = parse_claim(claim_values(CODE_SITE_CLAIM))
    register_claim(db_session, ticket, claim)
    try:
        record_measurement(
            db_session, ticket, claim_slug(claim.claim), value=float("nan"), unit="artifacts"
        )
    except ValueError:
        return
    assert listed_members(_list(db_session, workspace, repo))[0]["status"] == "open"


# =========================================================================== #
# IDENTITY — the count is over slugs, so the slug must not collapse members
# =========================================================================== #


def _register_or_refuse(db_session, ticket, values):
    try:
        return register_claim(db_session, ticket, parse_claim(values))
    except ValueError:
        return None


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("the reaper keeps dirty checkouts", "The reaper keeps dirty checkouts!"),
        ("the reaper keeps dirty checkouts", "the  reaper  keeps  dirty  checkouts"),
        ("the reaper keeps dirty checkouts", "the reaper — keeps dirty checkouts"),
    ],
    ids=["case-and-punctuation", "repeated-spaces", "em-dash"],
)
def test_two_distinct_statements_never_silently_become_one_member(
    db_session, workspace, repo, ticket, first, second
):
    """Identity is `(ticket_id, slugified claim)`. Slugification folds case,
    punctuation and runs of whitespace, so these pairs collide.

    A colliding second write must either be refused or become its own member.
    What it must not do is return the first row's id with `amended: false` —
    that is a silent overwrite of a claim the operator believes is filed, and
    the count lies downward, which is the one direction it must not.
    """
    one = _register_or_refuse(db_session, ticket, claim_values(claim=first))
    assert one is not None
    two = _register_or_refuse(db_session, ticket, claim_values(claim=second))
    if two is None:
        return
    assert two.artifact_id != one.artifact_id, "a colliding claim silently overwrote the first"
    assert len(listed_members(_list(db_session, workspace, repo))) == 2


def test_two_long_statements_differing_only_at_the_end_stay_twomembers(
    db_session, workspace, repo, ticket
):
    """A slug truncated to a fixed prefix makes every long claim the same claim.

    Claim statements in this repo's own documents run to a sentence; truncation
    is the cheapest way to build the collision above and the hardest to notice,
    because the first write always looks correct.
    """
    stem = "the enumeration merges stored rows and scanned code sites " * 30
    one = _register_or_refuse(db_session, ticket, claim_values(claim=f"{stem} under load"))
    two = _register_or_refuse(db_session, ticket, claim_values(claim=f"{stem} under idle"))
    assert one is not None
    if two is None:
        return
    assert two.artifact_id != one.artifact_id
    assert len(listed_members(_list(db_session, workspace, repo))) == 2


def test_the_same_statement_on_two_tickets_is_twomembers(db_session, workspace, repo):
    """Identity is the pair. Two tickets can believe the same thing without
    proof, and collapsing them to one hides a ticket from its own debt."""
    first = make_ticket(db_session, workspace, number=1)
    second = make_ticket(db_session, workspace, number=2)
    register_claim(db_session, first, parse_claim(claim_values()))
    register_claim(db_session, second, parse_claim(claim_values()))

    members = listed_members(_list(db_session, workspace, repo))
    assert len(members) == 2
    assert {m["ticket_external_id"] for m in members} == {first.external_id, second.external_id}


# =========================================================================== #
# DOUBLE-FIRE — AC12(g) names the write AND the close tool
# =========================================================================== #


def test_a_superseded_payload_resent_after_an_amendment_is_not_a_no_op(db_session, ticket):
    """R10.1 compares against the **latest** stored payload.

    An implementation that compares against *any* stored revision treats a
    re-sent original as idempotent and quietly reverts nothing — the operator's
    correction is accepted, then lost on the next retry of the earlier call.
    """
    original = claim_values()
    register_claim(db_session, ticket, parse_claim(original))
    amend_claim(
        db_session,
        ticket,
        parse_claim(claim_values(qualifies_because="re-observed under a 20-way parallel push")),
        dependent_document_answers={},
    )
    third = amend_claim(db_session, ticket, parse_claim(original), dependent_document_answers={})
    assert third.amended is True, "a re-sent superseded payload is a change, not a no-op"


def test_closing_the_same_claim_twice_does_not_inflate_the_class(
    db_session, workspace, repo, ticket
):
    """AC12(g) verbatim: "the write and close tools are IDEMPOTENT on
    (ticket_id, claim)". Only the write half is pinned next door."""
    claim = parse_claim(claim_values())
    register_claim(db_session, ticket, claim)
    land_owed_test(repo, claim.owed_artifact)
    kwargs = {
        "outcome": ClaimOutcome.PROVEN,
        "evidence": claim.owed_artifact,
        "dependent_document_answers": {},
        "evidence_exists": True,
    }
    first = close_claim(db_session, ticket, claim_slug(claim.claim), **kwargs)
    second = close_claim(db_session, ticket, claim_slug(claim.claim), **kwargs)

    assert second.artifact_id == first.artifact_id
    response = _list(db_session, workspace, repo, status=AssertedClaimStatus.ALL)
    assert response["total"] == 1


def test_recording_the_same_measurement_twice_does_not_inflate_the_class(
    db_session, workspace, repo, ticket
):
    """A retried MCP call is the normal failure here, and a measurement is a
    write like any other."""
    claim = parse_claim(claim_values(CODE_SITE_CLAIM))
    register_claim(db_session, ticket, claim)
    slug = claim_slug(claim.claim)
    record_measurement(db_session, ticket, slug, value=612.0, unit="artifacts")
    record_measurement(db_session, ticket, slug, value=612.0, unit="artifacts")

    assert _list(db_session, workspace, repo, status=AssertedClaimStatus.ALL)["total"] == 1


def test_amending_one_claim_leaves_its_neighbour_untouched(db_session, workspace, repo, ticket):
    """Identity is per claim, not per ticket. An amendment keyed on the ticket
    alone rewrites whichever member happens to be newest."""
    first = parse_claim(claim_values(claim="the first unproven behaviour"))
    second = parse_claim(claim_values(claim="the second unproven behaviour"))
    register_claim(db_session, ticket, first)
    register_claim(db_session, ticket, second)
    amend_claim(
        db_session,
        ticket,
        parse_claim(
            claim_values(
                claim="the first unproven behaviour",
                qualifies_because="re-observed under a 20-way parallel push",
            )
        ),
        dependent_document_answers={},
    )

    reasons = {
        m["claim"]: m["qualifies_because"]
        for m in listed_members(_list(db_session, workspace, repo))
    }
    assert len(reasons) == 2
    assert reasons["the second unproven behaviour"] == BEHAVIOUR_CLAIM["qualifies_because"]


def test_two_sessions_racing_the_same_write_leave_one_member(
    db_session, workspace, repo, ticket, isolated_db
):
    """Two agents retrying the same MCP call is the live shape of double-fire.

    Whatever rows land, the *member* count is the feature, and it must be one.
    """
    register_claim(db_session, ticket, parse_claim(claim_values()))
    db_session.commit()

    with Session(isolated_db) as other:
        other_ticket = other.get(Ticket, ticket.id)
        try:
            register_claim(other, other_ticket, parse_claim(claim_values()))
        except ValueError:
            other.rollback()
        else:
            other.commit()

    db_session.expire_all()
    assert _list(db_session, workspace, repo)["total"] == 1


# =========================================================================== #
# COUNTING UNDER AMENDMENT — every count is over identities, never rows
# =========================================================================== #


def test_amendment_history_does_not_push_the_class_over_the_cap(db_session, workspace, repo):
    """R10's counting rule, where it actually breaks.

    110 claims amended once is 220 artifact rows against a 200-row cap. A reader
    that applies `MAX_ARTIFACT_LIST_LIMIT` to rows passes the 250-unamended-claims
    test next door and reports 110 members as truncated here — the count that is
    the feature, wrong, with `truncated: true` to make it look deliberate.
    """
    ticket = make_ticket(db_session, workspace, number=1)
    claims = 110
    for index in range(claims):
        register_claim(
            db_session, ticket, parse_claim(claim_values(claim=f"unproven behaviour {index}"))
        )
        amend_claim(
            db_session,
            ticket,
            parse_claim(
                claim_values(
                    claim=f"unproven behaviour {index}",
                    qualifies_because="re-observed under a 20-way parallel push",
                )
            ),
            dependent_document_answers={},
        )

    response = _list(db_session, workspace, repo)
    assert response["total"] == claims
    assert response["returned"] == claims
    assert response["truncated"] is False
    assert response["groups"][0]["count"] == claims


# =========================================================================== #
# THE CAP — ordering is applied before it, and it is global
# =========================================================================== #


def test_the_closable_member_survives_the_cap(db_session, workspace, repo):
    """R5.7 and R5.2 together, which is where the implementation can split them.

    A reader that runs `LIMIT 200` and sorts the page it got back passes both
    tests separately and drops the one member the operator came for. "Which of
    those can I close now?" is the question; a cap that eats the answer leaves
    the tool answering the half nobody asked.
    """
    ticket = make_ticket(db_session, workspace, number=1)
    for index in range(MAX_ARTIFACT_LIST_LIMIT + 20):
        register_claim(
            db_session,
            ticket,
            parse_claim(
                claim_values(
                    claim=f"unproven behaviour {index}",
                    owed_artifact=f"server/tests/test_owed.py::test_owed_{index}",
                )
            ),
        )
    # Made closable LAST, so insertion order puts it beyond the cap.
    closable = parse_claim(
        claim_values(
            claim="the proof for this one has landed",
            owed_artifact="server/tests/test_landed.py::test_landed_proof",
        )
    )
    register_claim(db_session, ticket, closable)
    land_owed_test(repo, closable.owed_artifact)

    members = listed_members(_list(db_session, workspace, repo))
    assert members[0]["status"] == "closable"
    assert members[0]["claim"] == "the proof for this one has landed"


def test_the_cap_is_global_across_the_groups(db_session, workspace, repo):
    """R5: `returned` is members actually in `groups`, and it never exceeds the
    cap. A per-group cap returns 400 members under a limit of 200."""
    ticket = make_ticket(db_session, workspace, number=1)
    per_kind = MAX_ARTIFACT_LIST_LIMIT - 50
    for index in range(per_kind):
        register_claim(
            db_session, ticket, parse_claim(claim_values(claim=f"unproven behaviour {index}"))
        )
        register_claim(
            db_session,
            ticket,
            parse_claim(
                claim_values(
                    CODE_SITE_CLAIM,
                    claim=f"a knowingly insufficient read number {index}",
                    owed_artifact=f"server/loregarden/services/foo.py:{index + 1}",
                )
            ),
        )

    response = _list(db_session, workspace, repo)
    assert response["total"] == per_kind * 2
    assert response["returned"] == MAX_ARTIFACT_LIST_LIMIT
    assert len(listed_members(response)) == MAX_ARTIFACT_LIST_LIMIT
    assert {g["member_kind"]: g["count"] for g in response["groups"]} == {
        "behaviour": per_kind,
        "code_site": per_kind,
    }


# =========================================================================== #
# THE FILTERS, and the empty response that still says what it read
# =========================================================================== #


def test_each_status_filter_narrows_to_exactly_its_ownmembers(db_session, workspace, repo):
    """R5.5's vocabulary is four values, and R5.1 pins only two of them."""
    ticket = make_ticket(db_session, workspace, number=1)
    closable = parse_claim(
        claim_values(
            claim="the proof for this one has landed",
            owed_artifact="server/tests/test_landed.py::test_landed_proof",
        )
    )
    register_claim(db_session, ticket, closable)
    land_owed_test(repo, closable.owed_artifact)

    plain = parse_claim(
        claim_values(
            claim="this one is plainly open", owed_artifact="server/tests/test_o.py::test_o"
        )
    )
    register_claim(db_session, ticket, plain)

    settled = parse_claim(
        claim_values(
            claim="this one is finished", owed_artifact="server/tests/test_s.py::test_settled"
        )
    )
    register_claim(db_session, ticket, settled)
    land_owed_test(repo, settled.owed_artifact)
    close_claim(
        db_session,
        ticket,
        claim_slug(settled.claim),
        outcome=ClaimOutcome.PROVEN,
        evidence=settled.owed_artifact,
        dependent_document_answers={},
        evidence_exists=True,
    )

    only_closable = listed_members(
        _list(db_session, workspace, repo, status=AssertedClaimStatus.CLOSABLE)
    )
    assert [m["claim"] for m in only_closable] == ["the proof for this one has landed"]

    only_settled = listed_members(
        _list(db_session, workspace, repo, status=AssertedClaimStatus.SETTLED)
    )
    assert [m["claim"] for m in only_settled] == ["this one is finished"]

    assert (
        len(listed_members(_list(db_session, workspace, repo, status=AssertedClaimStatus.ALL))) == 3
    )


def test_a_kind_filter_excludes_scanned_members_of_the_other_kind(db_session, workspace, repo):
    """R4.4. The scan only ever produces CODE_SITE members, so a BEHAVIOUR
    filter that still returns them is reporting a kind nobody asked for."""
    ticket = make_ticket(db_session, workspace, number=1)
    register_claim(db_session, ticket, parse_claim(claim_values()))
    (repo / "server" / "loregarden" / "services" / "scanned.py").write_text(
        "# ceiling: 500 tickets — upgrade: paginate the join and merge per page\nx = 1\n",
        encoding="utf-8",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "a marked site")

    members = listed_members(
        _list(db_session, workspace, repo, member_kind=AssertedNotProvenKind.BEHAVIOUR)
    )
    assert members, "the behaviour member should still be there"
    assert {m["member_kind"] for m in members} == {AssertedNotProvenKind.BEHAVIOUR.value}


def test_the_empty_response_still_says_how_much_of_the_tree_it_read(db_session, workspace, repo):
    """R5.3 spells the empty body as three keys; R7.1 says `scanned_files` is on
    **every** response. R7.1 wins, and this is why.

    `total == 0` with no `scanned_files` cannot be told apart from a scan that
    covered nothing — the zero-may-be-the-detector failure, on the one surface
    this ticket ships.
    """
    response = _list(db_session, workspace, repo)
    assert response["total"] == 0
    assert "scanned_files" in response
    assert "scan_truncated" in response
    assert response["question"]


# =========================================================================== #
# DETERMINISM — a count that is the feature is the same count twice
# =========================================================================== #


def test_the_same_question_asked_twice_gets_the_same_answer(db_session, workspace, repo):
    """Ordering within a bucket must be total, not incidental. A response that
    reshuffles between calls makes every operator comparison a false diff."""
    ticket = make_ticket(db_session, workspace, number=1)
    for index in range(12):
        register_claim(
            db_session,
            ticket,
            parse_claim(
                claim_values(
                    claim=f"unproven behaviour {index}",
                    owed_artifact=f"server/tests/test_owed.py::test_owed_{index}",
                )
            ),
        )
        register_claim(
            db_session,
            ticket,
            parse_claim(
                claim_values(
                    CODE_SITE_CLAIM,
                    claim=f"a knowingly insufficient read {index}",
                    owed_artifact=f"server/loregarden/services/foo.py:{index + 1}",
                )
            ),
        )

    answers = [
        json.dumps(_list(db_session, workspace, repo, status=AssertedClaimStatus.ALL))
        for _ in range(3)
    ]
    assert answers[0] == answers[1] == answers[2]


# =========================================================================== #
# AC8 — the dependent-document refusal, at its edges
# =========================================================================== #


def test_an_answer_for_a_different_document_does_not_discharge_the_obligation(db_session, ticket):
    """AC8 is per document. A truthy answers mapping that happens to be
    non-empty must not be read as "answered"."""
    owed = "AGENTS.md §WHERE TO LOOK"
    register_claim(db_session, ticket, parse_claim(claim_values(dependent_documents=[owed])))
    with pytest.raises(ValueError) as excinfo:
        amend_claim(
            db_session,
            ticket,
            parse_claim(
                claim_values(
                    dependent_documents=[owed],
                    qualifies_because="re-observed under a 20-way parallel push",
                )
            ),
            dependent_document_answers={"CLAUDE.md §Anti-patterns": "the table now names it"},
        )
    assert owed in str(excinfo.value)


def test_a_ticket_answer_that_does_not_resolve_is_refused(db_session, ticket):
    """R10: the answer is "the edit that was made" or "a filed ticket external
    id **that resolves**". An id nobody can open is the same as no answer."""
    owed = "AGENTS.md §WHERE TO LOOK"
    register_claim(db_session, ticket, parse_claim(claim_values(dependent_documents=[owed])))
    with pytest.raises(ValueError):
        amend_claim(
            db_session,
            ticket,
            parse_claim(
                claim_values(
                    dependent_documents=[owed],
                    qualifies_because="re-observed under a 20-way parallel push",
                )
            ),
            dependent_document_answers={owed: "lg-no-such-ticket-99999"},
        )


def test_every_unanswered_document_is_named_not_only_the_first(db_session, ticket):
    """A refusal naming one of three costs the author three round trips."""
    owed = ["AGENTS.md §WHERE TO LOOK", "CLAUDE.md §Anti-patterns", "AGENTS.md §STRUCTURE"]
    register_claim(db_session, ticket, parse_claim(claim_values(dependent_documents=owed)))
    with pytest.raises(ValueError) as excinfo:
        amend_claim(
            db_session,
            ticket,
            parse_claim(
                claim_values(
                    dependent_documents=owed,
                    qualifies_because="re-observed under a 20-way parallel push",
                )
            ),
            dependent_document_answers={},
        )
    message = str(excinfo.value)
    assert all(document in message for document in owed)


# =========================================================================== #
# AC7 — the challenger is an artifact class, and backticks are not a bypass
# =========================================================================== #


@pytest.mark.parametrize(
    "challenger",
    ["`backend_implementer`", "the `backend_implementer` agent", "`test_breaker`"],
    ids=["backticked-agent", "agent-in-prose", "another-agent"],
)
def test_backticks_around_a_role_do_not_make_it_an_artifact_class(challenger):
    """R9.3 names two halves: the shape check AND an explicit refusal of any
    token in `agents.registry`. The shape check alone is satisfied by putting
    the role in backticks, which is the first thing an author will try."""
    assert _refusal(claim_values(DRAFTED_DEFAULT_CLAIM, challenger=challenger))


@pytest.mark.parametrize(
    "challenger", ["``", "`  `", "spec-review"], ids=["empty", "blank", "bare"]
)
def test_a_challenger_with_nothing_in_the_backticks_is_refused(challenger):
    """AC7 is verbatim that the challenger is a named artifact class."""
    assert _refusal(claim_values(DRAFTED_DEFAULT_CLAIM, challenger=challenger))


# =========================================================================== #
# A landed ticket's debt is never dropped (AC12 d)
# =========================================================================== #


def test_unpaid_after_landing_members_are_not_hidden_by_the_cap(db_session, workspace, repo):
    """AC12(d): "neither drop them nor list them indistinguishably". The cap is
    the third way to drop them, and it is the one no assertion next door covers.

    The live shape is the reason: 899 of 3,165 tickets are done, so at real
    volume the unpaid-after-landing members are the *majority* of a long list.
    """
    live = make_ticket(db_session, workspace, number=1, state=TicketState.IN_PROGRESS)
    landed = make_ticket(db_session, workspace, number=2, state=TicketState.DONE)
    for index in range(MAX_ARTIFACT_LIST_LIMIT + 20):
        register_claim(
            db_session,
            live,
            parse_claim(
                claim_values(
                    claim=f"unproven behaviour {index}",
                    owed_artifact=f"server/tests/test_owed.py::test_owed_{index}",
                )
            ),
        )
    register_claim(
        db_session,
        landed,
        parse_claim(
            claim_values(
                claim="this one shipped and its proof never did",
                owed_artifact="server/tests/test_never.py::test_never_written",
            )
        ),
    )

    members = listed_members(_list(db_session, workspace, repo))
    assert members[0]["unpaid_after_landing"] is True
    assert members[0]["claim"] == "this one shipped and its proof never did"


# =========================================================================== #
# BOTH SPELLINGS, AND STILL CLOSABLE (lg-carry-product-3010 R7/R8)
#
# `schemas.py` carried a python-only `_TEST_REF`, so a document-shaped member
# whose owed test is a jest test could not be filed at all. Sharing
# lg-carry-product-1384's `PY_TEST_REF`/`JEST_TEST_REF` fixes the write — and
# on its own files claims that can NEVER be closed, because
# `listing.owed_test_resolves` asked `f"def {name}("` of the source. A jest
# pointer yields a name of `does x`, `def does x(` never appears, and the write
# succeeds while the failure arrives later, to whoever tries to close it.
#
# That is this ticket's inherited learning inverted: a rule LOOSENED where a
# value is written and not where it is USED fires on the wrong run. So both
# halves are pinned here, and (d) is the one that makes (a) honest.
# =========================================================================== #


_DOCUMENT_SHAPED_BASES = [
    (BEHAVIOUR_CLAIM, "behaviour"),
    (DRAFTED_DEFAULT_CLAIM, "drafted-default"),
    (DOCUMENT_DEFECT_CLAIM, "document-defect"),
]


@pytest.mark.parametrize(
    "base",
    [base for base, _ in _DOCUMENT_SHAPED_BASES],
    ids=[name for _, name in _DOCUMENT_SHAPED_BASES],
)
def test_a_jest_owed_artifact_is_accepted_on_every_document_shaped_kind(base):
    """R8(a). None of the three document-shaped kinds is python-specific.

    `BEHAVIOUR`, `DRAFTED_DEFAULT` and `DOCUMENT_DEFECT` owe "a checked-in
    test"; the ceiling fields are `CODE_SITE`-only (`_KIND_FIELDS`). Refusing a
    jest pointer on them was a fact about the parser, never about the kind.
    """
    claim = parse_claim(claim_values(base, owed_artifact=JEST_OWED))

    assert claim.owed_artifact == JEST_OWED


def test_the_python_spelling_is_still_accepted():
    """R8(a)'s other side: sharing the patterns must not trade one spelling for
    the other. Every stored member at HEAD carries a python pointer."""
    claim = parse_claim(claim_values(owed_artifact="server/tests/test_x.py::test_y"))

    assert claim.owed_artifact == "server/tests/test_x.py::test_y"


@pytest.mark.parametrize(
    "owed",
    [
        f"a test proving it: {JEST_OWED}, eventually",
        f"{JEST_OWED} is what this owes",
        f"TODO {JEST_OWED}",
        f"see {JEST_OWED} (once someone writes it)",
    ],
    ids=["trailing-prose", "leading-pointer", "todo-prefix", "parenthesised"],
)
def test_prose_with_a_jest_pointer_buried_in_it_is_still_prose(owed):
    """R8(b). The jest equivalents of the four strings above.

    `JEST_TEST_REF` is a `.search` pattern at its source, exactly as the python
    one is, so the anchoring this module pins has to be applied to BOTH
    branches. An implementation that `fullmatch`es python and `search`es jest
    passes every other assertion here and reopens AC12(b)'s hole on the new
    spelling alone.
    """
    assert _refusal(claim_values(owed_artifact=owed))


@pytest.mark.parametrize(
    "owed",
    [
        "client/src/components/__tests__/select.test.ts::not quoted",
        'client/src/components/__tests__/select.test.ts::"unterminated',
        'client/src/components/__tests__/select.ts::"a real name"',
        'client/src/components/__tests__/select.test.ts::""',
    ],
    ids=["unquoted", "unterminated", "not-a-test-file", "empty-name"],
)
def test_a_jest_pointer_that_only_looks_resolvable_is_refused(owed):
    """R8(b)'s corners, mirroring `test_a_pointer_that_only_looks_resolvable…`.

    `select.ts` is not a file jest's `testMatch` collects, so a pointer at one
    resolves to nothing however well formed it looks.
    """
    assert _refusal(claim_values(owed_artifact=owed))


@pytest.mark.parametrize(
    "owed",
    [JEST_OWED, "client/src/components/select.ts:412", "client/src/components/select.tsx:1"],
    ids=["a-jest-test", "a-ts-line", "a-tsx-line"],
)
def test_a_code_site_still_owes_a_marked_python_line(owed):
    """R8(c). `_CODE_SITE` stays python-only, deliberately: it points at a line
    carrying a `ceiling:` marker, and that marker gate reads python.

    This is the assertion that keeps the loosening scoped. A sweep that shares
    the test patterns and then widens `_CODE_SITE` "for symmetry" changes a
    different field, on a different kind, for no stated reason.
    """
    assert _refusal(claim_values(CODE_SITE_CLAIM, owed_artifact=owed))


def test_a_jest_owed_test_resolves_in_the_checkout(repo):
    """R8(d). The half that makes R8(a) honest rather than a trap.

    `owed_test_resolves` is python-only by construction at HEAD, and its only
    caller feeds `evidence_exists` into `record._closable_as`, which refuses a
    `PROVEN` outcome without resolving evidence. If the write is loosened and
    this is not, every jest claim filed is permanently unclosable.
    """
    land_owed_jest_test(repo, JEST_OWED)

    assert owed_test_resolves(repo, JEST_OWED) is True


def test_a_jest_pointer_naming_a_name_the_file_does_not_hold_does_not_resolve(repo):
    """R8(d)'s other direction, and the mutation that matters most.

    A file-exists check alone returns True here. It is the one direction this
    function must not be wrong in: a member reported `closable` on a test nobody
    wrote is a count that lies, and the operator acts on it.
    """
    land_owed_jest_test(repo, JEST_OWED)
    absent = jest_pointer("a name nobody wrote")

    assert owed_test_resolves(repo, absent) is False


def test_a_jest_pointer_at_a_file_the_checkout_does_not_have_does_not_resolve(repo):
    assert owed_test_resolves(repo, JEST_OWED) is False


def test_the_python_branch_still_asks_for_a_definition_not_a_substring(repo):
    """R7's explicit prohibition. `named_tests.named_test_exists` answers "is
    this name anywhere in the file", which is right for jest (the name is a
    string literal) and too weak for python.

    Delegating BOTH branches to it is the obvious simplification and it silently
    weakens the python side: a file merely MENTIONING `test_y` — in a comment, a
    parametrize list, an import — would make the member closable.
    """
    target = repo / "server" / "tests" / "test_mentions_only.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "# test_y is the test this module still owes\n"
        'NAMES = ["test_y"]\n'
        "def test_other():\n"
        "    assert True\n",
        encoding="utf-8",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "a file mentioning a test it does not define")

    assert owed_test_resolves(repo, "server/tests/test_mentions_only.py::test_y") is False


def test_a_jest_claim_reaches_closable_and_can_be_closed_as_proven(
    db_session, workspace, ticket, repo
):
    """R8(d) end to end, through the real seam rather than the resolver alone.

    `closable` is computed by `open_claims`, and `evidence_exists` is computed
    by `asserted_claims.py` from this same function before `close_claim` is
    called. Wiring the real resolver in — rather than passing `True` — is the
    only way this proves the chain a jest claim has to walk: filed, enumerated
    as closable, closed as PROVEN. The unit assertions above would all pass
    while this chain stayed broken.
    """
    claim = parse_claim(claim_values(owed_artifact=JEST_OWED))
    register_claim(db_session, ticket, claim)
    land_owed_jest_test(repo, JEST_OWED)

    members = listed_members(_list(db_session, workspace, repo, status=AssertedClaimStatus.ALL))
    assert [m["status"] for m in members] == [AssertedClaimStatus.CLOSABLE.value], members

    close_claim(
        db_session,
        ticket,
        claim_slug(claim.claim),
        outcome=ClaimOutcome.PROVEN,
        evidence=JEST_OWED,
        dependent_document_answers={},
        evidence_exists=owed_test_resolves(repo, JEST_OWED),
    )

    settled = listed_members(_list(db_session, workspace, repo, status=AssertedClaimStatus.SETTLED))
    assert [m["outcome"] for m in settled] == [ClaimOutcome.PROVEN.value], settled


# =========================================================================== #
# A POINTER MAY NOT LEAVE THE CHECKOUT — AT THE RESOLVER, NOT ONLY AT THE
# WRITE BOUNDARY (lg-carry-product-3010 R12)
#
# `schemas.escapes_checkout` guards `owed_artifact` where it is WRITTEN, for
# the reason the module docstring states. `owed_test_resolves` is reached by a
# second field (`asserted_claims.py:139`'s bare `evidence`) and had no guard at
# all, so the containment question was answered on one path and not on the one
# that opens the file.
#
# Measured at HEAD, before R12, all six of these returned True:
#
#     owed_test_resolves(repo, '<abs>/credentials::"wJalrXUtnFEMI"')     -> True
#     owed_test_resolves(repo, '../credentials::"wJalrXUtnFEMI"')        -> True
#     owed_test_resolves(repo, 'server/tests/linked/credentials::"…"')   -> True
#     …and the three pytest spellings of the same three escapes.
#
# The one-character variant of that name returned False, which is what makes it
# an oracle rather than a coincidence: the answer is read out of a file outside
# the tree. R7's loosening is what put an arbitrary file within reach of the
# jest branch, so the containment question belongs here now.
# =========================================================================== #


#: A string that exists only in a file OUTSIDE the checkout. The resolver
#: answering True about it is the resolver having read that file.
_ESCAPED_NAME = "wJalrXUtnFEMI"


@pytest.fixture(name="outside")
def outside_fixture(repo):
    """Readable files outside ``repo``, and a symlink from inside it to them.

    Three, deliberately. `credentials` is an arbitrary file — the real reach of
    the jest branch, which asks only whether a name appears in it. The other
    two are well-formed pointers of each spelling, so the agreement test below
    can ask the WRITE boundary about the same strings without its refusal
    coming from the pointer's shape instead of from containment.
    """
    outside = repo.parent
    (outside / "credentials").write_text(f"AWS_SECRET={_ESCAPED_NAME}\n", encoding="utf-8")
    (outside / "tests").mkdir(parents=True, exist_ok=True)
    (outside / "tests" / "test_leak.py").write_text(
        "def test_y():\n    assert True\n", encoding="utf-8"
    )
    (outside / "client").mkdir(parents=True, exist_ok=True)
    (outside / "client" / "leak.test.ts").write_text(
        f'it("{_ESCAPED_NAME}", () => {{}});\n', encoding="utf-8"
    )
    link = repo / "server" / "tests" / "linked"
    link.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(outside, link)
    return outside


#: How a pointer leaves the checkout. `symlink` is the one a textual rule
#: cannot see: it carries no `..` and no leading `/`, so only resolving the
#: path and comparing it to the resolved root catches it.
_ESCAPE_STEMS = {"absolute": None, "dot-dot": "..", "symlink": "server/tests/linked"}


def _escaping(repo: Path, outside: Path, shape: str, spelling: str) -> str:
    stem = str(outside) if shape == "absolute" else _ESCAPE_STEMS[shape]
    if spelling == "jest":
        return f'{stem}/credentials::"{_ESCAPED_NAME}"'
    return f"{stem}/tests/test_leak.py::test_y"


@pytest.mark.parametrize("shape", list(_ESCAPE_STEMS), ids=list(_ESCAPE_STEMS))
@pytest.mark.parametrize("spelling", ["pytest", "jest"])
def test_a_pointer_that_leaves_the_checkout_does_not_resolve(repo, outside, shape, spelling):
    """R12. Six pointers, three escapes by two spellings, all True at HEAD.

    Both spellings, parametrized rather than asserted once: the finding that
    produced R12 was written about the jest branch, and a containment check
    added to that branch alone leaves the python branch exactly as it was
    while every sentence of the report reads as answered.
    """
    assert owed_test_resolves(repo, _escaping(repo, outside, shape, spelling)) is False


@pytest.mark.parametrize("shape", list(_ESCAPE_STEMS), ids=list(_ESCAPE_STEMS))
@pytest.mark.parametrize("spelling", ["pytest", "jest"])
def test_an_escaping_pointer_is_refused_before_any_file_is_opened(repo, outside, shape, spelling):
    """R12's "before it opens anything", which the verdict alone cannot show.

    A resolver that reads the file and then throws the answer away returns
    False too, and passes the test above. It has still read a file the operator
    never authorised — which on this path is the whole defect, because the
    answer is a one-bit oracle over that file's contents. Both readers are
    replaced by a raise, so an implementation that opens first goes red with
    the reason named.
    """
    pointer = _escaping(repo, outside, shape, spelling)

    with (
        mock.patch.object(Path, "read_text", side_effect=AssertionError(f"opened {pointer!r}")),
        mock.patch.object(
            listing,
            "named_test_exists",
            side_effect=AssertionError(f"delegated {pointer!r} before checking containment"),
        ),
    ):
        assert owed_test_resolves(repo, pointer) is False


@pytest.mark.parametrize("shape", ["absolute", "dot-dot"], ids=["absolute", "dot-dot"])
@pytest.mark.parametrize("spelling", ["pytest", "jest"])
def test_the_resolver_refuses_what_the_write_boundary_already_refuses(
    repo, outside, shape, spelling
):
    """R12's "shared rather than written a second time", asked as behaviour.

    Both pointers here are well-formed test refs of their spelling and both
    name a file that really exists outside the checkout, so neither refusal can
    come from the pointer's shape. The write boundary refuses them today; the
    resolver must give the same answer about the same string, or there are two
    containment rules and the one that drifts is the one nobody is testing.
    """
    stem = str(outside) if shape == "absolute" else ".."
    pointer = (
        f'{stem}/client/leak.test.ts::"{_ESCAPED_NAME}"'
        if spelling == "jest"
        else f"{stem}/tests/test_leak.py::test_y"
    )

    assert _refusal(claim_values(owed_artifact=pointer))
    assert owed_test_resolves(repo, pointer) is False


def test_the_textual_containment_rule_has_exactly_one_definition():
    """R12 again: shared, not copied. A second spelling of `..`/leading-`/` in
    this package is the drift the test above can only catch once it has already
    happened on a case someone thought to parametrize."""
    package = Path(listing.__file__).parent
    sources = {module.name: module.read_text(encoding="utf-8") for module in package.glob("*.py")}
    spellers = sorted(
        name
        for name, text in sources.items()
        if 'startswith("/")' in text or '".." in' in text or "'..' in" in text
    )

    assert len(spellers) == 1, f"the containment rule is spelled in {spellers}; share one"
    assert "listing.py" not in spellers, (
        "the resolver carries its own copy of the write boundary's rule"
    )


@pytest.mark.parametrize("spelling", ["pytest", "jest"])
def test_a_contained_pointer_still_resolves(repo, spelling):
    """The over-refusal direction. `return False` satisfies every assertion
    above, and R7's whole point was that a jest claim must be closable."""
    if spelling == "jest":
        land_owed_jest_test(repo, JEST_OWED)
        assert owed_test_resolves(repo, JEST_OWED) is True
    else:
        land_owed_test(repo, "server/tests/test_x.py::test_y")
        assert owed_test_resolves(repo, "server/tests/test_x.py::test_y") is True


def test_a_filename_with_dots_in_it_is_not_an_escape(repo):
    """`..` is a path SEGMENT, never a substring — which is what
    `escapes_checkout` already says, by splitting on `/` before comparing. A
    resolver that asks `".." in pointer` refuses this file, and the member it
    belongs to can never be closed."""
    land_owed_test(repo, "server/tests/test_edge..case.py::test_y")

    assert owed_test_resolves(repo, "server/tests/test_edge..case.py::test_y") is True


def test_the_checkout_root_is_resolved_before_the_comparison(repo, tmp_path):
    """The half-fix that passes every escape test and refuses everything real.

    `(repo_root / relpath).resolve().is_relative_to(repo_root)` — the resolved
    target against the UNresolved root — is False for every pointer whenever
    the checkout is reached through a symlink, which is the ordinary case on
    macOS (`/tmp` and `/var` are symlinks) and for a worktree reached through
    one. R12 names `repo_root.resolve()` for this reason.
    """
    land_owed_test(repo, "server/tests/test_x.py::test_y")
    through_a_link = tmp_path / "ws-reached-through-a-link"
    os.symlink(repo, through_a_link)

    assert owed_test_resolves(through_a_link, "server/tests/test_x.py::test_y") is True


@pytest.mark.parametrize("pad", [" ", "\t"], ids=["space", "tab"])
def test_a_padded_absolute_pointer_does_not_sneak_past_the_containment_check(repo, outside, pad):
    """R12, defeated by one leading space, because two parsers read one string.

    `owed_test_resolves` asks the containment question about the RAW left half
    of the pointer, and the jest branch then hands the WHOLE pointer to
    `named_tests.split_test_id`, which `.strip()`s the path before opening it.
    `" /etc/passwd"` is not absolute to `escapes_checkout` and, joined to the
    root, resolves inside it — so both halves of `_within_checkout` pass — and
    is absolute again by the time the file is opened, where `root / "/abs"` is
    `/abs`. The answer is the same one-bit oracle R12 was written to close,
    over any file the server user can read.

    Containment must be asked about the path the reader will actually open:
    parse once, with `split_test_id`, and check that.
    """
    pointer = f'{pad}{outside}/credentials::"{_ESCAPED_NAME}"'

    assert owed_test_resolves(repo, pointer) is False


# --------------------------------------------------------------------------- #
# lg-carry-product-3191 — the leading-quote test made any file a one-bit
# substring oracle.
#
# `is_jest_test_id` selected the jest branch by asking whether the remainder
# after `::` merely STARTS with a quote, not by asking whether the pointer is
# a well-formed jest test id. Once a pointer stays inside the checkout (R12),
# that heuristic is the only gate left, and `named_tests.named_test_exists`
# answers "is this name anywhere in the file" for whatever file the pointer
# names — a dotfile, a path with no test-shaped extension, anything the
# server user can read. Selecting the branch by the same grammar the write
# boundary accepts (`fix_coverage.JEST_TEST_REF.fullmatch` /
# `.PY_TEST_REF.fullmatch`) closes it: neither pattern matches a non-test
# path, so no file is opened at all.
# --------------------------------------------------------------------------- #

#: Measured at HEAD before this ticket's fix: both resolved, and only the
#: second character told the two apart — the signature of a one-bit oracle.
_LEAKED_SECRET = "wJalrXUtnFEMI"


def _write_dotfile_secret(repo: Path, relpath: str = ".env") -> None:
    (repo / relpath).write_text(f"AWS_SECRET={_LEAKED_SECRET}\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"add {relpath}")


def test_a_dotfile_is_not_readable_through_the_leading_quote_oracle(repo):
    """The repro named in the ticket, verbatim.

    At HEAD, `.env::"wJalrXUtnFEMI"` resolved `True` and the one-character
    variant `.env::"wJalrXUtnFEMJ"` resolved `False`: the jest branch was
    answering "is this substring in this file", one bit per call. `.env`
    matches neither `JEST_TEST_REF` nor `PY_TEST_REF`, so after the fix
    neither variant resolves and the two answers agree.
    """
    _write_dotfile_secret(repo)

    assert owed_test_resolves(repo, f'.env::"{_LEAKED_SECRET}"') is False
    assert owed_test_resolves(repo, f'.env::"{_LEAKED_SECRET[:-1]}J"') is False


def test_a_path_with_no_test_shaped_extension_does_not_resolve(repo):
    """The oracle's reach was never jest files alone — any readable file. A
    path with no extension `JEST_TEST_REF`/`PY_TEST_REF` could ever accept
    must not be opened either."""
    (repo / "server" / "scripts" / "build").parent.mkdir(parents=True, exist_ok=True)
    (repo / "server" / "scripts" / "build").write_text(
        f"SECRET={_LEAKED_SECRET}\n", encoding="utf-8"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "add a no-extension file")

    assert owed_test_resolves(repo, f'server/scripts/build::"{_LEAKED_SECRET}"') is False


def test_a_pointer_whose_name_holds_no_quotes_does_not_resolve(repo):
    """The write boundary's jest grammar requires the name to be quoted; a
    pointer with no quotes at all is not jest-shaped and is not a python test
    id either, so it must resolve against nothing."""
    _write_dotfile_secret(repo)

    assert owed_test_resolves(repo, f".env::{_LEAKED_SECRET}") is False


def test_a_real_jest_pointer_still_resolves_after_the_narrowing(repo):
    """The fix must not become `return False`: a real jest pointer, at a real
    jest-shaped file, still resolves `True`."""
    land_owed_jest_test(repo, JEST_OWED)

    assert owed_test_resolves(repo, JEST_OWED) is True


#: Jest names the write boundary accepts whose spelling the narrowing could
#: plausibly have taken with it. The escape is the only two-character token in
#: `JEST_TEST_REF`'s name grammar, and the padding sits INSIDE the quotes,
#: where a resolver that strips the remainder before unquoting it loses it.
#: The `::` and `[` names are covered by lg-carry-product-3170's own cases
#: below, which assert the same direction.
_STILL_RESOLVABLE_JEST_NAMES = [
    r"renders a \"quoted\" label",
    "  padded on both sides  ",
]


@pytest.mark.parametrize(
    "name", _STILL_RESOLVABLE_JEST_NAMES, ids=["backslash-escape", "inner-padding"]
)
def test_a_jest_name_the_write_boundary_accepts_still_resolves_after_the_narrowing(repo, name):
    """The narrowing must refuse only what the write boundary refuses.

    Every string `JEST_TEST_REF` accepts can be a filed `owed_artifact`, so a
    narrowing that refuses one of them files claims that can never be closed —
    the inverse failure, and the quiet one, because it arrives later and to
    somebody else. These two spellings are the ones a plausible implementation
    drops: a resolver that unquotes by index loses the escape, and one that
    `.strip()`s the name rather than the remainder loses the padding and then
    searches the file for a string with its own padding gone.
    """
    owed = jest_pointer(name)
    land_owed_jest_test(repo, owed)

    assert owed_test_resolves(repo, owed) is True


@pytest.mark.parametrize(
    "pointer",
    [
        "a test proving it: server/tests/test_x.py::test_y, eventually",
        "TODO server/tests/test_x.py::test_y",
        "see server/tests/test_x.py::test_y (once someone writes it)",
        f"TODO {JEST_OWED}",
        f"{JEST_OWED} is what this owes",
    ],
    ids=[
        "pytest-trailing-prose",
        "pytest-todo-prefix",
        "pytest-parenthesised",
        "jest-todo-prefix",
        "jest-trailing-prose",
    ],
)
def test_prose_carrying_a_pointer_that_would_resolve_on_its_own_does_not_resolve(repo, pointer):
    """Break pass on "fullmatch, never search".

    `PY_TEST_REF` and `JEST_TEST_REF` are `.search` patterns at their source
    (`.github/scripts/fix_coverage_refs.py`), used that way by the fix-coverage
    scanner, which reads references OUT of prose. Borrowing them here with
    `.search` is therefore the natural mistake rather than a contrived one, and
    it is invisible to every other assertion in this section: the pointers both
    patterns refuse outright stay refused either way.

    Both files really exist and really hold their tests, so neither refusal can
    come from a missing file — the only thing separating these strings from the
    resolvable pointers inside them is the anchoring. Under `.search` the three
    pytest rows resolve True: the match's `path` group is the real file, it is
    inside the checkout, and it holds `def test_y(`. That is `_closable_as`
    reading a PROVEN outcome off a sentence an agent wrote about a test it has
    not written. The write boundary refuses all five
    (`test_prose_with_a_jest_pointer_buried_in_it_is_still_prose`); the
    resolver must give the same answer about the same string.
    """
    land_owed_test(repo, "server/tests/test_x.py::test_y")
    land_owed_jest_test(repo, JEST_OWED)

    assert owed_test_resolves(repo, pointer) is False


# --------------------------------------------------------------------------- #
# lg-carry-product-3170 — the caller with no run behind it.
#
# `split_test_id` applied both of pytest's trimming rules to every shape, so a
# jest name containing `[` or `::` was truncated and `named_test_exists` then
# matched the surviving fragment. `criterion_check` and `reject_tests` survive
# that because the jest command receives the UNTRUNCATED id and a genuinely
# absent test still fails at the run. `owed_test_resolves` has no run: it feeds
# `evidence_exists` through `asserted_claims.py` into `record._closable_as`,
# which is the only thing between a claim and a `PROVEN` outcome. So the weak
# check is the sole arbiter here, and it is asserted directly.
# --------------------------------------------------------------------------- #

#: A jest name carrying a `[`, and the one-word fragment the bracket rule left
#: of it. `renders` is in essentially every jest file.
_BRACKETED_NAME = "renders [draft] badge"
_SHARES_THE_BRACKET_PREFIX = "renders nothing at all"

#: A jest name carrying `::`, and a different test holding the fragment the
#: `::` rule left of it (`before`).
_DOUBLE_COLON_NAME = "measures ::after as well as ::before"
_SHARES_THE_COLON_FRAGMENT = "measures the before state"


@pytest.mark.parametrize(
    ("owed_name", "decoy_name"),
    [
        (_BRACKETED_NAME, _SHARES_THE_BRACKET_PREFIX),
        (_DOUBLE_COLON_NAME, _SHARES_THE_COLON_FRAGMENT),
    ],
    ids=["bracket", "double-colon"],
)
def test_a_jest_owed_test_is_not_resolved_by_a_different_test_sharing_its_truncated_fragment(
    repo, owed_name, decoy_name
):
    """lg-carry-product-3170 AC7, both rules, each with its own live stored rows.

    The checkout holds ONE jest test, and it is not the owed one — it is a
    different `it(...)` whose text contains the fragment the shared pytest rule
    truncated the owed name down to. At HEAD both cases answer True, so a claim
    whose `owed_artifact` names a bracketed or `::`-containing jest test closes
    as `PROVEN` against a file that does not hold it.

    A real file written by `land_owed_jest_test`, the way jest reads it, and a
    real git checkout — no parser is stubbed, because the defect IS the parser.
    """
    land_owed_jest_test(repo, jest_pointer(decoy_name))
    owed = jest_pointer(owed_name)

    assert owed_test_resolves(repo, owed) is False


@pytest.mark.parametrize(
    "owed_name",
    [_BRACKETED_NAME, _DOUBLE_COLON_NAME],
    ids=["bracket", "double-colon"],
)
def test_a_jest_owed_test_whose_exact_name_is_in_the_file_still_resolves(repo, owed_name):
    """AC7's other half, and what stops the fix being "answer False".

    The same two names, landed verbatim. Both must resolve, or every stored
    settlement and every owed claim naming such a test becomes unclosable —
    the silent failure in the opposite direction.
    """
    owed = jest_pointer(owed_name)
    land_owed_jest_test(repo, owed)

    assert owed_test_resolves(repo, owed) is True


def test_a_pytest_owed_test_is_unaffected_by_the_jest_branch(repo):
    """AC4's consequence here. The python branch asks `def {name}(`, so a
    branch that routes a pytest node id into the jest reading would ask the
    file for a bare `test_y` — which a comment or a parametrize list satisfies
    — and a branch that routes a jest id into the python reading would ask for
    `def renders [draft] badge(` and never close a legitimate claim.
    """
    land_owed_test(repo, "server/tests/test_x.py::test_y")

    assert owed_test_resolves(repo, "server/tests/test_x.py::test_y") is True
    assert owed_test_resolves(repo, "server/tests/test_x.py::test_absent") is False


def test_a_parametrized_pytest_id_does_not_resolve(repo):
    """lg-carry-product-3191: branch selection now mirrors the write boundary
    (`PY_TEST_REF.fullmatch`), which never accepted a `[case-1]` suffix either
    — no filed claim's `owed_artifact` can carry one. Before this ticket the
    bracket was stripped by `split_test_id` regardless of what the writer
    would accept, which is the two-readings shape this ticket's fix removes.
    """
    land_owed_test(repo, "server/tests/test_x.py::test_y")

    assert owed_test_resolves(repo, "server/tests/test_x.py::test_y[case-1]") is False



#: Jest pointers whose quoted part is nothing but quote characters: a pointer
#: ending in three double quotes, and one ending in a double quote then an
#: apostrophe. Every `.test.ts` file in any checkout contains a double quote,
#: and almost every one an apostrophe.
_QUOTES_ONLY_POINTERS = [
    "client/src/components/__tests__/select.test.ts::" + '"' * 3,
    "client/src/components/__tests__/select.test.ts::\"'",
]


@pytest.mark.parametrize("pointer", _QUOTES_ONLY_POINTERS, ids=["double", "single"])
def test_a_jest_pointer_naming_only_quote_characters_resolves_against_nothing(repo, pointer):
    r"""A degenerate jest pointer must not become a one-character oracle.

    `evidence` reaches `owed_test_resolves` from
    `operations/asserted_claims.py:247` as a bare agent-supplied string that
    never passed `schemas._owed_pointer`, and its answer is `evidence_exists`,
    which `record._closable_as` treats as the only thing between a claim and a
    `PROVEN` outcome. So a pointer whose quoted name is nothing but quote
    characters must not resolve. `split_test_id`'s jest branch drops the
    leading quote and `removesuffix`-es a trailing one, so a remainder of
    three double quotes parses to the one-character name `"`, and a double
    quote followed by an apostrophe parses to `'`. Both are present in
    essentially every file in the tree, so the claim closes as PROVEN against
    a file holding no such test. Before the jest branch existed both parsed to
    the empty string and `owed_test_resolves` refused them, so this is a
    regression, not a pre-existing corner.

    The name must be read by the grammar the write boundary already accepts
    (`fix_coverage_refs.JEST_TEST_REF`: one or more characters that are
    neither a quote, a backslash nor a newline, or a backslash escape, between
    the quotes), which rejects every quotes-only spelling while still
    accepting a name containing `[` or `::`.
    """
    land_owed_jest_test(repo, jest_pointer("renders nothing at all, doesn't it"))

    assert owed_test_resolves(repo, pointer) is False
