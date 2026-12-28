"""Fixtures shared by the asserted-not-proven suites (spec `6d686e57`).

Two suites need the same well-formed claim and the same ticket: one pins the
record's validation and lifecycle, the other pins the enumeration and the PR
section. A second copy of this payload would drift, and a drifted copy still
passes its own assertions.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from loregarden.models.domain import (
    Artifact,
    Ticket,
    TicketState,
    WorkItemType,
    Workspace,
)
from sqlmodel import Session

#: A BEHAVIOUR claim with every required field answered. The owed artifact is a
#: resolvable `path.py::test_name`, as R2 requires of every document-shaped kind.
BEHAVIOUR_CLAIM: dict[str, Any] = {
    "claim": "the worktree reaper never removes a checkout with uncommitted work",
    "member_kind": "behaviour",
    "qualifies_because": "observed once while drafting; no checked-in test exercises it",
    "owed_artifact": "server/tests/test_worktree_lifecycle.py::test_reaper_keeps_dirty_checkouts",
    "fallback": "refuse every removal and report the cost to the operator — named, not built",
    "upstream_id": "lg-code-knowledge-1055",
    "citation": "WG §.lefthook/scripts/workspace-gates.sh:34",
}

#: A CODE_SITE claim: the owed artifact is the marked line, and the ceiling is
#: the quantity that lets the member be closed rather than only accumulate.
CODE_SITE_CLAIM: dict[str, Any] = {
    "claim": "the artifact listing loads every row of a ticket before it filters",
    "member_kind": "code_site",
    "qualifies_because": "a knowingly insufficient read, marked at the site with ceiling:",
    "owed_artifact": "server/loregarden/services/ticket_documents.py:196",
    "fallback": "page the read and merge per page — named, not built",
    "upstream_id": "lg-code-knowledge-1055",
    "citation": "TD §services/ticket_documents.py:196",
    "ceiling": "500 artifacts on one ticket",
    "ceiling_quantity": 500.0,
    "ceiling_unit": "artifacts",
    "upgrade_path": "paginate the read and merge per page",
}

#: A DRAFTED_DEFAULT claim: frozen, and challenged by an artifact class in
#: backticks, never by a role (AC7 is verbatim on that point).
DRAFTED_DEFAULT_CLAIM: dict[str, Any] = {
    "claim": "the enumerate cap of 200 members is the right ceiling for this class",
    "member_kind": "drafted_default",
    "qualifies_because": "a drafted number the parent does not pin; registered and frozen",
    "owed_artifact": "server/tests/test_asserted_not_proven_listing.py::test_the_cap_is_stated",
    "fallback": "raise the cap and paginate instead — named, not built",
    "upstream_id": "lg-code-knowledge-1055",
    "citation": "UXD §AC12(c)",
    "frozen": True,
    "challenger": "`spec-review`",
}

#: A DOCUMENT_DEFECT claim: a defect in a document this one depends on, routed
#: to a ticket rather than silently absorbed (AC9).
DOCUMENT_DEFECT_CLAIM: dict[str, Any] = {
    "claim": "the plan names the workspace-gate list CHECKERS; it is GATES",
    "member_kind": "document_defect",
    "qualifies_because": "a defect in a document this spec depends on, found while drafting",
    "owed_artifact": "server/tests/test_ceiling_marker_gate.py::test_the_gate_is_in_the_workspace_gates_list",
    "fallback": "read the list from the dispatcher at gate time — named, not built",
    "upstream_id": "lg-code-knowledge-1055",
    "citation": "PLAN §step 0",
    "routed_ticket": "lg-code-knowledge-1055",
}


def claim_values(base: dict[str, Any] | None = None, **overrides: Any) -> dict[str, Any]:
    """A copy of ``base`` (BEHAVIOUR by default) with ``overrides`` applied."""
    values = dict(base if base is not None else BEHAVIOUR_CLAIM)
    values.update(overrides)
    return values


def make_workspace(session: Session, repo_path: str) -> Workspace:
    workspace = Workspace(slug=f"anp-{uuid4().hex[:8]}", name="ANP", repo_path=repo_path)
    session.add(workspace)
    session.commit()
    session.refresh(workspace)
    return workspace


def make_ticket(
    session: Session,
    workspace: Workspace,
    *,
    title: str = "A capability that believes something without proof",
    state: TicketState = TicketState.IN_PROGRESS,
    number: int = 1,
) -> Ticket:
    ticket = Ticket(
        external_id=f"{workspace.slug}-{number}",
        ticket_number=number,
        workspace_id=workspace.id,
        title=title,
        work_item_type=WorkItemType.CAPABILITY,
        state=state,
    )
    session.add(ticket)
    session.commit()
    session.refresh(ticket)
    return ticket


def artifact_payload(session: Session, artifact_id: str) -> dict[str, Any]:
    artifact = session.get(Artifact, artifact_id)
    assert artifact is not None, f"no artifact {artifact_id}"
    return json.loads(artifact.content_json or "{}")


# --------------------------------------------------------------------------- #
# The git repository the listing suites need, because the code-site scan is
# bounded to git-tracked files (R7) and `closable` is computed from the
# checkout (R5). Shared so the two suites cannot drift apart on the fixture
# their answers are measured against.
# --------------------------------------------------------------------------- #

_SCRUBBED_ENV_KEYS = ("GIT_DIR", "GIT_WORK_TREE")


def git(repo: Path, *args: str) -> None:
    """Run git in ``repo`` with `GIT_DIR`/`GIT_WORK_TREE` scrubbed.

    Git exports an absolute `GIT_DIR` into hooks, and it beats `cwd`, so an
    unscrubbed call here operates on the pushing repository instead of the
    throwaway one.
    """
    env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED_ENV_KEYS}
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, env=env)


def build_repo(root: Path) -> Path:
    """A committed checkout shaped like this repo's own tree."""
    (root / "server" / "tests").mkdir(parents=True)
    (root / "server" / "loregarden" / "services").mkdir(parents=True)
    git(root, "init", "-q", ".")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "t")
    (root / "server" / "loregarden" / "services" / "ticket_documents.py").write_text(
        "MAX = 200\n", encoding="utf-8"
    )
    git(root, "add", "-A")
    git(root, "commit", "-qm", "base")
    return root


def land_owed_test(repo: Path, reference: str) -> None:
    """Make an owed `path.py::test_name` resolve in the checkout."""
    path, name = reference.split("::")
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(f"def {name}():\n    assert True\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"land {name}")


def listed_members(response: dict[str, Any]) -> list[dict[str, Any]]:
    """Every member in an `open_claims` response, in its rendered order."""
    return [member for group in response["groups"] for member in group["members"]]


@pytest.fixture(name="repo")
def repo_fixture(tmp_path) -> Path:
    return build_repo(tmp_path / "ws")


@pytest.fixture(name="workspace")
def workspace_fixture(db_session, repo):
    return make_workspace(db_session, str(repo))


@pytest.fixture(name="ticket")
def ticket_fixture(db_session, workspace):
    return make_ticket(db_session, workspace, number=1)


# --------------------------------------------------------------------------- #
# "This change ships no X" — measured against this ticket's own commits.
#
# R1.2 and R5.10 are both of the form "the change adds no file under <prefix>",
# and the obvious proxy — every path in `origin/main...HEAD` — is wrong on a
# branch that has merged an integration branch. This one carries
# lg-code-knowledge-299's `db/versions/code_signals.py` that way, and the
# migration assertion failed on a migration this ticket did not write.
#
# Attribution is fail-closed: a path counts against this change unless the
# commit that ADDED it positively names a different ticket.
# --------------------------------------------------------------------------- #

TICKET = "lg-code-knowledge-1055"
_TICKET_ID = re.compile(r"\b[a-z]{2,4}-[a-z-]+-\d+\b")


def _git_out(root: Path, *args: str) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k not in _SCRUBBED_ENV_KEYS}
    return subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, check=False, env=env
    )


def paths_this_change_adds(root: Path, prefixes: tuple[str, ...]) -> list[str] | None:
    """Branch-diff paths under ``prefixes`` this ticket's own commits added.

    ``None`` when there is no comparable ``origin/main`` to diff against, which
    the caller skips on — the same thing it did before, said once here.
    """
    changed = _git_out(root, "diff", "--name-only", "origin/main...HEAD")
    if changed.returncode != 0:
        return None
    candidates = [line for line in changed.stdout.split() if line.startswith(prefixes)]
    mine: list[str] = []
    for path in candidates:
        introduced = _git_out(
            root, "log", "--diff-filter=A", "--format=%s", "-1", "origin/main...HEAD", "--", path
        )
        others = {
            found for found in _TICKET_ID.findall(introduced.stdout.lower()) if found != TICKET
        }
        if introduced.returncode == 0 and others and TICKET not in introduced.stdout.lower():
            # Positively another ticket's: inherited through an integration merge.
            continue
        mine.append(path)
    return mine


def mark_a_code_site(repo: Path, relpath: str, *, line: str = "500 tickets") -> str:
    """Commit a file carrying one valid `ceiling:` marker; return its pointer.

    Per-test rather than in `build_repo`, deliberately. Marking the shared
    fixture was tried and measured: 26 landed tests go red, because the exact
    counts the adversarial suite exists to pin — "does the class count 1 or 2?"
    — all shift by one, as does `test_an_empty_class_is_not_a_failure`.
    Re-baselining 26 contract assertions to cover one filter is the wrong
    trade; a test that needs a scanned member available to leak asks for one.
    """
    pointer = _write_marked_site(repo, relpath, line)
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"a marked site in {relpath}")
    return pointer


def mark_code_sites(repo: Path, relpaths: list[str]) -> list[str]:
    """`mark_a_code_site` for many files in one commit; return their pointers.

    One commit, not one per file: 200 files at two git calls each put
    `test_a_ticket_filter_returns_only_that_tickets_members` over the slow-test
    ceiling on CI (5.36 s against 5.31 s, PR 1077).
    """
    pointers = [_write_marked_site(repo, relpath, "500 tickets") for relpath in relpaths]
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"{len(relpaths)} marked sites")
    return pointers


def _write_marked_site(repo: Path, relpath: str, line: str) -> str:
    target = repo / relpath
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        "def read():\n"
        f"    # ceiling: {line} — upgrade: paginate the join and merge per page\n"
        "    return 1\n",
        encoding="utf-8",
    )
    return f"{relpath}:2"


# --------------------------------------------------------------------------- #
# The jest half (lg-carry-product-3010 R7/R8). The owed artifact of a
# document-shaped member is a checked-in test, and a checked-in test is not
# necessarily a python one: `schemas.py` refused every jest pointer, while the
# closability resolver beside it could not have opened one anyway.
# --------------------------------------------------------------------------- #

#: A jest test's exact name, as jest itself takes it: a string, not an
#: identifier. Deliberately carrying spaces, which is what makes the quotes
#: part of the POINTER rather than decoration around a name.
JEST_TEST_NAME = "keeps a stored value while the options are still loading"
JEST_OWED = f'client/src/components/__tests__/select.test.ts::"{JEST_TEST_NAME}"'


def jest_pointer(name: str, relpath: str = "client/src/components/__tests__/select.test.ts") -> str:
    """A jest owed-artifact pointer naming ``name`` in ``relpath``."""
    return f'{relpath}::"{name}"'


def land_owed_jest_test(repo: Path, reference: str) -> None:
    """Make an owed `path.test.ts::"exact name"` resolve in the checkout.

    The file is written the way jest reads it — the name as the first argument
    to `it(...)` — rather than with the name on a line of its own, so a resolver
    that only works against a contrived layout does not pass.
    """
    path, _, quoted = reference.partition("::")
    name = quoted.strip().strip('"')
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        'import { render } from "@testing-library/react";\n\n'
        'describe("Select", () => {\n'
        f'  it("{name}", () => {{\n'
        "    render(null);\n"
        "  });\n"
        "});\n",
        encoding="utf-8",
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", f"land a jest test in {path}")
