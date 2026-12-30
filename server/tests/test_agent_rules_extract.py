"""R2 extractor and R10 reviewer-only tokens."""

from __future__ import annotations

import pytest
from tests.agent_rules_support import extract_lines, reviewer_only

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
