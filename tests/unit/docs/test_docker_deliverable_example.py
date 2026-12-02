"""The docker deliverable example keeps the shape its page teaches.

``docs/cli/docker/deliverable.md`` literalincludes the files of
``docs/examples/docker-deliverable/``: a Dockerfile that ``ADD``s a tarball
living elsewhere in the project, the ``[[docker.images]]`` entry whose
``context_files`` places it, and lab data reaching a plain compose file through
the use-case's ``env`` table. Each test below pins one sentence of that page;
the last holds the dry-run output the page shows to what otto prints.
"""

import json
import re
import tarfile
from pathlib import Path

import pytest
import tomli
import yaml

from otto.config.project import Project
from scripts.build_example_archives import build
from tests._fixtures.example_project import copy_project, invoke_app
from tests._fixtures.paths import CHECKOUT_ROOT

EXAMPLE = CHECKOUT_ROOT / "docs" / "examples" / "docker-deliverable"
PAGE = CHECKOUT_ROOT / "docs" / "cli" / "docker" / "deliverable.md"
DRY_RUN = EXAMPLE / "output" / "compose-up-dry-run.txt"
SETTINGS = tomli.loads((EXAMPLE / ".otto" / "settings.toml").read_text())
[IMAGE] = SETTINGS["docker"]["images"]
[COMPOSE] = SETTINGS["docker"]["composes"]
[USE_CASE] = SETTINGS["docker"]["use_cases"]
REFERENCE = re.compile(r"\$\{otto:([^}]*)\}")


def test_the_dockerfile_adds_a_path_the_context_does_not_hold():
    """The ADD source is a context_files key, absent from the committed context."""
    dockerfile = (EXAMPLE / IMAGE["dockerfile"]).read_text()
    assert re.findall(r"(?m)^FROM (\S+)", dockerfile) == ["alpine:3.20"]
    [(source, _dest)] = re.findall(r"(?m)^ADD (\S+) (\S+)$", dockerfile)
    assert list(IMAGE["context_files"]) == [source]
    assert not (EXAMPLE / IMAGE["context"] / source).exists()


def test_the_tarball_lives_elsewhere_in_the_project_and_holds_the_sdk():
    [value] = IMAGE["context_files"].values()
    tarball = EXAMPLE / value
    assert not tarball.is_relative_to(EXAMPLE / IMAGE["context"])
    with tarfile.open(tarball) as archive:
        assert archive.getnames() == ["VERSION"]


def test_otto_reads_the_value_anchored_to_the_project_root():
    [image] = Project(root=EXAMPLE).docker_settings.images
    [(key, value)] = IMAGE["context_files"].items()
    assert image.context_files == ((key, EXAMPLE / value),)


def test_the_compose_file_reads_plain_variables_and_never_otto():
    text = (EXAMPLE / COMPOSE["path"]).read_text()
    assert "otto:" not in text
    read = set(re.findall(r"\$\{([A-Z_]+)\}", text))
    assert read == set(USE_CASE["env"])
    assert list(yaml.safe_load(text)["services"]) == COMPOSE["services"]


def test_every_env_value_is_a_fact_reference_to_a_unix_lab_host():
    lab = json.loads((EXAMPLE / "lab_data" / "lab.json").read_text())
    unix = {e["name"] for e in lab["elements"] if all(h["os_type"] == "unix" for h in e["hosts"])}
    refs = [REFERENCE.fullmatch(v) for v in USE_CASE["env"].values()]
    assert all(refs), USE_CASE["env"]
    names = [m.group(1) for m in refs if m]
    assert names == ["host.edge.addr", "parent.addr"]
    assert "edge" in unix


def test_the_page_includes_only_markers_the_settings_file_has():
    text = (EXAMPLE / ".otto" / "settings.toml").read_text()
    page = PAGE.read_text()
    used = set(re.findall(r":start-after: \"# doc: begin (\S+)\"", page))
    assert used == {"image", "compose"}
    for marker in used:
        assert f"# doc: begin {marker}\n" in text
        assert f"# doc: end {marker}\n" in text


def test_the_dry_run_prints_what_the_page_shows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    copy_project(EXAMPLE, "docker-deliverable", tmp_path, monkeypatch)
    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("OTTO_XDIR", str(tmp_path / "xdir"))
    monkeypatch.setenv("OTTO_COMPOSE_SUFFIX", "me")
    monkeypatch.setenv("NO_COLOR", "1")
    result = invoke_app(
        "--lab", "example_lab", "-n", "docker", "compose", "up", "--build", "deliverable"
    )
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    shown = " ".join(DRY_RUN.read_text().split())
    start = flat.index("'deploy(deliverable)'")
    end = flat.index("--remove-orphans") + len("--remove-orphans")
    assert flat[start:end] == shown[shown.index("'deploy(") :], result.output


LAB = json.loads((EXAMPLE / "lab_data" / "lab.json").read_text())


def _ip(host_id: str) -> str:
    """The ip of the one host of the lab element *host_id* (its host takes the element's name)."""
    [element] = [e for e in LAB["elements"] if e["name"] == host_id]
    [host] = element["hosts"]
    return host["ip"]


def test_the_example_ships_as_a_download_holding_every_file_the_page_names(tmp_path: Path):
    (built,) = build(EXAMPLE.parent, tmp_path, checkout=CHECKOUT_ROOT, only={"docker-deliverable"})
    with tarfile.open(built) as tar:
        names = set(tar.getnames())
    for member in (
        "lab_data/lab.json",
        ".otto/settings.toml",
        IMAGE["dockerfile"],
        COMPOSE["path"],
        *IMAGE["context_files"].values(),
    ):
        assert f"docker-deliverable/{member}" in names, sorted(names)
    page = PAGE.read_text()
    assert "/_static/generated/examples/docker-deliverable.tar.gz" in page
    assert "tar xzf docker-deliverable.tar.gz && cd docker-deliverable" in page


def test_every_reference_names_parent_or_a_host_id_in_the_lab():
    ids = {e["name"] for e in LAB["elements"]}
    for value in USE_CASE["env"].values():
        [path] = REFERENCE.findall(value)
        parts = path.split(".")
        assert parts[0] in {"host", "parent"}, path
        if parts[0] == "host":
            assert parts[1] in ids, path


def test_the_values_the_page_states_are_the_lab_files_ips():
    """The page's walk-through table pins each reference to the ip lab.json holds."""
    page = " ".join(PAGE.read_text().split())
    capable = [e["name"] for e in LAB["elements"] if e["hosts"][0].get("docker_capable")]
    assert capable == ["docker-host"]
    expected = {"EDGE_ADDR": _ip("edge"), "PARENT_ADDR": _ip("docker-host")}
    for key, ip in expected.items():
        row = re.search(rf"\| `{key}` \|[^\n]*?`{re.escape(ip)}`", PAGE.read_text())
        assert row, (key, ip)
        assert f"{key}={ip}" in page
    assert page.count('"ip": "') == 0  # the page includes lab.json rather than retyping it
