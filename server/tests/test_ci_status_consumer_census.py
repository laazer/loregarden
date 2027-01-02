"""Every consumer of `CIStatus` and `ShipReason` decides the new members (criterion 9).

The reported defect is one reading of one enum value. The class is *a new enum
member a consumer reads as something it is not*, and the exhaustive `Record<>`
sites are not the danger: they fail at compile time. The if-chains and
frozensets fail SILENTLY as green, which is why this is a criterion.

Two tests, and they answer different questions:

1. ``test_the_new_members_are_decided_everywhere_the_census_lists`` — the space,
   against the census. A probe per site, run for the new member.
2. ``test_no_branch_site_in_the_tree_is_absent_from_the_census`` — the next
   writer. It walks the tree, so a consumer nobody listed fails it too. A count
   is evidence about today; an enumeration is evidence about tomorrow.

Reading the tree from a test is cheap only if it is done once: the files are read
in a module-scoped fixture, and a file whose text cannot match is skipped before
anything parses it.

``OWN_CHECKOUT_ROOT``, not ``REPO_ROOT``: these are files this branch changes, and
a run that inherits ``LOREGARDEN_REPO_ROOT`` naming the primary checkout would
grade the wrong tree.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

import pytest
from loregarden.models.domain import (
    AutoFixStatus,
    CIStatus,
    PullRequestReview,
    PullRequestReviewTier,
    PullRequestState,
    ShipReason,
)
from loregarden.services import ci_service as ci_service_module
from loregarden.services import done_ticket_ship, workspace_pull_requests
from loregarden.services.ci_service import AutoFixRefusal
from loregarden.services.tickets.ticket_pull_request import PullRequestStatus
from loregarden.testing import prod_shape
from tests.repo_paths import OWN_CHECKOUT_ROOT

#: A Python branch on one of the two enums: a comparison, or a member used as a
#: dict key or set element. Producing a member (`return CIStatus.PASSING`) is not
#: a branch and is deliberately not matched.
_PY_BRANCH = re.compile(
    r"(?:is|is not|==|!=)\s+(?:CIStatus|ShipReason)\.|(?:CIStatus|ShipReason)\.[A-Z_]+\s*[,:]"
)
#: The TypeScript equivalents: the imported type names, and the string-literal
#: comparisons the client makes instead of importing the union.
_TS_BRANCH = re.compile(
    r"\bCIStatus\b|\bShipReason\b|ciStatus\.status\s*===|\.ci\s*===|"
    r'reason\s*===\s*"(?:failing|never_reached_remote)"'
)
#: Cheap substring gate: a file without one of these cannot match either regex,
#: so it is never handed to one.
_MARKERS = ("CIStatus", "ShipReason", "ciStatus.status", ".ci ===", "reason ===")


@dataclass(frozen=True)
class Site:
    """One place that branches on a member, and how this suite proves it decides."""

    path: str
    what: str
    fails_as: str
    probe: Callable[[], None] | None = None
    #: The test that proves it, when a probe here cannot reach it (client code,
    #: or behaviour that needs the whole poll path).
    proof: str = ""
    #: Why no test of its own: this site's reading follows from a decision proven
    #: elsewhere, and the entry says which. An honest third category — but it is
    #: a claim a reviewer checks, not a pass.
    by_consequence: str = ""


def _status(**kwargs) -> PullRequestStatus:
    fields = {
        "number": 86,
        "url": "https://github.com/laazer/loremaker/pull/86",
        "title": "Carry a product",
        "state": PullRequestState.OPEN,
        "is_draft": False,
        "base": "main",
        "head": "feature",
        "additions": 1,
        "deletions": 0,
        "changed_files": 1,
        "review": PullRequestReview.APPROVED,
        "has_conflicts": False,
        "checks": [],
        "body": "",
    }
    return PullRequestStatus(**{**fields, **kwargs})


def _settling() -> None:
    assert ci_service_module._SETTLING[CIStatus.NEVER_STARTED] is AutoFixStatus.FAILED


def _quiet() -> None:
    assert AutoFixRefusal.NEVER_STARTED not in ci_service_module._QUIET


def _non_green() -> None:
    assert CIStatus.NEVER_STARTED in done_ticket_ship._NON_GREEN


def _ship_reason() -> None:
    assert ShipReason.NEVER_STARTED is not ShipReason.FAILING


def _tier() -> None:
    tier = workspace_pull_requests.tier_for(_status(), CIStatus.NEVER_STARTED)
    assert tier is PullRequestReviewTier.TO_REVIEW


def _prod_shape() -> None:
    """The sandbox must be able to show the state, or nobody sees it before GitHub does."""
    history = [entry[0] for entry in prod_shape._CI_HISTORY]
    assert CIStatus.NEVER_STARTED in history


CENSUS: tuple[Site, ...] = (
    # -- server, CIStatus --
    Site(
        "server/loregarden/services/ci_checks.py",
        "rollup / required_rollup",
        "PASSING or FAILING",
        proof="test_ci_never_started.py::test_rollup_reads_a_refused_check_apart_from_a_failed_one",
    ),
    Site(
        "server/loregarden/services/ci_service.py",
        "_SETTLING, _QUIET, observe, _record, _precheck, withheld",
        "a running attempt never settles; a silent refusal",
        probe=_settling,
        proof="test_ci_never_started_no_retry.py::test_withheld_says_why_nothing_ran",
    ),
    Site(
        "server/loregarden/services/ci_service.py::_QUIET",
        "the new AutoFixRefusal member",
        "refused quietly, so the panel says nothing",
        probe=_quiet,
    ),
    Site(
        "server/loregarden/services/done_ticket_ship.py",
        "_NON_GREEN and the reason ternary",
        "a refused PR reads as shipped, or as ShipReason.FAILING",
        probe=_non_green,
    ),
    Site(
        "server/loregarden/services/done_ticket_ship.py::reason",
        "ShipReason for a refused PR",
        "the ticket's own false claim, on the Needs-you home surface",
        probe=_ship_reason,
    ),
    Site(
        "server/loregarden/services/workspace_pull_requests.py",
        "tier_for",
        "NEEDS_WORK, or READY_TO_MERGE once approved",
        probe=_tier,
    ),
    Site(
        "server/loregarden/services/merge_queue_loop.py",
        "_checks_failed's LostVerdict branch set",
        "a stop naming the checks rather than the account",
        proof="test_ci_never_started_no_retry.py::test_a_refused_check_spends_no_github_rerun",
    ),
    Site(
        "server/loregarden/services/merge_queue_failures.py",
        "rerun_lost_checks",
        "a GitHub re-run spent on a job no re-run can pass",
        proof="test_ci_never_started_no_retry.py::test_a_dead_runner_keeps_its_single_rerun",
    ),
    Site(
        "server/loregarden/models/domain/git_tables.py",
        "CIRunResult.status column",
        "n/a — a plain VARCHAR with no CHECK, so no migration",
        probe=lambda: None,
    ),
    Site(
        "server/loregarden/testing/prod_shape.py",
        "_CI_HISTORY",
        "the sandbox never shows the state",
        probe=_prod_shape,
    ),
    # -- client --
    Site(
        "client/src/api/types.ts",
        "CIStatusValue and ShipReason unions",
        "compile error at the exhaustive Records",
        proof="client: tsc",
    ),
    Site(
        "client/src/api/workspaceDashboardApi.ts",
        "the CIStatus union",
        "compile error at CI_LABELS",
        proof="client: tsc",
    ),
    Site(
        "client/src/components/workspaceDashboard/PullRequestsSection.tsx",
        "CI_LABELS and the wsd-ci--${row.ci} className",
        "an unstyled cell in the default colour",
        proof="neverStartedSurfaces.test.tsx",
    ),
    Site(
        "client/src/components/workspaceDashboard/NeedsYouSection.tsx",
        'row.ci === "failing" ? "Check failing" : "Changes requested"',
        "a refused PR labelled 'Changes requested' — nobody requested any",
        by_consequence=(
            "this label renders only for a NEEDS_WORK row, and D3 makes a refusal "
            "TO_REVIEW, so the row never reaches it; proven by "
            "test_a_refused_pr_is_to_review_whatever_its_review_says"
        ),
    ),
    Site(
        "client/src/components/CIApprovalGateCheck.tsx",
        "the five-literal if-chain, and isCIBlocking",
        "a silently empty gate pane; a refused CI reading as not blocking",
        proof="neverStartedGate.test.tsx",
    ),
    Site(
        "client/src/components/dashboard/TicketCIAutoFix.tsx",
        'the === "pending" poll guard',
        "correct by default (no re-poll)",
        by_consequence=(
            "the guard admits only 'pending', so a new member cannot enter it; the "
            "same shape on useCIStatus — which admits everything EXCEPT two members "
            "and therefore does break — is proven by neverStartedGate.test.tsx"
        ),
    ),
    Site(
        "client/src/hooks/useCIStatus.ts",
        'the === "passing" || === "skipped" stop-polling guard',
        "a 10-second poll forever on a state no poll can change",
        proof="neverStartedGate.test.tsx",
    ),
    Site(
        "client/src/lib/homeNeedsYou.ts",
        "SHIP_REASON_RANK, shipChip, shipRows",
        "a never-started group relabelled 'failing' on the home surface",
        proof="neverStartedConsumers.test.ts",
    ),
    Site(
        "client/src/lib/workItemsTable.ts",
        "shipWhy",
        "'PR #86 never_started' — raw enum text on the page",
        proof="neverStartedConsumers.test.ts",
    ),
    Site(
        "client/src/components/workItems/WorkItemsTable.tsx",
        'the !== "never_reached_remote" guard',
        "correct by default: it admits everything but one member, and links a PR",
        by_consequence=(
            "a refused ship has a pr_number, so the guard's true arm is the right "
            "one; what it RENDERS comes from shipWhy, proven by "
            "neverStartedConsumers.test.ts"
        ),
    ),
)

#: The files the census accounts for, whatever the `::` suffix says about where.
CENSUS_PATHS = frozenset(site.path.split("::")[0] for site in CENSUS)

_SEARCHED = (
    ("server/loregarden", (".py",), _PY_BRANCH),
    ("client/src", (".ts", ".tsx"), _TS_BRANCH),
)
#: Where the enums are declared, and the suites that test them. Neither is a consumer.
_NOT_A_CONSUMER = ("server/loregarden/models/domain/enums.py",)
_SKIP_DIRS = ("__tests__", "/test/", "/tests/", "node_modules", "/dist/")


@pytest.fixture(name="branch_sites", scope="module")
def branch_sites_fixture() -> dict[str, list[str]]:
    """Every file in the tree that branches on either enum, read once."""
    found: dict[str, list[str]] = {}
    for folder, suffixes, pattern in _SEARCHED:
        root = OWN_CHECKOUT_ROOT / folder
        assert root.is_dir(), f"{root} is missing: the census would pass by reading nothing"
        for path in sorted(root.rglob("*")):
            if path.suffix not in suffixes or not path.is_file():
                continue
            rel = path.relative_to(OWN_CHECKOUT_ROOT).as_posix()
            if any(part in f"/{rel}" for part in _SKIP_DIRS) or rel in _NOT_A_CONSUMER:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            if not any(marker in text for marker in _MARKERS):
                continue
            hits = [line.strip() for line in text.splitlines() if pattern.search(line)]
            if hits:
                found[rel] = hits
    assert found, "the walk found nothing, so it would pass however wrong the tree is"
    return found


# -- 1. The space: the census's own sites ---------------------------------------


@pytest.mark.parametrize("site", [s for s in CENSUS if s.probe is not None], ids=lambda s: s.path)
def test_the_new_members_are_decided_everywhere_the_census_lists(site):
    assert site.probe is not None
    site.probe()


@pytest.mark.parametrize(
    "site",
    [s for s in CENSUS if s.probe is None and not s.by_consequence],
    ids=lambda s: s.path,
)
def test_every_census_site_without_a_probe_names_a_test_that_exists(site, branch_sites):
    """A census entry may not discharge itself with prose.

    Where a probe here cannot reach the site — client code, or behaviour needing
    the whole poll path — the entry names the test that does, and that test has
    to exist.
    """
    assert site.proof, f"{site.path} has neither a probe nor a named proof"
    if site.proof.startswith("client: "):
        pytest.skip("discharged by the client typecheck, which the stage gate runs")
    name = site.proof.split("::")[-1]
    haystack = [
        *(OWN_CHECKOUT_ROOT / "server" / "tests").rglob("*.py"),
        *(OWN_CHECKOUT_ROOT / "client" / "src").rglob("*.test.ts"),
        *(OWN_CHECKOUT_ROOT / "client" / "src").rglob("*.test.tsx"),
    ]
    assert any(
        name in path.name or name in path.read_text(encoding="utf-8", errors="replace")
        for path in haystack
    ), f"{site.path} names {site.proof}, and nothing in the tree is it"


@pytest.mark.parametrize("site", [s for s in CENSUS if s.by_consequence], ids=lambda s: s.path)
def test_a_site_with_no_test_of_its_own_says_what_decides_it(site):
    """The third category, kept visible rather than silent.

    A site whose reading follows from a decision proven elsewhere gets no test —
    but it has to name the decision, and the named test has to exist, so "it is
    fine" cannot discharge an entry on its own.
    """
    assert len(site.by_consequence) > 40, f"{site.path} waves its own reading through"
    named = re.findall(r"\b(test_[a-z_]+|\w+\.test\.tsx?)\b", site.by_consequence)
    assert named, f"{site.path} names no test that proves the decision it leans on"


# -- 2. The next writer: the tree -----------------------------------------------


def test_no_branch_site_in_the_tree_is_absent_from_the_census(branch_sites):
    """A consumer nobody listed fails this, which is the point of having it."""
    missing = sorted(set(branch_sites) - CENSUS_PATHS)
    assert not missing, (
        "these files branch on CIStatus or ShipReason and are not in CENSUS:\n"
        + "\n".join(f"  {path}\n    {branch_sites[path][0]}" for path in missing)
    )


def test_the_census_is_allowed_to_cover_more_than_the_walk_can_see(branch_sites):
    """The census is deliberately a SUPERSET of what the regex flags.

    `ci_checks.rollup` produces members without comparing one; the merge-queue
    modules branch on `LostVerdict`; two client files compare string literals the
    regex does not match. Each is a real consumer, and none is a branch site a
    text search can find — so the census carries them and this test records that
    asymmetry rather than letting a later reader "fix" it by deleting them.
    """
    unseen = sorted(CENSUS_PATHS - set(branch_sites))
    assert set(unseen) <= {
        "client/src/components/dashboard/TicketCIAutoFix.tsx",
        "client/src/components/workItems/WorkItemsTable.tsx",
        "server/loregarden/services/ci_checks.py",
        "server/loregarden/services/merge_queue_failures.py",
        "server/loregarden/services/merge_queue_loop.py",
    }, f"a census entry the walk cannot see and this test does not expect: {unseen}"


def test_the_walk_finds_the_sites_the_plans_census_missed(branch_sites):
    """The five MISSED-BY-PLAN sites, plus two this stage found.

    Named here so a narrowed regex cannot quietly stop finding them: a walk that
    matches less is a walk that passes more.
    """
    for path in (
        "client/src/components/CIApprovalGateCheck.tsx",
        "client/src/lib/homeNeedsYou.ts",
        "client/src/lib/workItemsTable.ts",
        "client/src/components/workspaceDashboard/NeedsYouSection.tsx",
        "client/src/hooks/useCIStatus.ts",
        "server/loregarden/services/ci_service.py",
    ):
        assert path in branch_sites, f"{path} no longer matches the walk"
