"""Vocabulary for a ticket's claim on a file (`services.path_claims`).

A ticket claims the files its plan names, the files its runs have changed, and
the files an agent declared mid-run. The source says which, because a plan is a
prediction, a declaration is an intent and a changed path is a fact, and the
agent reading the warning should weigh them differently.
"""

from __future__ import annotations

from enum import StrEnum


class PathClaimSource(StrEnum):
    """Where a ticket's claim on a path comes from."""

    #: Named in the newest plan artifact's `modules_touched`.
    PLANNED = "planned"
    #: Declared by an agent mid-run with `loregarden_claim_paths`.
    DECLARED = "declared"
    #: In some run's recorded `changed_paths_json`.
    OBSERVED = "observed"


class StageParkReason(StrEnum):
    """Why a STAGE_PARK approval was raised, when its resolution depends on it.

    Stored in the approval's `tool_name`, which a park otherwise leaves empty.
    A park without a reason is the environment or boundary park, whose reject
    blocks in place.
    """

    #: An open sibling in the same landing tree claims files this ticket is
    #: about to write. Rejecting makes the ticket wait for the sibling.
    SIBLING_OVERLAP = "sibling_overlap"


class ClaimOutcome(StrEnum):
    """Whether a claims read answered, and when it did not, that it did not.

    Three members, and the members are the verdict alone: the cause travels
    beside it as an itemised `ClaimDropReason` mapping, so adding a cause never
    widens what a consumer switches on. `RetrievalEmptiness` in this same tree
    fused the two and has five members for that reason; this is the shape
    `MapStatus` and `ChangedPathsOutcome` already use.
    """

    #: Rows were read and at least one was found.
    FOUND = "found"
    #: Everything was read, nothing was dropped, and the answer is zero.
    EMPTY = "empty"
    #: The answer is not known. Never to be read as a zero.
    UNAVAILABLE = "unavailable"


class ClaimDropReason(StrEnum):
    """Why a ticket's claim on a file went unread, recorded where it was dropped.

    Each member has a producer in this tree and a live count (spec
    `d06b6aa6` §0, measured 2026-11-24 over 847 plan artifacts and 4,001 runs
    with recorded changed paths). The three causes the ticket's source project
    names — a path outside the repository, absent from disk, or in an ignored
    path — are deliberately not here: nothing in this tree can emit them, and a
    cause that never fires reads, to the next author, as a cause that never
    fires.
    """

    #: A plan with no `modules_touched`, or an empty one. 479 of 847.
    PLAN_NAMES_NO_FILES = "plan_names_no_files"
    #: `modules_touched` is a shape nothing knows. 79 of 847.
    PLAN_SHAPE_UNKNOWN = "plan_shape_unknown"
    #: `modules_touched` is a count summary (`{"new": 3}`), naming no file.
    PLAN_IS_COUNT_SUMMARY = "plan_is_count_summary"
    #: Every `modules_touched` entry is prose, so none names a path. 8 of 847.
    PLAN_ENTRY_NAMES_NO_PATH = "plan_entry_names_no_path"
    #: A plan artifact exists but none holds a usable plan object. 0 of 847.
    PLAN_CONTENT_UNREADABLE = "plan_content_unreadable"
    #: A run's `changed_paths_json` could not be read. 0 of 4,001.
    RUN_PATHS_UNREADABLE = "run_paths_unreadable"
    #: The landing tree or its open tickets could not be enumerated.
    SIBLING_ENUMERATION_FAILED = "sibling_enumeration_failed"
