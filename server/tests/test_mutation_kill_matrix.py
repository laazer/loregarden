"""The mutation reducer: what counts as killed, and which tests killed nothing.

`scripts/mutation/kill_matrix.py` is the only place in the pilot that decides
what a mutation score means. Neither tool gives us the answer whole — mutmut
scores a pytest internal error as a kill and has no kill matrix at all, and
Stryker publishes a second score that quietly drops its uncovered mutants — so
the rules live here, and these tests are what pins them. They run against
checked-in fixtures in both tools' real on-disk shapes, in milliseconds, with
neither tool installed. That is deliberate: this repo's last mutation control
failed silently (a router bound the name at import), and a control nobody can
cheaply re-run is a control nobody re-runs.

Criterion map (lg-build-verification-2639):

| criterion | tests here |
|---|---|
| AC-1 scoped config, both sides | `test_mutmut_config_*`, `test_stryker_config_*` |
| AC-4 control gates the score | `test_control_*`, `test_no_score_is_reported_*` |
| AC-6 a real kill matrix, keyed by the mutant | `test_every_failing_test_in_a_row_is_credited_as_a_killer`, `test_maxfail_zero_is_configured_and_says_why`, `test_the_coverage_map_is_never_used_as_the_kill_matrix` |
| AC-7 (i) not-killed sub-categories | `test_survived_is_not_killed`, `test_no_tests_is_not_killed`, `test_a_skip_is_not_killed` |
| AC-7 (ii) NoCoverage counts, covered-code score never does | `test_no_coverage_is_not_killed_and_stays_in_the_denominator`, `test_the_covered_code_score_is_never_reported` |
| AC-7 (iii) import-fatal excluded from both sides of the ratio | `test_an_import_fatal_mutant_is_excluded_from_both_numerator_and_denominator`, `test_nothing_unrecognised_is_scored_as_a_kill` |
| AC-7 (iv) timeouts are kills, and name their instrument | `test_a_sigxcpu_timeout_*`, `test_a_pytest_timeout_*`, `test_a_stryker_timeout_*` |
| AC-7 purity | `test_the_reducer_imports_nothing_impure`, `test_the_reducer_prints_json_to_stdout` |
| AC-9 file:line operator status, and the operator list | `test_every_not_killed_mutant_reports_file_line_operator_and_status`, `test_the_operator_list_ships_with_the_report`, `test_a_mutant_missing_from_the_index_is_reported_not_blanked` |
| AC-10 a skip reaches the not-killed list | `test_a_skip_is_not_killed`, `test_a_test_that_only_ever_skipped_is_a_zero_killer` |
| AC-11 the zero-kill list | `test_zero_kill_tests_*` |

The reducer's contract, which these tests are the specification of:

    parse_mutmut_run(document)  -> report      # document: the mutmut envelope, below
    parse_stryker_run(document) -> report      # document: a mutation-testing-elements report
    score(report)               -> {"killed", "not_killed", "excluded", "denominator",
                                    "mutation_score"}
    zero_kill_tests(report)     -> [{"test", "observed_as", "covered_mutants"}, ...]
    compare_control(report, predictions) -> {"passed", "rows": [{"mutant", "predicted",
                                                                 "actual", "match"}]}
    reduce_run(document, side, control)  -> the JSON payload printed to stdout
    main(argv)                  -> int, printing that payload

`report` is a plain dict (the reducer prints JSON, so nothing in it may be a
type json cannot carry):

    {"side", "tool", "wall_clock_seconds", "operators_in_play": [...],
     "mutants": [{"mutant_id", "file", "line", "operator", "tool_status",
                  "classification", "category", "killed_by": [...],
                  "timeout_instrument"}],
     "tests": {"<test id>": {"killed": [mutant ids], "observed_as": [...]}},
     "unindexed_mutants": [...]}

The mutmut envelope is three real on-disk documents collected by
`scripts/mutation/run-server.sh`, each verbatim under its own key, because no
single mutmut file holds all of it:

    meta          `mutants/<path>.meta`, written by SourceFileMutationData.save() —
                  `exit_code_by_key` is mutmut's whole per-mutant verdict
    mutant_index  file / line / operator per mutant, which mutmut persists nowhere;
                  the run script derives it when the mutants are generated
    kill_matrix   the AC-6 plugin's output, keyed by `MUTANT_UNDER_TEST`

`loregarden/services/example_pilot.py` in the fixtures is a fixture path, not
the pilot module AC-3 selects. The shapes are real; the module is invented, so
that nobody reads a number here as a measurement.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_REDUCER = _ROOT / "scripts" / "mutation" / "kill_matrix.py"
_PLUGIN = _ROOT / "scripts" / "mutation" / "mutmut_killers.py"
_FIXTURES = _ROOT / "scripts" / "mutation" / "fixtures"
_SERVER_PYPROJECT = _ROOT / "server" / "pyproject.toml"
_STRYKER_CONFIG = _ROOT / "client" / "stryker.config.json"

PILOT = "loregarden.services.example_pilot"


# Until the reducer exists these tests are red, which is the point of them. They
# must be red as FAILURES and not as a collection error: an ImportError at module
# scope aborts collection for the whole `server/tests` run, which would take the
# rest of the suite down with work that has not been written yet. So the missing
# deliverables are named by an autouse guard instead, one clear line per test.

_REQUIRED = {
    "the reducer": _REDUCER,
    "the kill-matrix pytest plugin": _PLUGIN,
    "the Stryker config": _STRYKER_CONFIG,
}


def _missing_deliverables():
    missing = [
        f"{what} ({path.relative_to(_ROOT)})"
        for what, path in _REQUIRED.items()
        if not path.exists()
    ]
    if "[tool.mutmut]" not in _SERVER_PYPROJECT.read_text():
        missing.append("the [tool.mutmut] block (server/pyproject.toml)")
    return missing


def _load_reducer():
    if not _REDUCER.exists():
        return None
    spec = importlib.util.spec_from_file_location("mutation_kill_matrix", _REDUCER)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


reducer = _load_reducer()


@pytest.fixture(autouse=True)
def _deliverables_exist():
    missing = _missing_deliverables()
    if missing:
        pytest.fail("mutation pilot deliverable not written yet: " + "; ".join(missing))


def _fixture(name):
    return json.loads((_FIXTURES / name).read_text())


@pytest.fixture
def server_document():
    return _fixture("mutmut-pilot-run.json")


@pytest.fixture
def client_document():
    return _fixture("stryker-pilot-run.json")


@pytest.fixture
def server_report(server_document):
    return reducer.parse_mutmut_run(server_document)


@pytest.fixture
def client_report(client_document):
    return reducer.parse_stryker_run(client_document)


def _mutant(report, mutant_id):
    matches = [m for m in report["mutants"] if m["mutant_id"] == mutant_id]
    assert len(matches) == 1, f"{mutant_id} appears {len(matches)} times in the report"
    return matches[0]


# --------------------------------------------------------------------------- #
# the parsers: every mutant the tool recorded reaches the report, exactly once
# --------------------------------------------------------------------------- #


def test_the_mutmut_parser_carries_every_mutant_mutmut_recorded(server_document, server_report):
    recorded = server_document["meta"][next(iter(server_document["meta"]))]["exit_code_by_key"]
    assert sorted(m["mutant_id"] for m in server_report["mutants"]) == sorted(recorded)


def test_the_mutmut_parser_keeps_the_tools_own_status_word(server_report):
    # mutmut's status_by_exit_code is the vocabulary a reader will see in the
    # tool's own output; the report must not rename it out from under them.
    assert _mutant(server_report, f"{PILOT}.x_classify__mutmut_2")["tool_status"] == "survived"
    assert _mutant(server_report, f"{PILOT}.x_threshold__mutmut_1")["tool_status"] == "skipped"
    assert _mutant(server_report, f"{PILOT}.x_threshold__mutmut_4")["tool_status"] == "no tests"


def test_the_mutmut_parser_reports_the_run_wall_clock_and_side(server_report):
    assert server_report["side"] == "server"
    assert server_report["tool"] == "mutmut"
    assert server_report["wall_clock_seconds"] == pytest.approx(611.4)


def test_the_stryker_parser_carries_every_mutant_in_the_report(client_document, client_report):
    recorded = client_document["files"]["src/lib/examplePilot.ts"]["mutants"]
    assert sorted(m["mutant_id"] for m in client_report["mutants"]) == sorted(
        m["id"] for m in recorded
    )


def test_the_stryker_parser_keeps_the_tools_own_status_word(client_report):
    assert _mutant(client_report, "3")["tool_status"] == "NoCoverage"
    assert _mutant(client_report, "5")["tool_status"] == "CompileError"


def test_the_stryker_parser_resolves_test_ids_to_test_names(client_report):
    # Stryker's killedBy/coveredBy are opaque ids. A review list of ids is not
    # a review list, so the parser resolves them through `testFiles`.
    assert _mutant(client_report, "1")["killed_by"] == [
        "examplePilot > classifies a large budget",
        "examplePilot > classifies the boundary as small",
    ]


def test_the_stryker_parser_takes_wall_clock_from_the_performance_block(client_report):
    # setup 4012ms + initialRun 18233ms + mutation 265110ms
    assert client_report["side"] == "client"
    assert client_report["tool"] == "stryker"
    assert client_report["wall_clock_seconds"] == pytest.approx(287.355)


# --------------------------------------------------------------------------- #
# AC-6: the kill matrix is a set of killers, not the first one
# --------------------------------------------------------------------------- #


def test_every_failing_test_in_a_row_is_credited_as_a_killer(server_report):
    # This is what `--maxfail=0` buys. Under mutmut's forced `-x` only the first
    # failing test is ever recorded, so the second one here would be reported as
    # having killed nothing — a false "delete this test", the most expensive
    # output this pilot can produce.
    killed_by = _mutant(server_report, f"{PILOT}.x_classify__mutmut_1")["killed_by"]
    assert killed_by == [
        "tests/test_example_pilot.py::test_classify_rejects_a_negative_budget",
        "tests/test_example_pilot.py::test_classify_rounds_to_the_floor",
    ]


def test_a_passing_test_in_a_row_is_not_credited_as_a_killer(server_report):
    mutant = _mutant(server_report, f"{PILOT}.x_classify__mutmut_1")
    assert "tests/test_example_pilot.py::test_classify_logs_the_budget" not in mutant["killed_by"]


def test_a_surviving_mutant_has_no_killers(server_report):
    assert _mutant(server_report, f"{PILOT}.x_classify__mutmut_2")["killed_by"] == []


# --------------------------------------------------------------------------- #
# AC-7 (i): not killed = survived + no tests + skipped, as named sub-categories
# --------------------------------------------------------------------------- #


def test_survived_is_not_killed(server_report):
    mutant = _mutant(server_report, f"{PILOT}.x_classify__mutmut_2")
    assert mutant["classification"] == reducer.CLASSIFICATION_NOT_KILLED
    assert mutant["category"] == reducer.CATEGORY_SURVIVED


@pytest.mark.parametrize(
    "mutant_id", [f"{PILOT}.x_classify__mutmut_3", f"{PILOT}.x_threshold__mutmut_4"]
)
def test_no_tests_is_not_killed(server_report, mutant_id):
    # exit 5 and exit 33 are both "no tests" to mutmut.
    mutant = _mutant(server_report, mutant_id)
    assert mutant["classification"] == reducer.CLASSIFICATION_NOT_KILLED
    assert mutant["category"] == reducer.CATEGORY_NO_TESTS


def test_a_skip_is_not_killed(server_report):
    # AC-10. A skipped test executes nothing and asserts nothing, so a mutant
    # whose only covering test skips survived — it did not go untested.
    mutant = _mutant(server_report, f"{PILOT}.x_threshold__mutmut_1")
    assert mutant["classification"] == reducer.CLASSIFICATION_NOT_KILLED
    assert mutant["category"] == reducer.CATEGORY_SKIPPED


def test_the_three_not_killed_sub_categories_stay_distinct(server_report):
    categories = {
        m["category"]
        for m in server_report["mutants"]
        if m["classification"] == reducer.CLASSIFICATION_NOT_KILLED
    }
    assert categories == {
        reducer.CATEGORY_SURVIVED,
        reducer.CATEGORY_NO_TESTS,
        reducer.CATEGORY_SKIPPED,
    }


def test_a_skip_is_not_collapsed_into_no_tests(server_report):
    # The reason the sub-categories must stay apart: "no tests" reads to a
    # reviewer as "write a test", when the truth here is "a test covers it and
    # said nothing".
    assert (
        _mutant(server_report, f"{PILOT}.x_threshold__mutmut_1")["category"]
        != reducer.CATEGORY_NO_TESTS
    )


# --------------------------------------------------------------------------- #
# AC-7 (ii): NoCoverage is folded in with Survived; the covered-code score is not
# reported at all
# --------------------------------------------------------------------------- #


def test_no_coverage_is_not_killed_and_stays_in_the_denominator(client_report):
    mutant = _mutant(client_report, "3")
    assert mutant["classification"] == reducer.CLASSIFICATION_NOT_KILLED
    assert mutant["category"] == reducer.CATEGORY_NO_COVERAGE
    assert "3" in {
        m["mutant_id"]
        for m in client_report["mutants"]
        if m["classification"] in (reducer.CLASSIFICATION_KILLED, reducer.CLASSIFICATION_NOT_KILLED)
    }


def _keys(payload):
    if isinstance(payload, dict):
        for key, value in payload.items():
            yield key
            yield from _keys(value)
    elif isinstance(payload, list):
        for item in payload:
            yield from _keys(item)


def test_the_covered_code_score_is_never_reported(client_document, client_report):
    # `mutationScoreBasedOnCoveredCode` excludes exactly the NoCoverage mutants,
    # which is the case this pilot exists to surface. Reporting it would hand a
    # reader the flattering number.
    payload = reducer.reduce_run(
        client_document, side="client", control=_fixture("control-predictions-client.json")
    )
    for blob in (client_report, payload):
        assert "mutationScoreBasedOnCoveredCode" not in set(_keys(blob))
        assert "mutation_score_based_on_covered_code" not in set(_keys(blob))


# --------------------------------------------------------------------------- #
# AC-7 (iii): import-fatal is a third category, out of both numerator and
# denominator — and nothing unrecognised is ever rounded up into a kill
# --------------------------------------------------------------------------- #


def test_an_import_fatal_mutant_is_excluded_from_both_numerator_and_denominator(server_report):
    # mutmut scores exit 3 as `killed` ("internal error in pytest means a kill").
    # server/tests/conftest.py imports 20+ loregarden modules at module scope, so
    # an import-fatal mutant kills collection rather than behaviour.
    mutant = _mutant(server_report, f"{PILOT}.x_threshold__mutmut_2")
    assert mutant["classification"] == reducer.CLASSIFICATION_EXCLUDED
    assert mutant["category"] == reducer.CATEGORY_IMPORT_FATAL

    totals = reducer.score(server_report)
    assert totals["killed"] == 3
    assert totals["not_killed"] == 4
    assert totals["denominator"] == 7
    assert totals["excluded"] == 4
    assert totals["mutation_score"] == pytest.approx(3 / 7)


def test_the_score_names_its_numerator_and_denominator(server_report):
    totals = reducer.score(server_report)
    assert totals["mutation_score"] == pytest.approx(totals["killed"] / totals["denominator"])
    assert totals["killed"] + totals["not_killed"] == totals["denominator"]


@pytest.mark.parametrize(
    ("mutant_id", "tool_status"),
    [
        (f"{PILOT}.x_threshold__mutmut_5", "suspicious"),  # exit 35
        (f"{PILOT}.x_threshold__mutmut_6", "segfault"),  # exit -11
        (f"{PILOT}.xǁBudgetǁspend__mutmut_2", "not checked"),  # exit code null
    ],
)
def test_nothing_unrecognised_is_scored_as_a_kill(server_report, mutant_id, tool_status):
    # Killed is exit 1 and the timeout codes, and nothing else. Every other
    # verdict is excluded from both sides of the ratio and keeps mutmut's own
    # word, because scoring an unclear verdict as a kill errs upward and nobody
    # audits that direction.
    mutant = _mutant(server_report, mutant_id)
    assert mutant["classification"] == reducer.CLASSIFICATION_EXCLUDED
    assert mutant["category"] == tool_status


@pytest.mark.parametrize(("mutant_id", "category"), [("5", "compile error"), ("6", "ignored")])
def test_stryker_verdicts_that_are_not_a_test_result_are_excluded(
    client_report, mutant_id, category
):
    mutant = _mutant(client_report, mutant_id)
    assert mutant["classification"] == reducer.CLASSIFICATION_EXCLUDED
    assert mutant["category"] == category


def test_the_client_score_counts_no_coverage_and_drops_the_compile_errors(client_report):
    totals = reducer.score(client_report)
    assert (totals["killed"], totals["not_killed"], totals["excluded"]) == (2, 2, 2)
    assert totals["mutation_score"] == pytest.approx(0.5)


# --------------------------------------------------------------------------- #
# AC-7 (iv): a timeout is a kill, and the report names the instrument that fired
# --------------------------------------------------------------------------- #


def test_a_sigxcpu_timeout_is_a_kill_and_names_mutmut_as_the_instrument(server_report):
    mutant = _mutant(server_report, f"{PILOT}.x_threshold__mutmut_3")  # exit 24
    assert mutant["classification"] == reducer.CLASSIFICATION_KILLED
    assert mutant["category"] == reducer.CATEGORY_TIMEOUT
    assert mutant["timeout_instrument"] == reducer.TIMEOUT_MUTMUT_SIGXCPU


def test_a_pytest_timeout_is_a_kill_and_names_pytest_timeout_as_the_instrument(server_report):
    # pytest-timeout's SIGALRM fails the one test, so pytest exits 1 and mutmut
    # records an ordinary kill. Only the plugin's row says a timeout fired.
    mutant = _mutant(server_report, f"{PILOT}.xǁBudgetǁspend__mutmut_1")
    assert mutant["classification"] == reducer.CLASSIFICATION_KILLED
    assert mutant["category"] == reducer.CATEGORY_TIMEOUT
    assert mutant["timeout_instrument"] == reducer.TIMEOUT_PYTEST
    assert mutant["killed_by"] == ["tests/test_example_pilot.py::test_budget_spend_stops_at_zero"]


def test_a_stryker_timeout_is_a_kill_and_names_stryker_as_the_instrument(client_report):
    mutant = _mutant(client_report, "4")
    assert mutant["classification"] == reducer.CLASSIFICATION_KILLED
    assert mutant["category"] == reducer.CATEGORY_TIMEOUT
    assert mutant["timeout_instrument"] == reducer.TIMEOUT_STRYKER


def test_an_ordinary_kill_names_no_timeout_instrument(server_report):
    mutant = _mutant(server_report, f"{PILOT}.x_classify__mutmut_1")
    assert mutant["category"] == reducer.CATEGORY_KILLED
    assert mutant["timeout_instrument"] is None


# --------------------------------------------------------------------------- #
# AC-9: file:line, operator and status for every not-killed mutant
# --------------------------------------------------------------------------- #


def test_every_not_killed_mutant_reports_file_line_operator_and_status(
    server_report, client_report
):
    for report in (server_report, client_report):
        not_killed = [
            m for m in report["mutants"] if m["classification"] == reducer.CLASSIFICATION_NOT_KILLED
        ]
        assert not_killed
        for mutant in not_killed:
            if mutant["mutant_id"] in report["unindexed_mutants"]:
                continue
            assert mutant["file"]
            assert isinstance(mutant["line"], int)
            assert mutant["operator"]
            assert mutant["category"]


def test_a_mutant_missing_from_the_index_is_reported_not_blanked(server_report):
    # mutmut persists no operator and no original-source line for a mutant; the
    # run script derives both. A gap in that derivation must be visible, not a
    # blank cell in a review list that reads as "no operator reached this".
    missing = f"{PILOT}.x_threshold__mutmut_4"
    assert server_report["unindexed_mutants"] == [missing]
    mutant = _mutant(server_report, missing)
    assert mutant["line"] is None
    assert mutant["operator"] is None


def test_the_operator_list_ships_with_the_report(server_report, client_report):
    # Without it a zero-kill verdict is unreadable: some tests here guard
    # concurrency, migration order and prompt shape that no operator can reach.
    assert "operator_swap_op" in server_report["operators_in_play"]
    assert len(server_report["operators_in_play"]) == 15
    assert client_report["operators_in_play"] == [
        "ArithmeticOperator",
        "BlockStatement",
        "ConditionalExpression",
        "EqualityOperator",
        "OptionalChaining",
        "StringLiteral",
    ]


# --------------------------------------------------------------------------- #
# AC-11: the zero-kill list
# --------------------------------------------------------------------------- #


def test_zero_kill_tests_lists_a_test_that_ran_and_killed_nothing(server_report):
    zero = {row["test"]: row for row in reducer.zero_kill_tests(server_report)}
    assert "tests/test_example_pilot.py::test_classify_logs_the_budget" in zero
    assert zero["tests/test_example_pilot.py::test_classify_logs_the_budget"]["observed_as"] == [
        "passed"
    ]


def test_a_test_that_only_ever_skipped_is_a_zero_killer(server_report):
    # AC-10 on the reducer side: the skipped test is a zero-killer, and the
    # report says it only ever skipped, so a reviewer does not read it as a
    # test that ran and asserted nothing.
    zero = {row["test"]: row for row in reducer.zero_kill_tests(server_report)}
    row = zero["tests/test_example_pilot.py::test_threshold_reads_the_database"]
    assert row["observed_as"] == ["skipped"]


def test_zero_kill_tests_excludes_every_test_that_killed_something(server_report):
    zero = {row["test"] for row in reducer.zero_kill_tests(server_report)}
    assert zero == {
        "tests/test_example_pilot.py::test_classify_logs_the_budget",
        "tests/test_example_pilot.py::test_threshold_reads_the_database",
    }


def test_zero_kill_tests_names_the_mutants_the_test_did_cover(server_report):
    zero = {row["test"]: row for row in reducer.zero_kill_tests(server_report)}
    row = zero["tests/test_example_pilot.py::test_classify_logs_the_budget"]
    assert row["covered_mutants"] == [
        f"{PILOT}.x_classify__mutmut_1",
        f"{PILOT}.x_classify__mutmut_2",
    ]


def test_zero_kill_tests_works_the_same_way_on_the_stryker_side(client_report):
    zero = {row["test"] for row in reducer.zero_kill_tests(client_report)}
    assert zero == {"examplePilot > does not throw on a small budget"}


def test_a_test_that_never_ran_is_not_a_zero_killer(server_report):
    # A test the run never reached killed nothing because it was never asked to.
    # Listing it would put tests on a review list on no evidence at all.
    observed = set(server_report["tests"])
    assert "tests/test_example_pilot.py::test_never_collected" not in observed


# --------------------------------------------------------------------------- #
# AC-4: the control run gates every score
# --------------------------------------------------------------------------- #


def test_control_passes_when_every_prediction_matches(server_report):
    result = reducer.compare_control(server_report, _fixture("control-predictions-server.json"))
    assert result["passed"] is True
    assert [row["match"] for row in result["rows"]] == [True, True, True, True]


def test_control_rows_show_the_prediction_beside_the_outcome(server_report):
    result = reducer.compare_control(server_report, _fixture("control-predictions-server.json"))
    rows = {row["mutant"]: row for row in result["rows"]}
    skip_row = rows[f"{PILOT}.x_threshold__mutmut_1"]
    assert skip_row["predicted"] == reducer.CATEGORY_SKIPPED
    assert skip_row["actual"] == reducer.CATEGORY_SKIPPED


def test_control_fails_when_any_prediction_misses(server_report):
    result = reducer.compare_control(
        server_report, _fixture("control-predictions-server-mismatch.json")
    )
    assert result["passed"] is False
    missed = [row for row in result["rows"] if not row["match"]]
    assert [row["mutant"] for row in missed] == [f"{PILOT}.x_threshold__mutmut_1"]
    assert missed[0]["predicted"] == reducer.CATEGORY_KILLED
    assert missed[0]["actual"] == reducer.CATEGORY_SKIPPED


def test_control_fails_when_a_predicted_mutant_is_absent_from_the_run(server_report):
    # A control whose mutant never ran proves nothing, and must not read as a
    # pass: that is this repo's silently-failing mutation control, again.
    result = reducer.compare_control(
        server_report,
        {
            "side": "server",
            "predictions": [{"mutant": f"{PILOT}.x_absent__mutmut_1", "bucket": "killed"}],
        },
    )
    assert result["passed"] is False
    assert result["rows"][0]["actual"] is None


def test_no_score_is_reported_when_the_control_failed(server_document):
    payload = reducer.reduce_run(
        server_document,
        side="server",
        control=_fixture("control-predictions-server-mismatch.json"),
    )
    assert payload["mutation_score"] is None
    assert payload["control"]["passed"] is False
    assert f"{PILOT}.x_threshold__mutmut_1" in payload["score_refused_because"]


def test_no_score_is_reported_when_there_was_no_control_at_all(server_document):
    payload = reducer.reduce_run(server_document, side="server", control=None)
    assert payload["mutation_score"] is None
    assert payload["score_refused_because"]


def test_a_score_is_reported_once_the_control_passed(server_document):
    payload = reducer.reduce_run(
        server_document, side="server", control=_fixture("control-predictions-server.json")
    )
    assert payload["control"]["passed"] is True
    assert payload["mutation_score"] == pytest.approx(3 / 7)
    assert payload.get("score_refused_because") in (None, "")


def test_the_not_killed_list_survives_a_refused_score(server_document):
    # Refusing the score is not refusing the run: the surviving mutants and the
    # zero-kill list are what a person reads to find out why the control failed.
    payload = reducer.reduce_run(
        server_document,
        side="server",
        control=_fixture("control-predictions-server-mismatch.json"),
    )
    assert payload["not_killed"]
    assert payload["zero_kill_tests"]


# --------------------------------------------------------------------------- #
# AC-7: the reducer is pure, and prints JSON
# --------------------------------------------------------------------------- #


_FORBIDDEN_IMPORTS = {
    "subprocess",
    "socket",
    "http",
    "urllib",
    "requests",
    "httpx",
    "sqlite3",
    "sqlmodel",
    "sqlalchemy",
    "loregarden",
    "os.popen",
}


def test_the_reducer_imports_nothing_impure():
    tree = ast.parse(_REDUCER.read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module.split(".")[0])
    assert not imported & _FORBIDDEN_IMPORTS, sorted(imported & _FORBIDDEN_IMPORTS)


def test_the_reducer_prints_json_to_stdout(tmp_path):
    out = subprocess.run(
        [
            sys.executable,
            str(_REDUCER),
            "--side",
            "server",
            "--report",
            str(_FIXTURES / "mutmut-pilot-run.json"),
            "--control",
            str(_FIXTURES / "control-predictions-server.json"),
        ],
        capture_output=True,
        text=True,
        check=False,
        cwd=tmp_path,
    )
    assert out.returncode == 0, out.stderr
    payload = json.loads(out.stdout)
    assert payload["mutation_score"] == pytest.approx(3 / 7)


def test_the_reducer_output_is_json_serialisable(server_document, client_document):
    for document, side, control in (
        (server_document, "server", "control-predictions-server.json"),
        (client_document, "client", "control-predictions-client.json"),
    ):
        payload = reducer.reduce_run(document, side=side, control=_fixture(control))
        json.dumps(payload)


# --------------------------------------------------------------------------- #
# AC-1 / AC-6: the configuration the run depends on, pinned where a regression
# in it is cheap to see rather than a wrong number six hundred seconds later
# --------------------------------------------------------------------------- #


def _mutmut_block():
    text = _SERVER_PYPROJECT.read_text()
    start = text.index("[tool.mutmut]")
    rest = text[start + len("[tool.mutmut]") :]
    end = rest.find("\n[")
    return rest if end == -1 else rest[:end]


def test_mutmut_config_defeats_the_forced_dash_x():
    block = _mutmut_block()
    assert '"--maxfail=0"' in block
    assert '"-p"' in block and '"mutmut_killers"' in block


def test_maxfail_zero_is_configured_and_says_why():
    # mutmut forces `-x` in harness._pytest_args_regular_run. `-x` is
    # store_const const=1 dest=maxfail, and the later-appended `--maxfail=0`
    # writes the same dest, so it wins. Without the comment the next reader
    # deletes it as a slow default.
    comments = "\n".join(
        line for line in _mutmut_block().splitlines() if line.lstrip().startswith("#")
    ).lower()
    assert "-x" in comments
    assert "first killer" in comments or "only the first" in comments


@pytest.mark.parametrize(
    "setting",
    ["max_stack_depth", "mutate_only_covered_lines", "also_copy"],
)
def test_mutmut_config_names_the_sandbox_settings(setting):
    assert setting in _mutmut_block()


def test_mutmut_config_copies_the_kill_matrix_plugin_into_the_sandbox():
    # mutmut runs pytest with cwd=mutants/. A plugin that is not in `also_copy`
    # is not there, and `-p mutmut_killers` fails the whole run.
    assert "scripts/mutation/mutmut_killers.py" in _mutmut_block()


def test_the_kill_matrix_plugin_keys_its_output_by_the_mutant_under_test():
    source = _PLUGIN.read_text()
    assert "MUTANT_UNDER_TEST" in source


def test_the_coverage_map_is_never_used_as_the_kill_matrix():
    # mutmut's `tests_by_mangled_function_name` is COVERAGE. Substituting it for
    # kills omits exactly the tests that touch the code and assert nothing,
    # which are the tests the zero-kill list exists to find (ticket 434).
    for path in sorted((_ROOT / "scripts" / "mutation").rglob("*")):
        if path.is_file() and path.suffix in (".py", ".sh", ".json", ".toml"):
            assert "tests_by_mangled_function_name" not in path.read_text(), path
    assert "tests_by_mangled_function_name" not in _mutmut_block()


def test_stryker_config_scopes_the_pilot_and_asks_for_per_test_coverage():
    config = json.loads(_STRYKER_CONFIG.read_text())
    assert config["coverageAnalysis"] == "perTest"
    assert "json" in config["reporters"]
    assert len(config["mutate"]) == 1


@pytest.mark.parametrize(
    "pattern", [".stryker-tmp", "data/", ".profile/", "server/.venv", "server/mutants"]
)
def test_stryker_config_ignores_the_trees_that_would_be_copied_into_the_sandbox(pattern):
    config = json.loads(_STRYKER_CONFIG.read_text())
    ignored = " ".join(config["ignorePatterns"])
    assert pattern in ignored
