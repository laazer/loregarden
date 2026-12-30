"""R2 extractor and R10 reviewer-only tokens. R15 whole-sentence text."""

from __future__ import annotations

import pytest
from tests.agent_rules_support import extract_lines, reviewer_only
from tests.repo_paths import OWN_CHECKOUT_ROOT

FRONTMATTER = """---
description: A role
alwaysApply: false
---
"""


@pytest.mark.parametrize(
    "line, expected",
    [
        ("- Never write code.", "Never write code."),
        ("* Always say why.", "Always say why."),
        ("1. Do not guess.", "Do not guess."),
        ("- don't skip hooks.", "don't skip hooks."),
        ("- You must not invent ids.", "You must not invent ids."),
        ("- You must record the assumption.", "You must record the assumption."),
        ("- Agents shall not skip the gate.", "Agents shall not skip the gate."),
        ("Always name the ticket.", "Always name the ticket."),
        ("Never assume missing behavior.", "Never assume missing behavior."),
    ],
)
def test_extractor_keeps_obligation_and_prohibition_lines(line, expected):
    assert extract_lines(FRONTMATTER + line + "\n") == [expected]


@pytest.mark.parametrize(
    "source",
    [
        "# Never write a heading as a rule\n",
        "| Do not extract table cells | always |\n",
        "This paragraph says never but is not a list item.\n",
        "Read workflow_enforcement_v1.md before acting.\n",
    ],
)
def test_extractor_skips_headings_tables_and_unmarked_paragraphs(source):
    assert extract_lines(source) == []


def test_extractor_strips_yaml_frontmatter_before_matching():
    body = FRONTMATTER + "- Never write a report markdown file.\n"
    assert extract_lines(body) == ["Never write a report markdown file."]
    # A matcher that forgot to strip frontmatter would also keep nothing from
    # the YAML keys, but a body whose first line is `alwaysApply: false` must
    # not become a rule.
    assert "alwaysApply: false" not in extract_lines(body)


def test_extractor_does_not_treat_always_apply_frontmatter_as_a_rule():
    assert extract_lines(FRONTMATTER) == []


def test_reviewer_only_when_the_forbidden_act_is_a_judgment():
    assert reviewer_only("Never assume missing behavior.") is True
    assert reviewer_only("Do not guess.") is True
    assert reviewer_only("Never invent a ticket.") is True
    assert reviewer_only("You must not infer a path.") is True


def test_spec_named_judgment_lines_stay_reviewer_only_when_they_mention_a_run_or_slash():
    # R10 names triage's live "Never invent a ticket" line. `\brun\b` in "run id"
    # is not a command, and `/` in "ticket/agent" is not a file. Mutation: those
    # tokens make is_reviewer_only false, so Stopped by prints Nothing.
    assert (
        reviewer_only(
            "Never invent a ticket, agent, or run id. Reference only ids present in the snapshot above"
        )
        is True
    )
    assert reviewer_only("Do not invent ticket/agent ids. Look them up via MCP first.") is True
    assert (
        reviewer_only(
            "Do not assume you must preserve existing behaviour; the run context tells you whether you must."
        )
        is True
    )


def test_a_judgment_line_that_also_names_a_file_command_or_tool_is_not_reviewer_only():
    # Mutation: marking every unmatched line Needs a reviewer hides rules 3574 can check.
    assert reviewer_only("Never assume server/foo.py is unchanged.") is False
    assert reviewer_only("Do not guess; run pytest.") is False
    assert reviewer_only("Never invent a call to loregarden_get_ticket.") is False


def test_an_unmatched_prompt_line_a_later_check_could_match_is_not_reviewer_only():
    assert reviewer_only("Never write outside server/.") is False
    assert reviewer_only("Do not run git stash.") is False


def test_must_as_a_substring_is_not_an_obligation():
    # Mutation: matching `must` inside `mustard` stores a non-rule as a rule.
    assert extract_lines("- Check mustard jars.\n") == []
    assert extract_lines("- You must record the assumption.\n") == [
        "You must record the assumption."
    ]


# --- R15 whole-sentence rule text (criterion 9) ---

PREMISES_SENTENCE = (
    "The plan artifact's content must carry premises_checked, a list of "
    '{"claim", "checked", "holds", "correction"}: checked is where you looked '
    "(file:line, a command). The attach is refused without it."
)
MCP_STDIO_SENTENCE = (
    'Config uses "type": "stdio" or "type": "http" — never a bare url alone '
    "(Claude Code schema validation fails)."
)
NO_FABRICATION_SENTENCE = (
    "No fabrication — if memory_sqlite_path is null, report it; do not invent "
    "durable storage in the vault alone."
)
INDEPENDENT_SENTENCE = (
    "All tasks must be independent and executable once dependencies are satisfied."
)
REPO_ROOT_SENTENCE = (
    "Find the repository root with tests.repo_paths.REPO_ROOT, never "
    "Path(__file__).parents[N] "
    "(tests/test_repo_paths.py::test_no_test_finds_the_repo_root_by_depth)."
)
PROMPT_SOURCES = (
    "agent_context/agents/1_planner/planner_v1.md",
    "agent_context/agents/common_assets/loregarden_mcp_v1.md",
    "agent_context/agents/common_assets/memory_protocol_v1.md",
    "agent_context/agents/4_test_breaker/test_breaker_v1.md",
)


def _source(rel: str) -> str:
    return (OWN_CHECKOUT_ROOT / rel).read_text(encoding="utf-8")


def test_a_wrapped_list_item_is_one_whole_sentence():
    # R15 AC: a fixture whose list item wraps across two source lines extracts
    # one whole sentence. Mutation: storing the first physical line.
    source = "- The stored rule must carry the rest of\n  the wrapped clause before it is stored.\n"
    assert extract_lines(source) == [
        "The stored rule must carry the rest of the wrapped clause before it is stored."
    ]


def test_markdown_pairs_are_stripped_and_the_inner_words_stay():
    # R15 AC: **independent** and a backtick pair store the inner words.
    source = "- All tasks must be **independent** and call `fill_missing`.\n"
    assert extract_lines(source) == ["All tasks must be independent and call fill_missing."]


def test_an_always_opener_whose_obligation_is_only_on_the_continuation_is_kept():
    # R15 AC: join before the obligation match. Mutation: matching the opener
    # line alone stores "Always" or drops the item.
    source = "Always\n  keep the wrapped sentence together.\n"
    found = extract_lines(source)
    assert found == ["Always keep the wrapped sentence together."]


def test_a_never_opener_whose_obligation_is_only_on_the_continuation_is_kept():
    source = "Never\n  split a wrapped prohibition.\n"
    assert extract_lines(source) == ["Never split a wrapped prohibition."]


def test_bold_never_opener_is_stripped_before_the_starts_with_check():
    # R15 risk: stripping after the starts-with check skips `**Never** write`.
    assert extract_lines("**Never** write a report markdown file.\n") == [
        "Never write a report markdown file."
    ]


def test_a_blank_line_ends_a_wrapped_item():
    # Mutation: joining the next paragraph into the list item.
    source = "- Never write code.\n\nThis paragraph says must but is not a continuation.\n"
    assert extract_lines(source) == ["Never write code."]


def test_a_nested_list_item_is_its_own_rule_not_a_continuation():
    source = "- Parent rules must stay whole.\n  - Nested rules must not merge into the parent.\n"
    assert extract_lines(source) == [
        "Parent rules must stay whole.",
        "Nested rules must not merge into the parent.",
    ]


def test_a_heading_ends_a_wrapped_item():
    source = "- Never write code.\n# A heading that must not join\n"
    assert extract_lines(source) == ["Never write code."]


def test_a_fence_line_ends_a_wrapped_item():
    source = "- Never write code.\n```\nmust not join the fence body\n```\n"
    assert extract_lines(source) == ["Never write code."]


def test_unmarked_prose_that_is_not_a_continuation_is_still_skipped():
    assert extract_lines("This paragraph says never but is not a list item.\n") == []


def test_single_asterisks_underscores_and_links_are_not_stripped():
    # Out of scope: criterion 9 names ** pairs and backtick pairs only.
    source = "- Never use *italic* or _under_ or [docs](https://example.test).\n"
    assert extract_lines(source) == [
        "Never use *italic* or _under_ or [docs](https://example.test)."
    ]


def test_a_complete_item_with_no_terminal_period_is_kept_whole():
    # R15: a complete source item is a whole clause even with no period.
    assert extract_lines("- Do not approve partial evidence\n") == [
        "Do not approve partial evidence"
    ]


def test_live_planner_premises_item_is_the_joined_sentence():
    found = extract_lines(_source(PROMPT_SOURCES[0]))
    assert PREMISES_SENTENCE in found
    assert "The plan artifact's content must carry `premises_checked`, a list of" not in found
    assert not any(line.endswith("a list of") for line in found)


def test_live_planner_independent_item_strips_bold_markers():
    found = extract_lines(_source(PROMPT_SOURCES[0]))
    assert INDEPENDENT_SENTENCE in found
    assert (
        "All tasks must be **independent** and executable once dependencies are satisfied."
        not in found
    )


def test_live_mcp_stdio_item_is_the_joined_sentence():
    found = extract_lines(_source(PROMPT_SOURCES[1]))
    assert MCP_STDIO_SENTENCE in found
    assert not any(line.endswith("(Claude Code") for line in found)


def test_live_memory_no_fabrication_item_strips_markers_and_the_list_number():
    found = extract_lines(_source(PROMPT_SOURCES[2]))
    assert NO_FABRICATION_SENTENCE in found
    assert not any(line.startswith("6.") for line in found)


def test_live_test_breaker_repo_root_item_is_the_joined_sentence():
    found = extract_lines(_source(PROMPT_SOURCES[3]))
    assert REPO_ROOT_SENTENCE in found
    assert "Find the repository root with `tests.repo_paths.REPO_ROOT`, never" not in found


def test_named_live_prompt_extracts_show_neither_bold_nor_backtick_markers():
    # Criterion 9 class: no extracted prompt/embed row shows ** or a backtick.
    dirty = []
    for rel in PROMPT_SOURCES:
        for line in extract_lines(_source(rel)):
            if "**" in line or "`" in line:
                dirty.append((rel, line))
    assert dirty == []
