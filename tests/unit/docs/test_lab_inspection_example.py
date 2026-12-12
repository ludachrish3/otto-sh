"""The lab inspection example holds the hosts its page names, and needs no lab machine.

``docs/cli/lab/index.md`` and the ``otto host`` page show ``otto lab list``,
``otto lab show``, ``otto lab show --graph`` and ``otto host <id> describe``
captured at docs build time (``scripts/capture_docs_termynal.py``) against
``docs/examples/lab-inspection``. The pages' prose says what that lab holds:
``dut`` two hops from otto, ``board`` behind its console server ``builder``,
and the container ``builder.staging.web`` on ``builder``. These tests hold the
example to those claims, through the root app over a scratch copy, so a change
to the example that would leave the prose wrong fails here, not on a reader.
"""

import re
from pathlib import Path

import pytest

from tests._fixtures.example_project import copy_project, invoke_app
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.templating import conftest as _templating

otto_home = _templating.otto_home

EXAMPLE = CHECKOUT_ROOT / "docs" / "examples" / "lab-inspection"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, otto_home: Path) -> Path:
    """A scratch copy of the example, the only project ``OTTOPATH`` names."""
    return copy_project(EXAMPLE, "lab-inspection", tmp_path, monkeypatch)


def _graph_parents(output: str) -> "dict[str, str]":
    """Each graph node's id, mapped to the id of the node it hangs from."""
    above: dict[int, str] = {}
    parents: dict[str, str] = {}
    for line in output.splitlines():
        match = re.search(r"▶ (\S+)", line)
        if match is None:
            continue
        column = match.start()
        host = match.group(1)
        parent = [above[c] for c in sorted(above) if c < column]
        if parent:
            parents[host] = parent[-1]
        above = {c: h for c, h in above.items() if c < column}
        above[column] = host
    return parents


def test_the_graph_places_each_host_as_the_page_says(project: Path) -> None:
    result = invoke_app("lab", "show", "tour", "--graph")
    assert result.exit_code == 0, result.output
    assert _graph_parents(result.output) == {
        "gateway": "local",
        "builder": "gateway",
        "dut": "builder",
        "board": "builder",
        "builder.staging.web": "builder",
    }


def test_depth_one_lists_every_host_and_the_link(project: Path) -> None:
    result = invoke_app("lab", "show", "tour", "--depth", "1")
    assert result.exit_code == 0, result.output
    assert re.findall(r"── (\S+)  \w+Host", result.output) == [
        "gateway",
        "builder",
        "dut",
        "board",
        "local",
        "builder.staging.web",
    ]
    assert "links (1)" in result.output


def test_board_is_a_console_host(project: Path) -> None:
    result = invoke_app("-l", "tour", "host", "board", "describe")
    assert result.exit_code == 0, result.output
    assert "transports: console" in result.output


def test_lab_list_names_the_one_lab(project: Path) -> None:
    result = invoke_app("lab", "list")
    assert result.exit_code == 0, result.output
    assert re.findall(r"• (\S+)", result.output) == ["tour"]


def test_dut_carries_a_declared_product(project: Path) -> None:
    """The full ``show`` and ``describe`` captures carry a ``products:`` line, on ``dut`` only."""
    shown = invoke_app("lab", "show", "tour")
    assert shown.exit_code == 0, shown.output
    assert shown.output.count("products: agent") == 1
    described = invoke_app("-l", "tour", "host", "dut", "describe")
    assert described.exit_code == 0, described.output
    assert "products: agent" in described.output
