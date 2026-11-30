"""A private ``~/.otto/settings.toml`` for tests of user lab sources (``key = "<name>"``)."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from otto.config.user_settings import clear_user_settings_memo, user_settings_path


@pytest.fixture
def user_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], Path]]:
    """Write ``$OTTO_HOME/settings.toml`` in a private home, forgetting the memoized read."""
    home = tmp_path / "otto-home"
    home.mkdir()
    monkeypatch.setenv("OTTO_HOME", str(home))
    clear_user_settings_memo()

    def write(text: str) -> Path:
        user_settings_path().write_text(text)
        clear_user_settings_memo()
        return user_settings_path()

    yield write
    clear_user_settings_memo()


def one_host_in(lab: str) -> list[dict]:
    """One host in *lab*: the smallest lab a user source can read."""
    return [
        {
            "ip": "10.0.0.1",
            "element": "alt1",
            "creds": [{"login": "u", "password": "p"}],
            "resources": ["alt1"],
            "labs": [lab],
        }
    ]
