"""Each otto installation keeps its own completion records (``otto.home_root.store_name``).

Two installations sharing one ``OTTO_HOME`` -- another release, or the same
release installed somewhere else -- name their records apart, file their
refresher requests apart, and never rebuild each other's records.
"""

import re
from pathlib import Path

import pytest

from otto import home_root
from otto import subcache_refresh as sr
from otto.config import refresher
from otto.config.cache_maintenance import _SCHEMA_DIR_RE
from otto.home_root import SCHEMA, record_path, schema_dir, store_name
from tests._fixtures.paths import CHECKOUT_ROOT

PYPROJECT = CHECKOUT_ROOT / "pyproject.toml"

ELSEWHERE = [("OTTO_VERSION", "0.0.1"), ("INSTALL_DIR", "/elsewhere/site-packages/otto")]
"""What makes a second installation: another version, or another install location."""


def test_the_store_name_is_the_schema_and_a_short_hash_of_the_installation():
    name = store_name()
    assert re.fullmatch(rf"v{SCHEMA}-[0-9a-f]{{8}}", name), name
    assert _SCHEMA_DIR_RE.fullmatch(name), "prune and info find it"
    assert store_name() == name, "stable"
    assert store_name(home_root.OTTO_VERSION, home_root.INSTALL_DIR) == name
    assert store_name(version="0.0.1") != name
    assert store_name(install_dir="/elsewhere/otto") != name
    assert schema_dir("/ws") == f"/ws/completion/{name}"


def test_the_version_stamp_is_the_releases_version():
    """The release bump rewrites ``OTTO_VERSION`` with ``pyproject.toml``; drift fails here."""
    found = re.search(r'^version = "([^"]+)"$', PYPROJECT.read_text(), re.MULTILINE)
    assert found is not None
    assert found.group(1) == home_root.OTTO_VERSION


def test_the_install_dir_is_where_the_otto_package_is():
    import otto

    assert str(Path(otto.__file__).absolute().parent) == home_root.INSTALL_DIR


@pytest.mark.parametrize(("attribute", "value"), ELSEWHERE, ids=["version", "location"])
def test_two_installations_on_one_workspace_never_rebuild_each_others_records(
    tmp_path, monkeypatch, run_refresher, attribute, value
):
    workspace = str(tmp_path / "ws")
    builds: list[str] = []

    def build(_ctx):
        builds.append(store_name())
        return refresher.Built({"commands": []}, [], 86400)

    assert run_refresher(["registered"], {"registered": build}) == 0
    mine = Path(record_path(schema_dir(workspace), "registered"))
    written = mine.read_bytes()
    my_name = store_name()

    with monkeypatch.context() as other:
        other.setattr(home_root, attribute, value)
        their_name = store_name()
        assert their_name != my_name
        assert run_refresher(["registered"], {"registered": build}) == 0
        theirs = Path(record_path(schema_dir(workspace), "registered"))
        # Their TAB's request is theirs: this installation's refresher never drains it.
        sr.request(workspace, their_name, ["projects"])

    assert theirs.parent.name == their_name
    assert theirs.is_file(), "built in their own directory"
    assert mine.read_bytes() == written, "this installation's record was not touched"
    assert builds == [my_name, their_name]

    # Back on this installation: its record is fresh, so nothing is rebuilt,
    # and the other installation's request is left for its own refresher.
    assert run_refresher(["registered"], {"registered": build}) == 0
    assert builds == [my_name, their_name]
    assert sr.pending(workspace, my_name) == []
    assert sr.pending(workspace, their_name) == ["projects"]
