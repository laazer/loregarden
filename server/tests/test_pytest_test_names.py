"""An id naming the wrong class is refused while the verifier can still fix it.

Eight criteria on lmkr-deploy-product-54 were settled on ids whose test name was
in the file and whose class was not; pytest found none of them.
"""

from __future__ import annotations

import pytest
from loregarden.services.criterion_test_ids import _line
from loregarden.services.named_tests import named_test_exists

FILE = "tests/test_box.py"
SOURCE = """
class TestBox:
    def test_starts(self): ...
    class TestInner:
        async def test_nested(self): ...

class TestShared(Base):
    def test_own(self): ...

def test_alone():
    def test_hidden(): ...

test_made = make_test()
NAMES = ["test_listed"]
"""


@pytest.fixture(name="root")
def root_fixture(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / FILE).write_text(SOURCE)
    return tmp_path


@pytest.mark.parametrize(
    "name",
    [
        "TestBox::test_starts",
        "TestBox::test_starts[a::b]",
        "TestBox::TestInner::test_nested",
        "test_alone",
        "TestShared::test_starts",  # may be inherited
        "test_made",  # no def spells it
        "TestBox::test_listed",
    ],
)
def test_an_id_that_is_or_may_be_right_resolves(root, name):
    assert named_test_exists(root, f"{FILE}::{name}")


@pytest.mark.parametrize(
    ("name", "meant"),
    [
        ("TestCrate::test_starts", "TestBox::test_starts"),
        ("test_starts", "TestBox::test_starts"),
        ("TestInner::test_nested", "TestBox::TestInner::test_nested"),
        ("TestBox::test_alone", "test_alone"),
    ],
)
def test_an_id_with_the_wrong_class_is_refused_with_the_right_one(root, name, meant):
    assert not named_test_exists(root, f"{FILE}::{name}")
    assert f"{FILE}::{meant}" in _line(root, f"{FILE}::{name}")


def test_a_file_that_does_not_parse_is_left_to_pytest(root):
    (root / FILE).write_text("def test_starts(:\n")
    assert named_test_exists(root, f"{FILE}::TestAny::test_starts")
