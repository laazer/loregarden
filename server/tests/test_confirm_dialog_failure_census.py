"""lg-carry-product-826 — a `ConfirmDialog` caller may not be its own only failure surface.

`ConfirmDialog`'s Cancel and close icon stay usable while the confirm is in
flight (this ticket's in-flight criterion, decided against the primitive's own
contract: Escape and the backdrop are the accidental dismissals held back, a
button a person presses is not). A caller that sets
`meta.suppressErrorToast` on the strength of the dialog's inline `errorText`
can therefore have its only failure renderer taken away before the request
answers — which is finding lg-carry-product-3278, and why
`ReferenceRepoDelete` and `ReferenceSourceDelete` came to report a dismissed
in-flight failure as a toast. `ReferenceRepoDelete` left with Ticket Studio;
`ReferenceSourceDelete` remains, and `AgentPromptReplaceDialog` does the same.

The amended criterion says *the class, not the instance*: both callers are
fixed, every call site is censused, and any other site whose only failure
surface is the dialog is fixed the same way. Nothing in the tree keeps that
true. Two callers' jest tests prove those two callers; a seventh caller added
next month with `suppressErrorToast` and no dismissal reporting reintroduces
the silent failure and turns nothing red. That is what this census is for.

It is a structural read of the source, so it states its own limits: it sees
whether a file that renders `<ConfirmDialog` and suppresses the error toast
also wires `useDismissedInFlightFailure`, not whether it wires it correctly.
Correctness per caller is the jest tests' job (`ReferenceLibraryTabDelete.adversarial`,
`useDismissedInFlightFailure.test.tsx`). Both failure modes are represented
below — a check that cannot report a bad caller is a vacuous pass, and one
that accuses a caller routing failures through `meta.errorTitle` is noise.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import pytest
from tests.repo_paths import OWN_CHECKOUT_ROOT

#: The call sites as censused for the amended criterion: five besides this
#: ticket's own new one in `TicketWaitingOn`, four since Ticket Studio's deletion
#: took `studio/ReferenceRepoDelete.tsx`, five again with Agent Studio's prompt
#: replacement (lg-agent-studio-3572). The finding said seven. Pinned so that
#: adding a caller is a deliberate act that reads this file first.
CENSUS = (
    "components/chat/UnpublishedChatDeleteDialog.tsx",
    "components/memory/DiscreditConfirmModal.tsx",
    "components/memory/ProposalsPanel.tsx",
    "components/memory/ReferenceSourceDelete.tsx",
    "components/studio/AgentPromptReplaceDialog.tsx",
    "components/waiting/TicketWaitingOn.tsx",
)

_RENDERS = "<ConfirmDialog"
_SUPPRESSES = "suppressErrorToast"
_REPORTS_DISMISSAL = "useDismissedInFlightFailure"
_READ = re.compile(r"\buseQuery\s*(?:<[^()]*>)?\(")


def without_reads(body: str) -> str:
    """``body`` with every ``useQuery(...)`` call removed.

    A dialog confirms a mutation, so only a mutation's failure can be dismissed
    away with it. A list read quieted in the same file draws its failure on the
    page, and counting it accused `ProposalsPanel`, whose mutation toasts. An
    unbalanced call is left in place: over-reporting is the safe direction.
    """
    kept, at = [], 0
    while match := _READ.search(body, at):
        depth, end = 1, match.end()
        while depth and end < len(body):
            depth += {"(": 1, ")": -1}.get(body[end], 0)
            end += 1
        if depth:
            break
        kept.append(body[at : match.start()])
        at = end
    return "".join(kept) + body[at:]


@dataclass(frozen=True)
class Caller:
    path: str
    suppresses: bool
    reports_dismissal: bool

    @property
    def is_its_own_only_surface(self) -> bool:
        """Its failure is rendered inline in a dialog that can be dismissed first."""
        return self.suppresses and not self.reports_dismissal


def census(src: Path) -> list[Caller]:
    """Every file under ``src`` that renders a `ConfirmDialog`, and how it reports a failure."""
    found: list[Caller] = []
    for path in sorted(src.rglob("*.tsx")):
        if "__tests__" in path.parts:
            continue
        body = path.read_text(encoding="utf-8")
        if _RENDERS not in body:
            continue
        found.append(
            Caller(
                path=path.relative_to(src).as_posix(),
                suppresses=_SUPPRESSES in without_reads(body),
                reports_dismissal=_REPORTS_DISMISSAL in body,
            )
        )
    return found


@pytest.fixture(name="client_src")
def client_src_fixture() -> Path:
    # The branch's own tree: these are files this branch changed, and reading
    # them through LOREGARDEN_REPO_ROOT would check the primary checkout.
    src = OWN_CHECKOUT_ROOT / "client" / "src"
    if not src.is_dir():
        pytest.skip(f"no client source at {src}")
    return src


def test_no_confirm_dialog_caller_is_its_own_only_failure_surface(client_src: Path) -> None:
    """The criterion's class claim: this is what a seventh caller trips."""
    offenders = [caller.path for caller in census(client_src) if caller.is_its_own_only_surface]
    assert offenders == [], (
        "these ConfirmDialog callers suppress the error toast and never report a "
        "failure that arrives after the dialog was dismissed mid-flight, so that "
        f"failure reaches nobody: {offenders}. Wire useDismissedInFlightFailure "
        "as ReferenceSourceDelete does, or drop meta.suppressErrorToast."
    )


def test_the_census_is_the_roster_the_criterion_settled(client_src: Path) -> None:
    """Five call sites besides `TicketWaitingOn`'s, not the finding's seven."""
    assert [caller.path for caller in census(client_src)] == list(CENSUS)
    assert len(CENSUS) - 1 == 5


def test_only_the_callers_that_report_a_dismissal_suppress(client_src: Path) -> None:
    """The permanent delete and the prompt replacement keep the failure inline."""
    suppressing = [caller.path for caller in census(client_src) if caller.suppresses]
    assert suppressing == [
        "components/memory/ReferenceSourceDelete.tsx",
        "components/studio/AgentPromptReplaceDialog.tsx",
    ]
    assert all(caller.reports_dismissal for caller in census(client_src) if caller.suppresses), (
        "a suppressing caller must report a dismissed in-flight failure"
    )


def test_the_census_reports_a_caller_that_keeps_its_failure_to_itself(tmp_path: Path) -> None:
    """A check that cannot fail is a vacuous pass, so the bad shape is driven here."""
    src = tmp_path / "src" / "components"
    src.mkdir(parents=True)
    (src / "Bad.tsx").write_text(
        "const m = useMutation({ meta: { suppressErrorToast: true } });\n"
        "return <ConfirmDialog errorText={describeError(m.error)} />;\n",
        encoding="utf-8",
    )

    [caller] = census(tmp_path / "src")

    assert caller.path == "components/Bad.tsx"
    assert caller.is_its_own_only_surface


def test_the_census_accuses_neither_a_toasting_caller_nor_a_migrated_one(tmp_path: Path) -> None:
    """The two shapes that are correct: `meta.errorTitle`, and the dismissal hook."""
    src = tmp_path / "src" / "components"
    src.mkdir(parents=True)
    (src / "Toasts.tsx").write_text(
        'const m = useMutation({ meta: { errorTitle: "Apply" } });\nreturn <ConfirmDialog />;\n',
        encoding="utf-8",
    )
    (src / "Migrated.tsx").write_text(
        "const d = useDismissedInFlightFailure('Delete');\n"
        "const m = useMutation({ meta: { suppressErrorToast: true } });\n"
        "return <ConfirmDialog />;\n",
        encoding="utf-8",
    )

    assert [caller.is_its_own_only_surface for caller in census(tmp_path / "src")] == [False, False]


@pytest.mark.parametrize(
    ("mutation_meta", "accused"),
    [('{ errorTitle: "Apply" }', False), ("{ suppressErrorToast: true }", True)],
)
def test_only_the_mutation_decides_when_the_file_also_quiets_a_read(
    tmp_path: Path, mutation_meta: str, accused: bool
) -> None:
    """A quieted read neither accuses its file nor hides a quieted mutation in it."""
    src = tmp_path / "src" / "components"
    src.mkdir(parents=True)
    (src / "Panel.tsx").write_text(
        "const q = useQuery<Row[]>({ queryFn: () => api.rows(slug), meta: { suppressErrorToast: true } });\n"
        f"const m = useMutation({{ meta: {mutation_meta} }});\n"
        "return <ConfirmDialog />;\n",
        encoding="utf-8",
    )

    [caller] = census(tmp_path / "src")

    assert caller.is_its_own_only_surface is accused


def test_a_file_that_renders_no_confirm_dialog_is_not_in_the_census(tmp_path: Path) -> None:
    """`suppressErrorToast` is widespread; only a dialog caller's failure can be dismissed away."""
    src = tmp_path / "src" / "components"
    src.mkdir(parents=True)
    (src / "Elsewhere.tsx").write_text(
        "const m = useMutation({ meta: { suppressErrorToast: true } });\nreturn <div />;\n",
        encoding="utf-8",
    )

    assert census(tmp_path / "src") == []
