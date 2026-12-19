"""The per-host login map --user completion reads, without building a host."""

import json
from pathlib import Path
from types import SimpleNamespace

from otto.config import completion_cache as cc
from otto.config.completion_cache import collect_logins_by_host
from otto.config.project import Project
from tests._fixtures.fake_project import fake_project
from tests._fixtures.labdata import json_lab_sources, write_lab_json

_CREDS = [
    {"login": "u", "password": "hunter2"},
    {"login": "root", "password": "toor", "proxy": "su"},
    {"login": "tel", "password": "tt", "protocols": ["telnet"]},
]


def _project(tmp_path: Path, hosts: list[dict]) -> Project:
    lab = tmp_path / "lab"
    lab.mkdir()
    write_lab_json(lab / "lab.json", hosts)
    return fake_project(lab_sources=json_lab_sources(tmp_path, [lab]), root=tmp_path)


def test_maps_ids_to_login_entries_sorted_by_login(tmp_path):
    project = _project(
        tmp_path, [{"ip": "1.1.1.1", "element": "u1", "labs": ["e"], "creds": _CREDS}]
    )
    assert collect_logins_by_host([project]) == {
        "u1": [
            {"login": "root", "protocols": [], "proxy": True},
            {"login": "tel", "protocols": ["telnet"], "proxy": False},
            {"login": "u", "protocols": [], "proxy": False},
        ]
    }


def test_the_map_is_record_driven_whatever_the_family(tmp_path):
    project = _project(
        tmp_path,
        [{"ip": "1.1.1.1", "element": "z1", "labs": ["e"], "creds": _CREDS, "os_type": "zephyr"}],
    )
    # A zephyr record still declares creds, so z1 IS present — refusing `--user`
    # on that family is the marker's job (spec §3.3), not the collector's.
    assert set(collect_logins_by_host([project])) == {"z1"}


def test_a_host_whose_summary_has_no_logins_is_omitted(monkeypatch):
    from otto.labs import HostSummary

    monkeypatch.setattr(cc, "resolve_process_inventory", lambda projects: object())
    monkeypatch.setattr(
        cc,
        "project_host_summaries",
        lambda project, resolution, *, profiles: [
            HostSummary(id="bare"),
            HostSummary(id="u1", logins=[]),
        ],
    )
    assert collect_logins_by_host([SimpleNamespace(os_profiles={})]) == {}


def test_empty_without_projects():
    assert collect_logins_by_host([]) == {}


def test_the_login_map_holds_no_password_and_passes_its_check(tmp_path):
    """The ``labs_hosts`` record's ``--user`` map: logins only, never a secret, and a valid map."""
    project = _project(
        tmp_path, [{"ip": "1.1.1.1", "element": "u1", "labs": ["e"], "creds": _CREDS}]
    )
    entries = collect_logins_by_host([project])
    stored = json.dumps(entries)
    assert "hunter2" not in stored
    assert "toor" not in stored
    assert cc.names_key_valid({"logins_by_host": entries}, "logins_by_host")
    assert not cc.names_key_valid({"logins_by_host": ["not", "a", "dict"]}, "logins_by_host")
