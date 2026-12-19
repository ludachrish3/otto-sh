"""A TAB reads the default parent from the ``labs_hosts`` sub-cache, never by loading a lab."""

import time
from unittest.mock import patch

import pytest

from otto import registry, subcache
from otto.cli import docker as docker_cli
from tests._fixtures.clickctx import chain
from tests._fixtures.subcache_records import write_fake_record


@pytest.fixture
def stored_names(tmp_path):
    """Write a ``labs_hosts`` record carrying the map, and install a view over it as the TAB's."""
    write_fake_record(
        str(tmp_path),
        "labs_hosts",
        {"docker_default_parent_by_lab": {"east": "test3", "west": "alt2"}},
        built_at=time.time(),
        checked_at=time.time(),
    )
    saved = registry.get_completion_names()
    registry.set_completion_names(subcache.NamesView(str(tmp_path), time.time()))
    try:
        yield
    finally:
        registry.set_completion_names(saved)


def _ctx(labs=None):
    """The ``otto docker`` context under otto's root, with ``-l`` parsed as *labs*."""
    return chain("otto", "docker", root_params={"labs": labs} if labs else {})


def test_the_selected_labs_entry_is_read_from_the_stored_map(stored_names):
    assert docker_cli._default_parent_for_tab(_ctx(["east"])) == "test3"
    assert docker_cli._default_parent_for_tab(_ctx(["west"])) == "alt2"


def test_two_labs_with_different_defaults_is_not_guessed_at(stored_names):
    assert docker_cli._default_parent_for_tab(_ctx(["east", "west"])) is None
    assert docker_cli._default_parent_for_tab(_ctx()) is None


def test_a_lab_the_map_lacks_has_no_default(stored_names):
    assert docker_cli._default_parent_for_tab(_ctx(["north"])) is None


def test_a_selection_with_a_lab_the_map_lacks_offers_nothing(stored_names):
    """east resolves, north refused: the verb may refuse the merged lab, so TAB offers none."""
    assert docker_cli._default_parent_for_tab(_ctx(["east", "north"])) is None
    assert docker_cli._default_parent_for_tab(_ctx(["north", "east"])) is None


# The mirror table: ``(by_lab, labs, expected)``. Twin of ``MIRROR_ROWS`` in
# tests/unit/shim/test_observed_source.py, which runs the SAME rows through the shim's
# ``_default_parent`` -- keep the two verbatim (the "change both or neither" contract is this
# table). The real collector only writes ``dict[str, str]``, so the non-str rows are the only
# thing that pins the ``isinstance`` filter on each branch.
_AGREE = {"east": "dut1", "west": "dut3", "north": "dut1"}
MIRROR_ROWS = [
    pytest.param(_AGREE, ["east"], "dut1", id="one-lab-resolves"),
    pytest.param(_AGREE, ["east", "north"], "dut1", id="labs-agree"),
    pytest.param(_AGREE, ["east", "west"], None, id="labs-disagree"),
    pytest.param(_AGREE, ["south"], None, id="selected-lab-absent"),
    pytest.param(_AGREE, ["east", "south"], None, id="one-absent-after-one-resolves"),
    pytest.param(_AGREE, ["south", "east"], None, id="one-absent-before-one-resolves"),
    pytest.param(_AGREE, [], None, id="no-labs-two-str-entries"),
    pytest.param({"east": 5}, ["east"], None, id="selected-lab-non-str-int"),
    pytest.param({"east": None}, ["east"], None, id="selected-lab-non-str-none"),
    pytest.param({"east": 5, "west": 5}, ["east", "west"], None, id="labs-agree-on-a-non-str"),
    pytest.param({"east": "dut1"}, [], "dut1", id="no-labs-one-str-entry"),
    pytest.param({"east": "dut1", "west": 7}, [], "dut1", id="no-labs-non-str-entry-ignored"),
    pytest.param({"east": 5}, [], None, id="no-labs-only-a-non-str-entry"),
    pytest.param({"east": "dut1"}, ["east", "south"], None, id="single-entry-but-lab-absent"),
    pytest.param(["east"], [], None, id="non-dict-map-no-labs"),
    pytest.param(["east"], ["east"], None, id="non-dict-map-with-labs"),
    pytest.param("dut1", [], None, id="str-map"),
]


@pytest.mark.parametrize(("by_lab", "labs", "expected"), MIRROR_ROWS)
def test_default_parent_mirror_table(by_lab, labs, expected, monkeypatch):
    """The shim twin runs the identical rows; the two functions must agree on every one."""
    saved = registry.get_completion_names()
    registry.set_completion_names({"docker_default_parent_by_lab": by_lab})
    monkeypatch.setattr(docker_cli, "_selected_labs_for_tab", lambda ctx: list(labs))
    try:
        assert docker_cli._default_parent_for_tab(_ctx()) == expected
    finally:
        registry.set_completion_names(saved)


def test_reading_the_default_parent_never_bootstraps(stored_names):
    with patch(
        "otto.declared.get_projects", side_effect=AssertionError("bootstrap in a TAB")
    ) as get_projects:
        assert docker_cli._default_parent_for_tab(_ctx(["east"])) == "test3"
    get_projects.assert_not_called()
