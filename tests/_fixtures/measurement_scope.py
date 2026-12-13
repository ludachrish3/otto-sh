"""Share executed answers between tests only outside the repeat lane."""

from typing import Literal

import pytest


def measurement_scope(*, fixture_name: str, config: pytest.Config) -> Literal["function", "module"]:
    """Give every repeated item a fresh fixture, independently of repeat order and worker.

    Pytest calls a dynamic fixture scope with the session config. Read
    pytest-repeat's public option, including when the plugin is absent.
    """
    return "function" if config.getoption("--count", default=1) > 1 else "module"
