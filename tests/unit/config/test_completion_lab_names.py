"""Static, user-code-free collector behind ``--lab`` completion."""

from pathlib import Path

from otto.config.completion_cache import collect_lab_names
from tests._fixtures.fake_project import fake_project
from tests._fixtures.labdata import json_lab_sources, write_lab_json

_HOSTS = [
    {"ip": "10.0.0.1", "element": "r", "labs": ["tech1", "shared"]},
    {"ip": "10.0.0.2", "element": "s", "labs": ["tech2", "shared"]},
]


def _project(*, labs: list[Path] | None = None):
    """A stand-in Project whose only host source is a json one over `labs` —
    what a real project without a custom backend compiles to."""
    root = (labs or [Path()])[0]
    return fake_project(
        "stand-in",
        lab_sources=json_lab_sources(root, labs or []) if labs else [],
        root=root,
    )


def test_collect_lab_names_reads_declared_labs(tmp_path: Path) -> None:
    write_lab_json(tmp_path / "lab.json", _HOSTS)
    assert collect_lab_names([_project(labs=[tmp_path])]) == ["shared", "tech1", "tech2"]


def test_collect_lab_names_empty_without_hosts_file(tmp_path: Path) -> None:
    assert collect_lab_names([_project(labs=[tmp_path])]) == []
    assert collect_lab_names([]) == []


_PATTERNS = {"a": "alpha.*", "b": "beta.*"}


def _real_projects(tmp_path, monkeypatch, *, declared: "tuple[str, ...]"):
    """``a`` declares labs alpha1 and gamma, ``b`` beta1 and alpha2; each project in
    *declared* scopes to its ``_PATTERNS`` entry (``a``: ``alpha.*``, ``b``: ``beta.*``)."""
    from otto.config.project import discover
    from tests._fixtures.project_scaffold import make_project

    sources = '[[lab.sources]]\nbackend = "json"\npaths = ["lab"]\n'

    def scope(name: str) -> str:
        return f'[project]\nlab_patterns = ["{_PATTERNS[name]}"]\n\n' if name in declared else ""

    a = make_project(tmp_path / "a", name="a", extra=scope("a") + sources)
    b = make_project(tmp_path / "b", name="b", extra=scope("b") + sources)
    write_lab_json(
        a / "lab" / "lab.json", [{"ip": "10.0.0.1", "element": "r", "labs": ["alpha1", "gamma"]}]
    )
    write_lab_json(
        b / "lab" / "lab.json", [{"ip": "10.0.0.2", "element": "s", "labs": ["beta1", "alpha2"]}]
    )
    monkeypatch.setenv("OTTOPATH", f"{a}:{b}")
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("OTTO_LAB", raising=False)
    return discover().projects


def test_offered_labs_from_the_writer(tmp_path, monkeypatch):
    """Every project declared: the known labs some project's patterns match.

    ``alpha2`` is only ``b``'s, yet ``a``'s pattern matches it; ``gamma`` is
    ``a``'s own lab, which no pattern matches. ``labs`` stays the universe.
    """
    from otto.cli.main import _completion_collectors
    from otto.config.completion_cache import collect_offered_lab_names
    from otto.config.refresher import BuildContext
    from otto.config.subcache_builders import build_labs_hosts

    projects = _real_projects(tmp_path, monkeypatch, declared=("a", "b"))
    ctx = BuildContext.ready(projects, [], _completion_collectors(projects))
    payload = build_labs_hosts(ctx).payload
    assert payload["offered_labs"] == ["alpha1", "alpha2", "beta1"]
    assert payload["labs"] == ["alpha1", "alpha2", "beta1", "gamma"]
    assert collect_offered_lab_names(projects) == payload["offered_labs"]


def test_an_undeclared_project_beside_a_declared_one_offers_every_lab(tmp_path, monkeypatch):
    """``b`` has no ``[project]`` table, so it takes part under ``gamma`` too: every lab."""
    from otto.config.completion_cache import collect_offered_lab_names

    projects = _real_projects(tmp_path, monkeypatch, declared=("a",))
    assert collect_offered_lab_names(projects) == ["alpha1", "alpha2", "beta1", "gamma"]


def test_with_no_declared_project_every_lab_is_offered(tmp_path, monkeypatch):
    from otto.config.completion_cache import collect_offered_lab_names

    projects = _real_projects(tmp_path, monkeypatch, declared=())
    assert collect_offered_lab_names(projects) == collect_lab_names(projects)
    assert collect_lab_names(projects) == ["alpha1", "alpha2", "beta1", "gamma"]


def _user_entry_reading(user_file, where: str) -> None:
    """The user file declares the json source ``s`` reading ``otto_home()/<where>``."""
    user_file(f'[[lab.sources]]\nname = "s"\nbackend = "json"\npaths = ["{where}"]\n')


def _referencing_project(tmp_path):
    """Project ``p`` referencing ``s``; ``otto_home()/a`` holds lab_a, ``otto_home()/b`` lab_b."""
    from otto.config.project import Project
    from otto.home_root import otto_home
    from tests._fixtures.project_scaffold import make_project
    from tests._fixtures.user_lab import one_host_in

    write_lab_json(otto_home() / "a" / "lab.json", one_host_in("lab_a"))
    write_lab_json(otto_home() / "b" / "lab.json", one_host_in("lab_b"))
    project = Project(
        root=make_project(tmp_path / "p", name="p", extra='[[lab.sources]]\nkey = "s"\n')
    )
    project.parse_settings()
    return project


def test_second_load_follows_an_edited_user_entry(tmp_path, user_file):
    """The in-process enumeration memo follows an edit that cleared the user-settings memo."""
    _user_entry_reading(user_file, "a")
    p = _referencing_project(tmp_path)
    assert collect_lab_names([p]) == ["lab_a"]
    _user_entry_reading(user_file, "./b")  # another size: the identity moves on any clock
    assert collect_lab_names([p]) == ["lab_b"]


def test_second_cold_tab_follows_an_edited_user_entry(tmp_path, user_file):
    """The user settings file is a ``labs_hosts`` input: an edit moves it, and the rebuild reads
    the new paths."""
    from otto.config.completion_tree import stat_triple
    from otto.config.user_settings import user_settings_path
    from otto.subcache import moved_input

    _user_entry_reading(user_file, "a")
    p = _referencing_project(tmp_path)
    assert collect_lab_names([p]) == ["lab_a"]
    recorded = [stat_triple(user_settings_path())]
    _user_entry_reading(user_file, "./b")  # another size: the identity moves on any clock
    assert moved_input(recorded) is not None
    assert collect_lab_names([p]) == ["lab_b"]
