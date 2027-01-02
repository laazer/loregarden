"""Every merge-queue stop path writes a coded reason (lg-tickets-reach-2978).

Pattern: `test_block_settlement.BLOCK_WRITERS`. `STOP_PATHS` pins each place in
`merge_queue_loop` that ends an entry, with the reason it names; discovery reads
the module's source, so a new stop path that is not listed here, or that ends an
entry without a reason, fails before it ships. The paths are driven end to end in
`test_merge_queue_loop.STOP_CASES`.
"""

from __future__ import annotations

import ast
import inspect
import pathlib
from unittest import mock

import pytest
from loregarden.config import settings
from loregarden.models.domain import MergeQueueEntry, MergeQueueStopReason
from loregarden.services import merge_queue_loop
from loregarden.services.merge_queue_stop_reasons import (
    STOP_POLICIES,
    failed_checks_reason,
    retries_left,
    stop_policy,
)
from tests.source_ast import parse_source

SERVICES = pathlib.Path(merge_queue_loop.__file__).parent

#: (function, the reason expression it passes). A dynamic expression lists the
#: reasons it can produce in `DYNAMIC_REASONS`.
STOP_PATHS: frozenset[tuple[str, str]] = frozenset(
    {
        ("_begin_staging", "MergeQueueStopReason.ATTEMPTS_EXHAUSTED"),
        ("_unpushable", "staged.reason"),
        ("_conflicted", "MergeQueueStopReason.CONFLICT"),
        ("_wait", "MergeQueueStopReason.CHECKS_TIMED_OUT"),
        ("_wait", "MergeQueueStopReason.NO_CHECKS_TO_VERIFY"),
        ("_checks_failed", "MergeQueueStopReason.CHECKS_NEVER_STARTED"),
        ("_checks_failed", "failed_checks_reason([r.name for r in failing])"),
        ("_land", "MergeQueueStopReason.TREE_MISMATCH"),
        ("_merge_refused", "MergeQueueStopReason.MERGE_REFUSED"),
        ("_merge_unanswered", "MergeQueueStopReason.MERGE_UNANSWERED"),
        ("_confirm_merged", "MergeQueueStopReason.MERGE_UNCONFIRMED"),
        ("_confirm_merged", "MergeQueueStopReason.LANDED_DIFFERENT_TREE"),
        ("_closed_outside", "MergeQueueStopReason.CLOSED_OUTSIDE_QUEUE"),
    }
)

DYNAMIC_REASONS: dict[str, frozenset[MergeQueueStopReason]] = {
    "staged.reason": frozenset(
        {MergeQueueStopReason.MERGE_UNDETERMINED, MergeQueueStopReason.BASE_FETCH_FAILED}
    ),
    "failed_checks_reason([r.name for r in failing])": frozenset(
        {MergeQueueStopReason.CHECKS_FAILED, MergeQueueStopReason.FLAKY_CHECK_FAILED}
    ),
}

#: Where a stop is carried out: they write the terminal state and file the card.
STOP_WRITERS = frozenset({"_stop", "_conflicted"})
_TERMINAL = frozenset({"MergeQueueState.FAILED", "MergeQueueState.TIMED_OUT"})


def _functions(tree: ast.AST) -> list[ast.FunctionDef]:
    return [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]


def _calls(func: ast.FunctionDef, name: str) -> list[ast.Call]:
    return [
        node
        for node in ast.walk(func)
        if isinstance(node, ast.Call)
        and (
            (isinstance(node.func, ast.Attribute) and node.func.attr == name)
            or (isinstance(node.func, ast.Name) and node.func.id == name)
        )
    ]


def _keyword(call: ast.Call, name: str) -> str | None:
    for keyword in call.keywords:
        if keyword.arg == name:
            return ast.unparse(keyword.value)
    return None


def _discovered_stop_paths() -> set[tuple[str, str]]:
    tree = ast.parse(inspect.getsource(merge_queue_loop))
    found: set[tuple[str, str]] = set()
    for func in _functions(tree):
        for call in _calls(func, "_stop"):
            found.add((func.name, _keyword(call, "reason") or "<no reason>"))
        for call in _calls(func, "report_stopped"):
            if func.name == "_stop":
                continue
            reason = ast.unparse(call.args[2]) if len(call.args) > 2 else "<no reason>"
            found.add((func.name, reason))
    return found


def test_every_stop_path_is_listed_with_the_reason_it_writes():
    assert _discovered_stop_paths() == set(STOP_PATHS)


def test_the_listed_stop_paths_name_every_reason_there_is():
    named = set()
    for _, expression in STOP_PATHS:
        if expression in DYNAMIC_REASONS:
            named |= DYNAMIC_REASONS[expression]
        else:
            named.add(MergeQueueStopReason[expression.split(".")[1]])
    assert named == set(MergeQueueStopReason) - {MergeQueueStopReason.NONE}


def test_only_the_stop_writers_end_an_entry_and_each_records_its_reason():
    """A transition into FAILED or TIMED_OUT anywhere else would skip the reason and card.

    An offender names both `transition` and `MergeQueueState`, so a file without them
    is not parsed: 8 of 961 have both, and parsing the rest took 4-7s on CI.
    """
    offenders = []
    writers_seen = set()
    for path in sorted(SERVICES.rglob("*.py")):
        source = path.read_text()
        if "transition" not in source or "MergeQueueState" not in source:
            continue
        tree = parse_source(source, str(path))
        for func in _functions(tree):
            for call in _calls(func, "transition"):
                if _keyword(call, "state") not in _TERMINAL:
                    continue
                writers_seen.add(func.name)
                if func.name not in STOP_WRITERS or _keyword(call, "stop_reason") is None:
                    offenders.append(f"{path.name}:{func.name}:{call.lineno}")
    assert offenders == []
    assert writers_seen, "the scan read no file that ends an entry, so it checked nothing"


def test_every_reason_has_an_action_for_the_card():
    assert set(STOP_POLICIES) == set(MergeQueueStopReason) - {MergeQueueStopReason.NONE}
    assert all(policy.action.strip() for policy in STOP_POLICIES.values())


def test_a_reason_with_no_policy_is_refused_rather_than_carded_blank():
    with pytest.raises(ValueError, match="no policy"):
        stop_policy(MergeQueueStopReason.NONE)


def test_the_retryable_classes_are_exactly_the_ones_shown_to_recover():
    assert {reason for reason, policy in STOP_POLICIES.items() if policy.retryable} == {
        MergeQueueStopReason.CHECKS_TIMED_OUT,
        MergeQueueStopReason.FLAKY_CHECK_FAILED,
        MergeQueueStopReason.BASE_FETCH_FAILED,
        MergeQueueStopReason.MERGE_UNANSWERED,
    }


@pytest.mark.parametrize(
    ("failing", "reason"),
    [
        (["Suite time (vs main)"], MergeQueueStopReason.FLAKY_CHECK_FAILED),
        (["Suite time (vs main)", "Server (Python)"], MergeQueueStopReason.CHECKS_FAILED),
        (["Server (Python)"], MergeQueueStopReason.CHECKS_FAILED),
        ([], MergeQueueStopReason.CHECKS_FAILED),
    ],
)
def test_a_failure_is_flaky_only_when_every_failing_check_is_known_flaky(failing, reason):
    assert failed_checks_reason(failing) is reason


@pytest.mark.parametrize(
    ("reason", "spent", "left"),
    [
        (MergeQueueStopReason.CHECKS_TIMED_OUT, 0, 2),
        (MergeQueueStopReason.CHECKS_TIMED_OUT, 1, 1),
        (MergeQueueStopReason.CHECKS_TIMED_OUT, 2, 0),
        (MergeQueueStopReason.CHECKS_TIMED_OUT, 5, 0),
        (MergeQueueStopReason.MERGE_UNANSWERED, 0, 2),
        (MergeQueueStopReason.MERGE_UNANSWERED, 2, 0),
        (MergeQueueStopReason.MERGE_REFUSED, 0, 0),
        (MergeQueueStopReason.CHECKS_FAILED, 0, 0),
        (MergeQueueStopReason.CONFLICT, 0, 0),
    ],
)
def test_retries_are_bounded_and_only_for_retryable_reasons(reason, spent, left):
    entry = MergeQueueEntry(
        workspace_id="w", pr_number=1, head_sha="a" * 40, position=1, auto_retries=spent
    )
    with mock.patch.object(settings, "merge_queue_auto_retries", 2):
        assert retries_left(entry, reason) == left
