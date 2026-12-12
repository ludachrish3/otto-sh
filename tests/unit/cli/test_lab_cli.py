"""``otto lab``: a lab-free, ungated group, documented, and dispatched from the root.

``render`` needs no lab. ``explain`` takes its lab from the root ``-l``, as
every verb does, builds it once through the session and never presents the
reservation gate.
"""

import io
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from rich.console import Console
from typer.testing import CliRunner

from otto.cli.main import app
from otto.cli.registry import CLI_COMMANDS
from tests._fixtures.cli_registry import builtin_command_names
from tests._fixtures.example_project import invoke_app
from tests._fixtures.paths import CHECKOUT_ROOT
from tests.unit.templating import conftest as _templating
from tests.unit.templating._lab_project import (
    CREDS,
    json_source,
    jsonnet_source,
    project,
    write,
)

# The templating conftest's fixtures: the binding proof every templated test
# file carries, and a private OTTO_HOME.
jsonnet_binding_under_test = _templating.jsonnet_binding_under_test
otto_home = _templating.otto_home

runner = CliRunner()

DRY_RUN_BANNER = (
    "INFO [DRY RUN] Commands and file transfers will be skipped. No device will be contacted."
)
"""The INFO record every ``-n`` run that opens a session logs, its words joined by one space."""


def test_lab_group_is_registered_and_documented():
    assert "lab" in builtin_command_names()
    spec = CLI_COMMANDS.get("lab")
    assert (spec.lab_free, spec.output_dir, spec.gate) == (True, False, False)
    page = (CHECKOUT_ROOT / "docs" / "cli" / "lab" / "index.md").read_text()
    assert page.startswith("# otto lab\n")
    assert ":file: ../../_static/generated/termynal/help-lab.html" in page
    assert "otto lab render ENTRY [--source NAME]" in page
    assert "otto -l NAME lab explain HOST_ID" in page
    result = runner.invoke(app, ["lab", "--help"])
    assert result.exit_code == 0, result.output
    assert "render" in result.output
    assert "explain" in result.output


def test_lab_render_needs_no_lab(tmp_path, monkeypatch, otto_home):
    entry = write(tmp_path / "sut" / "lab.jsonnet", "function(otto) { labs: { bench: {} } }")
    sut = project(tmp_path / "sut", jsonnet_source(paths=[str(entry)]))
    monkeypatch.setenv("OTTOPATH", str(sut.root))
    monkeypatch.delenv("OTTO_LAB", raising=False)
    result = invoke_app("lab", "render", str(entry))
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == {"labs": {"bench": {}}}


# --------------------------------------------------------------------------- #
# explain: the lab is the root -l's, the session's, and ungated.
# --------------------------------------------------------------------------- #


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, otto_home: Path) -> Path:
    """A project ``OTTOPATH`` names whose plain lab file declares lab ``bench``, host ``dut``."""
    return _bench_project(tmp_path, monkeypatch)


def _bench_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: str = "") -> Path:
    """The ``bench`` project, its settings ending with *extra*; ``OTTOPATH`` names it."""
    root = tmp_path / "sut"
    lab_file = write(
        root / "lab_data" / "lab.json",
        {
            "labs": {"bench": {}},
            "elements": [
                {"name": "dut", "labs": ["bench"], "hosts": [{"ip": "10.0.0.9", "creds": CREDS}]}
            ],
        },
    )
    sut = project(root, json_source(lab_file) + extra)
    monkeypatch.setenv("OTTOPATH", str(sut.root))
    monkeypatch.setenv("COLUMNS", "300")
    monkeypatch.delenv("OTTO_LAB", raising=False)
    return sut.root


def test_global_lab_option_explains_a_host(bench):
    result = invoke_app("-l", "bench", "lab", "explain", "dut")
    assert result.exit_code == 0, result.output
    assert "lab file" in result.stdout
    assert "source: sut/json#1" in result.stdout.splitlines()


def test_explain_unknown_host_names_the_lab_and_its_hosts(bench):
    """An id no host has prints the shared unknown-id message, unquoted, and exits 1."""
    result = invoke_app("-l", "bench", "lab", "explain", "ghost")
    assert result.exit_code == 1, result.output
    assert "No host 'ghost' in lab 'bench'. Available: ['dut', 'local']" in result.output
    assert '"No host' not in result.output


def test_explain_presents_no_reservation_gate(bench, monkeypatch):
    """A gate that would refuse is never evaluated: explain touches no host."""
    from otto.cli import invoke
    from otto.reservations import MissingReservationError

    def refuse() -> None:
        raise MissingReservationError("bench is reserved by somebody else")

    gate = SimpleNamespace(identity=None, evaluate=refuse)
    monkeypatch.setattr(
        "otto.reservations.factory.build_reservation_gate", lambda *args, **kwargs: gate
    )
    presented: list[Any] = []
    monkeypatch.setattr(invoke, "present_reservation_gate", presented.append)
    result = invoke_app("-l", "bench", "lab", "explain", "dut")
    assert result.exit_code == 0, result.output
    assert presented == []
    # The gate it would have presented is the session's, and it refuses.
    with pytest.raises(MissingReservationError):
        gate.evaluate()


def test_unknown_lab_fails_like_other_verbs(bench):
    explained = invoke_app("-l", "nosuch", "lab", "explain", "dut")
    other = invoke_app("-l", "nosuch", "host", "dut", "exec", "true")
    assert explained.exit_code == other.exit_code == 1
    assert type(explained.exception) is type(other.exception)
    assert str(explained.exception) == str(other.exception)
    assert "nosuch" in str(explained.exception)
    assert (explained.output, other.output) == ("", "")
    missing = invoke_app("lab", "explain", "dut")
    assert missing.exit_code == 2
    assert "no lab selected" in missing.output


def test_explain_lab_option_is_unknown(bench):
    result = invoke_app("lab", "explain", "dut", "--lab", "bench")
    assert result.exit_code == 2
    assert "No such option: --lab" in result.output


def test_explain_reuses_the_session_lab_and_view(bench, monkeypatch):
    """One build per invocation, and explain_host reads exactly the session's lab and view."""
    from otto.labs import inspect
    from otto.session import lab as session_lab

    builds: list[Any] = []
    real_build = session_lab.build_lab_and_view

    def counting_build(projects: Any, *, labs: Any, view: Any = None, **kw: Any) -> Any:
        builds.append(real_build(projects, labs=labs, view=view, **kw))
        return builds[-1]

    explained: list[dict[str, Any]] = []
    real_explain = inspect.explain_host

    def spy_explain(**kwargs: Any) -> Any:
        explained.append(kwargs)
        return real_explain(**kwargs)

    monkeypatch.setattr(session_lab, "build_lab_and_view", counting_build)
    monkeypatch.setattr(inspect, "explain_host", spy_explain)
    result = invoke_app("-l", "bench", "lab", "explain", "dut")
    assert result.exit_code == 0, result.output
    [built] = builds
    [call] = explained
    assert call["lab"] is built.lab
    assert call["view"] is built.view
    assert call["trace"].entry_for(host_id="dut") is not None


# --------------------------------------------------------------------------- #
# scope: the group is scoped; `render` and `explain` opt out per leaf.
# --------------------------------------------------------------------------- #


def _lab_leaf(name: str) -> Any:
    from otto.cli.lab import lab_app

    return next(c.callback for c in lab_app.registered_commands if c.name == name)


def test_render_and_explain_stay_unscoped():
    from otto.cli.invoke import leaf_is_scoped

    spec = CLI_COMMANDS.get("lab")
    assert spec.scoped is True
    assert leaf_is_scoped(spec, _lab_leaf("render")) is False
    assert leaf_is_scoped(spec, _lab_leaf("explain")) is False


def test_a_new_lab_leaf_is_scoped_by_default():
    """A verb that says nothing about scope is scoped under the ``lab`` group."""
    from otto.cli.invoke import leaf_is_scoped

    def fresh() -> None: ...

    assert leaf_is_scoped(CLI_COMMANDS.get("lab"), fresh) is True


def test_explain_still_sees_an_out_of_scope_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, otto_home: Path
):
    """An unscoped leaf keeps explaining a host the active project's host_patterns exclude."""
    _bench_project(
        tmp_path,
        monkeypatch,
        extra='\n[project]\nlab_patterns = ["bench"]\nhost_patterns = ["nothing-matches"]\n',
    )
    result = invoke_app("-l", "bench", "lab", "explain", "dut")
    assert result.exit_code == 0, result.output
    assert "source: sut/json#1" in result.stdout.splitlines()


def test_the_cached_tree_records_the_lab_verdicts():
    """Warm TAB agrees with live: render and explain are ``scoped: false``, the group is not."""
    import typer

    from otto.cli.main import PENDING_SUBCMD_ARGS_KEY, _completion_collectors, app
    from otto.config.completion_tree import serialize_tree

    cli = _completion_collectors([])
    tree = serialize_tree(
        typer.main.get_command(app),
        pending_key=PENDING_SUBCMD_ARGS_KEY,
        entry_scope=cli.entry_scope,
    ).tree
    lab = tree["commands"]["lab"]
    assert "scoped" not in lab
    assert lab["commands"]["render"]["scoped"] is False
    assert lab["commands"]["explain"]["scoped"] is False


# --------------------------------------------------------------------------- #
# list and show: the lab listing, and the lab drawn as a tree or a reach graph.
# --------------------------------------------------------------------------- #


def test_lab_list_matches_today_list_labs_output(bench):
    """``otto lab list`` prints the one shared listing (``lab_listing_table``), panel for panel."""
    from otto.cli.main import lab_listing_table

    result = invoke_app("lab", "list")
    assert result.exit_code == 0, result.output
    console = Console(width=300, record=True, color_system=None, file=io.StringIO())
    console.print(lab_listing_table())
    assert result.stdout == console.export_text()
    assert "bench" in result.stdout


def test_show_depth_1_is_ids_and_kinds(bench):
    result = invoke_app("-l", "bench", "lab", "show", "--depth", "1")
    assert result.exit_code == 0, result.output
    assert "lab bench" in result.stdout
    assert "dut  UnixHost" in result.stdout
    assert "local  LocalHost" in result.stdout
    assert "10.0.0.9" not in result.stdout


def test_show_default_is_full(bench):
    by_flag = invoke_app("-l", "bench", "lab", "show")
    assert by_flag.exit_code == 0, by_flag.output
    assert "address: 10.0.0.9" in by_flag.stdout
    assert "address: this machine" in by_flag.stdout
    by_positional = invoke_app("lab", "show", "bench")
    assert by_positional.exit_code == 0, by_positional.output
    assert by_positional.stdout == by_flag.stdout
    assert invoke_app("lab", "show", "bench", "--depth", "0").stdout == by_flag.stdout


def test_show_graph_draws_the_reach_graph(bench):
    result = invoke_app("lab", "show", "bench", "--graph")
    assert result.exit_code == 0, result.output
    assert "▶ local" in result.stdout
    assert "▶ dut" in result.stdout
    assert "10.0.0.9" not in result.stdout


def test_show_graph_with_depth_is_usage_error(bench):
    for depth in ("0", "2"):
        result = invoke_app("lab", "show", "bench", "--graph", "--depth", depth)
        assert result.exit_code == 2, result.output
        assert "--graph has no levels; --depth does not apply" in result.output


def test_show_is_scoped_and_warns_on_empty_scope(monkeypatch, tmp_path):
    """Scoped, as the root lab flags were: no out-of-scope host, and a warning, not a refusal."""
    from tests._fixtures.fleet import _lab, _project, add_builtin_local, dispatch_root

    starved = _project(tmp_path, "starved", labs=["alpha"], hosts=["nothing-here"])
    lab = add_builtin_local(
        _lab(("a-dut", "alpha"), ("a-jump", "alpha"), component_names=["alpha"])
    )
    result = dispatch_root(
        monkeypatch, ["lab", "show"], lab=lab, projects=[starved], env={"COLUMNS": "240"}
    )
    assert result.exit_code == 0, (result.output, repr(result.exception))
    assert result.stderr.startswith("warning: no host in this run belongs to any project's")
    # The fleet INFO line names the hosts outside the scope; the drawn panel holds none.
    panel = [line for line in result.stdout.splitlines() if line.startswith(("│", "╭", "╰"))]
    assert any("local  LocalHost" in line for line in panel), result.stdout
    for host_id in ("a-dut", "a-jump"):
        assert not any(host_id in line for line in panel), result.stdout


def test_show_graph_cli_names_no_out_of_scope_host(monkeypatch, tmp_path):
    """``otto lab show --graph`` on a scoped lab draws no id outside the scope (spec 7a).

    ``a-dut``, the one host in scope, hops through ``a-jump`` and ``b-jump``,
    both out of scope. The assertions read stdout's panel only: the fleet INFO
    log line may name the excluded hosts, and spec 7a governs the graph's
    nodes and reasons, not the log.
    """
    from tests._fixtures.fleet import (
        _WORKSPACE_HOPS,
        _lab,
        _project,
        add_builtin_local,
        dispatch_root,
    )

    inscope = _project(tmp_path, "inscope", labs=["alpha"], hosts=["a-dut.*"])
    lab = add_builtin_local(
        _lab(
            ("a-dut", "alpha"),
            ("a-jump", "alpha"),
            ("b-dut", "beta"),
            ("b-jump", "beta"),
            component_names=["alpha", "beta"],
            subnet="192.0.2",
            hops=_WORKSPACE_HOPS,
        )
    )
    result = dispatch_root(
        monkeypatch,
        ["lab", "show", "--graph"],
        lab=lab,
        projects=[inscope],
        env={"COLUMNS": "240"},
    )
    assert result.exit_code == 0, (result.output, repr(result.exception))
    panel = [line for line in result.stdout.splitlines() if line.startswith(("│", "╭", "╰"))]
    assert any("▶ local" in line for line in panel), result.stdout
    assert any("a-dut  (via hosts outside this lab)" in line for line in panel), result.stdout
    for host_id in ("a-jump", "b-jump", "b-dut"):
        assert not any(host_id in line for line in panel), (host_id, result.stdout)


def test_show_no_lab_anywhere_exits_2(bench):
    from otto.cli.invoke import NO_LAB_SELECTED

    result = invoke_app("lab", "show")
    assert result.exit_code == 2, result.output
    assert NO_LAB_SELECTED in result.output


def test_show_takes_no_registered_options():
    """A positional-LAB verb must not accept registered options (``install_lab_selection``)."""
    from otto.cli.invoke import OWN_OPTIONS_ATTR, leaf_accepts_options

    show = _lab_leaf("show")
    assert leaf_accepts_options(CLI_COMMANDS.get("lab"), show, beneath_group=True) is False
    assert getattr(show, OWN_OPTIONS_ATTR, None) is None


def test_show_is_scoped_list_needs_no_lab(bench):
    from otto.cli.invoke import leaf_is_scoped

    assert leaf_is_scoped(CLI_COMMANDS.get("lab"), _lab_leaf("show")) is True
    help_text = invoke_app("lab", "--help").stdout
    assert "List, show and inspect labs." in help_text
    for verb in ("list", "show", "render", "explain"):
        assert verb in help_text


# --------------------------------------------------------------------------- #
# dry run: list and show contact nothing, so -n prints what they print.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("columns", ["300", "60"], ids=["wide", "narrow"])
def test_dry_run_list_and_show_print_their_output(bench, monkeypatch, columns):
    """``list`` and ``show`` preview their own dry run: under ``-n`` the output is the same.

    Only the dry run's INFO banner is added, before the output, by ``show``,
    which opens the run's session (``list`` opens none, so it logs none). The
    banner is matched as one record with its words joined, not line by line:
    at a narrow width it wraps, and a line filter would leave its tail behind.
    """
    monkeypatch.setenv("COLUMNS", columns)
    for verb in (("lab", "list"), ("lab", "show", "bench"), ("lab", "show", "bench", "--graph")):
        real = invoke_app(*verb)
        dry = invoke_app("-n", *verb)
        assert real.exit_code == dry.exit_code == 0, (verb, dry.output)
        # The dry run's own INFO banner aside, the output is the real run's.
        assert dry.stdout.endswith(real.stdout), verb
        banner = " ".join(dry.stdout[: len(dry.stdout) - len(real.stdout)].split())
        assert banner == ("" if verb[1] == "list" else DRY_RUN_BANNER), verb
    assert "dut  UnixHost" in invoke_app("-n", "lab", "show", "bench", "--depth", "1").stdout


def test_dry_run_show_still_refuses_what_a_real_run_refuses(bench):
    """A missing lab, an unknown lab and ``--graph --depth`` fail under ``-n`` as without it."""
    from otto.cli.invoke import NO_LAB_SELECTED

    missing = invoke_app("-n", "lab", "show")
    assert missing.exit_code == 2, missing.output
    assert NO_LAB_SELECTED in missing.output

    unknown_real = invoke_app("lab", "show", "nonexistent")
    unknown = invoke_app("-n", "lab", "show", "nonexistent")
    assert unknown.exit_code == unknown_real.exit_code != 0, unknown.output
    assert str(unknown.exception) == str(unknown_real.exception)
    assert "nonexistent" in str(unknown.exception) + unknown.output

    both = invoke_app("-n", "lab", "show", "nonexistent", "--graph", "--depth", "1")
    assert both.exit_code == 2, both.output
    assert "--graph has no levels; --depth does not apply" in both.output
