"""A pull request description is cut to what GitHub accepts before it is sent.

GitHub refuses a body past 65536 characters, and the refusal used to fail a whole
publish at `open_pr` with the branch already pushed.
"""

from loregarden.services.git.git_automation import (
    GENERATED_END,
    GENERATED_START,
    PR_BODY_LIMIT,
    fit_pr_body,
    generated_body,
    generated_text,
)


def test_a_body_inside_the_limit_is_untouched() -> None:
    body = generated_body("short enough")
    assert fit_pr_body(body) == body


def test_a_body_past_the_limit_is_cut_to_fit() -> None:
    fitted = fit_pr_body(generated_body("x" * (PR_BODY_LIMIT * 2)))
    assert len(fitted) <= PR_BODY_LIMIT


def test_the_cut_body_says_it_was_cut_and_how_much() -> None:
    fitted = fit_pr_body(generated_body("x" * (PR_BODY_LIMIT + 10_000)))
    assert "Trimmed to fit GitHub's" in fitted
    assert "characters cut" in fitted


def test_the_cut_keeps_the_generated_markers() -> None:
    fitted = fit_pr_body(generated_body("x" * (PR_BODY_LIMIT * 2)))
    assert fitted.count(GENERATED_START) == 1
    assert fitted.count(GENERATED_END) == 1
    assert generated_text(fitted) is not None


def test_words_a_person_wrote_outside_the_markers_survive_the_cut() -> None:
    body = "A note from a person.\n\n" + generated_body("x" * (PR_BODY_LIMIT * 2))
    fitted = fit_pr_body(body)
    assert fitted.startswith("A note from a person.")
    assert len(fitted) <= PR_BODY_LIMIT


def test_a_body_with_no_markers_is_still_cut_to_fit() -> None:
    fitted = fit_pr_body("y" * (PR_BODY_LIMIT + 5_000))
    assert len(fitted) <= PR_BODY_LIMIT
    assert "Trimmed to fit GitHub's" in fitted


def test_a_body_whose_overflow_is_all_markers_and_notice_still_fits() -> None:
    body = "z" * (PR_BODY_LIMIT - 10) + generated_body("w" * 500)
    fitted = fit_pr_body(body)
    assert len(fitted) <= PR_BODY_LIMIT
