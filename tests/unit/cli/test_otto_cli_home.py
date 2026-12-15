"""``otto_cli`` keeps the test's private ``OTTO_HOME`` (#2144)."""

import os
from pathlib import Path

import pytest


def test_otto_cli_keeps_the_private_otto_home(
    otto_cli, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, request: pytest.FixtureRequest
) -> None:
    """``otto_cli`` clears the ambient ``OTTO_*`` variables but not the test's private home.

    A run that lost ``OTTO_HOME`` fell back to ``$HOME/.otto``: the real home on
    a developer machine, where a stale cache flaked tests. ``HOME`` points at an
    empty directory here, so a run that reaches the default home leaves a trace.
    """
    private_home = str(request.getfixturevalue("_hermetic_otto_home_dir"))
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setenv("HOME", str(fake_home))
    assert os.environ["OTTO_HOME"] == private_home
    otto_cli(["--help"])
    assert os.environ["OTTO_HOME"] == private_home
    assert list(fake_home.iterdir()) == []
