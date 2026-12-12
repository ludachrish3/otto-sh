"""``otto --list-products`` / ``--list-tools``: the root flags over the listing library.

The library's rows and reasons are pinned in ``tests/unit/host/test_listing.py``;
this file pins what only the CLI decides: the flags exist, ``--lab`` selects the
view (and is not demanded), the table renders, user cells survive Rich markup,
and no host is contacted. The lab is the real one ``real_main_mocks`` builds from
``lab.json``; the entries are put on its real ``Project`` before the lab loads.
"""

import re
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from otto.cli.main import app
from otto.config.scope import ProjectScopeConfig
from otto.declared import DeclaredEntry
from otto.host.product import Product, register_product_provider
from otto.registry import registering_project
from otto.result import Result
from otto.utils import Status

runner = CliRunner()

# Wide enough that Rich never folds a table row or a cell in the output under test.
WIDE = {"COLUMNS": "240", "OTTO_LAB": ""}


def _entry(
    project, name, kind="shell", *, seam="products", match=None, install_order=None, **params
):
    return DeclaredEntry(
        name=name,
        kind=kind,
        seam=seam,
        owner=project.name,
        base_dir=project.root,
        match=match or {},
        params=params,
        install_order=install_order,
    )


class ProbeProduct(Product):
    def __init__(self, name: str) -> None:
        self.name = name

    async def stage(self, host):
        return Result(status=Status.Success)

    async def install(self, host):
        return Result(status=Status.Success)

    async def uninstall(self, host):
        return Result(status=Status.Success)

    async def is_installed(self, host):
        return True


@pytest.fixture
def listing_world(real_main_mocks):
    """The real lab's one project, which each test gives its declared entries."""
    return real_main_mocks["project"]


def _invoke(*args, env=None):
    return runner.invoke(app, list(args), env={**WIDE, **(env or {})})


def _declare_two(project):
    project.declared_products = [
        _entry(project, "agent", artifact="build/agent.tar.gz", stage_dir="/opt/stage"),
        _entry(project, "kcov", artifact="build/kcov.ko", match={"id": "host2"}, install_order=2),
    ]
    project.declared_dev_tools = [
        _entry(project, "trace", seam="dev_tools", artifact="tools/trace.sh"),
    ]


# ── Without --lab: what the project declares ─────────────────────────────────────


def test_list_products_without_lab_exits_zero_and_prints_the_declared_table(listing_world):
    _declare_two(listing_world)
    result = _invoke("--list-products")
    assert result.exit_code == 0, result.output
    header = next(line for line in result.output.splitlines() if "name" in line)
    assert [c.strip() for c in header.strip("│").split("│")] == [
        "name",
        "kind",
        "wave",
        "variant",
        "instrumented",
        "project",
        "match",
        "artifact",
    ]
    assert "products" in result.output.splitlines()[1]  # [0] is the no-lab cue
    assert "╭" in result.output  # box.ROUNDED
    agent = next(line for line in result.output.splitlines() if "agent" in line)
    assert [c.strip() for c in agent.strip("│").split("│")] == [
        "agent",
        "shell",
        "0",
        "any",
        "missing",
        "test_project",
        "any host",
        "build/agent.tar.gz",
    ]
    assert "id=host2" in result.output
    kcov = next(line for line in result.output.splitlines() if "kcov" in line)
    assert kcov.strip("│").split("│")[2].strip() == "2"


def test_list_tools_without_lab_lists_the_dev_tool_entries(listing_world):
    _declare_two(listing_world)
    result = _invoke("--list-tools")
    assert result.exit_code == 0, result.output
    assert "dev tools" in result.output.splitlines()[1]  # [0] is the no-lab cue
    assert "trace" in result.output
    assert "agent" not in result.output
    assert "wave" not in result.output  # dev tools install one after another, no waves


def test_both_flags_print_both_tables(listing_world):
    _declare_two(listing_world)
    result = _invoke("--list-products", "--list-tools")
    assert result.exit_code == 0, result.output
    assert "agent" in result.output
    assert "trace" in result.output


def test_a_registered_provider_gets_a_note_naming_module_and_qualname(listing_world):
    def supply(host):
        return None

    with registering_project(listing_world.name):
        register_product_provider(supply)
    result = _invoke("--list-products")
    assert result.exit_code == 0, result.output
    assert (
        "test_project also registers a product provider "
        f"({supply.__module__}.{supply.__qualname__}); "
        "what it supplies depends on the host, so it is listed only with --lab."
    ) in result.output


def test_user_cells_survive_rich_markup(listing_world):
    listing_world.declared_products = [_entry(listing_world, "fw[a]", artifact="out/[x].bin")]
    result = _invoke("--list-products")
    assert result.exit_code == 0, result.output
    assert "fw[a]" in result.output
    assert "out/[x].bin" in result.output


# ── With --lab: what each host gets ───────────────────────────────────────────


def test_list_products_with_lab_shows_hosts_stage_dir_and_not_used(listing_world):
    project = listing_world
    project.declared_products = [
        _entry(project, "agent", artifact="build/agent.tar.gz", stage_dir="/opt/stage"),
        _entry(
            project,
            "kcov",
            "kmod",
            artifact="build/kcov.ko",
            match={"id": "host2"},
            install_order=1,
        ),
        _entry(project, "fw", "embedded", artifact="out/fw.o", match={"id": "nope"}),
    ]
    project.project_scope = ProjectScopeConfig([re.compile("test_lab")], [re.compile("host.*")])
    result = _invoke("--lab", "test_lab", "--list-products")
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert "products in lab test_lab" in lines[0]
    header = next(line for line in lines if "stage dir" in line)
    assert [c.strip() for c in header.strip("│").split("│")] == [
        "name",
        "kind",
        "wave",
        "variant",
        "instrumented",
        "project",
        "hosts",
        "artifact",
        "stage dir",
    ]
    agent = next(line for line in lines if "agent" in line)
    assert [c.strip() for c in agent.strip("│").split("│")] == [
        "agent",
        "shell",
        "0",
        "any",
        "missing",
        "test_project",
        "host1, host2",
        "build/agent.tar.gz",
        "/opt/stage",
    ]
    kcov = next(line for line in lines if "kcov" in line)
    assert kcov.strip("│").split("│")[-1].strip() == "login home"
    assert kcov.strip("│").split("│")[2].strip() == "1"
    assert "not used in this lab:" in lines
    assert "  fw (embedded, test_project): no host matches" in lines


def test_the_not_used_section_is_absent_when_everything_landed(listing_world):
    _declare_two(listing_world)
    result = _invoke("--lab", "test_lab", "--list-products")
    assert result.exit_code == 0, result.output
    assert "not used in this lab" not in result.output


def test_a_project_outside_its_scope_is_omitted_from_the_lab_view(listing_world):
    """A project whose lab patterns miss the lab does not take part: no row, no unused line."""
    project = listing_world
    project.declared_products = [_entry(project, "agent", artifact="a")]
    project.project_scope = ProjectScopeConfig([re.compile("other")], [re.compile(".*")])
    result = _invoke("--lab", "test_lab", "--list-products")
    assert result.exit_code == 0, result.output
    assert "products in lab test_lab" in result.output
    assert "agent" not in result.output
    assert "not used in this lab" not in result.output


def test_a_project_forced_on_outside_its_scope_says_so_literally(listing_world):
    """``-I`` keeps the project but invents no fleet: its entry is outside its scope.

    The reason holds ``[project]``, which prints as written, not as Rich markup.
    """
    project = listing_world
    project.declared_products = [_entry(project, "agent", artifact="a")]
    project.project_scope = ProjectScopeConfig([re.compile("other")], [re.compile(".*")])
    result = _invoke("--lab", "test_lab", "-I", project.name, "--list-products")
    assert result.exit_code == 0, result.output
    assert "not used in this lab:" in result.output
    assert f"  agent (shell, {project.name}): outside {project.name}'s [project] scope" in (
        result.output
    )
    assert "no host matches" not in result.output


def test_a_provider_product_row_reads_code_and_its_class(listing_world):
    with registering_project(listing_world.name):
        register_product_provider(
            lambda host: [ProbeProduct("probe")] if host.id == "host1" else None
        )
    listing_world.project_scope = ProjectScopeConfig([re.compile(".*")], [re.compile(".*")])
    result = _invoke("--lab", "test_lab", "--list-products")
    assert result.exit_code == 0, result.output
    probe = next(line for line in result.output.splitlines() if "probe" in line)
    assert [c.strip() for c in probe.strip("│").split("│")][:7] == [
        "probe",
        "code (ProbeProduct)",
        "0",
        "any",
        "unknown",
        "test_project",
        "host1",
    ]


def test_list_tools_with_lab_lists_dev_tools(listing_world):
    _declare_two(listing_world)
    result = _invoke("--lab", "test_lab", "--list-tools")
    assert result.exit_code == 0, result.output
    assert "dev tools in lab test_lab" in result.output
    assert "trace" in result.output
    assert "wave" not in result.output


def test_neither_view_contacts_a_host(listing_world):
    _declare_two(listing_world)

    def refuse(*_a, **_k):
        raise AssertionError("the listing contacted a host")

    with (
        patch("otto.host.unix_host.UnixHost.login_home", refuse),
        patch("otto.host.unix_host.UnixHost.exec", refuse),
        patch("otto.host.unix_host.UnixHost.run", refuse),
    ):
        for args in (["--list-products"], ["--lab", "test_lab", "--list-products"]):
            result = _invoke(*args)
            assert result.exit_code == 0, result.output
            assert "agent" in result.output


def test_the_lab_view_with_an_unknown_lab_reports_like_the_other_lab_flags(listing_world):
    result = _invoke("--lab", "no_such_lab", "--list-products")
    assert result.exit_code != 0


# ── Contrast and help ─────────────────────────────────────────────────────────


def test_lab_show_still_needs_a_lab_while_list_products_does_not(listing_world):
    assert _invoke("lab", "show", "--depth", "1").exit_code == 2
    assert _invoke("--list-products").exit_code == 0


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _rendered_help() -> str:
    """``otto --help`` as one line of words, whatever width or colour Rich chose.

    Under ``GITHUB_ACTIONS`` Typer forces a Rich terminal, and with CI's
    ``TERM=dumb`` Rich then renders 80 columns wide and ignores ``COLUMNS``
    (``Console.size``'s dumb-terminal arm), so a sentence in the options
    panel wraps across box-drawn lines. Strip the escapes and the panel
    chrome and collapse the whitespace, so the assertions read the words.
    """
    result = _invoke("--help")
    assert result.exit_code == 0
    plain = _ANSI.sub("", result.output)
    for chrome in "│╭╮╰╯─":
        plain = plain.replace(chrome, " ")
    return " ".join(plain.split())


def test_the_new_columns_render_under_ci_width(listing_world):
    _declare_two(listing_world)
    result = _invoke(
        "--list-products", env={"GITHUB_ACTIONS": "true", "TERM": "dumb", "FORCE_COLOR": ""}
    )
    assert result.exit_code == 0, result.output
    plain = _ANSI.sub("", result.output)
    for chrome in "│╭╮╰╯─┬┼┴":
        plain = plain.replace(chrome, " ")
    words = " ".join(plain.split())
    assert "variant" in words
    assert "instrumented" in words
    assert "agent shell 0 any missing" in words


def test_help_describes_both_flags_in_plain_language():
    text = _rendered_help()
    assert "--list-products" in text
    assert "--list-tools" in text
    assert "List the products the projects declare" in text
    assert "List the dev tools the projects declare" in text
    assert "``" not in text


def test_the_listing_exits_before_any_subcommand_runs(listing_world):
    """``otto --list-products test X`` lists and stops; ``test`` would exit 2 without a lab."""
    _declare_two(listing_world)
    result = _invoke("--list-products", "test", "test_anything")
    assert result.exit_code == 0, result.output
    assert "agent" in result.output


def test_a_listing_flag_answers_before_lab_show_runs(listing_world):
    """The root lab flags it combined with are gone: ``lab show`` after it never runs."""
    _declare_two(listing_world)
    result = _invoke("--lab", "test_lab", "--list-products", "lab", "show", "--depth", "1")
    assert result.exit_code == 0, result.output
    assert "agent" in result.output
    assert "╭─" not in result.output.split("products in lab test_lab", 1)[0]
    assert "UnixHost" not in result.output  # no lab tree was drawn


def test_the_lab_name_in_the_title_is_not_read_as_markup(listing_world):
    from types import SimpleNamespace

    from otto.config.scope import Participation

    lab = SimpleNamespace(name="lab[x]", hosts={})
    with (
        patch("otto.cli.invoke.ensure_inline_lab"),
        patch(
            "otto.config.scope.participating",
            lambda projects, **_kw: Participation(list(projects), [], "lab"),
        ),
        patch("otto.run_context.get_context", return_value=SimpleNamespace(lab=lab)),
    ):
        result = _invoke("--lab", "test_lab", "--list-products")
    assert result.exit_code == 0, result.output
    assert "products in lab lab[x]" in result.output


def test_a_name_defined_in_data_and_by_a_provider_fails_the_lab_load_naming_both(listing_world):
    project = listing_world
    project.declared_products = [_entry(project, "agent", artifact="build/agent.tar.gz")]
    project.project_scope = ProjectScopeConfig([re.compile("test_lab")], [re.compile("host.*")])

    def products(host):
        return [ProbeProduct("agent")]

    with registering_project(project.name):
        register_product_provider(products)
    result = _invoke("--lab", "test_lab", "--list-products")
    assert result.exit_code != 0
    text = result.output + str(result.exception or "")
    assert "[[products]] 'agent' (project test_project) is also defined by provider" in text
    assert f"{products.__module__}:{products.__qualname__}" in text


def test_a_listing_line_prints_hostile_text_literally(monkeypatch, capsys):
    """#785: ``_print_line`` is a trampoline into ``print_literal``: no emoji, no wrap."""
    from otto.cli import listing
    from tests._fixtures.literal_text import HOSTILE, assert_one_verbatim_line

    monkeypatch.setenv("COLUMNS", "40")
    listing._print_line(HOSTILE)
    assert_one_verbatim_line(capsys.readouterr().out, HOSTILE)


def test_identifier_cells_are_literal_and_fold_whole_at_60_columns(listing_world):
    """#785 D3: the name and artifact cells print ``[red]`` and ``:smile:`` as written,
    and a long space-free artifact folds over lines rather than ending in "…"."""
    from tests._fixtures.literal_text import rejoin_column

    artifact = "out/[red]a:smile:/" + "q" * 120
    listing_world.declared_products = [_entry(listing_world, "[red]n:smile:", artifact=artifact)]
    result = _invoke("--list-products", env={"COLUMNS": "60"})
    assert result.exit_code == 0, result.output
    assert rejoin_column(result.output, 0) == "[red]n:smile:"
    assert rejoin_column(result.output, 7) == artifact


# ── Only the participating projects ──────────────────────────────────────────────


def test_list_products_honours_exclude(listing_world):
    _declare_two(listing_world)
    result = _invoke("-E", listing_world.name, "--list-products")
    assert result.exit_code == 0, result.output
    assert "products" in result.output.splitlines()[1]  # [0] is the no-lab cue
    assert "test_project" not in result.output.split("no lab selected")[-1]
    assert "agent" not in result.output
    assert "kcov" not in result.output


@pytest.mark.parametrize("flag", ["--list-products", "--list-tools"])
def test_list_star_no_lab_cue(listing_world, flag):
    _declare_two(listing_world)
    cue = "no lab selected, showing every project; -l <lab> narrows"
    assert cue in " ".join(_invoke(flag).output.split())
    assert cue not in " ".join(_invoke("--lab", "test_lab", flag).output.split())


def test_a_typod_exclude_with_no_projects_is_the_switch_refusal_not_no_project(monkeypatch):
    """The gates run in the old order: switches (exit 2) before the no-projects refusal (exit 1)."""
    from otto.cli import invoke

    monkeypatch.setattr("otto.declared.get_projects", list)
    monkeypatch.setattr(invoke, "fail_loud_on_bootstrap_errors", lambda ctx=None: None)
    result = runner.invoke(app, ["-E", "typo", "--list-products"], env=WIDE)
    assert result.exit_code == 2, result.output
    assert "no project 'typo'" in result.output


def test_list_products_and_tools_lab_hosts_targetable_only(monkeypatch, tmp_path):
    """Each product and tool row names the targetable hosts only; ``a-jump``'s own rows are gone."""
    from tests._fixtures.fleet import dispatch_root, scope_workspace

    ws = scope_workspace(tmp_path)
    for host in ws.lab.hosts.values():
        host.products = [ProbeProduct(f"prod-{host.id}")]
        host.dev_tools = [ProbeProduct(f"tool-{host.id}")]
    projects = [ws.inscope, ws.outscope]

    for flag, prefix in (("--list-products", "prod"), ("--list-tools", "tool")):
        result = dispatch_root(monkeypatch, [flag], lab=ws.lab, projects=projects, env=WIDE)
        assert result.exit_code == 0, (result.output, repr(result.exception))
        rows = [line for line in result.stdout.splitlines() if line.startswith("\u2502")]
        assert any(f"{prefix}-a-dut" in line for line in rows), result.stdout
        assert any(f"{prefix}-local" in line for line in rows), result.stdout
        assert not any("a-jump" in line for line in rows), result.stdout


def test_list_products_unused_judged_over_targetable_hosts(monkeypatch, tmp_path):
    """``--list-products`` judges what is unused over the targetable hosts, at its call site.

    ``plain`` declares no ``[project]``, so its entries pass the scope gate on
    every lab host; its ``fw`` matches only ``a-jump``, which the declaring
    projects leave out of the run. Through the root dispatch, ``fw`` matches
    no host the run may target; judged over the whole lab it would match.
    """
    from tests._fixtures.fleet import dispatch_root, scope_workspace

    ws = scope_workspace(tmp_path, mixed=True)
    plain = ws.ctx.unscoped.projects[2]
    plain.declared_products = [_entry(plain, "fw", artifact="build/fw.bin", match={"id": "a-jump"})]

    result = dispatch_root(
        monkeypatch, ["--list-products"], lab=ws.lab, projects=ws.ctx.unscoped.projects, env=WIDE
    )

    assert result.exit_code == 0, (result.output, repr(result.exception))
    lines = result.stdout.splitlines()
    assert "not used in this lab:" in lines, result.stdout
    assert "  fw (shell, plain): no host matches" in lines, result.stdout


def test_install_dir_is_a_column_for_products_and_tools(listing_world):
    project = listing_world
    project.declared_products = [
        _entry(project, "agent", artifact="build/agent.tar.gz", install_dir="/usr/local/bin"),
    ]
    project.declared_dev_tools = [
        _entry(project, "trace", seam="dev_tools", artifact="tools/trace.sh", install_dir="/opt/t"),
    ]
    for flag, name, path in (
        ("--list-products", "agent", "/usr/local/bin"),
        ("--list-tools", "trace", "/opt/t"),
    ):
        for lab in ((), ("--lab", "test_lab")):
            result = _invoke(*lab, flag)
            assert result.exit_code == 0, result.output
            lines = result.output.splitlines()
            header = next(line for line in lines if "install dir" in line)
            cells = [c.strip() for c in header.strip("│").split("│")]
            row = next(line for line in lines if name in line and "│" in line)
            row_cells = [c.strip() for c in row.strip("│").split("│")]
            assert row_cells[cells.index("install dir")] == path, result.output


def test_no_install_dir_column_when_no_entry_sets_one(listing_world):
    _declare_two(listing_world)
    for flag in ("--list-products", "--list-tools"):
        for lab in ((), ("--lab", "test_lab")):
            result = _invoke(*lab, flag)
            assert result.exit_code == 0, result.output
            assert "install dir" not in result.output
