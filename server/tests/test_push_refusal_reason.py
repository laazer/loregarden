"""`push_refusal_reason`: a failed push read into the check that failed it."""

from __future__ import annotations

from loregarden.services.push_refusal_reason import failed_checks, plain, read_failed_push

#: Shaped on the live blob-core-absorption-131 refusal, 2026-12-17 19:25Z.
HOOK_OUTPUT = (
    "FAILED tests/test_tripo_image_to_mesh_provider.py::test_default_provider_stays_stub\n"
    "1 failed, 1753 passed, 11 xfailed in 14.87s\n"
    "\x1b[38;2;6;6;6mcapacity: 'pre-push web-backend-tests · blobert@main' exited 1 after "
    "waiting 0s and running 15s, on 1.0 of 1 cpus\x1b[0m\n"
    "capacity: 'pre-push godot-tests · blobert@main' exited 0 after waiting 0s\n"
    "  🥊  web-backend-tests (15.1 seconds)\n"
    "  🥊  py-tests\n"
    "exit status 1\n"
)


def test_the_checks_that_failed_are_named_once_each_and_passing_ones_not_at_all():
    assert failed_checks(HOOK_OUTPUT) == ["pre-push web-backend-tests (exit 1)", "py-tests"]


def test_colour_codes_are_stripped():
    assert "\x1b" not in plain(HOOK_OUTPUT)


def test_a_failed_check_makes_it_a_refusal_even_when_the_deadline_stopped_it():
    outcome = read_failed_push(None, HOOK_OUTPUT, 600)
    assert outcome.refused
    assert outcome.reason.startswith(
        "failed pre-push web-backend-tests (exit 1), py-tests (then stopped at 600s)"
    )
    assert "test_default_provider_stays_stub" in outcome.reason


def test_a_push_stopped_before_any_check_failed_is_unfinished_not_refused():
    outcome = read_failed_push(None, "capacity: waiting for host capacity — 2 ahead\n", 600)
    assert not outcome.refused
    assert outcome.reason.startswith("unfinished: stopped at 600s before any check failed")


def test_a_rejection_no_check_names_still_counts_as_refused():
    outcome = read_failed_push(1, "! [rejected] main -> main (non-fast-forward)\n", 600)
    assert outcome.refused and outcome.reason.startswith("git exited 1.")


#: Shaped on the live blob-core-absorption-131 refusal, 2026-12-18 00:23Z: lefthook
#: printed the failing py-tests-ci block first and the passing frontend block last.
PARALLEL_OUTPUT = (
    "╭──────────────────────────────╮\n"
    "│ 🥊 lefthook  v2.1.10   hook:  \x1b[1mpre-push\x1b[m │\n"
    "╰──────────────────────────────╯\n"
    "┃  py-tests-ci ❯ \n"
    "FAILED tests/ci/test_parallel_hook_execution.py::"
    "TestRequirement03LefthookParallelContract::test_pre_push_globs_match_spec\n"
    "2 failed, 3055 passed, 17 skipped in 105.14s\n"
    "capacity: 'pre-push py-tests-ci · loregarden-backup-push-checkout' exited 1 after "
    "waiting 0s and running 1m05s, on 0.8 of 0.5 cpus\n"
    "\n"
    "exit status 1\n"
    "┃  web-frontend-tests ❯ \n"
    + "".join(f" ✓ src/component_{i}.test.ts (1 test) 1ms\n" for i in range(30))
    + " Test Files  235 passed (235)\n"
    "capacity: 'pre-push web-frontend-tests · loregarden-backup-push-checkout' exited 0\n"
    "\x1b[38;2;56;56;56m  ────────────────────────────────────\x1b[m\n"
    "summary: (done in 703.82 seconds)\n"
    "✔️ web-frontend-tests (162.68 seconds)\n"
    "🥊 py-tests-ci (65.77 seconds)\n"
    "error: failed to push some refs to 'github.com:laazer/blobert.git'\n"
)


def test_the_reason_quotes_the_failing_commands_own_output_not_whatever_finished_last():
    reason = read_failed_push(1, PARALLEL_OUTPUT, 1500).reason

    assert reason.startswith("failed pre-push py-tests-ci (exit 1). Output of py-tests-ci:")
    assert "test_pre_push_globs_match_spec" in reason
    assert "src/component_" not in reason, "quoted the passing frontend block"


def test_without_colour_lefthook_marks_a_failure_with_a_cross_and_it_is_still_quoted():
    no_colour = PARALLEL_OUTPUT.replace("🥊 py-tests-ci", "✗ py-tests-ci")

    assert "test_pre_push_globs_match_spec" in read_failed_push(1, no_colour, 1500).reason


def test_a_failed_command_with_no_block_falls_back_to_the_end_of_all_output():
    reason = read_failed_push(1, HOOK_OUTPUT, 600).reason

    assert "Last output:" in reason and "test_default_provider_stays_stub" in reason


def test_when_the_failing_command_finished_last_its_quote_stops_at_lefthooks_summary():
    failing_last = (
        "┃  py-tests-ci ❯ \n"
        + "".join(f"FAILED tests/ci/test_x.py::test_{i}\n" for i in range(14))
        + "14 failed, 3043 passed in 105.14s\n"
        "exit status 1\n"
        "  ────────────────────────────────────\n"
        "summary: (done in 703.82 seconds)\n"
        "✔️ web-frontend-tests (162.68 seconds)\n"
        "🥊 py-tests-ci (65.77 seconds)\n"
        "error: failed to push some refs to 'github.com:laazer/blobert.git'\n"
    )
    reason = read_failed_push(1, failing_last, 1500).reason

    assert "14 failed, 3043 passed" in reason
    assert "summary:" not in reason and "failed to push some refs" not in reason
