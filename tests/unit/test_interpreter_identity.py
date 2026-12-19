"""The one answer to "which interpreter is this": its build, by value.

Two builds of one version (another compiler, another patch set, another
build date) answer ``platform.python_version()`` and ``sys.version_info``
alike, and a cache or a record one of them wrote is not the other's.
:func:`otto.interpreter_identity.interpreter_identity` answers by the whole
of ``sys.version``, and an interpreter that cannot import otto (a bare one
``uv`` found) asks it by running the module's file.
"""

import runpy
import subprocess
import sys

from otto import interpreter_identity as module
from otto.interpreter_identity import interpreter_identity

_BUILD_A = "3.10.22 (main, Oct  9 2026, 15:21:30) [Clang 22.1.3 ]"
_BUILD_B = "3.10.22 (main, Jan  4 2027, 09:00:00) [GCC 14.2.0]"
"""Two builds of 3.10.22, as ``sys.version`` spells them."""


def test_two_builds_of_one_version_are_two_interpreters(monkeypatch):
    monkeypatch.setattr(sys, "version", _BUILD_A)
    first = interpreter_identity()
    monkeypatch.setattr(sys, "version", _BUILD_B)

    assert interpreter_identity() != first
    assert first == "3.10.22 (main, Oct 9 2026, 15:21:30) [Clang 22.1.3 ]"


def test_the_identity_is_one_line_whatever_the_build_spells(monkeypatch):
    """Some builds put a newline in ``sys.version``: the identity is one line, for a key."""
    monkeypatch.setattr(sys, "version", "3.8.10 (default, Nov 22 2023, 10:22:35) \n[GCC 9.4.0]")
    assert interpreter_identity() == "3.8.10 (default, Nov 22 2023, 10:22:35) [GCC 9.4.0]"


def test_another_interpreter_asks_it_by_running_the_file():
    """Isolated (``-I``): no environment, no site directory of the user, no otto to import."""
    ran = subprocess.run(
        [sys.executable, "-I", module.__file__], capture_output=True, text=True, check=True
    )
    assert ran.stdout == interpreter_identity() + "\n"


def test_the_file_prints_the_identity_when_run(capsys):
    runpy.run_path(module.__file__, run_name="__main__")
    assert capsys.readouterr().out == interpreter_identity() + "\n"
