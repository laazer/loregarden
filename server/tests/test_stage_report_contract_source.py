"""Every agent is given this control plane's stage-report contract.

The contract describes the report `stage_report` parses and `finding_bar`
judges, and both run from this checkout. A workspace's own copy used to win
when it had the section; blobert's predated the `findings` rules, so its
review agents never learned what a reject must carry and 22 of their rejects
were settled as passes. A workspace copy is now reported, never used.
"""

from __future__ import annotations

from pathlib import Path
from unittest import mock

import pytest
from loregarden.agents import mcp_context
from loregarden.agents.mcp_context import (
    STAGE_REPORT_SECTION_TITLE,
    WORKFLOW_ENFORCEMENT_DOC_REL,
    load_stage_report_contract_doc,
    resolve_stage_report_contract,
)
from loregarden.models.domain import ContractAudience


def _module(agent_context: Path, body: str | None) -> Path:
    """A workflow-enforcement module, with the section when ``body`` is given."""
    path = agent_context / WORKFLOW_ENFORCEMENT_DOC_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    divider = "-" * 30
    section = f"{divider}\n{STAGE_REPORT_SECTION_TITLE}\n{divider}\n{body}\n" if body else ""
    path.write_text(f"intro\n\n{section}", encoding="utf-8")
    return path


@pytest.fixture(name="shared")
def shared_fixture(tmp_path: Path):
    """This control plane's agent_context, holding a contract."""
    root = tmp_path / "control-plane"
    _module(root, "The control plane's report format.")
    with mock.patch.object(mcp_context.settings, "agent_context_dir", root):
        yield root


def test_a_workspace_with_its_own_section_is_still_given_the_control_planes(tmp_path, shared):
    """Blobert's case: a stale copy of the section must not reach the agent."""
    workspace = tmp_path / "workspace"
    own = _module(workspace, "A stale copy with no findings rules.")

    contract = resolve_stage_report_contract(workspace, audience=ContractAudience.JUDGING)

    assert contract.text == "The control plane's report format."
    assert contract.source == shared / WORKFLOW_ENFORCEMENT_DOC_REL
    assert contract.ignored_copy == own
    assert load_stage_report_contract_doc(workspace, audience=ContractAudience.JUDGING) == (
        "The control plane's report format."
    )


def test_a_workspace_without_the_section_has_no_ignored_copy(tmp_path, shared):
    workspace = tmp_path / "workspace"
    _module(workspace, None)

    contract = resolve_stage_report_contract(workspace, audience=ContractAudience.OTHER)

    assert contract.text == "The control plane's report format."
    assert contract.ignored_copy is None


def test_the_control_plane_is_never_its_own_ignored_copy(shared):
    contract = resolve_stage_report_contract(shared, audience=ContractAudience.OTHER)

    assert contract.text == "The control plane's report format."
    assert contract.ignored_copy is None


def test_a_control_plane_without_the_section_gives_an_empty_contract(tmp_path):
    empty = tmp_path / "control-plane"
    empty.mkdir()
    workspace = tmp_path / "workspace"
    _module(workspace, "The workspace's own format.")
    with mock.patch.object(mcp_context.settings, "agent_context_dir", empty):
        contract = resolve_stage_report_contract(workspace, audience=ContractAudience.OTHER)

    assert contract.text == ""
    assert contract.source is None
