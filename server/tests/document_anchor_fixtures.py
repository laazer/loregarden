"""Repositories, documents and anchorings for the document-anchor suite (lg-code-knowledge-1189).

Holds no tests. Every repository and every document a document-anchor test uses
is built here, in a fixture, never in a test body: `xfail` and the call phase
both swallow a broken setup, so setup that fails inside a test reads as a
healthy failure of the thing under test.

**The contract these fixtures fix.** Specification artifacts 3/8-8/8 name every
module, every enum member and every test name, but not every signature. Where a
signature was not named upstream, test-design fixes it here and the stage report
says so; if implement picks another spelling, these fixtures move with it and
the behaviour they pin does not:

    hashing.blob_hash(data: bytes) -> str                       (spec 4/8, named)
    hashing.body_hash(text: str) -> str                         (spec 4/8, named)
    citations.resolve(body, tracked_paths) -> Sequence[Citation] (spec 6/8; the
        return type was not named. A `Citation` carries `.token` as written in
        the body, `.resolution` (CitationResolution) and `.path`, the tracked
        path it resolved to or "" when it resolved to none.)
    citations.tracked_paths(repo_root) -> frozenset[str]         (not named
        upstream; freshness and reanchor both take a repo_root and must get the
        tracked set from somewhere, and `git ls-files` wants one seam.)
    freshness.state_for(session, artifact, repo_root) -> AnchorStatus
                                                                 (spec 5/8, named)
    reanchor.reanchor(session, artifact_id, *, repo_root, reason="",
        foreign_attested=False, actor="") -> AnchorStatus        (spec 7/8 named
        the parameters but not `repo_root`, which the call needs to re-derive the
        citation set and re-hash the files. Keyword-only here so the implementer
        may order them freely.)

Every call in this suite goes through a keyword-passing helper below rather than
spelling a positional signature in a test, so a signature change is one edit.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

import pytest
from loregarden.models.domain import Artifact, Ticket, WorkItemType
from loregarden.services.git.git_subprocess import run_git
from loregarden.services.tickets.document_delivery import DeliveryMode, DocumentDelivery
from loregarden.services.tickets.ticket_documents import write_document
from loregarden.services.tickets.ticket_service import TicketService
from loregarden.testing.factories import DEFAULT_CRITERIA
from sqlmodel import Session
from tests.repo_templates import from_template

# --------------------------------------------------------------------------
# Repository scaffolding. Used only by the fixtures below.
# --------------------------------------------------------------------------


def git(root: Path, *args: str, check: bool = True):
    """One git command in *root*, with git's repo-binding env vars scrubbed."""
    return run_git(list(args), cwd=root, check=check, capture_output=True, text=True)


def _write(root: Path, rel: str, body: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(body, encoding="utf-8", newline="\n")


def commit(root: Path, message: str) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD").stdout.strip()


#: The tracked tree every anchor test reasons about, shaped so that each of the
#: four citation resolutions is reachable from a SLASH-BEARING token — which is
#: what a citation is (spec 6/8). `pkg/widget.py` is citable verbatim (EXACT);
#: `server/pkg/config.py` is the tail-match of `pkg/config.py` and of nothing
#: else (SUFFIX_UNIQUE); the two `lib/helpers.ts` files share a two-segment tail,
#: which is the only thing that makes AMBIGUOUS reachable at all — and AMBIGUOUS
#: is the resolution no attestation clears.
TRACKED_FILES = {
    "pkg/widget.py": "def render():\n    return 1\n",
    "server/pkg/config.py": "PROVIDER = object()\n",
    "client/lib/helpers.ts": "export const one = 1;\n",
    "server/lib/helpers.ts": "export const two = 2;\n",
    "docs/notes.md": "Notes.\n",
}


#: The anchors `LOCAL_BODY` derives: one EXACT, one SUFFIX_UNIQUE.
LOCAL_ANCHORS = frozenset({"pkg/widget.py", "server/pkg/config.py"})


def _build_anchor_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Fixture")
    git(root, "config", "user.email", "fixture@example.com")
    git(root, "config", "commit.gpgsign", "false")
    for rel, body in TRACKED_FILES.items():
        _write(root, rel, body)
    commit(root, "feat: the tracked tree")


@pytest.fixture(name="anchor_repo")
def anchor_repo_fixture(tmp_path: Path) -> Path:
    """A committed checkout holding `TRACKED_FILES`, copied from a per-process template."""
    return from_template(tmp_path / "anchor-repo", "document-anchors", _build_anchor_repo)


# --------------------------------------------------------------------------
# Documents
# --------------------------------------------------------------------------

#: A body citing two tracked files and nothing else, so its anchor set is
#: exactly `LOCAL_ANCHORS` and it can reach FRESH. `pkg/config.py` is cited the
#: way a document actually cites one — from inside the package, not from the
#: repository root — which is the SUFFIX_UNIQUE case, 600 of the live corpus.
LOCAL_BODY = (
    "# Widget rendering\n\n"
    "The route parameter binds as a component input only because of the provider in "
    "`pkg/config.py`; remove it and the binding breaks.\n\n"
    "`pkg/widget.py` renders it.\n"
)

#: The same prose with one citation naming a file in a surveyed outside
#: repository. 5,616 of 6,635 live citations look like this (spec 6/8).
FOREIGN_BODY = LOCAL_BODY + "\nThe pattern comes from `graphify/hooks.py` in the reference.\n"

#: One token that tail-matches two tracked files: AMBIGUOUS, and no attestation
#: clears it — the remedy is editing the body to name the full path.
AMBIGUOUS_BODY = LOCAL_BODY + "\nSee `lib/helpers.ts` for the shared part.\n"

#: Cites no path at all: the modal's cites-nothing case and a zero-evidence path.
CITES_NOTHING_BODY = "# A document about nothing in particular\n\nNo path is named here.\n"


def make_ticket(session: Session, title: str = "Anchoring feature") -> Ticket:
    """A feature under a milestone: a feature with no parent is refused
    (`hierarchy_service._PARENTLESS_TYPES`), and the ancestor-document block
    walks a chain, so a one-ticket tree would not exercise it."""
    service = TicketService(session)
    milestone = service.create_ticket(
        workspace_slug="loregarden",
        title=f"{title} milestone",
        work_item_type=WorkItemType.MILESTONE,
    )
    return service.create_ticket(
        workspace_slug="loregarden",
        title=title,
        work_item_type=WorkItemType.FEATURE,
        acceptance_criteria=DEFAULT_CRITERIA,
        parent_ticket_id=milestone.id,
    )


def make_document(
    session: Session,
    ticket: Ticket,
    *,
    body: str = LOCAL_BODY,
    title: str = "Prior art — widget rendering",
    kind: str = "finding",
    inline: bool = True,
) -> Artifact:
    """One document version, written the way `loregarden_write_document` writes it.

    `inline` by default, because the read-path criterion is about a BODY being
    withheld and the stored default policy is a pointer, which carries no body at
    all — a pointer document would make every refusal assertion vacuously true.
    """
    delivery = DocumentDelivery(mode=DeliveryMode.INLINE if inline else DeliveryMode.POINTER)
    return write_document(
        session, ticket, title=title, body=body, kind=kind, delivery=delivery
    ).artifact


@pytest.fixture(name="anchor_ticket")
def anchor_ticket_fixture(db_session: Session) -> Ticket:
    return make_ticket(db_session)


@pytest.fixture(name="local_document")
def local_document_fixture(db_session: Session, anchor_ticket: Ticket) -> Artifact:
    """A document citing two tracked files, with no anchoring row yet."""
    return make_document(db_session, anchor_ticket, body=LOCAL_BODY)


# --------------------------------------------------------------------------
# The calls under test, each passed by keyword from one place.
# --------------------------------------------------------------------------


def state_of(session: Session, artifact: Artifact, repo_root: Path | None):
    from loregarden.services.document_anchors import freshness

    return freshness.state_for(session, artifact, repo_root)


def reanchor_document(
    session: Session,
    artifact_id: str,
    *,
    repo_root: Path,
    reason: str = "",
    foreign_attested: bool = False,
    actor: str = "operator",
):
    from loregarden.services.document_anchors import reanchor as reanchor_module

    return reanchor_module.reanchor(
        session,
        artifact_id,
        repo_root=repo_root,
        reason=reason,
        foreign_attested=foreign_attested,
        actor=actor,
    )


def resolve_citations(body: str, tracked: Iterable[str]):
    from loregarden.services.document_anchors import citations

    return citations.resolve(body, frozenset(tracked))


@pytest.fixture(name="fresh_document")
def fresh_document_fixture(db_session: Session, local_document: Artifact, anchor_repo: Path):
    """A document anchored through the real writer, so the fixture asserts nothing of its own.

    Built with `reanchor`, not with hand-written rows: a fixture that inserts the
    anchoring itself would still stand after the writer stopped working.
    """
    reanchor_document(db_session, local_document.id, repo_root=anchor_repo)
    return local_document
