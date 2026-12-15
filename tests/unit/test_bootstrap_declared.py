"""A project's products / dev-tools list files load at bootstrap (#2118).

Discovery parses settings and never renders; :func:`otto.bootstrap.bootstrap`
reads each project's ``.otto/<seam>.jsonnet|.json`` right after it, under the
declared lists' one view over every discovered project, before the dependency
pass. A list that fails to load drops its project with a framed
:class:`~otto.config.scope.BootstrapError`, as a broken ``settings.toml``
does. The doctor reads the lists the same way, under the same protection.
"""

import dataclasses
import json
import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from otto import bootstrap as bs
from otto.config.scope import BootstrapError, DuplicateProjectError
from tests._fixtures import entry_runner
from tests._fixtures.declared_lists import BOARD_ENTRIES, BOARD_LIST, toml_arrays
from tests._fixtures.entry_runner import CliRun, bash_tab
from tests._fixtures.project_scaffold import make_project

SCOPED = '[project]\nlab_patterns = [".*"]\n'
"""A declaring project owes its scope (D2): every project here declares it."""

BROKEN_AT_LINE_3 = """\
[
  {name: 'ok', kind: 'shell'},
  error 'the board table is broken',
]
"""

Roots = Callable[..., None]
Otto = Callable[..., CliRun]

# The console-script runner the CLI tests share (tests/unit/cli/conftest.py).
otto_cli = entry_runner.otto_cli


@pytest.fixture
def ottopath(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Roots]:
    """``ottopath(*roots)``: make *roots* the discovered projects, with a private ``OTTO_HOME``."""
    from otto.config.user_settings import clear_user_settings_memo

    monkeypatch.setenv("OTTO_HOME", str(tmp_path / "home"))
    clear_user_settings_memo()

    def set_roots(*roots: Path) -> None:
        monkeypatch.setenv("OTTOPATH", os.pathsep.join(str(r) for r in roots))
        bs._reset()

    yield set_roots
    bs._reset()
    clear_user_settings_memo()


def _project(
    tmp_path: Path, name: str, *, files: "dict[str, str] | None" = None, extra: str = ""
) -> Path:
    """A scoped project *name* whose ``.otto`` directory holds *files*; *extra* is TOML."""
    return make_project(
        tmp_path / name,
        name=name,
        extra=f"{extra}\n{SCOPED}",
        files={f".otto/{rel}": text for rel, text in (files or {}).items()},
    )


def _loaded(name: str):
    return next(p for p in bs.bootstrap().projects if p.name == name)


def _no_evaluation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make any render (the binding's load or the evaluator) fail the test."""
    from otto.templating import render

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("rendered a list file")

    monkeypatch.setattr(render, "_evaluate", refuse)
    monkeypatch.setattr(render, "load_binding", refuse)


def _rebased(entries):
    return [dataclasses.replace(e, base_dir=Path("/anchor")) for e in entries]


def test_jsonnet_products_load_like_toml(tmp_path: Path, ottopath: Roots) -> None:
    rendered = _project(tmp_path / "j", "acme", files={"products.jsonnet": BOARD_LIST})
    ottopath(rendered)
    from_jsonnet = _loaded("acme").declared_products
    assert bs.bootstrap().errors == []
    written = _project(tmp_path / "t", "acme", extra=toml_arrays({"products": BOARD_ENTRIES}))
    ottopath(written)
    from_toml = _loaded("acme").declared_products
    assert len(from_jsonnet) == 6
    assert [(e.params["artifact"], e.variant) for e in from_jsonnet] == [
        (e["artifact"], e.get("variant")) for e in BOARD_ENTRIES
    ]
    assert _rebased(from_jsonnet) == _rebased(from_toml)
    assert [e.base_dir for e in from_jsonnet] == [rendered] * 6


def test_broken_list_is_contained(tmp_path: Path, ottopath: Roots) -> None:
    broken = _project(tmp_path, "a", files={"products.jsonnet": BROKEN_AT_LINE_3})
    fine = _project(tmp_path, "b", files={"products.json": json.dumps(BOARD_ENTRIES)})
    ottopath(broken, fine)
    result = bs.bootstrap()
    assert [p.root for p in result.projects] == [fine]
    assert [p.root for p in result.ordered_projects] == [fine]
    (error,) = result.errors
    assert isinstance(error, BootstrapError)
    assert error.root == broken
    assert error.source.endswith("products.jsonnet")
    assert "products.jsonnet:3" in str(error)
    assert "Error('" not in str(error)  # the reason, never the cause's repr
    assert len(_loaded("b").declared_products) == 6


def test_broken_json_dev_tools_names_its_file(tmp_path: Path, ottopath: Roots) -> None:
    broken = _project(
        tmp_path,
        "a",
        files={"products.json": "[]", "dev_tools.json": '[{"name": "t"}]'},
    )
    ottopath(broken)
    (error,) = bs.bootstrap().errors
    assert error.source == str(Path(".otto") / "dev_tools.json")
    assert "dev_tools.json[0]" in str(error)
    assert "Error(" not in str(error)  # the reason, never the cause's repr


def test_dependent_of_broken_project_is_skipped(tmp_path: Path, ottopath: Roots) -> None:
    broken = _project(tmp_path, "a", files={"products.jsonnet": BROKEN_AT_LINE_3})
    dependent = _project(tmp_path, "c", extra='[dependencies]\nrequired = ["a"]\n')
    ottopath(broken, dependent)
    result = bs.bootstrap()
    assert [p.root for p in result.projects] == [dependent]
    assert result.ordered_projects == []
    assert [e.root for e in result.errors] == [broken, dependent]
    assert "'a'" in str(result.errors[1])


def test_broken_list_does_not_rescue_same_named_sibling(
    tmp_path: Path, ottopath: Roots, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two roots of one name are both refused at discovery: no list of either is read."""
    _no_evaluation(monkeypatch)
    one = _project(tmp_path / "one", "twin", files={"products.jsonnet": BROKEN_AT_LINE_3})
    two = _project(tmp_path / "two", "twin")
    ottopath(one, two)
    result = bs.bootstrap()
    assert result.projects == []
    assert [type(e) for e in result.errors] == [DuplicateProjectError] * 2
    assert [e.root for e in result.errors] == [one, two]


def test_cannot_import_protected_file(tmp_path: Path, ottopath: Roots) -> None:
    leaky = _project(
        tmp_path,
        "a",
        extra='# token = "s3cret-settings-marker"\n',
        files={"products.jsonnet": "[{name: importstr 'settings.toml', kind: 'shell'}]"},
    )
    ottopath(leaky)
    result = bs.bootstrap()
    assert result.projects == []
    (error,) = result.errors
    assert error.source.endswith("products.jsonnet")
    assert "settings.toml" in str(error)
    assert "protected" in str(error)
    assert "s3cret-settings-marker" not in str(error)


def _sharing(tmp_path: Path) -> "tuple[Path, Path]":
    """A list importing ``shared/hosts.json``, and a sibling declaring that file its inventory."""
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "hosts.json").write_text("{}")
    importer = _project(
        tmp_path,
        "a",
        extra='[declared]\nimport_paths = ["../shared"]\n',
        files={"products.jsonnet": "assert std.isObject(import 'hosts.json'); []"},
    )
    owner = make_project(
        tmp_path / "b",
        name="b",
        extra='[inventory]\nbackend = "json"\npath = "../shared/hosts.json"\n',
    )
    return importer, owner


def test_doctor_and_bootstrap_share_protection(tmp_path: Path, ottopath: Roots) -> None:
    from otto.init.doctor import check_project

    importer, owner = _sharing(tmp_path)
    # Alone, the import is an ordinary one.
    ottopath(importer)
    assert bs.bootstrap().errors == []
    assert check_project(importer).verdict(name="settings").state == "ok"
    # Beside the project that declares it an inventory file, both refuse it.
    ottopath(importer, owner)
    result = bs.bootstrap()
    assert [p.root for p in result.projects] == [owner]
    (error,) = result.errors
    assert error.root == importer
    assert "hosts.json" in str(error)
    # The doctor of a root that is not active still renders under every discovered project.
    ottopath(owner)
    settings = check_project(importer).verdict(name="settings")
    assert settings.state == "failed"
    (problem,) = settings.problems
    assert "products.jsonnet" in problem
    assert "hosts.json" in problem


def test_a_record_whose_import_became_protected_is_not_served(
    tmp_path: Path, ottopath: Roots
) -> None:
    """A protected file relinked onto an imported one leaves path strings and stats as they
    were: the record's read set is checked against today's catalog on every hit."""
    import os

    importer = _project(
        tmp_path,
        "a",
        files={
            "products.jsonnet": "assert std.isObject(import 'data.json'); []",
            "lib/data.json": "{}",
        },
    )
    shared = tmp_path / "shared"
    shared.mkdir()
    hosts = shared / "hosts.json"
    hosts.write_text("{}")
    owner = make_project(
        tmp_path / "b",
        name="b",
        extra='[inventory]\nbackend = "json"\npath = "../shared/hosts.json"\n',
    )
    ottopath(importer, owner)
    assert bs.bootstrap().errors == []  # rendered and stored: data.json is nobody's inventory
    data = importer / ".otto" / "lib" / "data.json"
    before = data.stat()
    hosts.unlink()
    os.link(data, hosts)  # the inventory path now names data.json's inode
    assert (data.stat().st_mtime_ns, data.stat().st_size) == (before.st_mtime_ns, before.st_size)
    bs._reset()
    result = bs.bootstrap()
    assert [p.root for p in result.projects] == [owner]
    (error,) = result.errors
    assert error.root == importer
    assert "data.json" in str(error)


def test_doctor_reports_broken_products_file(tmp_path: Path, ottopath: Roots) -> None:
    from otto.config.project import validate_settings
    from otto.init.doctor import check_project

    broken = _project(tmp_path, "a", files={"products.jsonnet": BROKEN_AT_LINE_3})
    ottopath(broken)
    (problem,) = validate_settings(broken)
    assert f"{broken / '.otto' / 'products.jsonnet'}:3" in problem
    assert "the board table is broken" in problem
    settings = check_project(broken).verdict(name="settings")
    assert (settings.state, settings.problems) == ("failed", [problem])


def test_doctor_line_names_the_list_file_once(tmp_path: Path, ottopath: Roots) -> None:
    """A JSON entry error already names its file and index: the doctor line adds no second name."""
    from otto.config.project import validate_settings

    broken = _project(tmp_path, "a", files={"products.json": '[{"name": "t"}]'})
    ottopath(broken)
    (problem,) = validate_settings(broken)
    assert problem.startswith(f"{Path('.otto') / 'products.json'}[0]: "), problem
    assert problem.count("products.json") == 1, problem
    (error,) = bs.bootstrap().errors
    assert str(error).endswith(f"failed to load {error.source}: {problem}")


def test_fresh_record_never_evaluates(
    tmp_path: Path, ottopath: Roots, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _project(tmp_path, "acme", files={"products.jsonnet": BOARD_LIST})
    ottopath(root)
    first = _loaded("acme").declared_products
    assert len(first) == 6
    bs._reset()
    _no_evaluation(monkeypatch)
    result = bs.bootstrap()
    assert result.errors == []
    assert _loaded("acme").declared_products == first


def test_discover_never_renders(
    tmp_path: Path, ottopath: Roots, monkeypatch: pytest.MonkeyPatch
) -> None:
    from otto.config.project import discover

    _no_evaluation(monkeypatch)
    root = _project(tmp_path, "acme", files={"products.jsonnet": BOARD_LIST})
    ottopath(root)
    found = discover()
    assert found.errors == []
    (project,) = found.projects
    assert project.declared_sources["products"].format == "jsonnet"
    assert project.declared_products == []


def test_toml_only_builds_no_view(
    tmp_path: Path, ottopath: Roots, monkeypatch: pytest.MonkeyPatch
) -> None:
    from otto.config import declared_lists

    def no_view(projects: object) -> None:
        raise AssertionError("built the declared lists' view")

    monkeypatch.setattr(declared_lists, "declared_view", no_view)
    root = _project(tmp_path, "acme", extra=toml_arrays({"products": BOARD_ENTRIES}))
    ottopath(root)
    result = bs.bootstrap()
    assert result.errors == []
    assert len(_loaded("acme").declared_products) == 6


def test_deprecation_warning_names_each_array_key(tmp_path: Path, ottopath: Roots) -> None:
    root = _project(
        tmp_path,
        "acme",
        extra="products = []\n" + toml_arrays({"dev_tools": BOARD_ENTRIES[2:3]}),
    )
    ottopath(root)
    settings = root / ".otto" / "settings.toml"
    assert [(w.root, w.message) for w in bs.bootstrap().warnings] == [
        (
            root,
            (
                f"{settings}: [[{seam}]] is deprecated and will be removed in otto 0.26.0; "
                f"move it to .otto/{seam}.jsonnet (or .json) with `otto init --migrate-declared`"
            ),
        )
        for seam in ("products", "dev_tools")
    ]


def test_no_deprecation_warning_for_files(tmp_path: Path, ottopath: Roots) -> None:
    root = _project(tmp_path, "acme", files={"products.json": "[]", "dev_tools.jsonnet": "[]"})
    ottopath(root)
    result = bs.bootstrap()
    assert (result.errors, result.warnings) == ([], [])


# --- every consumer, through the console script -----------------------------

LAB = {
    "labs": {"example_lab": {}},
    "elements": [
        {
            "name": "dut",
            "labs": ["example_lab"],
            "hosts": [
                {
                    "ip": "192.0.2.10",
                    "os_type": "unix",
                    "creds": [{"login": "admin", "password": "changeme"}],
                }
            ],
        }
    ],
}

STAGE = {"stage_dir": "/tmp/stage", "match": {"id": "dut"}}

CONSUMER_LISTS: "dict[str, list[dict[str, object]]]" = {
    "products": [
        {
            "name": "wordcount",
            "kind": "shell",
            "variant": "field",
            "artifact": "build/wc-field",
            **STAGE,
        },
        {"name": "wordcount", "kind": "shell", "artifact": "build/wc", **STAGE},
        {"name": "wordcount", "kind": "shell", "artifact": "build/wc-never"},
        {"name": "shout", "kind": "shell", "artifact": "build/shout", **STAGE},
    ],
    "dev_tools": [{"name": "trace", "kind": "shell", "artifact": "tools/trace.sh", **STAGE}],
}
"""A variant entry before its fallback, a first-match loser, and one dev tool."""

CONSUMER_COMMANDS: "tuple[tuple[str, ...], ...]" = (
    ("--list-products",),
    ("--list-tools",),
    ("--lab", "example_lab", "--list-products"),
    ("--lab", "example_lab", "--list-tools"),
    ("--lab", "example_lab", "-n", "run", "install"),
    ("--field", "--lab", "example_lab", "-n", "run", "install"),
    ("--lab", "example_lab", "-n", "run", "install-tools"),
)


def _consumer_project(root: Path, source: str) -> Path:
    """Project ``acme`` declaring :data:`CONSUMER_LISTS` in *source*: toml, json or jsonnet."""
    files = {"lab_data/lab.json": json.dumps(LAB)}
    extra = '[[lab.sources]]\nbackend = "json"\npaths = ["lab_data"]\n'
    if source == "toml":
        extra = toml_arrays(CONSUMER_LISTS) + extra
    else:
        for seam, entries in CONSUMER_LISTS.items():
            # Plain JSON is Jsonnet too; the local makes the .jsonnet file a real template.
            text = json.dumps(entries, indent=2)
            if source == "jsonnet":
                text = f"local stage = {json.dumps(STAGE)};\n{text}"
            files[f".otto/{seam}.{source}"] = text
    return make_project(
        root,
        name="acme",
        extra=f'{extra}\n[project]\nlab_patterns = ["example_lab"]\n',
        files=files,
    )


def _stable(run: CliRun) -> "tuple[int, str]":
    """A run's exit code and what it printed, without its log records or its output directory.

    The log records reach stdout from otto's log listener, in no fixed order
    against the command's own lines, and the output directory is timestamped.
    """
    lines = [
        line
        for line in run.stdout.splitlines()
        if not line.startswith(("INFO ", "Output directory"))
    ]
    return run.code, "\n".join(lines)


@pytest.mark.parametrize("source", ["toml", "json", "jsonnet"])
def test_file_sourced_products_reach_every_consumer(
    source: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, otto_cli: Otto
) -> None:
    import shutil

    from otto.host.product import ShellProduct, register_product_provider
    from otto.registry import registering_project

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)  # the artifacts anchor at the project root, not the cwd
    root = tmp_path / "acme"
    env = {"OTTOPATH": str(root), "OTTO_HOME": str(tmp_path / "home"), "OTTO_LAB": None}

    def outputs() -> "dict[tuple[str, ...], tuple[int, str]]":
        ran = {}
        for argv in CONSUMER_COMMANDS:
            bs._reset()
            ran[argv] = _stable(otto_cli(list(argv), **env))
        return ran

    _consumer_project(root, "toml")
    expected = outputs()
    shutil.rmtree(root)
    _consumer_project(root, source)
    got = outputs()
    assert got == expected
    assert all(code == 0 for code, _ in got.values()), got
    assert "shout" in got[("--list-products",)][1]
    assert "trace" in got[("--list-tools",)][1]
    listed = " ".join(got[("--lab", "example_lab", "--list-products")][1].split())
    assert "variant 'field' (run is debug)" in listed
    assert f"PUT {root / 'build' / 'wc'} -> /tmp/stage" in got[CONSUMER_COMMANDS[4]][1]
    assert f"PUT {root / 'build' / 'wc-field'} -> /tmp/stage" in got[CONSUMER_COMMANDS[5]][1]
    assert f"PUT {root / 'tools' / 'trace.sh'} -> /tmp/stage" in got[CONSUMER_COMMANDS[6]][1]
    assert "wc-never" not in got[CONSUMER_COMMANDS[4]][1]

    # A provider returning a declared entry's name is refused, naming where the entry is written.
    def products(host: object) -> "list[ShellProduct]":
        return [ShellProduct(name="shout", artifact=root / "build" / "shout")]

    with registering_project("acme"):
        register_product_provider(products)
    bs._reset()
    refused = otto_cli(["--lab", "example_lab", "-n", "run", "install"], **env)
    origin = "[[products]]" if source == "toml" else f".otto/products.{source}[3]"
    assert refused.code != 0
    assert f"{origin} 'shout' (project acme) is also defined by provider" in refused.text


def test_deprecation_warning_once_on_stderr(tmp_path: Path, otto_cli: Otto) -> None:
    root = _consumer_project(tmp_path / "acme", "toml")
    bs._reset()
    ran = otto_cli(
        ["--lab", "example_lab", "-n", "run", "install"],
        OTTOPATH=str(root),
        OTTO_HOME=str(tmp_path / "home"),
        OTTO_LAB=None,
    )
    assert ran.code == 0, ran.stdout + ran.stderr
    assert "deprecated" not in ran.stdout
    for seam in ("products", "dev_tools"):
        warning = f"[[{seam}]] is deprecated and will be removed in otto 0.26.0"
        assert ran.stderr.count(warning) == 1, ran.stderr


def test_cold_tab_prints_no_deprecation_warning(tmp_path: Path, otto_cli: Otto) -> None:
    """A TAB that loads the projects (no names cache yet) says nothing on the terminal."""
    root = _consumer_project(tmp_path / "acme", "toml")
    bs._reset()
    ran = otto_cli(
        [],
        OTTOPATH=str(root),
        OTTO_HOME=str(tmp_path / "home"),
        OTTO_LAB=None,
        **bash_tab("otto ho"),
    )
    assert ran.code == 0, ran.stdout + ran.stderr
    assert "deprecated" not in ran.stderr, ran.stderr


def test_json_only_project_loads_when_the_view_cannot_be_built(
    tmp_path: Path, ottopath: Roots, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A ``.json`` list never consults the protection; ``.jsonnet`` lists share one failed build."""
    from otto.config import declared_lists
    from otto.inventory.errors import InventoryError

    builds: list[object] = []

    def broken(projects: object) -> None:
        builds.append(projects)
        raise InventoryError("a sibling's [inventory] table is broken")

    monkeypatch.setattr(declared_lists, "declared_view", broken)
    plain = _project(tmp_path, "a", files={"products.json": json.dumps(BOARD_ENTRIES)})
    first = _project(tmp_path, "b", files={"products.jsonnet": BOARD_LIST})
    second = _project(tmp_path, "c", files={"dev_tools.jsonnet": "[]"})
    ottopath(plain, first, second)
    result = bs.bootstrap()
    assert [p.root for p in result.projects] == [plain]
    assert len(_loaded("a").declared_products) == 6
    assert [(e.root, e.source) for e in result.errors] == [
        (first, str(Path(".otto") / "products.jsonnet")),
        (second, str(Path(".otto") / "dev_tools.jsonnet")),
    ]
    assert all("[inventory] table is broken" in str(e) for e in result.errors)
    assert len(builds) == 1


def test_doctor_keys_its_record_as_bootstrap_does(
    tmp_path: Path, ottopath: Roots, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The doctor reads an active project's list under the root ``OTTOPATH`` spells."""
    from otto.config.project import validate_settings

    real = _project(tmp_path, "acme", files={"products.jsonnet": BOARD_LIST})
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    ottopath(link)
    assert validate_settings(real) == []  # renders and stores the record
    bs._reset()
    _no_evaluation(monkeypatch)
    assert len(_loaded("acme").declared_products) == 6  # bootstrap reads that record


def test_doctor_line_names_the_jsonnet_file_without_a_binding(
    tmp_path: Path, ottopath: Roots, monkeypatch: pytest.MonkeyPatch
) -> None:
    from otto.config.project import validate_settings
    from otto.templating import render
    from otto.templating.errors import TemplatingUnavailableError

    def unavailable() -> None:
        raise TemplatingUnavailableError("Jsonnet templating is not available here.")

    monkeypatch.setattr(render, "load_binding", unavailable)
    root = _project(tmp_path, "acme", files={"products.jsonnet": "[]"})
    ottopath(root)
    entry = root / ".otto" / "products.jsonnet"
    # The reason names no file, so the line leads with the list's label, as bootstrap's does.
    expected = (
        f"{Path('.otto') / 'products.jsonnet'}: Jsonnet templating is not available here. "
        f"Or write this list as plain JSON in {entry.with_suffix('.json')}."
    )
    assert validate_settings(root) == [expected]


KMODCOV_TOOL = {
    "name": "kmodcov-6.8",
    "kind": "kmodcov",
    "artifact": "build/otto_kmodcov.ko",
    "source": "vendor/kmodcov",
    "match": {"id": ".*"},
}


@pytest.mark.parametrize("source", ["toml", "json"])
def test_doctor_checks_a_kmodcov_tool_wherever_it_is_declared(
    source: str, tmp_path: Path, ottopath: Roots, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One read: the TOML array's entries or the list file's, the same entries either way."""
    from otto.init import doctor
    from otto.init.areas import kmodcov_entries

    tool = KMODCOV_TOOL
    other = {"name": "trace", "kind": "shell", "artifact": "tools/trace.sh"}
    if source == "toml":
        root = _project(tmp_path, "acme", extra=toml_arrays({"dev_tools": [other, tool]}))
    else:
        root = _project(tmp_path, "acme", files={"dev_tools.json": json.dumps([other, tool])})
    ottopath(root)
    (entry,) = kmodcov_entries(root)
    assert (entry.name, entry.kind, entry.params["source"]) == (
        "kmodcov-6.8",
        "kmodcov",
        "vendor/kmodcov",
    )
    reads: list[Path] = []

    def counted(at: Path) -> list:
        reads.append(at)
        return kmodcov_entries(at)

    monkeypatch.setattr(doctor, "kmodcov_entries", counted)
    kmodcov = doctor.check_project(root).verdict(name="kmodcov")
    assert kmodcov.state == "failed"
    (problem,) = kmodcov.problems
    assert f"{root / 'vendor' / 'kmodcov'}: a kmodcov dev tool names it as `source`" in problem
    assert reads == [root], "the doctor reads the kmodcov entries once per check"


_LISTS_LOADED = """
import json, sys
from otto import bootstrap
result = bootstrap.bootstrap()
print(json.dumps([[str(e) for e in result.errors], "otto.config.declared_lists" in sys.modules]))
"""


@pytest.mark.parametrize("declares", [False, True])
def test_a_project_without_a_list_never_loads_the_lists_module(
    tmp_path: Path, declares: bool
) -> None:
    """Discovery and bootstrap load :mod:`otto.config.declared_lists` only for a declared list."""
    from tests._fixtures.fresh_composition import run_fresh

    extra = toml_arrays({"products": BOARD_ENTRIES[:1]}) if declares else ""
    errors, loaded = run_fresh(tmp_path, _LISTS_LOADED, extra=SCOPED + extra)
    assert errors == []
    assert loaded is declares
