"""json backend path forms: a search path is a directory, a .json file, or a glob."""

import json
from pathlib import Path

import pytest

from otto.labs import LabNotFoundError, LabRepositoryError
from otto.labs.documents import expand_lab_files
from otto.labs.json_repository import _JsonFileLabRepository
from otto.labs.sources import JSON_FILE_RULE
from tests._fixtures.labdata import write_lab_json

HOST = {
    "ip": "10.0.0.1",
    "element": "alt1",
    "creds": [{"login": "u", "password": "p"}],
    "resources": ["alt1"],
    "labs": ["veg"],
}


def test_directory_entry_still_finds_lab_json(tmp_path: Path) -> None:
    write_lab_json(tmp_path / "lab" / "lab.json", [HOST])
    repository = _JsonFileLabRepository(search_paths=[tmp_path / "lab"])
    assert "alt1" in repository.load_lab("veg").hosts


def test_json_file_entry_is_used_directly(tmp_path: Path) -> None:
    f = write_lab_json(tmp_path / "global-hosts.json", [HOST])
    repository = _JsonFileLabRepository(search_paths=[f])
    assert "alt1" in repository.load_lab("veg").hosts


def test_mixed_file_and_directory_entries_merge(tmp_path: Path) -> None:
    write_lab_json(tmp_path / "lab" / "lab.json", [HOST])
    other = dict(HOST, ip="10.0.0.2", element="test2", resources=["test2"])
    # The second file only CONTRIBUTES members: within one source a lab
    # declared in two files is an error (spec §2.4).
    f = write_lab_json(tmp_path / "extra.json", [other], declare_labs=False)
    repository = _JsonFileLabRepository(search_paths=[tmp_path / "lab", f])
    assert set(repository.load_lab("veg").hosts) == {"alt1", "test2"}


def test_missing_json_file_entry_is_skipped_like_missing_dir(tmp_path: Path) -> None:
    with pytest.raises(LabNotFoundError):
        _JsonFileLabRepository(search_paths=[tmp_path / "absent.json"]).load_lab("veg")


def test_glob_entry_expands_sorted_json_files_only(tmp_path: Path) -> None:
    d = tmp_path / "elements"
    d.mkdir()
    write_lab_json(d / "b.json", [dict(HOST, element="b", ip="10.0.0.2")], declare_labs=False)
    write_lab_json(d / "a.json", [dict(HOST, element="a", ip="10.0.0.1")], declare_labs=False)
    (d / "notes.md").write_text("not a lab file")
    (tmp_path / "labs.json").write_text(json.dumps({"labs": {"veg": {"resources": ["bed"]}}}))
    repository = _JsonFileLabRepository([tmp_path / "labs.json", tmp_path / "elements" / "*.json"])
    lab = repository.load_lab("veg")
    assert set(lab.hosts) == {"a", "b"}
    assert lab.resources == {"bed"}  # declared in a labs-only file, members elsewhere


def test_recursive_glob(tmp_path: Path) -> None:
    (tmp_path / "sites" / "east").mkdir(parents=True)
    write_lab_json(tmp_path / "sites" / "east" / "e.json", [HOST], declare_labs=False)
    (tmp_path / "labs.json").write_text(json.dumps({"labs": {"veg": {}}}))
    repository = _JsonFileLabRepository(
        [tmp_path / "labs.json", tmp_path / "sites" / "**" / "*.json"]
    )
    assert set(repository.load_lab("veg").hosts) == {"alt1"}


def test_glob_matching_nothing_contributes_nothing(tmp_path: Path) -> None:
    (tmp_path / "labs.json").write_text(
        json.dumps(
            {
                "labs": {"veg": {}},
                "elements": [
                    {
                        "name": "x",
                        "labs": ["veg"],
                        "hosts": [{"ip": "10.0.0.9", "creds": HOST["creds"]}],
                    }
                ],
            }
        )
    )
    repository = _JsonFileLabRepository([tmp_path / "labs.json", tmp_path / "nothing" / "*.json"])
    assert set(repository.load_lab("veg").hosts) == {"x"}


def test_overlapping_path_entries_read_a_file_once(tmp_path: Path) -> None:
    """A directory plus a glob over it is the documented layout, not a duplicate.

    ``paths = [d, d/"*.json"]`` — the main file by directory, the split files by
    glob — named ``d/lab.json`` twice, and the in-source duplicate rule then
    reported the file as colliding with ITSELF.
    """
    d = tmp_path / "lab"
    write_lab_json(d / "lab.json", [HOST])
    repository = _JsonFileLabRepository([d, d / "*.json"])
    assert set(repository.load_lab("veg").hosts) == {"alt1"}


def test_expand_lab_files_dedupes_keeping_first_seen_order(tmp_path: Path) -> None:
    """De-dup is by RESOLVED path and preserves the first occurrence's position."""
    d = tmp_path / "lab"
    write_lab_json(d / "lab.json", [HOST])
    write_lab_json(d / "extra.json", [dict(HOST, element="b", ip="10.0.0.2")], declare_labs=False)

    # The third entry spells the SAME file a different way, so a textual
    # de-dup would keep it and a resolved one drops it.
    found = expand_lab_files(
        [d, d / "*.json", d.parent / "lab" / ".." / "lab" / "lab.json"], rule=JSON_FILE_RULE
    )

    assert found == [d / "lab.json", d / "extra.json"]


def test_expand_lab_files_resolves_nothing_for_a_single_file(tmp_path, monkeypatch) -> None:
    """One file cannot repeat itself: no ``lstat`` per path component is paid to ask."""
    d = tmp_path / "lab"
    write_lab_json(d / "lab.json", [HOST])

    def refuse(self, strict=False):
        raise AssertionError(f"resolved {self}")

    monkeypatch.setattr(Path, "resolve", refuse)
    assert expand_lab_files([d], rule=JSON_FILE_RULE) == [d / "lab.json"]


def test_duplicate_element_across_files_of_one_source_errors(tmp_path: Path) -> None:
    write_lab_json(tmp_path / "one.json", [HOST], declare_labs=False)
    write_lab_json(tmp_path / "two.json", [dict(HOST, ip="10.0.0.9")], declare_labs=False)
    repository = _JsonFileLabRepository([tmp_path / "*.json"])
    # Identical spellings take the plain duplicate form, the same one
    # ``parse_elements`` uses within a file (spec §6), with the two paths
    # standing where its two entry indices stand.
    match = r"duplicate element 'alt1' in .*one\.json and .*two\.json"
    with pytest.raises(LabRepositoryError, match=match):
        repository.load_lab("veg")


def test_elements_that_slug_alike_across_files_of_one_source_error(tmp_path: Path) -> None:
    """Identity is the slug, so two spellings of one name are one element (spec §2.3).

    Spellings that differ take the OTHER of the two forms — what each file
    wrote and the slug they share — rather than the duplicate form above:
    ``Alt1`` and ``alt1`` are different strings, and a message quoting one of
    them as though both files contained it names half the problem.
    """
    write_lab_json(tmp_path / "one.json", [HOST], declare_labs=False)
    write_lab_json(
        tmp_path / "two.json", [dict(HOST, element="Alt1", ip="10.0.0.9")], declare_labs=False
    )
    repository = _JsonFileLabRepository([tmp_path / "*.json"])
    match = r"one\.json 'alt1' and .*two\.json 'Alt1' both slug to 'alt1'"
    with pytest.raises(LabRepositoryError, match=match):
        repository.load_lab("veg")


def test_the_first_files_spelling_survives_the_cross_file_slug_error(tmp_path: Path) -> None:
    """BOTH spellings are named, so neither file's author hunts a string it lacks.

    The running state is keyed by the slug; recording only that key loses the
    first file's spelling, and the message then quotes the second file's twice.
    ``ALT1`` appears nowhere in ``two.json`` and ``Alt1`` nowhere in
    ``one.json`` — a message carrying one of them names half the problem.
    """
    write_lab_json(tmp_path / "one.json", [dict(HOST, element="ALT1")], declare_labs=False)
    write_lab_json(
        tmp_path / "two.json", [dict(HOST, element="Alt1", ip="10.0.0.9")], declare_labs=False
    )
    repository = _JsonFileLabRepository([tmp_path / "*.json"])
    with pytest.raises(LabRepositoryError) as excinfo:
        repository.load_lab("veg")
    message = str(excinfo.value)
    assert "'ALT1'" in message, message
    assert "'Alt1'" in message, message
    assert "both slug to 'alt1'" in message, message
    assert "one.json" in message, message
    assert "two.json" in message, message


def test_duplicate_lab_declaration_across_files_of_one_source_errors(tmp_path: Path) -> None:
    (tmp_path / "one.json").write_text(json.dumps({"labs": {"veg": {}}}))
    (tmp_path / "two.json").write_text(json.dumps({"labs": {"veg": {"resources": ["x"]}}}))
    with pytest.raises(LabRepositoryError, match=r"'veg'.*one\.json.*two\.json"):
        _JsonFileLabRepository([tmp_path / "*.json"]).load_lab("veg")


def test_the_backend_reads_the_files_its_prepared_state_lists(tmp_path: Path) -> None:
    """The backend and the cache/doctor side list one source's files by one rule."""
    from otto.host.os_profile import ProfileContext
    from otto.labs.sources import compile_lab_sources, prepare_lab_sources
    from otto.models.settings import LabConfigSpec

    d = tmp_path / "lab"
    write_lab_json(d / "lab.json", [HOST])
    write_lab_json(d / "extra.json", [dict(HOST, element="b", ip="10.0.0.2")], declare_labs=False)
    (d / "main.lab").write_text("{}")
    paths = ["lab", "lab/*"]
    (state,) = prepare_lab_sources(
        compile_lab_sources(
            LabConfigSpec.model_validate({"sources": [{"backend": "json", "paths": paths}]}),
            project_name="r",
            root=tmp_path,
        ),
        profiles=ProfileContext.empty(),
    )
    repository = _JsonFileLabRepository([tmp_path / p for p in paths])
    assert repository._find_lab_files() == state.lab_files() == [d / "lab.json", d / "extra.json"]
    assert set(repository.load_lab("veg").hosts) == {"alt1", "b"}


def test_relative_path_anchors_to_env_anchor_not_project_root(tmp_path: Path) -> None:
    from otto.host.os_profile import ProfileContext
    from otto.labs.json_repository import JsonLabSourceConfig
    from otto.labs.sources import LabSourceEnv

    env = LabSourceEnv(
        project_root=tmp_path / "proj",
        anchor_dir=tmp_path / "home",
        label="proj/x",
        origin="o",
        profiles=ProfileContext.empty(),
    )
    config = JsonLabSourceConfig.model_validate({"paths": ["labs"]}, context={"env": env})
    assert config.paths == (tmp_path / "home" / "labs",)


def test_env_anchor_defaults_to_project_root(tmp_path: Path) -> None:
    from otto.host.os_profile import ProfileContext
    from otto.labs.sources import LabSourceEnv

    env = LabSourceEnv(
        project_root=tmp_path, label="p/x", origin="o", profiles=ProfileContext.empty()
    )
    assert env.anchor == tmp_path
    assert env.anchor_dir is None
    assert env.user_source is None


def test_no_anchor_and_project_root_anchor_parse_the_same(tmp_path: Path) -> None:
    """An existing source (no anchor given) anchors exactly as an explicit project-root anchor."""
    from otto.host.os_profile import ProfileContext
    from otto.labs.json_repository import JsonLabSourceConfig
    from otto.labs.sources import LabSourceEnv

    raw = {"paths": ["labs", "a/*.json", "~/x.json", str(tmp_path / "abs")]}

    def parsed(anchor_dir: "Path | None") -> "tuple[Path, ...]":
        env = LabSourceEnv(
            project_root=tmp_path,
            anchor_dir=anchor_dir,
            label="p/x",
            origin="o",
            profiles=ProfileContext.empty(),
        )
        return JsonLabSourceConfig.model_validate(raw, context={"env": env}).paths

    assert parsed(None) == parsed(tmp_path)
    assert parsed(None)[0] == tmp_path / "labs"
