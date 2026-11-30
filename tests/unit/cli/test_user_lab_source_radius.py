"""A failing user lab source reference has the blast radius of any source option error.

Each refusal of a ``key = "<name>"`` reference fails at prepare, never at
settings load: ``otto --help``, a TAB and a lab-free command work;
``--list-labs`` shows the error on that project's panel and exits 0; every lab
load of a selection holding the project fails; and ``otto init``'s doctor
reports it under the lab area, not as a settings failure. Project ``q`` beside
``p`` declares a valid source of its own throughout.
"""

from pathlib import Path
from typing import NamedTuple

import pytest

from otto.home_root import otto_home
from otto.labs.errors import LabSourceConstructionError
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.project_scaffold import make_project
from tests._fixtures.user_lab import one_host_in
from tests._fixtures.warm_tab import cli_env, run_otto, typer_tab

_USER_S = '[[lab.sources]]\nname = "s"\nbackend = "json"\npaths = ["labs"]\n'
_REF_S = '[[lab.sources]]\nkey = "s"\n'


class _Case(NamedTuple):
    user: "str | None"
    """The user settings file; ``None``: a directory in its place."""
    lab: str
    """Project ``p``'s ``[[lab.sources]]``."""


R6_CASES = {
    "not-declared": _Case(_USER_S, '[[lab.sources]]\nkey = "missing"\n'),
    "no-file": _Case(
        '[[lab.sources]]\nname = "s"\nbackend = "json"\npaths = ["nowhere"]\n', _REF_S
    ),
    "key-beside-other": _Case(_USER_S, '[[lab.sources]]\nkey = "s"\npaths = ["x"]\n'),
    "referenced-twice": _Case(_USER_S, _REF_S + "\n" + _REF_S),
    "declared-and-referenced": _Case(
        _USER_S, _REF_S + '\n[[lab.sources]]\nname = "s"\nbackend = "json"\npaths = ["lab"]\n'
    ),
    "user-nameless": _Case(
        _USER_S + '\n[[lab.sources]]\nbackend = "json"\npaths = ["labs"]\n', _REF_S
    ),
    "user-reference": _Case(_USER_S + "\n" + _REF_S, _REF_S),
    "empty-key": _Case(_USER_S, '[[lab.sources]]\nkey = ""\n'),
    "non-string-key": _Case(_USER_S, "[[lab.sources]]\nkey = 3\n"),
    "user-lab-not-a-table": _Case("lab = 3\n", _REF_S),
    "user-lab-extra-key": _Case("[lab]\nextra = 1\n\n" + _USER_S, _REF_S),
    "user-duplicate-name": _Case(_USER_S + "\n" + _USER_S, _REF_S),
    "user-file-not-toml": _Case("[lab\n", _REF_S),
    "user-file-a-directory": _Case(None, _REF_S),
}


class _World(NamedTuple):
    p: Path
    q: Path
    env: "dict[str, str]"


@pytest.fixture(params=sorted(R6_CASES))
def world(request, tmp_path, user_file) -> _World:
    case = R6_CASES[request.param]
    if case.user is None:
        from otto.config.user_settings import clear_user_settings_memo, user_settings_path

        user_settings_path().mkdir()
        clear_user_settings_memo()
    else:
        user_file(case.user)
    write_lab_json(otto_home() / "labs" / "lab.json", one_host_in("user_lab"))
    p = make_project(tmp_path / "p", name="p", extra=case.lab)
    write_lab_json(p / "lab" / "lab.json", one_host_in("p_lab"))
    q = make_project(
        tmp_path / "q", name="q", extra='[[lab.sources]]\nbackend = "json"\npaths = ["lab"]\n'
    )
    write_lab_json(q / "lab" / "lab.json", one_host_in("q_lab"))
    return _World(p, q, cli_env(f"{p}:{q}", otto_home()))


def _parsed(root: Path):
    from otto.config.project import Project

    project = Project(root=root)
    project.parse_settings()  # a failed reference never fails the settings load
    return project


def test_help_works(world):
    result = run_otto(world.env, "--help")
    assert result.returncode == 0, result.stderr


def test_lab_free_command_works(world):
    result = run_otto(world.env, "cache", "info")
    assert result.returncode == 0, result.stderr


def test_tab_completion_works(world):
    assert "--list-labs" in typer_tab(world.env, "otto --list-l")


def test_lab_tab_offers_the_healthy_projects_labs(world):
    """A cold ``--lab`` TAB composes every project's sources: p's failure costs q nothing."""
    assert "q_lab" in typer_tab(world.env, "otto --lab ")  # exit 0, no traceback


def test_list_labs_shows_the_error_on_that_panel_and_exits_zero(world):
    result = run_otto(world.env, "--list-labs")
    assert result.returncode == 0, result.stderr
    p_panel, q_panel = _panels(result.stdout)
    assert p_panel.startswith("p 1.0.0")
    assert "host source unavailable" in p_panel
    assert q_panel.startswith("q 1.0.0")
    assert "q_lab" in q_panel
    assert "host source unavailable" not in q_panel


def _panels(output: str) -> "tuple[str, str]":
    """The flattened text of the two side-by-side panels of *output*, left then right."""
    lines = output.splitlines()
    top = next(line for line in lines if line.count("╭") == 2)
    split = top.index("╭", top.index("╭") + 1)

    def flat(column: "list[str]") -> str:
        text = " ".join(column)
        for border in "│╭╮╰╯─":
            text = text.replace(border, " ")
        return " ".join(text.split())

    return flat([ln[:split] for ln in lines]), flat([ln[split:] for ln in lines])


def test_any_lab_load_fails(world):
    from otto.labs.sources import build_lab_sources

    with pytest.raises(LabSourceConstructionError):
        build_lab_sources(projects=[_parsed(world.p), _parsed(world.q)])


def test_init_doctor_reports_it_under_lab_not_settings(world):
    from otto.init import check_project

    verdicts = {v.name: v for v in check_project(world.p).verdicts}
    assert verdicts["settings"].state == "ok", verdicts["settings"]
    assert verdicts["lab"].state == "failed", verdicts["lab"]
