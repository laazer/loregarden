"""The one spelling of a "Prevention" test reference this repository accepts.

A bug's fix names the test proving the state cannot be entered. Two sides read
that value: `.github/scripts/pr_fix_coverage_check.py` on the PR, and
`loregarden_record_fix_coverage` when the spec stage writes it
(`server/loregarden/services/fix_coverage.py`). Each carried its own copy of
the accepted shape, only the PR check grew a jest branch, and so a client-side
`fix:` PR had no Prevention value that passed both: the record refused what CI
already accepted (lg-carry-product-1384).

What is shared is the **shape** of a reference plus the one refusal naming both
accepted spellings. What is deliberately *not* shared is existence: at spec
time the prevention test is planned, not written, so the record checks shape
alone and the PR check proves later that the file and the test are really
there. That asymmetry is why this module reads no files.

It lives here, rather than in the server package, because `.github/scripts/` is
the only directory the toolchain holds to Python 3.9 and the standard library
(`.lefthook/scripts/py-staged-paths.sh`), which is the hard constraint on code
the CI script imports under the system `python3`. The dependency points
service -> script and never the reverse. Keep it stdlib-only, filesystem-free,
and parsable under 3.9.
"""

from __future__ import annotations

import re

#: Every file name jest's `testMatch` collects. A shape narrowed to `.test.ts`
#: would silently refuse `.spec.tsx`, which jest does run.
JEST_FILE = r"[\w./-]+\.(?:test|spec)\.tsx?"

#: A pytest reference, `path/to/test_file.py::test_name`. A pytest test is an
#: identifier, so the name is matched as one: loosening this to any `path::name`
#: would let a client reference through the python branch, where none of the
#: jest rules (placement, skipped, named at runtime) are ever applied.
PY_TEST_REF = re.compile(r"(?P<path>[\w./-]+\.py)::(?P<name>test_\w+)")

#: A jest reference. A jest test is named by a string, so the reference quotes
#: that string exactly as it is passed to `it()`/`test()`.
JEST_TEST_REF = re.compile(rf'(?P<path>{JEST_FILE})::"(?P<name>(?:[^"\\\n]|\\.)+)"')

#: A jest file whose test name was left unquoted. Matched so the refusal can
#: say what is wrong with it, rather than claiming no test was named at all.
JEST_UNQUOTED_REF = re.compile(rf'(?P<path>{JEST_FILE})::(?!")')

#: The one wording for "this is not a test reference", used verbatim by every
#: refusal about Prevention: the PR check's finding, the record's own
#: `ValueError`, the spec-stage rejection, the PreToolUse deny message and the
#: `prevention` field description an agent reads before writing a value. Three
#: places wording this themselves is how the python-only hint outlived the
#: jest support it was already wrong about.
PREVENTION_SHAPE = (
    "as `path/to/test_file.py::test_name`, or "
    '`path/to/__tests__/file.test.ts::"the exact jest test name"`'
)
