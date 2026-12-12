"""R6: 0123's ui-design role refresh, and the sentinel it gates on.

`_refresh_ux_design_role` (`loregarden/db/migrations_ux_lanes.py:174`) reads
`settings.seed_context_dir / _UX_DESIGN_ROLE_FILE` and copies it into the
`ui-design-decision` role body — but only after deciding the live body has no
`_STAGE_REPORT_SENTINEL` section (`:152`). The refresh exists to PUT that
section there, so a seed shipping without it makes the migration a permanent
no-op: it reads the file, writes a body that still lacks the sentinel, and the
ui-design stage keeps blocking with nothing failing anywhere.

Its own module, deliberately: the coverage this migration was missing would
otherwise go in `tests/test_migrations.py`, which is 2118 of its 2500-line cap,
and editing it would make that cap this ticket's for no gain.
"""

from __future__ import annotations

from loregarden.db.migrations_ux_lanes import (
    _STAGE_REPORT_SENTINEL,
    _UX_DESIGN_ROLE_FILE,
)
from tests.role_refresh_helpers import seed_body


def test_the_seed_carries_the_sentinel_the_refresh_exists_to_install():
    """R6. Mutant: edit the seed's outcome section and rename the sentinel.

    Nothing else in the tree reads this pair together. The migration's own
    guard at `:152` would then find no sentinel in the live body, pass the
    check, copy in a body that still has none, and report success — and the
    next run would do it again, because the condition it gates on is still
    true. One statement, the migration's two constants and the sanctioned seed
    read, so the tightened census predicate counts it.
    """
    assert _STAGE_REPORT_SENTINEL in seed_body(_UX_DESIGN_ROLE_FILE), (
        f"{_UX_DESIGN_ROLE_FILE} does not carry {_STAGE_REPORT_SENTINEL!r}, so 0123's "
        "refresh copies a body that still lacks the section it exists to install and the "
        "ui-design stage keeps blocking"
    )


def test_the_seed_is_not_empty():
    """Edge: `:179` declines on a body that is whitespace.

    Separate from the sentinel check because the two fail for different
    reasons, and an empty file reads as 'sentinel missing' otherwise.
    """
    assert seed_body(_UX_DESIGN_ROLE_FILE).strip(), (
        f"{_UX_DESIGN_ROLE_FILE} is empty, so 0123 declines and only logs about it"
    )
