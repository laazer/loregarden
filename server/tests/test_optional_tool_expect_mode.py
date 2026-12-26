"""An optional host tool that is absent is recorded, and a release context can demand it.

R1 and A3.4 of the spec (artifact d9a500b4). Eight sites in seven files skip
when tmux, bash or ssh-keygen is missing, and nothing lets CI say "on this
runner those tools must be there". This is that opt-in, modelled on
`.lefthook/scripts/workspace-gates.sh`'s 0/1/69 trichotomy.

The shape matters more than the switch, and two of these tests are the whole
design:

* `test_the_call_site_never_reads_the_variable` — the site skips and registers
  identically whether or not the var is set. A `pytest.fail` at the site would
  write `outcome="failed"` into lore-eden's profile row, which is the row the
  skip report (R2) counts, so switching expect mode on would zero the number
  the ticket exists to produce.
* `test_the_records_are_identical_with_the_variable_set_and_unset` — A3.4, the
  derivability clause, asserted directly rather than cited.

The escalation is exit 69, not 1: 1 routes to the stage's own agent, and
`gate_enums.py:35-41` records what that costs for a tool no agent can install.
"""

from __future__ import annotations

import ast
import json
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from tests import toolchain, unavailable_register
from tests.repo_paths import OWN_CHECKOUT_ROOT

TESTS = OWN_CHECKOUT_ROOT / "server" / "tests"
CI = OWN_CHECKOUT_ROOT / ".github" / "workflows" / "ci.yml"

#: The eight sites expect mode covers, by file and tool. Line numbers are
#: deliberately absent: two of them drifted between the ticket's two plans, and
#: a test that pins them fails on an unrelated edit above.
COVERED = {
    "test_tmux_reaper.py": "tmux",
    "test_agent_transport.py": "tmux",
    "test_detached_run_adversarial.py": "tmux",
    "test_print_mode_detached.py": "tmux",
    "test_sandbox_script.py": "bash",
    "test_git_signing_guards.py": "ssh-keygen",
    "test_git_merge_noco_signing.py": "ssh-keygen",
}
#: Sites deliberately NOT converted, each of which must say so at the site.
#: test_gate_client_modules.py gates on an nvm Node <18 found by globbing
#: ~/.nvm — not a command on PATH and not installable on ubuntu-latest, so
#: demanding it would make expect mode permanently red on the one context that
#: sets the var. test_host_capacity.py gates on a platform, and a platform
#: cannot be installed.
NOT_COVERED = ("test_gate_client_modules.py", "test_host_capacity.py")

NODE_ID = "tests/test_tmux_reaper.py::test_it"


@pytest.fixture(name="register", autouse=True)
def register_fixture():
    """An empty register per test, restored afterwards: it is process-wide state."""
    toolchain.reset_could_not_run()
    yield
    toolchain.reset_could_not_run()


@pytest.fixture(autouse=True)
def controller_identity(monkeypatch) -> None:
    """Drive the session hook as the CONTROLLER, whatever process this test is in.

    `unavailable_register.pytest_sessionfinish` returns before it prints or
    escalates when `PYTEST_XDIST_WORKER` is set, because the controller reports
    for the whole run; `_write_sidecar` suffixes its path per worker for the
    same reason. CI runs this shard as `pytest -n auto --dist loadgroup`
    (`.github/workflows/ci.yml:183`) on the step that sets
    `LOREGARDEN_EXPECT_OPTIONAL_TOOLS`, so under CI every test body here runs
    inside a worker and would inherit that identity while asserting the
    controller's behaviour — green serially, red the one way CI invokes it.

    The product branch is right; the ambient variable is what these tests must
    not pick up by accident. A case that is genuinely about worker behaviour
    sets the variable itself, deliberately.
    """
    monkeypatch.delenv(unavailable_register.WORKER_ENV, raising=False)


def _session(exitstatus: int = 0) -> Any:
    """A stand-in for pytest's Session, carrying the one attribute the hook writes."""
    return SimpleNamespace(exitstatus=exitstatus)


def _finish(monkeypatch, *, expecting: bool, exitstatus: int = 0) -> Any:
    """Run the session-finish hook with the variable set or unset, and hand back the session."""
    if expecting:
        monkeypatch.setenv(toolchain.EXPECT_ENV, toolchain.EXPECT_DECLARED)
    else:
        monkeypatch.delenv(toolchain.EXPECT_ENV, raising=False)
    session = _session(exitstatus)
    unavailable_register.pytest_sessionfinish(session, exitstatus)
    return session


# -- A1.1-A1.3: what happens at the call site ----------------------------------------


def test_a_tool_that_is_present_neither_skips_nor_records():
    """`python` is on PATH in any environment that is running this test."""
    toolchain.need_optional_commands(NODE_ID, "python3", feature="nothing in particular")

    assert toolchain.could_not_run_records() == ()


def test_a_tool_that_is_absent_skips_naming_the_tool_and_the_feature():
    with pytest.raises(Exception) as raised:  # pytest.skip raises Skipped
        toolchain.need_optional_commands(NODE_ID, "no-such-tool-at-all", feature="tmux sessions")

    reason = str(raised.value)
    assert "no-such-tool-at-all" in reason and "tmux sessions" in reason


def test_a_tool_that_is_absent_records_exactly_one_could_not_run():
    with pytest.raises(Exception):
        toolchain.need_optional_commands(NODE_ID, "no-such-tool-at-all", feature="tmux sessions")

    [record] = toolchain.could_not_run_records()
    assert record["nodeid"] == NODE_ID
    assert record["tool"] == "no-such-tool-at-all"
    assert record["feature"] == "tmux sessions"


def test_two_absent_tools_at_one_site_are_one_record_naming_both():
    """A site needing two tools is one could-not-run, not two: it is one test that did not run."""
    with pytest.raises(Exception):
        toolchain.need_optional_commands(
            NODE_ID, "no-such-tool-a", "no-such-tool-b", feature="a feature"
        )

    [record] = toolchain.could_not_run_records()
    assert "no-such-tool-a" in record["tool"] and "no-such-tool-b" in record["tool"]


def test_a_present_tool_beside_an_absent_one_still_records_only_the_absent_one():
    with pytest.raises(Exception):
        toolchain.need_optional_commands(
            NODE_ID, "python3", "no-such-tool-at-all", feature="a feature"
        )

    [record] = toolchain.could_not_run_records()
    assert "python3" not in record["tool"]


def test_the_call_site_never_reads_the_variable(monkeypatch):
    """A1.3. The escalation is applied TO the recorded value, never instead of it.

    Kills the implementation that calls `pytest.fail` under the variable: that
    writes outcome="failed" into the profile row R2's count is derived from.
    """
    captured = []
    for value in (None, toolchain.EXPECT_DECLARED):
        toolchain.reset_could_not_run()
        if value is None:
            monkeypatch.delenv(toolchain.EXPECT_ENV, raising=False)
        else:
            monkeypatch.setenv(toolchain.EXPECT_ENV, value)
        with pytest.raises(Exception) as raised:
            toolchain.need_optional_commands(NODE_ID, "no-such-tool-at-all", feature="a feature")
        captured.append((type(raised.value).__name__, str(raised.value)))

    assert captured[0] == captured[1], "the site behaved differently under the variable"


def test_the_decision_function_reads_no_environment_variable_at_all():
    """The structural half of the test above: `need_optional_commands` cannot consult os.environ.

    A behavioural pair only proves the two values it tried; this proves the
    function has no branch on the variable to begin with.
    """
    source = (TESTS / "toolchain.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    [function] = [
        node
        for node in ast.walk(tree)
        if type(node) is ast.FunctionDef and node.name == "need_optional_commands"
    ]
    body = ast.get_source_segment(source, function) or ""

    assert toolchain.EXPECT_ENV not in body
    assert "environ" not in body and "getenv" not in body


# -- A1.4-A1.7: what the session does with the register -------------------------------


def _record_one() -> None:
    with pytest.raises(Exception):
        toolchain.need_optional_commands(NODE_ID, "no-such-tool-at-all", feature="tmux sessions")


def test_with_the_variable_unset_a_could_not_run_leaves_the_run_green(monkeypatch, capsys):
    """A1.4. The default stays exactly what it is today: the skip stands."""
    _record_one()

    session = _finish(monkeypatch, expecting=False)

    assert session.exitstatus == 0
    assert "could not run" in capsys.readouterr().out, "it is still said, as information"


def test_with_the_variable_set_a_could_not_run_makes_the_run_unavailable(monkeypatch, capsys):
    """A1.5. 69, so the orchestrator routes it to a person rather than to an agent."""
    _record_one()

    session = _finish(monkeypatch, expecting=True)

    assert session.exitstatus == unavailable_register.EX_UNAVAILABLE == 69
    out = capsys.readouterr().out
    for named in (NODE_ID, "no-such-tool-at-all", "tmux sessions", toolchain.EXPECT_ENV):
        assert named in out, f"the escalation must name {named}"


def test_the_escalation_is_not_one(monkeypatch):
    """Kills `exit 1`, which routes a tool no agent can install to the stage's own agent."""
    _record_one()

    assert _finish(monkeypatch, expecting=True).exitstatus != 1


def test_a_real_failure_outranks_the_escalation(monkeypatch, capsys):
    """A1.6. workspace-gates.sh:40-41's rule, reused for its stated reason."""
    _record_one()

    session = _finish(monkeypatch, expecting=True, exitstatus=1)

    assert session.exitstatus == 1
    assert "outrank" in capsys.readouterr().out.lower(), "and the summary says why it stood"


def test_an_empty_register_leaves_the_run_green_under_the_variable(monkeypatch, capsys):
    """A1.7. Expect mode asserts the tools were there; when they were, it says nothing."""
    session = _finish(monkeypatch, expecting=True)

    assert session.exitstatus == 0
    assert capsys.readouterr().out.strip() == ""


def test_the_escalation_line_follows_the_workspace_gates_shape(monkeypatch, capsys):
    """D6: the literal prefix, so whatever greps gate output already finds this line."""
    _record_one()
    _finish(monkeypatch, expecting=True)

    out = capsys.readouterr().out
    assert "[loregarden tests]" in out
    assert "could not run (" in out and ")" in out


# -- break pass: the boundaries and the failure states of the register ----------------


def test_the_hook_does_not_fail_a_run_that_has_nowhere_to_write_the_sidecar(monkeypatch, capsys):
    """A developer's `pytest` sets no sidecar path; the hook must still be harmless.

    The mutation this kills: an unconditional `Path(os.environ[...]).write_text`,
    which turns every local run into a KeyError at session finish.
    """
    monkeypatch.delenv(unavailable_register.SIDECAR_ENV, raising=False)
    _record_one()

    session = _finish(monkeypatch, expecting=False)

    assert session.exitstatus == 0
    assert "could not run" in capsys.readouterr().out


def test_a_sidecar_path_that_cannot_be_written_does_not_pass_silently(monkeypatch, tmp_path):
    """A could-not-run nobody recorded is the defect this ticket is about, one layer down."""
    unwritable = tmp_path / "no-such-dir" / "sidecar.json"
    monkeypatch.setenv(unavailable_register.SIDECAR_ENV, str(unwritable))
    _record_one()

    session = _finish(monkeypatch, expecting=False)

    assert session.exitstatus != 0, "a sidecar that could not be written is itself a could-not-run"


def test_a_site_that_names_no_tool_is_a_programming_error(monkeypatch):
    """Boundary: `need_optional_commands(nodeid, feature=...)` demands nothing and skips nothing.

    Reading it as "no tools missing, carry on" is how a converted site quietly
    stops gating anything at all.
    """
    with pytest.raises((ValueError, TypeError)):
        toolchain.need_optional_commands(NODE_ID, feature="a feature")


def test_a_site_that_names_no_feature_is_a_programming_error():
    """The feature is what the escalation line tells a person they lost; it cannot be blank."""
    with pytest.raises((ValueError, TypeError)):
        toolchain.need_optional_commands(NODE_ID, "no-such-tool-at-all", feature="")


def test_two_sites_missing_the_same_tool_are_two_records():
    """Deduplicating by tool would under-count exactly the number R2 exists to report."""
    for node in ("tests/a.py::test_one", "tests/b.py::test_two"):
        with pytest.raises(Exception):
            toolchain.need_optional_commands(node, "no-such-tool-at-all", feature="a feature")

    assert len(toolchain.could_not_run_records()) == 2


def test_the_summary_names_every_record_not_just_the_first(monkeypatch, capsys):
    """One line per run with only the first node id is how the second one is never fixed."""
    for node in ("tests/a.py::test_one", "tests/b.py::test_two"):
        with pytest.raises(Exception):
            toolchain.need_optional_commands(node, "no-such-tool-at-all", feature="a feature")

    _finish(monkeypatch, expecting=True)

    out = capsys.readouterr().out
    assert "tests/a.py::test_one" in out and "tests/b.py::test_two" in out


def test_the_record_is_the_same_whatever_order_the_tools_were_named_in():
    """Determinism: A3.4 compares the sidecar byte-for-byte, so its order must be fixed."""
    recorded = []
    for names in (("no-tool-b", "no-tool-a"), ("no-tool-a", "no-tool-b")):
        toolchain.reset_could_not_run()
        with pytest.raises(Exception):
            toolchain.need_optional_commands(NODE_ID, *names, feature="a feature")
        recorded.append(toolchain.could_not_run_records())

    assert recorded[0] == recorded[1]


# -- A1.8: the variable accepts exactly "1" -------------------------------------------


@pytest.mark.parametrize("value", ["true", "yes", "0", "on", "1 ", "TRUE", "false"])
def test_any_other_value_raises_rather_than_reading_as_off(value):
    """An ignored tightening is invisible; an ignored loosening is not.

    `judge_test_run.DECLARED` takes the opposite choice for the opposite
    reason: there, a value that is not "1" must not turn a fail-closed guard
    off. Here a value that is not "1" must not quietly stop demanding.
    """
    with pytest.raises(ValueError) as raised:
        toolchain.expect_optional_tools({toolchain.EXPECT_ENV: value})

    assert toolchain.EXPECT_ENV in str(raised.value)
    assert repr(value) in str(raised.value) or value in str(raised.value)


@pytest.mark.parametrize(
    ("env", "expecting"),
    [({}, False), ({"LOREGARDEN_EXPECT_OPTIONAL_TOOLS": ""}, False)],
)
def test_absent_and_empty_are_both_off(env, expecting):
    assert toolchain.expect_optional_tools(env) is expecting


def test_the_one_declared_value_is_on():
    assert toolchain.expect_optional_tools({toolchain.EXPECT_ENV: "1"}) is True


def test_the_predicate_reads_the_process_environment_by_default(monkeypatch):
    """The hook calls it with no argument; a default of `{}` would make expect mode dead code."""
    monkeypatch.setenv(toolchain.EXPECT_ENV, "1")

    assert toolchain.expect_optional_tools() is True


@pytest.mark.parametrize("value", ["true", "yes", "TRUE", "0", "on"])
def test_a_value_the_run_cannot_read_is_refused_on_a_run_that_could_run_everything(
    monkeypatch, value
):
    """A1.8 reaches the run, not only the helper.

    `test_any_other_value_raises_rather_than_reading_as_off` calls
    `expect_optional_tools` directly, so it proves the predicate is right and
    nothing about whether a session ever asks it. Today the only caller is
    `unavailable_register._report`, which `pytest_sessionfinish` reaches only
    when at least one site could not run — so on every green run, which is
    nearly all of them, an unreadable value is accepted in silence and expect
    mode is simply off. That is the shape this ticket exists to close one layer
    down: a gate that examined nothing reads exactly like a gate that passed.

    Asserted on the session hook because that is the only hook the plugin
    contributes today; validating at `pytest_configure` instead is the better
    place (a misread variable is worth hearing before the suite runs) and this
    stays true as long as the finished session still refuses the value.
    """
    monkeypatch.setenv(toolchain.EXPECT_ENV, value)
    toolchain.reset_could_not_run()
    session = _session(0)

    with pytest.raises(ValueError) as raised:
        unavailable_register.pytest_sessionfinish(session, 0)

    assert toolchain.EXPECT_ENV in str(raised.value)


def test_the_variable_is_named_as_the_spec_settled_it():
    """Q1 of the spec: the name is binding, not a placeholder, because CI and the copy use it."""
    assert toolchain.EXPECT_ENV == "LOREGARDEN_EXPECT_OPTIONAL_TOOLS"
    assert toolchain.EXPECT_DECLARED == "1"


# -- A3.4: the derivability clause, asserted directly ---------------------------------


def test_the_records_are_identical_with_the_variable_set_and_unset(monkeypatch, tmp_path):
    """A3.4, and the one test that is this ticket.

    Everything else here can be satisfied by a design that still destroys R2's
    count. For one run, the sidecar must be byte-identical under both settings:
    only the exit status and the summary may differ.
    """
    written = {}
    for expecting in (False, True):
        toolchain.reset_could_not_run()
        _record_one()
        target = tmp_path / f"sidecar-{expecting}.json"
        monkeypatch.setenv(unavailable_register.SIDECAR_ENV, str(target))
        _finish(monkeypatch, expecting=expecting)
        written[expecting] = target.read_bytes()

    assert written[False] == written[True]


def test_the_sidecar_is_written_even_when_nothing_could_not_run(monkeypatch, tmp_path):
    """An absent file and a zero must be different outputs (R2's A2.3 reads this)."""
    target = tmp_path / "sidecar.json"
    monkeypatch.setenv(unavailable_register.SIDECAR_ENV, str(target))

    _finish(monkeypatch, expecting=False)

    assert target.is_file(), "an empty register still writes a sidecar saying so"
    assert b'"total": 0' in target.read_bytes() or b'"total":0' in target.read_bytes()


def test_the_sidecar_carries_every_field_the_vocabulary_names(monkeypatch, tmp_path):
    _record_one()
    target = tmp_path / "sidecar.json"
    monkeypatch.setenv(unavailable_register.SIDECAR_ENV, str(target))
    _finish(monkeypatch, expecting=False)

    payload = json.loads(target.read_text(encoding="utf-8"))
    assert payload["total"] == 1
    [record] = payload["records"]
    assert set(record) == {"nodeid", "tool", "feature", "outcome"}
    assert record["outcome"] == "could_not_run"


# -- A1.9-A1.11: the sites and the job that demands them ------------------------------


def _sources() -> dict[str, str]:
    return {name: (TESTS / name).read_text(encoding="utf-8") for name in COVERED}


def test_every_covered_site_goes_through_the_helper():
    """A1.10, stated as a property of each file rather than as a grep of the tree."""
    raw = {
        name: text
        for name, text in _sources().items()
        if f'which("{COVERED[name]}")' in text or f"which('{COVERED[name]}')" in text
    }

    assert raw == {}, f"these still decide for themselves instead of asking the helper: {raw}"


def test_every_covered_site_names_its_tool_through_the_helper():
    """The other half: removing the `which` without routing through the helper is not enough."""
    without = {
        name: COVERED[name]
        for name, text in _sources().items()
        if COVERED[name] not in text or "optional" not in text
    }

    assert without == {}, f"these no longer demand their tool at all: {without}"


@pytest.mark.parametrize("name", NOT_COVERED)
def test_a_site_expect_mode_does_not_cover_says_so_at_the_site(name):
    """A1.11. The exclusion is a decision; a reviewer must find its reason where it applies."""
    text = (TESTS / name).read_text(encoding="utf-8")

    assert toolchain.EXPECT_ENV in text, f"{name} must name the variable it is outside"


@pytest.mark.parametrize(
    ("fixture", "tool"),
    [("needs_tmux", "tmux"), ("needs_bash", "bash"), ("needs_ssh_keygen", "ssh-keygen")],
)
def test_one_fixture_per_optional_tool_is_available_to_every_site(fixture, tool, request):
    """conftest.py is held to four added lines: one plugin, three one-line fixtures.

    Asked of the fixture manager rather than of conftest's text, because what a
    site can `usefixtures` is the behaviour; where it is defined is not.
    """
    definitions = request.session._fixturemanager.getfixturedefs(fixture, request.node)

    assert definitions, f"{fixture} must be a fixture every site can use"
    assert tool in (TESTS / "conftest.py").read_text(encoding="utf-8")


def test_ci_demands_the_optional_tools_and_checks_for_them_first():
    """A1.9. A preflight in the same job fails in seconds, naming the tool.

    Without it, the first run after the variable is switched on reds the whole
    server suite twenty minutes in, on an error nobody can read.
    """
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    job = jobs["server-tests"]
    names = [step.get("name") for step in job["steps"]]
    [preflight] = [step for step in job["steps"] if "command -v" in step.get("run", "")]
    [pytest_step] = [step for step in job["steps"] if step.get("name") == "Pytest"]

    for tool in ("tmux", "ssh-keygen", "bash"):
        assert tool in preflight["run"], f"the preflight must check for {tool}"
    assert names.index(preflight["name"]) < names.index("Pytest")
    assert pytest_step["env"][toolchain.EXPECT_ENV] == toolchain.EXPECT_DECLARED


def test_the_variable_is_set_in_no_other_job():
    """Expect mode pages a person on every red, so exactly one context may demand the tools."""
    jobs = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]
    setting = sorted(
        name
        for name, job in jobs.items()
        for step in job.get("steps", [])
        if toolchain.EXPECT_ENV in (step.get("env") or {})
    )

    assert setting == ["server-tests"]
