"""The PR UX check: a PR touching a user-facing surface says what it is for."""

from __future__ import annotations

import importlib.util

import pytest
from tests.repo_paths import REPO_ROOT

_SCRIPT = REPO_ROOT / ".github" / "scripts" / "pr_ux_section_check.py"
_spec = importlib.util.spec_from_file_location("pr_ux_section_check", _SCRIPT)
check = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(check)

PAGE = ["client/src/pages/MemoryPage.tsx"]
TEMPLATE = (REPO_ROOT / ".github" / "pull_request_template.md").read_text()

FILLED = """## Summary
x

## User-facing surfaces
- **Question:** which tickets need me right now, and why?
- **Action:** each ticket links to its detail pane
- **Real data:** 138 findings on the sandbox; 53 on live tickets, grouped into 12 cards

## Verification
"""


@pytest.mark.parametrize(
    ("path", "surface"),
    [
        ("client/src/pages/MemoryPage.tsx", True),
        ("client/src/components/reader/Reader.css", True),
        ("client/src/components/__tests__/X.test.tsx", False),
        ("client/src/lib/monitorFindings.ts", False),
        ("server/loregarden/api/memory.py", False),
    ],
)
def test_what_counts_as_a_surface(path, surface):
    assert check.is_surface(path) is surface


def test_a_pr_with_no_surface_needs_no_section():
    assert check.problems("", ["server/loregarden/api/memory.py"]) == []


def test_a_filled_section_passes():
    assert check.problems(FILLED, PAGE) == []


def test_the_untouched_template_fails_every_field():
    found = check.problems(TEMPLATE, PAGE)

    assert len(found) == 3
    assert all("placeholder" in problem for problem in found)


def test_a_missing_section_fails():
    assert "no '## User-facing surfaces' section" in check.problems("## Summary\nx", PAGE)[0]


def test_real_data_needs_a_measured_number():
    body = FILLED.replace(
        "138 findings on the sandbox; 53 on live tickets, grouped into 12 cards",
        "looked great on the sandbox, much better",
    )

    [problem] = check.problems(body, PAGE)

    assert "no number" in problem


def test_a_commented_out_answer_does_not_count():
    body = FILLED.replace(
        "- **Action:** each ticket links to its detail pane",
        "<!-- - **Action:** each ticket links to its detail pane -->",
    )

    [problem] = check.problems(body, PAGE)

    assert "'Action'" in problem


def test_the_no_visible_change_waiver_needs_a_reason():
    ok = "## User-facing surfaces\n- **No user-visible change:** split the file; same DOM, same styles\n"
    thin = "## User-facing surfaces\n- **No user-visible change:** refactor\n"

    assert check.problems(ok, PAGE) == []
    assert "real reason" in check.problems(thin, PAGE)[0]


def test_the_cli_exits_non_zero_and_names_the_problem(tmp_path, capsys):
    body = tmp_path / "body.md"
    body.write_text(TEMPLATE)
    changed = tmp_path / "changed.txt"
    changed.write_text("client/src/pages/MemoryPage.tsx\nserver/x.py\n")

    assert check.main(["--body", str(body), "--changed", str(changed)]) == 1
    assert "::error::" in capsys.readouterr().out


def test_a_label_written_with_a_period_is_the_same_field():
    """`**Question.**` is the same answer as `**Question:**`, not a missing one."""
    assert check.problems(FILLED.replace(":**", ".**"), PAGE) == []


WRAPPED = """## Summary
x

## User-facing surfaces
**Question:** which items are waiting on a person, and on what work?

**Action:** it leads to the one press that moves the item — resolving the
attention item, taking the approval, or launching the instance.

**Real data:** read against the live control-plane database (read-only) while
writing this: 13 workspaces, 4,041 tickets, 9,300 agent runs and 13 pending
approvals. The largest case is the approval inbox at 13 pending items across
3 workspaces.

## Verification
"""


def test_an_answer_wrapped_over_several_lines_is_read_whole():
    """The number lands on a continuation line in every answer long enough to wrap."""
    assert check.problems(WRAPPED, PAGE) == []


def test_a_wrapped_answer_with_no_number_anywhere_still_fails():
    body = WRAPPED.replace("13 workspaces, 4,041 tickets, 9,300 agent runs and 13 pending\n", "")
    body = body.replace(
        "approvals. The largest case is the approval inbox at 13 pending items across\n3 workspaces.",
        "it all looked fine.",
    )
    found = check.problems(body, PAGE)
    assert len(found) == 1 and "no number in it" in found[0]


SUB_BULLETED = """## User-facing surfaces
- **Question:** which items are waiting on a person?
- **Action:** the one press that resolves the item
- **Real data:**
  - 13 workspaces, 4,041 tickets, 9,300 agent runs
  - **largest case:** 13 pending approvals across 3 workspaces
"""


def test_an_answer_written_as_sub_bullets_is_read_whole():
    """The first sub-bullet alone would be judged differently from the list."""
    assert check.problems(SUB_BULLETED, PAGE) == []
    first_only = SUB_BULLETED.replace(
        "13 workspaces, 4,041 tickets, 9,300 agent runs", "it looked fine"
    ).replace(
        "**largest case:** 13 pending approvals across 3 workspaces", "**largest case:** fine too"
    )
    found = check.problems(first_only, PAGE)
    assert len(found) == 1 and "no number in it" in found[0]


def test_a_bold_sub_bullet_does_not_truncate_the_field_it_belongs_to():
    fields = check._body_fields(check._section(SUB_BULLETED), (*check.FIELDS, check.WAIVER))
    assert "largest case" not in fields
    assert "13 pending approvals across 3 workspaces" in fields["real data"]


def test_one_answer_does_not_absorb_the_next_label():
    fields = check._body_fields(
        WRAPPED.split("## User-facing surfaces")[1], (*check.FIELDS, check.WAIVER)
    )
    assert "Action:" not in fields["question"]
    assert fields["action"].endswith("launching the instance.")
    assert fields["real data"].endswith("3 workspaces.")


def test_an_answer_stops_at_the_next_heading():
    fields = check._body_fields(check._section(WRAPPED), (*check.FIELDS, check.WAIVER))
    assert "Verification" not in fields["real data"]
