"""Every command loregarden starts gets a locale, even when its launcher gave it none.

lmkr-execution-leaves-91 could never land: loregarden's server had no LANG, so a
Python child under land verification coerced its own locale (PEP 538) and grew
an `LC_CTYPE` that loremaker's env-shape test rejected, while the same test
passed in every agent's shell, which had LANG from the user's profile.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest
from loregarden.services.locale_env import DEFAULT_LOCALE, prime_locale_env
from tests.repo_paths import REPO_ROOT


def test_a_process_with_no_locale_gets_the_default():
    environ = {"PATH": "/bin", "LC_CTYPE": "C.UTF-8"}

    assert prime_locale_env(environ) is True
    assert environ["LANG"] == DEFAULT_LOCALE


@pytest.mark.parametrize("chosen", [{"LANG": "en_GB.UTF-8"}, {"LC_ALL": "de_DE.UTF-8"}])
def test_a_locale_the_launcher_chose_is_kept(chosen):
    environ = dict(chosen)

    assert prime_locale_env(environ) is False
    assert environ == chosen


def test_a_blank_lang_is_no_locale():
    environ = {"LANG": "  "}

    assert prime_locale_env(environ) is True
    assert environ["LANG"] == DEFAULT_LOCALE


#: loremaker's shape, run under land verification's environment: a runtime that
#: keeps only PATH/HOME/LANG/PYTHON*, starting a Python child that prints its
#: own environment's keys.
_LOREMAKER_SHAPE = r"""
import json, os, subprocess, sys
import loregarden.config  # every entry point imports it
from loregarden.services.land_verification import _verify_base_env

keep = {"PATH", "HOME", "LANG", "PYTHONPATH", "PYTHONNOUSERSITE"}
minimal = {k: v for k, v in _verify_base_env().items() if k in keep or k.startswith("PYTHON")}
child = subprocess.run(
    [sys.executable, "-c", "import json, os; print(json.dumps(sorted(os.environ)))"],
    env=minimal, capture_output=True, text=True, check=True,
)
print(child.stdout.strip())
"""


def test_a_python_child_under_land_verification_does_not_coerce_its_locale():
    """The server's own launch environment, as `ps` showed it: no LANG, and the
    LC_CTYPE its interpreter coerced for itself."""
    launcher = {k: v for k, v in os.environ.items() if k not in {"LANG", "LC_ALL", "LC_CTYPE"}}
    launcher["LC_CTYPE"] = "C.UTF-8"

    done = subprocess.run(
        [sys.executable, "-c", _LOREMAKER_SHAPE],
        env=launcher,
        cwd=REPO_ROOT / "server",
        capture_output=True,
        text=True,
        check=True,
    )

    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert "LANG" in seen
    assert not [key for key in seen if key.startswith("LC_")], seen
