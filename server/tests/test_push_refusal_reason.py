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
