"""User lab sources: a project's ``key = "<name>"`` reference, resolved at prepare."""

import logging
import re
from collections.abc import Iterator
from pathlib import Path

import pytest

from otto.config.user_settings import (
    cache_enabled,
    load_user_settings,
    user_settings_path,
)
from otto.home_root import otto_home
from otto.labs.errors import LabSourceConstructionError
from otto.labs.sources import build_lab_sources, prepared_lab_sources
from otto.models.settings import user_lab_source_entry
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.project_scaffold import make_project

HOSTS = [
    {
        "ip": "10.0.0.1",
        "element": "alt1",
        "creds": [{"login": "u", "password": "p"}],
        "resources": ["alt1"],
        "labs": ["lab1"],
    }
]


def _project(root: Path, *, name: str, lab: str):
    """A parsed Project at *root* whose settings carry *lab* (``[[lab.sources]]`` entries)."""
    from otto.config.project import Project

    make_project(root, name=name, extra=lab)
    project = Project(root=root)
    project.parse_settings()
    return project


def _host_ids(repository, lab: str) -> set[str]:
    return set(repository.load_lab(lab).hosts)


@pytest.fixture
def spy_expanded(monkeypatch: pytest.MonkeyPatch) -> list[Path]:
    """Record every input path ``expand_lab_files`` receives."""
    from otto.labs import documents

    seen: list[Path] = []
    real = documents.expand_lab_files

    def spy(inputs, *args, **kwargs):
        seen.extend(inputs)
        return real(inputs, *args, **kwargs)

    monkeypatch.setattr(documents, "expand_lab_files", spy)
    return seen


@pytest.fixture
def register_probe_backend() -> Iterator[None]:
    """Register a ``probe`` backend whose own option is called ``key``."""
    from otto.labs import register_lab_repository
    from otto.labs.registry import LAB_REPOSITORIES
    from otto.models.base import OttoModel

    class ProbeConfig(OttoModel):
        key: str

    register_lab_repository("probe", config=ProbeConfig, factory=lambda c: None)
    yield
    LAB_REPOSITORIES.unregister(name="probe")


def test_declared_and_referenced_identical_entries_load_the_same_hosts(tmp_path, user_file):
    # spec §9 bullet 1: same hosts, differing only in anchor, origin, label
    write_lab_json(otto_home() / "labs" / "lab.json", HOSTS)
    write_lab_json(tmp_path / "a" / "labs" / "lab.json", HOSTS)
    user_file('[[lab.sources]]\nname = "site"\nbackend = "json"\npaths = ["labs"]\n')
    a = _project(
        tmp_path / "a",
        name="a",
        lab='[[lab.sources]]\nname = "site"\nbackend = "json"\npaths = ["labs"]',
    )
    b = _project(tmp_path / "b", name="b", lab='[[lab.sources]]\nkey = "site"')
    (sa,), (sb,) = prepared_lab_sources(a), prepared_lab_sources(b)
    assert sa.prepared is not None
    assert sb.prepared is not None
    assert sa.prepared.env.anchor == a.root
    assert sb.prepared.env.anchor == otto_home()
    assert sb.pending.origin.startswith(str(user_settings_path()))
    assert sb.pending.user_source == "site"
    assert sa.pending.user_source is None
    assert (sa.pending.label, sb.pending.label) == ("a/site", "b/site")
    assert _host_ids(build_lab_sources(projects=[a]), "lab1") == _host_ids(
        build_lab_sources(projects=[b]), "lab1"
    )


@pytest.mark.parametrize(
    ("lab", "needle"),
    [
        ('[[lab.sources]]\nkey = "s"\npaths = ["x"]', "paths"),
        ('[[lab.sources]]\nkey = "s"\nname = "s"', "name"),
        ('[[lab.sources]]\nkey = "Bad Name"', "key"),
        ('[[lab.sources]]\nname = "s"', "neither `backend` nor `key`"),
        ('[[lab.sources]]\nkey = "s"\n[[lab.sources]]\nkey = "s"', "referenced twice"),
        (
            (
                '[[lab.sources]]\nkey = "v"\n'
                '[[lab.sources]]\nname = "v"\nbackend = "json"\npaths = ["d"]'
            ),
            "declared",
        ),
    ],
)
def test_malformed_reference_parses_and_is_refused_at_prepare(tmp_path, user_file, lab, needle):
    user_file('[[lab.sources]]\nname = "s"\nbackend = "json"\npaths = ["labs"]\n')
    p = _project(tmp_path / "p", name="p", lab=lab)  # settings load: no raise
    with pytest.raises(LabSourceConstructionError) as e:
        prepared_lab_sources(p)
    assert needle in str(e.value)
    assert str(p.root / ".otto" / "settings.toml") in str(e.value)


def test_entry_with_neither_backend_nor_key_offers_both_fixes(tmp_path, user_file):
    """A forgotten `backend` reads as one: the refusal names it beside `key`."""
    user_file("")
    p = _project(tmp_path / "p", name="p", lab='[[lab.sources]]\npaths = ["lab_data"]')
    with pytest.raises(LabSourceConstructionError) as e:
        prepared_lab_sources(p)
    assert (
        "a [[lab.sources]] entry has neither `backend` nor `key`: give it a `backend` to "
        'declare a source here, or `key = "<name>"` to use a user lab source'
    ) in str(e.value)


def test_reference_to_undeclared_source_prints_the_entry_to_add(tmp_path, user_file, monkeypatch):
    # Through a symlinked OTTO_HOME: the message spells the user file as every
    # other message does, unresolved, so the link stays visible.
    from otto.config.user_settings import clear_user_settings_memo

    user_file("")
    link = tmp_path / "home-link"
    link.symlink_to(user_settings_path().parent)
    monkeypatch.setenv("OTTO_HOME", str(link))
    clear_user_settings_memo()
    p = _project(tmp_path / "p", name="p", lab='[[lab.sources]]\nkey = "site-labs"')
    with pytest.raises(LabSourceConstructionError) as e:
        prepared_lab_sources(p)
    msg = str(e.value)
    assert "p/site-labs" in msg
    assert f"that {user_settings_path()} does not declare" in msg
    assert user_lab_source_entry(name="site-labs", path="<path to your clone>") in msg
    assert "cannot resolve yet" not in msg


def test_referenced_json_source_matching_no_file_is_refused(tmp_path, user_file):
    user_file('[[lab.sources]]\nname = "s"\nbackend = "json"\npaths = ["missing/labs"]\n')
    p = _project(tmp_path / "p", name="p", lab='[[lab.sources]]\nkey = "s"')
    with pytest.raises(
        LabSourceConstructionError, match=re.escape(str(otto_home() / "missing/labs"))
    ):
        prepared_lab_sources(p)


def test_project_declared_json_source_matching_no_file_still_skips(tmp_path):
    p = _project(
        tmp_path / "p", name="p", lab='[[lab.sources]]\nbackend = "json"\npaths = ["nowhere"]'
    )
    assert len(prepared_lab_sources(p)) == 1


def test_user_entry_option_error_names_the_user_file(tmp_path, user_file):
    user_file('[[lab.sources]]\nname = "s"\nbackend = "json"\npathz = ["x"]\n')
    p = _project(tmp_path / "p", name="p", lab='[[lab.sources]]\nkey = "s"')
    with pytest.raises(
        LabSourceConstructionError, match=re.escape(f"configured in {user_settings_path()}")
    ):
        prepared_lab_sources(p)


@pytest.mark.parametrize(
    ("user_lab", "needle"),
    [
        ('[[lab.sources]]\nbackend = "json"\npaths = ["x"]\n', "name"),
        ('[[lab.sources]]\nkey = "s"\n', "reference"),
        (
            (
                '[[lab.sources]]\nname = "s"\nbackend = "json"\npaths = ["x"]\n'
                '[[lab.sources]]\nname = "s"\nbackend = "json"\npaths = ["y"]\n'
            ),
            "unique",
        ),
        ("[lab]\nroots = 3\n", "roots"),
    ],
)
def test_malformed_user_lab_table_is_refused_when_referenced(tmp_path, user_file, user_lab, needle):
    path = user_file(user_lab)
    p = _project(tmp_path / "p", name="p", lab='[[lab.sources]]\nkey = "s"')
    with pytest.raises(LabSourceConstructionError) as e:
        prepared_lab_sources(p)
    msg = str(e.value)
    assert needle in msg
    assert str(path) in msg
    assert "'s'" in msg


def test_unreadable_user_file_is_refused_when_referenced(tmp_path, user_file):
    path = user_file("[lab\n")
    p = _project(tmp_path / "p", name="p", lab='[[lab.sources]]\nkey = "s"')
    with pytest.raises(LabSourceConstructionError, match=re.escape(str(path))) as e:
        prepared_lab_sources(p)
    assert isinstance(e.value.__cause__, ValueError)


def test_malformed_user_lab_table_does_not_fail_an_unreferencing_project(tmp_path, user_file):
    user_file("[lab]\nroots = 3\n[cache]\nenabled = true\n")
    p = _project(
        tmp_path / "p", name="p", lab='[[lab.sources]]\nbackend = "json"\npaths = ["lab_data"]'
    )
    assert prepared_lab_sources(p)
    assert cache_enabled().on is True
    assert load_user_settings() is not None


def test_active_reference_leaves_an_unreferenced_user_source_unread(
    tmp_path, user_file, spy_expanded
):
    from otto.config.cache_sections import lab_key_paths

    write_lab_json(otto_home() / "a" / "lab.json", HOSTS)
    user_file(
        '[[lab.sources]]\nname = "a"\nbackend = "json"\npaths = ["a"]\n'
        '[[lab.sources]]\nname = "b"\nbackend = "json"\npaths = ["b-never"]\n'
    )
    p = _project(tmp_path / "p", name="p", lab='[[lab.sources]]\nkey = "a"')
    lab_key_paths([p])
    assert any(str(otto_home() / "a") in str(x) for x in spy_expanded)
    assert not any("b-never" in str(x) for x in spy_expanded)


def test_an_edited_user_entry_is_prepared_afresh(tmp_path, user_file):
    user_file('[[lab.sources]]\nname = "s"\nbackend = "json"\npaths = ["one"]\n')
    for d in ("one", "two"):
        write_lab_json(otto_home() / d / "lab.json", HOSTS)
    p = _project(tmp_path / "p", name="p", lab='[[lab.sources]]\nkey = "s"')
    (first,) = prepared_lab_sources(p)
    user_file('[[lab.sources]]\nname = "s"\nbackend = "json"\npaths = ["two"]\n')
    (second,) = prepared_lab_sources(p)
    assert first.lab_files() == [otto_home() / "one" / "lab.json"]
    assert second.lab_files() == [otto_home() / "two" / "lab.json"]


def test_key_beside_backend_reaches_the_backend_untouched(tmp_path, register_probe_backend):
    p = _project(tmp_path / "p", name="p", lab='[[lab.sources]]\nbackend = "probe"\nkey = "s3cr3t"')
    (state,) = prepared_lab_sources(p)
    assert state.prepared is not None
    assert state.prepared.config.key == "s3cr3t"
    assert state.pending.user_source is None


# --------------------------------------------------------------------------- #
# Two projects sharing one user source (spec §5).
#
# A process has one inventory catalog, so two projects cannot resolve one bare
# reference to different machines. What does differ per project is the render:
# a shared jsonnet entry reads ``otto.project``, so each project's instance of
# the one user source contributes what its own render produced.
# --------------------------------------------------------------------------- #


def _shared_entry(*, ip: str, resources: str) -> str:
    """A jsonnet entry declaring ``lab1`` and its element ``board`` (Jsonnet expressions)."""
    return (
        f"function(otto) {{ labs: {{ lab1: {{ resources: [{resources}] }} }}, "
        "elements: [{ name: 'board', labs: ['lab1'], "
        f"hosts: [{{ ip: {ip}, creds: [{{ login: 'u', password: 'p' }}] }}] }}] }}"
    )


AGREEING = _shared_entry(ip="'10.0.0.1'", resources="'bench'")
"""Both projects render the same element and the same lab declaration."""


def _shared_site(user_file, entry: str, *, b_first: str = "", root: Path) -> list:
    """Projects ``a`` and ``b`` referencing the user jsonnet source ``site`` rendering *entry*.

    *b_first* is a source ``b`` declares before its reference. The entry may
    replace ``board`` with different machines (``overrides``).
    """
    (otto_home() / "labs").mkdir()
    (otto_home() / "labs" / "lab.jsonnet").write_text(entry)
    # overrides: a jsonnet source may replace another's element with different
    # machines only when it says so, a policy check sharing does not relax
    user_file(
        '[[lab.sources]]\nname = "site"\nbackend = "jsonnet"\npaths = ["labs"]\n'
        'import_paths = []\noverrides = ["board"]\n'
    )
    reference = '[[lab.sources]]\nkey = "site"\n'
    return [
        _project(root / name, name=name, lab=(b_first if name == "b" else "") + reference)
        for name in ("a", "b")
    ]


def _load_shared(projects: list, caplog: pytest.LogCaptureFixture):
    from otto.inventory import build_inventory_view

    view = build_inventory_view(projects=projects)
    with caplog.at_level(logging.WARNING, logger="otto.labs.composite"):
        return build_lab_sources(projects=projects).load_lab_in_view("lab1", view=view)


def test_shared_user_source_agreeing_views_do_not_warn(tmp_path, user_file, caplog):
    lab = _load_shared(_shared_site(user_file, AGREEING, root=tmp_path), caplog)
    assert lab.hosts["board"].ip == "10.0.0.1"
    assert "overrides" not in caplog.text


def test_shared_user_source_differing_views_warn(tmp_path, user_file, caplog):
    # b renders the element onto another machine
    entry = _shared_entry(
        ip="if otto.project == 'a' then '10.0.0.1' else '10.0.0.2'", resources="'bench'"
    )
    lab = _load_shared(_shared_site(user_file, entry, root=tmp_path), caplog)
    assert lab.hosts["board"].ip == "10.0.0.2"
    assert "element 'board' in lab 'lab1': b/site overrides a/site" in caplog.text
    assert "labs entry" not in caplog.text


def test_shared_user_source_differing_lab_declaration_warns(tmp_path, user_file, caplog):
    # one element, but lab1's resources are named from the rendering project
    entry = _shared_entry(ip="'10.0.0.1'", resources="'bench-' + otto.project")
    lab = _load_shared(_shared_site(user_file, entry, root=tmp_path), caplog)
    assert lab.resources == {"bench-b"}
    assert "labs entry 'lab1': b/site overrides a/site" in caplog.text
    assert "element 'board'" not in caplog.text


def test_shared_user_source_keeps_each_projects_order(tmp_path, user_file, caplog):
    # b declares [virtual, key="site"]: site wins over virtual inside b
    virtual = write_lab_json(
        tmp_path / "virtual" / "lab.json",
        [{**HOSTS[0], "ip": "10.9.9.9", "element": "board", "resources": []}],
    )
    b_first = f'[[lab.sources]]\nname = "virtual"\nbackend = "json"\npaths = ["{virtual}"]\n'
    projects = _shared_site(user_file, AGREEING, b_first=b_first, root=tmp_path)
    labels = [s.label for s in build_lab_sources(projects=projects).sources]
    assert labels == ["a/site", "b/virtual", "b/site"]
    lab = _load_shared(projects, caplog)
    assert lab.hosts["board"].ip == "10.0.0.1"
    assert "element 'board' in lab 'lab1': b/site overrides b/virtual" in caplog.text


def test_shared_user_json_source_loads_without_an_override_warning(tmp_path, user_file, caplog):
    # the common case: one user json source referenced by a and b, loaded together
    write_lab_json(otto_home() / "labs" / "lab.json", HOSTS)
    user_file('[[lab.sources]]\nname = "site"\nbackend = "json"\npaths = ["labs"]\n')
    reference = '[[lab.sources]]\nkey = "site"\n'
    projects = [_project(tmp_path / n, name=n, lab=reference) for n in ("a", "b")]
    labels = [s.label for s in build_lab_sources(projects=projects).sources]
    assert labels == ["a/site", "b/site"]
    lab = _load_shared(projects, caplog)
    assert lab.hosts["alt1"].ip == "10.0.0.1"
    assert [r.getMessage() for r in caplog.records if "overrides" in r.getMessage()] == []


def test_same_absolute_path_in_two_projects_still_warns(tmp_path, caplog):
    shared = write_lab_json(tmp_path / "shared" / "lab.json", HOSTS)
    lab = f'[[lab.sources]]\nname = "site"\nbackend = "json"\npaths = ["{shared}"]'
    projects = [_project(tmp_path / n, name=n, lab=lab) for n in ("a", "b")]
    _load_shared(projects, caplog)
    element = [m for r in caplog.records if (m := r.getMessage()).startswith("element 'alt1'")]
    assert element == ["element 'alt1' in lab 'lab1': b/site overrides a/site"]
