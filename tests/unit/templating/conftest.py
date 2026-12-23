"""Shared fixtures for the Jsonnet template tests."""

from collections.abc import Iterator
from pathlib import Path

import pytest


@pytest.fixture
def otto_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """A private, empty ``OTTO_HOME`` for a test that builds real projects."""
    from otto.config.user_settings import clear_user_settings_memo

    path = tmp_path / "home"
    path.mkdir()
    monkeypatch.setenv("OTTO_HOME", str(path))
    clear_user_settings_memo()
    yield path
    clear_user_settings_memo()
