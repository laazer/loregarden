"""`loregarden_check_organization` — the on-demand organization gate.

One tool covers reading a workspace and rewriting that workspace's git hooks, so
the interesting part is that approval policy follows the *action*, not the tool
name: a read auto-approves, the write that edits another repo does not.
"""

import json
import subprocess
from unittest import mock

import pytest
from loregarden.agents.executors.tool_auto_approve import is_auto_approved_mcp_tool
from loregarden.mcp.tool_ids import AUTO_APPROVED_MCP_TOOLS, McpTool
from loregarden.mcp.tools import TOOL_DEFINITIONS
from loregarden.models.domain import Workspace
from loregarden.services import organization_gate_service as service
from loregarden.services.organization_gate_service import (
    CheckerResult,
    OrganizationAction,
    OrganizationScope,
    UnknownWorkspaceError,
    run_organization_gate,
    workspace_for_slug,
)

_TOOL = f"mcp__loregarden__{McpTool.CHECK_ORGANIZATION.value}"


def _workspace() -> Workspace:
    return Workspace(slug="demo", name="Demo", repo_path="/tmp/demo")


# --------------------------------------------------------------------------- #
# registration
# --------------------------------------------------------------------------- #


def test_tool_is_registered_with_a_schema():
    definition = next(t for t in TOOL_DEFINITIONS if t["name"] == McpTool.CHECK_ORGANIZATION)
    schema = definition["inputSchema"]
    assert schema["required"] == ["workspace_slug"]
    assert set(schema["properties"]["action"]["enum"]) == {a.value for a in OrganizationAction}
    assert set(schema["properties"]["scope"]["enum"]) == {s.value for s in OrganizationScope}


def test_tool_is_not_in_the_name_only_auto_approve_set():
    # Being listed there would auto-approve install_hooks along with the reads.
    assert McpTool.CHECK_ORGANIZATION not in AUTO_APPROVED_MCP_TOOLS


# --------------------------------------------------------------------------- #
# approval policy follows the action
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("action", ["check", "hooks_status"])
def test_read_only_actions_auto_approve(action):
    assert is_auto_approved_mcp_tool(_TOOL, {"action": action}) is True


def test_installing_hooks_needs_approval():
    assert is_auto_approved_mcp_tool(_TOOL, {"action": "install_hooks"}) is False


def test_omitted_action_is_the_read_only_default():
    assert is_auto_approved_mcp_tool(_TOOL, {}) is True


def test_absent_tool_input_refuses_rather_than_assuming_the_default():
    assert is_auto_approved_mcp_tool(_TOOL) is False


def test_unknown_action_refuses():
    assert is_auto_approved_mcp_tool(_TOOL, {"action": "nonsense"}) is False


def test_other_tools_are_unaffected():
    assert is_auto_approved_mcp_tool("mcp__loregarden__loregarden_get_ticket") is True
    assert is_auto_approved_mcp_tool("mcp__loregarden__loregarden_complete_stage") is False


# --------------------------------------------------------------------------- #
# what the tool reports
# --------------------------------------------------------------------------- #


def test_check_runs_both_checkers_and_sums_findings():
    with mock.patch.object(
        service,
        "check_workspace",
        return_value=[
            CheckerResult("python", ok=False, findings=["a.py:1: bad", "a.py:2: worse"]),
            CheckerResult("typescript", ok=True),
        ],
    ):
        report = run_organization_gate(_workspace(), OrganizationAction.CHECK)
    payload = report.as_payload()
    assert payload["ok"] is False
    assert payload["finding_count"] == 2
    assert [r["checker"] for r in payload["results"]] == ["python", "typescript"]


def test_clean_workspace_reports_ok():
    with mock.patch.object(
        service,
        "check_workspace",
        return_value=[CheckerResult("python", ok=True), CheckerResult("typescript", ok=True)],
    ):
        report = run_organization_gate(_workspace(), OrganizationAction.CHECK)
    assert report.ok is True
    assert report.as_payload()["finding_count"] == 0


def test_hooks_status_does_not_install():
    with mock.patch.object(service, "hooks_result") as hooks:
        hooks.return_value = CheckerResult("hooks", ok=False, message="missing")
        run_organization_gate(_workspace(), OrganizationAction.HOOKS_STATUS)
    assert hooks.call_args.kwargs["install"] is False


def test_install_hooks_installs():
    with mock.patch.object(service, "hooks_result") as hooks:
        hooks.return_value = CheckerResult("hooks", ok=True, message="installed")
        run_organization_gate(_workspace(), OrganizationAction.INSTALL_HOOKS)
    assert hooks.call_args.kwargs["install"] is True


def test_findings_are_parsed_from_checker_output():
    completed = mock.Mock(
        returncode=1, stdout=" - a.py:1: bad\nheader line\n - b.py:2: worse\n", stderr=""
    )
    with mock.patch.object(service, "_run", return_value=completed):
        result = service._checker_result("python", ["true"])
    assert result.findings == ["a.py:1: bad", "b.py:2: worse"]
    assert result.ok is False


def test_findings_are_read_in_every_shape_the_gates_print_them():
    """The silent-except and ceiling-marker gates print `   <path>:<line>: <why>`,
    and the TypeScript gates print ` - <finding>` on stderr. Unread, a failing
    gate had no findings, so a merge turn could not be narrowed to its own lines."""
    completed = mock.Mock(
        returncode=1,
        stdout=(
            "gate: ❌ Silently caught exception:\n"
            "   A broad catch with an inert body reports success the code never had.\n"
            "\n"
            "   /t/a.py:4: `Exception` returns a value indistinguishable from success\n"
            "    except OSError:  # silent-ok: an example in the help text\n"
        ),
        stderr="gate: silent failure check failed:\n - src/b.ts:9: empty catch\n",
    )
    with mock.patch.object(service, "_run", return_value=completed):
        result = service._checker_result("gate", ["true"])
    assert result.findings == [
        "/t/a.py:4: `Exception` returns a value indistinguishable from success",
        "src/b.ts:9: empty catch",
    ]


def test_missing_interpreter_is_reported_not_raised():
    with mock.patch.object(service, "_run", side_effect=OSError("node not found")):
        result = service._checker_result("typescript", ["node", "x"])
    assert result.ok is False
    assert "node not found" in result.message


def test_payload_is_json_serializable():
    with mock.patch.object(
        service, "check_workspace", return_value=[CheckerResult("python", ok=True)]
    ):
        report = run_organization_gate(_workspace(), OrganizationAction.CHECK)
    assert json.loads(json.dumps(report.as_payload()))["action"] == "check"


def test_unknown_slug_is_a_caller_error(db_session):
    with pytest.raises(UnknownWorkspaceError):
        workspace_for_slug(db_session, "nope-not-a-workspace")


# --------------------------------------------------------------------------- #
# the gate list comes from workspace-gates.sh
# --------------------------------------------------------------------------- #


def _dispatcher_list() -> list[str]:
    """What pre-commit and orchestration run, asked of the real dispatcher."""
    completed = subprocess.run(
        ["bash", str(service._scripts_dir() / service.GATES_DISPATCHER), "--list"],
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.split()


def _passing(argv: list[str]) -> mock.Mock:
    return mock.Mock(returncode=0, stdout="", stderr="")


def test_check_workspace_covers_every_gate_the_dispatcher_lists():
    listed = _dispatcher_list()
    assert listed, "workspace-gates.sh --list printed no gates"
    gate_calls: list[list[str]] = []
    real_run = service._run

    def run(argv: list[str]):
        if argv[-1] == "--list":
            return real_run(argv)
        gate_calls.append(argv)
        return _passing(argv)

    with (
        mock.patch.object(service, "_run", side_effect=run),
        mock.patch.object(service, "resolve_workspace_root", return_value="/tmp/demo"),
    ):
        results = service.check_workspace(_workspace(), OrganizationScope.WORKTREE)

    assert [r.checker for r in results] == listed
    assert all(r.ok for r in results), [r.message for r in results if not r.ok]
    for argv in gate_calls:
        assert argv[-4:] == ["--repo", "/tmp/demo", "--scope", "worktree"]
        if argv[-5].endswith(".py"):
            # Never a bare python3: that is 3.9 on macOS and the checkers need 3.11.
            assert argv[:2] == ["bash", str(service._scripts_dir() / "server_python.sh")]


def test_dispatcher_list_failure_is_a_failing_result_not_an_empty_one():
    failed = mock.Mock(returncode=127, stdout="", stderr="bash: no such file")
    with (
        mock.patch.object(service, "_run", return_value=failed),
        mock.patch.object(service, "resolve_workspace_root", return_value="/tmp/demo"),
    ):
        results = service.check_workspace(_workspace(), OrganizationScope.WORKTREE)
    assert len(results) == 1
    assert results[0].ok is False
    assert results[0].checker == service.GATES_DISPATCHER


def test_unknown_gate_kind_fails_instead_of_being_skipped():
    def run(argv: list[str]):
        if argv[-1] == "--list":
            return mock.Mock(returncode=0, stdout="new_gate.rb\n", stderr="")
        raise AssertionError(f"nothing should run: {argv}")

    with (
        mock.patch.object(service, "_run", side_effect=run),
        mock.patch.object(service, "resolve_workspace_root", return_value="/tmp/demo"),
    ):
        results = service.check_workspace(_workspace(), OrganizationScope.WORKTREE)
    assert [(r.checker, r.ok) for r in results] == [("new_gate.rb", False)]


def test_unavailable_gate_is_distinguished_from_a_failing_one():
    unavailable = mock.Mock(returncode=service.EX_UNAVAILABLE, stdout="", stderr="needs 3.11")
    failing = mock.Mock(returncode=1, stdout=" - a.py:1: bad\n", stderr="")
    with mock.patch.object(service, "_run", side_effect=[unavailable, failing]):
        could_not_run = service._checker_result("a.py", ["x"])
        failed = service._checker_result("b.py", ["x"])
    assert could_not_run.ok is False
    assert could_not_run.message.startswith("could not run")
    assert failed.ok is False
    assert failed.message.startswith("failed")


# --------------------------------------------------------------------------- #
# lg-carry-product-2117 — the reason reaches the reply, with a remedy
#
# AC-3 every member has its own remedy, and none falls through to a generic one
# AC-4 the two fallbacks stay distinguishable in the words the operator reads
# AC-5 the reason is additive in the payload and does not move `ok`
#
# `check_workspace` is mocked (it shells out to the gate scripts — a real
# external boundary); the reason, the remedy and the payload shape are produced
# for real, so nothing here can pass against a stubbed-out reason.
# --------------------------------------------------------------------------- #

#: AC-3: a remedy names the act that recovers. These are the words that mean it
#: did not — the exact failure the reference case shipped ("Unexpected mount
#: error… retry", told to an agent about a categorically forbidden path).
GENERIC_REMEDIES = (
    "retry",
    "try again",
    "check your configuration",
    "unexpected",
    "unknown",
    "something went wrong",
)

#: AC-3: and these are what naming the act looks like — a setting to change, a
#: tool to run, or a checkout to point at. Every remedy must reach for one.
ACTIONABLE = ("repo_path", "loregarden_bootstrap_workspace", "git init", "checkout", "settings")

#: AC-5: the keys `as_payload()` carries today. The reason is ADDITIVE — two new
#: siblings of `workspace_root`, and nothing else moves or disappears.
PAYLOAD_KEYS_TODAY = frozenset(
    {"action", "workspace_slug", "workspace_root", "ok", "finding_count", "results"}
)

NEW_PAYLOAD_KEYS = frozenset({"reason", "reason_remedy"})


@pytest.fixture(name="stand_in_root")
def stand_in_root_fixture(tmp_path, monkeypatch):
    """A throwaway directory standing in for `settings.repo_root`.

    `resolve_repo_path("")` maps the empty string onto `settings.repo_root`,
    which under pytest is this checkout. AC-4 asserts the empty-`repo_path`
    remedy does NOT contain that resolved path, so the test must not run
    against the real one — a mutant that prints it would otherwise be invisible.
    """
    from loregarden.config import settings

    root = tmp_path / "loregarden-stand-in"
    root.mkdir()
    monkeypatch.setattr(settings, "repo_root", root)
    return root


def _at(repo_path) -> Workspace:
    return Workspace(slug="reasoned", name="Reasoned", repo_path=str(repo_path))


def _payload(workspace: Workspace, *, results=None) -> dict:
    with mock.patch.object(
        service,
        "check_workspace",
        return_value=results if results is not None else [CheckerResult("python", ok=True)],
    ):
        return run_organization_gate(workspace, OrganizationAction.CHECK).as_payload()


# ---- AC-3: the mapping is total, and no remedy is generic ------------------------


def test_every_member_of_the_vocabulary_has_its_own_remedy(tmp_path):
    """AC-3's runtime totality test (pattern: tests/test_chat_mode.py:60).

    It is load-bearing and not redundant with the mypy override:
    `.lefthook/scripts/mypy-changed.sh` is staged-files-only with
    `follow_imports = silent`, so a member added alone re-checks no consumer.
    """
    from loregarden.models.domain import WorkspaceRootReason
    from loregarden.services.organization_gate_service import remedy_for_reason

    produced = {
        reason: remedy_for_reason(reason, _at(tmp_path), tmp_path) for reason in WorkspaceRootReason
    }

    assert set(produced) == set(WorkspaceRootReason)
    assert all(remedy.strip() for remedy in produced.values()), produced


def test_no_two_members_share_a_remedy(tmp_path):
    """Weakness this kills: a `match` whose arms collapse two members into one
    sentence is total, type-checks clean, and tells the operator nothing that
    distinguishes the two states it just went to the trouble of separating."""
    from loregarden.models.domain import WorkspaceRootReason
    from loregarden.services.organization_gate_service import remedy_for_reason

    remedies = [
        remedy_for_reason(reason, _at(tmp_path), tmp_path) for reason in WorkspaceRootReason
    ]

    assert len(set(remedies)) == len(list(WorkspaceRootReason)), remedies


def test_no_remedy_tells_the_reader_to_retry_or_check_their_configuration(tmp_path):
    """AC-3: a remedy names the act that actually recovers, never "retry" and
    never "check your configuration". This is the reference defect verbatim."""
    from loregarden.models.domain import WorkspaceRootReason
    from loregarden.services.organization_gate_service import remedy_for_reason

    offenders = [
        (reason.value, phrase)
        for reason in WorkspaceRootReason
        for phrase in GENERIC_REMEDIES
        if phrase in remedy_for_reason(reason, _at(tmp_path), tmp_path).lower()
    ]

    assert offenders == [], offenders


def test_every_remedy_names_a_setting_a_tool_or_a_checkout(tmp_path):
    """Weakness this kills: a remedy that avoids every forbidden phrase above and
    still says nothing an operator can act on ("the workspace root is unusable")."""
    from loregarden.models.domain import WorkspaceRootReason
    from loregarden.services.organization_gate_service import remedy_for_reason

    silent = [
        reason.value
        for reason in WorkspaceRootReason
        if not any(
            token in remedy_for_reason(reason, _at(tmp_path), tmp_path) for token in ACTIONABLE
        )
    ]

    assert silent == [], silent


# ---- AC-4: the two fallbacks stay distinguishable in the words read -------------


def test_the_empty_repo_path_remedy_names_the_slug_and_the_token_repo_path(stand_in_root):
    """AC-4, first half. The same three conditions
    `test_the_doctor_fails_a_workspace_whose_repo_path_is_the_empty_string` and
    the bootstrap refusal already assert, now on the gate's own reply."""
    payload = _payload(_at(""))

    assert payload["reason"] == "empty_repo_path", payload
    assert "reasoned" in payload["reason_remedy"], payload["reason_remedy"]
    assert "repo_path" in payload["reason_remedy"], payload["reason_remedy"]


def test_the_empty_repo_path_remedy_does_not_print_loregardens_own_root(stand_in_root):
    """AC-4, and the reason the fixture exists: resolving the empty string
    reaches loregarden's own checkout, and printing that path is exactly how the
    message tells the operator their workspace is fine when it is not."""
    payload = _payload(_at(""))

    assert str(stand_in_root) not in payload["reason_remedy"], payload["reason_remedy"]


def test_the_not_a_directory_remedy_names_the_path_it_looked_at(tmp_path):
    """AC-4, second half. The other fallback must print its resolved path — the
    opposite requirement from the one above, which is what keeps a `match` from
    collapsing the two arms into one sentence."""
    missing = tmp_path / "gone"

    payload = _payload(_at(missing))

    assert payload["reason"] == "root_not_a_directory", payload
    assert str(missing.resolve()) in payload["reason_remedy"], payload["reason_remedy"]


def test_the_two_fallbacks_do_not_read_the_same(stand_in_root, tmp_path):
    """Weakness this kills: both fallbacks mapped to one shared sentence still
    satisfies totality, and the enum then distinguishes two states that the
    operator cannot."""
    empty = _payload(_at(""))
    not_a_dir = _payload(_at(tmp_path / "gone"))

    assert empty["reason"] != not_a_dir["reason"]
    assert empty["reason_remedy"] != not_a_dir["reason_remedy"]


# ---- AC-5: additive in the payload, and `ok` does not move ----------------------


def test_both_keys_are_present_on_every_rung_including_the_ordinary_one(stand_in_root, tmp_path):
    """AC-5: "Both are always present; neither is omitted when the reason is the
    ordinary one." An agent that has to handle a missing key cannot branch on it.

    Weakness this kills: emitting the pair only when the reason is interesting
    (`if reason is not ORDINARY`) passes every fallback test above."""
    for recorded, expected in (("", "empty_repo_path"), (tmp_path, "ordinary")):
        payload = _payload(_at(recorded))
        assert NEW_PAYLOAD_KEYS <= set(payload), (recorded, payload)
        assert payload["reason"] == expected, payload
        assert payload["reason_remedy"].strip(), payload


def test_the_reason_is_a_plain_string_in_the_payload(tmp_path):
    """AC-5: `reason` is the enum's `.value`, a stable machine token.

    Weakness this kills: emitting the member itself. A `StrEnum` member compares
    equal to its value, so every `== "ordinary"` assertion passes either way —
    only the type separates them, and only one of the two survives a reply the
    caller re-reads from JSON."""
    payload = _payload(_at(tmp_path))

    assert type(payload["reason"]) is str, type(payload["reason"])
    assert json.loads(json.dumps(payload))["reason"] == "ordinary"


def test_the_reason_keys_are_additive_and_nothing_else_moved(tmp_path):
    """AC-5: two siblings beside `workspace_root`, and the rest of the payload
    is what it is today — `organization_check` is the only channel this reaches,
    and a renamed or dropped key is a silent break for every agent reading it."""
    payload = _payload(_at(tmp_path))

    assert set(payload) == PAYLOAD_KEYS_TODAY | NEW_PAYLOAD_KEYS, set(payload)


def test_ok_is_not_recomputed_from_the_reason(stand_in_root):
    """AC-5: `ok` keeps exactly its current meaning — every checker passed. Whether
    a worktree-versus-primary-checkout mismatch should make it false is sibling
    lg-carry-product-823's question, and this ticket must not decide it.

    Weakness this kills: `ok = all(...) and reason is ORDINARY`, which reads as an
    improvement, passes every other assertion here, and silently answers 823."""
    payload = _payload(_at(""), results=[CheckerResult("python", ok=True)])

    assert payload["reason"] == "empty_repo_path", payload
    assert payload["ok"] is True, payload


def test_a_not_a_directory_root_does_not_move_ok_either(tmp_path):
    """The other fallback, same rule — a mutant keyed on only one member."""
    payload = _payload(_at(tmp_path / "gone"), results=[CheckerResult("python", ok=True)])

    assert payload["reason"] == "root_not_a_directory", payload
    assert payload["ok"] is True, payload


def test_ok_still_falls_when_a_checker_fails_on_an_ordinary_workspace(tmp_path):
    """The inverse guard: `ok` must not become reason-shaped in the other
    direction either, pinning a failing checker to a passing report."""
    payload = _payload(
        _at(tmp_path), results=[CheckerResult("python", ok=False, findings=["a.py:1: bad"])]
    )

    assert payload["reason"] == "ordinary", payload
    assert payload["ok"] is False, payload
    assert payload["finding_count"] == 1, payload


def test_the_reason_reaches_an_mcp_caller_through_the_operation(db_session, tmp_path):
    """Integration, not interaction: the payload the operator and the agent read
    comes back through `execute_tool`, the way an MCP client calls it — so a
    reason produced correctly inside the service but dropped by the operation
    layer fails here rather than passing two unit tests."""
    from loregarden.mcp.tool_ids import McpTool
    from loregarden.mcp.tools import execute_tool
    from loregarden.services.operations import Transport

    db_session.add(_at(tmp_path))
    db_session.commit()

    with mock.patch.object(
        service, "check_workspace", return_value=[CheckerResult("python", ok=True)]
    ):
        reply = json.loads(
            execute_tool(
                db_session,
                McpTool.CHECK_ORGANIZATION.value,
                {"workspace_slug": "reasoned", "action": "check"},
                transport=Transport.MCP,
            )
        )

    assert reply["reason"] == "ordinary", reply
    assert reply["reason_remedy"].strip(), reply
