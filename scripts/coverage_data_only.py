"""Print pytest's -o override for a leg whose data another leg reports.

Also the one reader of the suite's ``addopts`` (:func:`suite_addopts`): this
script runs by path before anything of the repository is importable, so the
reader lives here, on the standard library and ``tomli``, and the tests that
ask what ``addopts`` carries import it from here.
"""

import shlex
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10
    import tomli as tomllib

_REPORT = "--cov-report"


def suite_addopts(pyproject_text: "str | None" = None) -> "list[str]":
    """Return the options of ``[tool.pytest.ini_options] addopts``, split as pytest splits them.

    *pyproject_text* is a ``pyproject.toml``'s content; the repository's own
    when omitted.
    """
    if pyproject_text is None:
        pyproject_text = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text()
    return shlex.split(tomllib.loads(pyproject_text)["tool"]["pytest"]["ini_options"]["addopts"])


def data_only_override(pyproject_text: "str | None" = None) -> str:
    """Keep every suite default except the reports, and ask for none.

    pytest-cov adds reports together, so appending ``--cov-report=`` to the
    command line leaves ``term-missing`` active: the override restates
    ``addopts`` without any report option, in either spelling, and with the
    empty one, which is also what stops the terminal report pytest-cov prints
    when none is named.
    """
    options = iter(suite_addopts(pyproject_text))
    kept: "list[str]" = []
    for option in options:
        if option == _REPORT:
            next(options, None)  # its value
        elif not option.startswith(_REPORT + "="):
            kept.append(option)
    return "addopts=" + shlex.join([*kept, _REPORT + "="])


if __name__ == "__main__":
    print(data_only_override())
