"""Nothing of otto's own loads a kernel module on ``test1`` to ``test4``.

The module guests behind ``test1`` and ``test2`` are the one place a module loads, on the local bed
as on a runner. Three things could still send a module to a bed host with no ``insmod`` spelled
anywhere, and each is judged here, over the subjects the tree itself holds (no list kept by hand):

- **Declarations.** Every ``tests/**/.otto/settings.toml`` (and the ``.otto/*.jsonnet`` lists
  beside it) is read as otto reads a project (:func:`otto.config.project.load_projects`). An entry
  loads a module when its kind is ``kmod`` or ``kmodcov``, or its ``class =`` resolves to a
  subclass of the kmod product or the kmod dev tool; a class that cannot be resolved is refused by
  name. Its ``match`` is asked of the real hosts of the bed's lab document, in every lab, as the
  loader builds them (:mod:`tests._fixtures.lab_hosts`), through :func:`otto.declared.host_matches`.
  ``tests/_fixtures/declared_legacy`` is out by name: it is migration input, and no bed run uses it.
- **Docs examples.** Every ``docs/examples/*/.otto`` that declares a module and has captures on the
  bed or an overlay under ``docs/examples/bed`` must be in the manifest's ``[kernel_modules]``, and
  its overlay's hosts are judged by address against the lab document's own.
- **Test sources.** Every Python file of ``tests/e2e``, ``tests/integration``,
  ``tests/conformance`` and ``tests/project*/tests`` whose code loads a module itself is judged by
  two rules, in this order. The pattern is ``bed_parts``' one (``insmod``/``modprobe`` in a
  command, a ``.insmod(`` call, ``.load(`` on any receiver but ``NOT_A_HOST_READER`` (and not in
  a file whose module-level ``pytestmark`` has ``embedded``: a board's load puts a binary on a
  board), the argv
  ``"host", <id>, "load"``, a ``kmod`` or ``kmodcov`` declaration), read from the parsed source,
  never comments or docstrings. (a) A file that spells ``test1`` to ``test4`` in its code (strings,
  names, attributes, ``test[12]`` patterns) is refused unless :data:`LOADS_ELSEWHERE` names it
  with rule ``"a"``, whatever it imports. (b) Otherwise it takes its hosts from ``module_hosts()``
  or is named with rule ``"b"``. A named file that no longer needs its entry fails.

What it still cannot see: a module loaded through a helper outside those three directories or a
command assembled at run time; a project that is outside ``tests/`` and ``docs/examples``;
``lab_patterns`` and the ``--host`` choice of a run (an entry is judged against every host of every
lab, which only widens); a project whose Jsonnet list cannot be rendered where this runs.
"""

import ast
import contextlib
import importlib
import json
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from otto.config.declared_lists import declared_scope
from otto.config.project import load_projects
from otto.declared import DeclaredEntry, host_matches
from scripts.refresh_docs_captures import (
    DEFAULT_MANIFEST,
    EXAMPLES,
    Capture,
    Manifest,
    read_manifest,
)
from scripts.render_chaos_guest_seed import module_guests
from tests._fixtures import bed_parts
from tests._fixtures.lab_hosts import hosts_by_lab
from tests._fixtures.paths import CHECKOUT_ROOT
from tests._fixtures.project_scaffold import make_project

NEVER = tuple(f"test{n}" for n in range(1, 5))
"""The bed's own hosts: they are never where a module is loaded."""
LOADS = ("kmod", "kmodcov")
"""The kinds whose install loads a module."""
LEGACY = CHECKOUT_ROOT / "tests" / "_fixtures" / "declared_legacy"
"""Migration input, read by the migration's own tests; no bed run uses it."""
SOURCE_DIRS = ("tests/e2e", "tests/integration", "tests/conformance")
"""Where bed-half test sources live, besides each project's own ``tests/project*/tests``."""
HOW_TO_FIX = (
    "modules load only in the module guests: match `ubumod[12]-qemu`, or take the hosts from "
    "tests/_fixtures/module_hosts.py; a file that loads elsewhere on purpose goes on "
    "LOADS_ELSEWHERE with its reason; a receiver whose `.load(` is no host's goes on "
    "NOT_A_HOST_READER in tests/_fixtures/bed_parts.py"
)
LOADS_ELSEWHERE = {
    "tests/e2e/host/test_install_dir_e2e.py": (
        "a",
        "its shell case leases test1 and test2; its module cases go to the guests",
    ),
    "tests/e2e/cov/_project5_build.py": (
        "a",
        "its docker overlay names test3 (container products); modules go to module_hosts()",
    ),
    "tests/e2e/test_marker_rule_deferral.py": (
        "a",
        (
            'its strings are the text of a guard\'s own test cases (`kind = "kmod"` on test1): '
            "it loads nothing"
        ),
    ),
    "tests/e2e/cov/_kmodcov_lane_boot.py": ("b", "loads in the old-kernel guest of its lane"),
    "tests/e2e/cov/_kmodcov_session.py": ("b", "loads in the old-kernel guest of its cell"),
    "tests/e2e/cov/test_kmodcov_conformance_e2e.py": (
        "b",
        "loads in the old-kernel guest of its cell",
    ),
    "tests/e2e/cov/test_kmodcov_debug_round_trip_e2e.py": (
        "b",
        "loads in the debug guest of its cell",
    ),
    "tests/e2e/cov/test_kmodcov_methods_e2e.py": (
        "b",
        "loads in the base guest of its cell and in its kernel-gcov twin",
    ),
    "tests/e2e/cov/test_kmodcov_stability_e2e.py": (
        "b",
        "loads in the old-kernel guest of its lane, one guest at a time",
    ),
    "tests/e2e/cov/test_kmodcov_versions_e2e.py": ("b", "loads in the plain guest of its cell"),
}
"""Test files that load a module and are let through, each with the rule it is an exception to.

``"a"``: the file spells ``test1`` to ``test4`` in its code (rule a). ``"b"``: it does not, and
takes its hosts from somewhere else than ``module_hosts()`` (rule b). An entry the file no longer
needs fails (:func:`named_problems`). ``test_module_loading_refused_e2e.py`` is on no list: it
takes its hosts from ``module_hosts()`` and never spells a bed host (its hop comes from the guest
table), so both rules hold it."""


class UnresolvedError(Exception):
    """An entry's ``class =`` cannot be resolved, so what it loads is unknown."""


@contextlib.contextmanager
def _importable(root: Path) -> Iterator[None]:
    """Let a project's own `libs` import, as otto adds them; then forget only modules in *root*.

    ``sys.path`` is put back. A module first imported inside the block stays when it is otto's,
    a script's or a test's (a second copy of one would split a class from its instances); one
    whose file is under *root* is the project's own and goes.
    """
    path, modules, here = list(sys.path), set(sys.modules), root.resolve()
    try:
        # Where otto looks: the project's own `libs`, added as the loaded project adds them.
        (project,) = load_projects([here])
        project.add_libs_to_pythonpath()
        yield
    finally:
        sys.path[:] = path
        for name in set(sys.modules) - modules:
            file = getattr(sys.modules[name], "__file__", None)
            if file and here in Path(file).resolve().parents:
                del sys.modules[name]


def project_entries(root: Path) -> "list[DeclaredEntry]":
    """Return the products and dev tools the project at *root* declares, as otto reads them."""
    (project,) = load_projects([root.resolve()])
    project.load_declared_files(view=declared_scope(root.resolve()).view)
    return [*project.declared_products, *project.declared_dev_tools]


def loads_a_module(entry: DeclaredEntry) -> bool:
    """Say whether *entry* installs a kernel module; a class that does not resolve is an error.

    Raises:
        UnresolvedError: ``class =`` names a class that cannot be imported or is no kind class.
    """
    if entry.cls is None:
        return entry.kind in LOADS
    from otto.host.kmod_kind import KmodProduct
    from otto.host.kmod_tool_kind import KmodTool
    from otto.host.shell_kind import resolve_dev_tool_class, resolve_product_class

    resolve = resolve_product_class if entry.seam == "products" else resolve_dev_tool_class
    try:
        built = resolve(entry)
    except Exception as exc:
        raise UnresolvedError(f"class {entry.cls!r} cannot be resolved: {exc}") from exc
    return isinstance(built, type) and issubclass(built, (KmodProduct, KmodTool))


def declared_problems(root: Path) -> "list[str]":
    """Say which entry of the project at *root* loads a module on which bed host, in which lab."""
    problems: set[str] = set()
    with _importable(root):
        entries = project_entries(root)
        for entry in entries:
            try:
                loads = loads_a_module(entry)
            except UnresolvedError as exc:
                problems.add(
                    f"{entry.seam} entry {entry.name!r} of {root.name}: {exc}. {HOW_TO_FIX}"
                )
                continue
            if not loads:
                continue
            for lab, hosts in hosts_by_lab().items():
                problems.update(
                    f"{entry.seam} entry {entry.name!r} of {root.name} loads a module on "
                    f"{host.id} (lab {lab}). {HOW_TO_FIX}"
                    for host in hosts
                    if host.id in NEVER and host_matches(entry.match, host)
                )
    return sorted(problems)


def settings_files(root: Path) -> "list[Path]":
    """Every ``.otto/settings.toml`` under ``tests/`` of *root*, the legacy migration input out."""
    return sorted(
        p
        for p in (root / "tests").rglob(".otto/settings.toml")
        if LEGACY not in p.parents and "node_modules" not in p.parts
    )


def _sources(root: Path) -> "list[Path]":
    directories = [root / d for d in SOURCE_DIRS] + sorted((root / "tests").glob("project*/tests"))
    return sorted(p for d in directories for p in d.rglob("*.py"))


def _spells_a_bed_host(tree: ast.Module) -> "str | None":
    """Return the first ``test1`` to ``test4`` the code writes, in a string or as a name."""
    for text, _line in bed_parts._strings(tree):
        if found := _BED_HOST.search(text):
            return found.group(0)
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and _BED_HOST.fullmatch(node.id):
            return node.id
        if isinstance(node, ast.Attribute) and _BED_HOST.fullmatch(node.attr):
            return node.attr
    return None


_BED_HOST = re.compile(r"(?<![\w-])test(?:[1-4]|\[[1-4-]+\])(?![\w-])")


def _takes_module_hosts(tree: ast.Module) -> bool:
    return any(
        (isinstance(n, ast.Name) and n.id == "module_hosts")
        or (isinstance(n, ast.Attribute) and n.attr == "module_hosts")
        or (isinstance(n, ast.alias) and n.name == "module_hosts")
        for n in ast.walk(tree)
    )


def _marked_embedded(tree: ast.Module) -> bool:
    """Whether the file's module-level ``pytestmark`` names the ``embedded`` mark: a board's file,
    where ``.load(`` puts a binary on a board and loads no kernel module."""
    return any(
        isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == "pytestmark" for t in node.targets)
        and any(isinstance(n, ast.Attribute) and n.attr == "embedded" for n in ast.walk(node.value))
        for node in tree.body
    )


def _judge(path: Path, root: Path) -> "tuple[str, tuple[str, int], str | None, bool] | None":
    """Return ``(relative, (text, line), spelled bed host, takes module_hosts)``; None: no load."""
    tree = bed_parts._tree_of(path)
    embedded = tree is not None and _marked_embedded(tree)
    hit = bed_parts.file_evidence(
        path, bed_parts._LOADS_A_MODULE_NOT_BY_CALL if embedded else bed_parts._LOADS_A_MODULE
    )
    if hit is None or tree is None:
        return None
    return (
        path.relative_to(root).as_posix(),
        hit,
        _spells_a_bed_host(tree),
        _takes_module_hosts(tree),
    )


def source_problems(root: Path, named: "dict[str, tuple[str, str]]") -> "list[str]":
    """Judge each test source under *root* that loads a module, by the two rules in order.

    (a) It spells ``test1`` to ``test4`` in its code: refused unless it is on *named* as ``"a"``,
    whatever it imports. (b) Otherwise it takes its hosts from ``module_hosts()`` or is on
    *named*.
    """
    problems = []
    for path in _sources(root):
        judged = _judge(path, root)
        if judged is None:
            continue
        relative, (text, line), spelled, takes = judged
        rule = named.get(relative, ("", ""))[0]
        where = f"{relative} loads a module ({text!r}, line {line})"
        if spelled and rule != "a":
            problems.append(f"{where} and spells {spelled!r} in its code. {HOW_TO_FIX}")
        elif not spelled and not takes and not rule:
            problems.append(
                f"{where} and does not take its hosts from module_hosts(). {HOW_TO_FIX}"
            )
    return problems


def named_problems(root: Path, named: "dict[str, tuple[str, str]]") -> "list[str]":
    """Say which entry of *named* the file no longer needs (or that is gone, or loads nothing)."""
    problems = []
    for relative, (rule, _reason) in sorted(named.items()):
        path = root / relative
        judged = _judge(path, root) if path.is_file() else None
        if judged is None:
            problems.append(f"{relative} is named and is gone or loads nothing: drop its entry")
            continue
        _, _, spelled, takes = judged
        if rule == "a" and not spelled:
            problems.append(f"{relative} is named for rule a and spells no bed host: drop it")
        if rule == "b" and (spelled or takes):
            why = "spells a bed host" if spelled else "takes module_hosts()"
            problems.append(f"{relative} is named for rule b and {why}: drop it or move it to a")
    return problems


def example_problems(examples: Path, manifest: Manifest) -> "list[str]":
    """Judge each docs example that declares a module: in the manifest, its overlay a guest."""
    by_ip: dict[str, set[str]] = {}
    for hosts in hosts_by_lab().values():
        for host in hosts:
            by_ip.setdefault(host.ip, set()).add(host.id)
    problems = []
    for settings in sorted(examples.glob("**/.otto/settings.toml")):
        project = settings.parent.parent
        name = project.relative_to(examples).as_posix()
        with _importable(project):
            try:
                declares = any(loads_a_module(e) for e in project_entries(project))
            except UnresolvedError as exc:
                problems.append(f"example {name}: {exc}")
                continue
        overlay_dir = manifest.overlays.get(name)
        on_the_bed = overlay_dir is not None or any(
            c.project == name and not c.labless for c in manifest.captures
        )
        if not (declares and on_the_bed):
            continue
        if name not in manifest.module_projects:
            problems.append(
                f"example {name} loads a module on the bed and is not in [kernel_modules]. "
                f"{HOW_TO_FIX}"
            )
        if overlay_dir is None:
            continue
        overlay = examples / overlay_dir / "lab_data" / "lab.json"
        hosts = [h for e in json.loads(overlay.read_text())["elements"] for h in e["hosts"]]
        for host in hosts:
            known = by_ip.get(host["ip"], set())
            if not known:
                problems.append(f"example {name}: {host['ip']} is no address of the bed's lab")
            problems.extend(
                f"example {name} loads a module on {found} (overlay address {host['ip']}). "
                f"{HOW_TO_FIX}"
                for found in sorted(known & set(NEVER))
            )
    return problems


# ---- the tree as it is ---------------------------------------------------------------------


def test_the_settings_files_found_are_the_ones_the_tree_holds():
    found = {p.parent.parent.name for p in settings_files(CHECKOUT_ROOT)}
    assert {"project5", "project1", "_templating_project"} <= found
    assert not any("declared_legacy" in str(p) for p in settings_files(CHECKOUT_ROOT))


def test_no_project_of_the_tree_loads_a_module_on_a_bed_host():
    problems = []
    for settings in settings_files(CHECKOUT_ROOT):
        if settings.parent.parent.name == "project_broken":
            continue  # its settings are invalid on purpose: it never loads, so it loads nothing
        problems += declared_problems(settings.parent.parent)
    assert problems == []


def test_project5_loads_on_the_guests_and_nowhere_else():
    reached = set()
    with _importable(CHECKOUT_ROOT / "tests/project5"):
        for entry in project_entries(CHECKOUT_ROOT / "tests/project5"):
            if loads_a_module(entry):
                reached |= {
                    h.id
                    for hs in hosts_by_lab().values()
                    for h in hs
                    if host_matches(entry.match, h)
                }
    assert {"ubumod1-qemu", "ubumod2-qemu"} <= reached
    assert not reached & set(NEVER)


def test_the_docs_examples_that_load_a_module_name_a_guest():
    manifest = read_manifest(DEFAULT_MANIFEST)
    assert example_problems(EXAMPLES, manifest) == []
    assert manifest.module_projects == ["quickstart-kmod"]


def test_the_overlay_of_the_kernel_module_example_is_the_first_guest():
    manifest = read_manifest(DEFAULT_MANIFEST)
    overlay = EXAMPLES / manifest.overlays["quickstart-kmod"] / "lab_data" / "lab.json"
    ips = {h["ip"] for e in json.loads(overlay.read_text())["elements"] for h in e["hosts"]}
    reached = {h.id for hs in hosts_by_lab().values() for h in hs if h.ip in ips}
    assert reached == {module_guests()[0].host_id}


def test_the_test_sources_that_load_a_module_take_their_hosts_from_the_one_definition():
    assert source_problems(CHECKOUT_ROOT, LOADS_ELSEWHERE) == []


def test_every_named_file_still_needs_its_entry():
    assert named_problems(CHECKOUT_ROOT, LOADS_ELSEWHERE) == []


def test_the_project_test_directories_are_scanned_too(tmp_path):
    directory = tmp_path / "tests" / "project9" / "tests"
    directory.mkdir(parents=True)
    (directory / "test_x.py").write_text('def test_a(host):\n    host.load("x.ko")\n')
    [problem] = source_problems(tmp_path, {})
    assert "tests/project9/tests/test_x.py" in problem


def test_a_module_of_the_project_itself_is_forgotten_after_the_call(tmp_path):
    extra = f'libs = ["pylib"]\n[project]\nlab_patterns = [".*"]\n{_entry("")}\n'
    project = make_project(
        tmp_path / "tests" / "project9",
        name="project9",
        extra=extra,
        files={"pylib/madeup_project_lib.py": "VALUE = 1\n"},
    )
    with _importable(project):
        importlib.import_module("madeup_project_lib")
        assert "madeup_project_lib" in sys.modules
    assert "madeup_project_lib" not in sys.modules


# ---- a made-up declaration is refused, naming entry and host -------------------------------


def _project(tmp_path: Path, entry: str, name: str = "project9") -> Path:
    extra = f'[project]\nlab_patterns = [".*"]\n{entry}\n'
    return make_project(tmp_path / "tests" / name, name=name, extra=extra)


def _entry(match: str, extra: str = 'kind = "kmod"', seam: str = "products") -> str:
    return f'[[{seam}]]\nname = "madeup"\n{extra}\nartifact = "x.ko"\n{match}\n'


@pytest.mark.parametrize(
    ("match", "host"),
    [
        ('match = { id = "test[12]" }', "test1"),
        ('match = { "element.name" = "test2" }', "test2"),
        ('match = { os_type = "unix", ip = "10.10.200.1.*" }', "test1"),
        ('match = { ip = "10\\\\.10\\\\.200\\\\.11" }', "test1"),
        ('match = { os_name = ".*" }', "test3"),
        ("", "test4"),
    ],
    ids=["id", "element-name", "os-type-and-ip", "ip", "os-name-any", "no-match"],
)
def test_a_product_that_reaches_a_bed_host_by_any_key_is_refused(tmp_path, match, host):
    problems = declared_problems(_project(tmp_path, _entry(match)))
    assert any("'madeup'" in p and f"on {host} " in p for p in problems), problems


def test_a_dev_tool_of_the_kmodcov_kind_is_refused_too(tmp_path):
    entry = _entry('match = { id = "test1" }', 'kind = "kmodcov"', "dev_tools")
    problems = declared_problems(_project(tmp_path, entry))
    assert any("dev_tools entry 'madeup'" in p and "on test1 " in p for p in problems), problems


@pytest.mark.parametrize(
    ("seam", "path"),
    [
        ("products", "otto.host.kmod_kind:KmodProduct"),
        ("dev_tools", "otto.host.kmod_tool_kind:KmodcovTool"),
    ],
)
def test_a_class_entry_that_is_a_module_kind_is_refused(tmp_path, seam, path):
    entry = _entry('match = { id = "test1" }', f'class = "{path}"', seam)
    problems = declared_problems(_project(tmp_path, entry))
    assert any("'madeup'" in p and "on test1 " in p for p in problems), problems


def test_a_class_in_the_projects_own_libs_is_resolved_whatever_the_directory_is_called(tmp_path):
    entry = _entry('match = { id = "test1" }', 'class = "madeup_ext_kmod:Mine"')
    extra = f'libs = ["extensions"]\n[project]\nlab_patterns = [".*"]\n{entry}\n'
    source = "from otto.host.kmod_kind import KmodProduct\n\n\nclass Mine(KmodProduct):\n    pass\n"
    project = make_project(
        tmp_path / "tests" / "project9",
        name="project9",
        extra=extra,
        files={"extensions/madeup_ext_kmod.py": source},
    )
    problems = declared_problems(project)
    assert any("'madeup'" in p and "on test1 " in p for p in problems), problems


def test_a_class_that_cannot_be_resolved_is_refused_by_name_and_never_skipped(tmp_path):
    entry = _entry('match = { id = "test1" }', 'class = "no.such.module:Thing"')
    problems = declared_problems(_project(tmp_path, entry))
    assert any("'madeup'" in p and "no.such.module:Thing" in p for p in problems), problems


def test_an_entry_that_loads_no_module_may_reach_a_bed_host(tmp_path):
    entry = _entry('match = { id = "test1" }', 'kind = "shell"')
    assert declared_problems(_project(tmp_path, entry)) == []


def test_a_made_up_project_under_tests_is_found_and_judged(tmp_path):
    _project(tmp_path, _entry('match = { id = "test1" }'), name="project9")
    [found] = settings_files(tmp_path)
    assert found.parent.parent.name == "project9"
    assert declared_problems(found.parent.parent)


# ---- a made-up docs example is refused ----------------------------------------------------


def _example(
    tmp_path: Path, ip: str, in_manifest: bool, *, overlay: bool = True, name: str = "madeup"
) -> tuple[Path, Any]:
    examples = tmp_path / "examples"
    make_project(
        examples / name,
        name="madeup",
        extra=(
            '[project]\nlab_patterns = [".*"]\n[[products]]\nname = "m"\nkind = "kmod"\n'
            'artifact = "x.ko"\nmatch = { id = "dut" }\n'
        ),
    )
    if overlay:
        lab = examples / "bed" / name / "lab_data" / "lab.json"
        lab.parent.mkdir(parents=True)
        lab.write_text(json.dumps({"elements": [{"name": "dut", "hosts": [{"ip": ip}]}]}))
    manifest = Manifest(
        captures=[Capture(id="c", argv=["x"], project=name)],
        overlays={name: f"bed/{name}"} if overlay else {},
        ordered=[],
        module_projects=[name] if in_manifest else [],
    )
    return examples, manifest


def test_a_nested_docs_example_is_found_and_named_by_its_path(tmp_path):
    examples, manifest = _example(tmp_path, "203.0.113.9", False, name="group/madeup")
    problems = example_problems(examples, manifest)
    assert any("example group/madeup " in p and "[kernel_modules]" in p for p in problems), problems


def test_a_docs_example_whose_overlay_is_test1_is_refused(tmp_path):
    examples, manifest = _example(tmp_path, "10.10.200.11", True)
    problems = example_problems(examples, manifest)
    assert any("madeup" in p and "test1" in p for p in problems), problems


def test_a_docs_example_that_loads_on_the_bed_and_is_not_in_the_manifest_is_refused(tmp_path):
    examples, manifest = _example(tmp_path, "203.0.113.9", False)
    problems = example_problems(examples, manifest)
    assert any("madeup" in p and "[kernel_modules]" in p for p in problems), problems


def test_a_docs_example_with_bed_captures_and_no_overlay_is_refused_when_unlisted(tmp_path):
    examples, manifest = _example(tmp_path, "", False, overlay=False)
    assert any("[kernel_modules]" in p for p in example_problems(examples, manifest))


def test_a_docs_example_on_a_guest_is_accepted(tmp_path):
    examples, manifest = _example(tmp_path, "203.0.113.9", True)
    assert example_problems(examples, manifest) == []


# ---- a made-up test source is refused -----------------------------------------------------


def _source(tmp_path: Path, body: str, name: str = "test_x.py") -> Path:
    directory = tmp_path / "tests" / "e2e"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(body)
    return tmp_path


_NAMED = "tests/e2e/test_x.py"


@pytest.mark.parametrize(
    "call",
    [
        "await host.load(ko)",
        "await self.host.insmod(ko)",
        'run("sudo insmod x.ko")',
        "await box.load(ko)",
        'await hosts["test1"].load(ko)',
        "await hosts[0].load(ko)",
        'await get_host("test1").load(ko)',
        '(await up("test1")).load(ko)',
        'run_otto(["host", hid, "load", "x.ko"])',
    ],
    ids=[
        "load",
        "insmod",
        "command",
        "any-receiver",
        "subscript-name",
        "subscript-number",
        "call-result",
        "awaited-result",
        "argv-form",
    ],
)
def test_a_test_that_loads_a_module_on_test1_is_refused_whatever_it_imports(tmp_path, call):
    body = (
        "from tests._fixtures.module_hosts import module_hosts\n"
        f'async def test_a(host, ko):\n    host = make("test1")\n    {call}\n'
    )
    [problem] = source_problems(_source(tmp_path, body), {})
    assert "tests/e2e/test_x.py" in problem
    assert "test1" in problem
    assert "line " in problem
    assert "match `ubumod[12]-qemu`" in problem
    assert "LOADS_ELSEWHERE" in problem
    assert "NOT_A_HOST_READER" in problem


def test_a_test_that_loads_and_names_no_bed_host_must_take_the_definition_or_be_named(tmp_path):
    body = "async def test_a(host, ko):\n    await host.load(ko)\n"
    [problem] = source_problems(_source(tmp_path, body), {})
    assert "module_hosts()" in problem
    assert source_problems(_source(tmp_path, body), {_NAMED: ("b", "its cell's guest")}) == []


def test_a_test_that_takes_its_hosts_from_the_definition_is_accepted(tmp_path):
    body = (
        "from tests._fixtures.module_hosts import module_hosts\n"
        "async def test_a(host, ko):\n    await host.load(ko)\n"
    )
    assert source_problems(_source(tmp_path, body), {}) == []


def test_an_entry_for_the_cells_guest_does_not_let_a_spelled_test1_through(tmp_path):
    body = 'async def test_a(host, ko):\n    host = make("test1")\n    await host.load(ko)\n'
    root = _source(tmp_path, body)
    assert source_problems(root, {_NAMED: ("b", "its cell's guest")})
    assert source_problems(root, {_NAMED: ("a", "shell case leases test1")}) == []


def test_a_name_or_string_of_the_code_counts_and_a_comment_or_docstring_does_not(tmp_path):
    by_name = "async def test_a(host, ko):\n    test3 = 1\n    await host.load(ko)\n"
    assert source_problems(_source(tmp_path, by_name), {})
    quiet = (
        '"""insmod x.ko on test1 with host.load( the file."""\n# modprobe x on test2\nVALUE = 1\n'
    )
    assert source_problems(_source(tmp_path / "q", quiet), {}) == []


@pytest.mark.parametrize(
    "spelled",
    ["site.test1", "self.test2", '"test[12]"', '"test[1-3]|ubumod[12]-qemu"', 'f"{x}test3"'],
    ids=["attribute", "self-attribute", "pattern", "alternation", "f-string"],
)
def test_a_bed_host_spelled_as_an_attribute_or_a_pattern_counts(tmp_path, spelled):
    body = (
        "from tests._fixtures.module_hosts import module_hosts\n"
        f"async def test_a(host, ko, site, x):\n    where = {spelled}\n    await host.load(ko)\n"
    )
    [problem] = source_problems(_source(tmp_path, body), {})
    assert "spells" in problem


def test_the_modules_of_a_scan_stay_and_nothing_is_left_behind_whatever_the_order(tmp_path):
    """Run in a child process: a first import it provokes cannot leave a second copy here."""
    entry = _entry(
        'match = { id = "test1" }', 'class = "otto.host.kmod_tool_kind:KmodcovTool"', "dev_tools"
    )
    root = _project(tmp_path, entry)
    script = (
        "import importlib.util, sys\n"
        f"sys.path.insert(0, {str(CHECKOUT_ROOT)!r})\n"
        "spec = importlib.util.spec_from_file_location('dest', sys.argv[1])\n"
        "dest = importlib.util.module_from_spec(spec)\n"
        "spec.loader.exec_module(dest)\n"
        "name = 'otto.host.kmod_tool_kind'\n"
        "sys.modules.pop(name, None)\n"
        "before = {n: m for n, m in sys.modules.items()\n"
        "          if n.split('.')[0] in ('otto', 'scripts', 'tests')}\n"
        "assert dest.declared_problems(__import__('pathlib').Path(sys.argv[2]))\n"
        "assert name in sys.modules, 'the import was forgotten'\n"
        "assert sys.modules[name] is sys.modules['otto.host'].kmod_tool_kind, 'two copies'\n"
        "assert all(sys.modules.get(n) is m for n, m in before.items()), 'a module changed'\n"
    )
    done = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, __file__, str(root)],
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("reader", ["json", "tomllib", "yaml"])
def test_a_file_reader_load_is_not_a_module_load(tmp_path, reader):
    assert source_problems(_source(tmp_path, f"VALUE = {reader}.load(open('x'))\n"), {}) == []


def test_a_board_load_in_a_file_marked_embedded_is_not_a_module_load(tmp_path):
    marked = "import pytest\npytestmark = pytest.mark.embedded\n"
    load = "async def test_a(board, binary):\n    await board.load(binary, name='demo')\n"
    assert source_problems(_source(tmp_path, marked + load), {}) == []
    # the mark is what decides, and a module word is a module load whatever the mark
    assert source_problems(_source(tmp_path / "u", load), {})
    argv = load + "    await run(['host', 'test1', 'load', 'x.ko'])\n"
    assert source_problems(_source(tmp_path / "w", marked + argv), {})
    insmod = load + "    await board.run('insmod x.ko')\n"
    assert source_problems(_source(tmp_path / "v", marked + insmod), {})


def test_a_named_file_that_no_longer_needs_its_entry_fails(tmp_path):
    spelled = 'async def test_a(host, ko):\n    make("test1")\n    await host.load(ko)\n'
    root = _source(tmp_path, spelled)
    assert named_problems(root, {_NAMED: ("a", "r")}) == []
    clean = (
        "from tests._fixtures.module_hosts import module_hosts\n"
        "VALUE = module_hosts()\nhost.load(1)\n"
    )
    taking = _source(tmp_path / "t", clean)
    assert named_problems(taking, {_NAMED: ("a", "r")})
    assert named_problems(taking, {_NAMED: ("b", "r")})
    assert named_problems(root, {_NAMED: ("b", "r")})  # it spells a bed host: not a rule-b file
    assert named_problems(root, {"tests/e2e/gone.py": ("b", "r")})


def test_the_pattern_is_the_one_the_bed_part_guard_reads():
    assert re.search(bed_parts._LOADS_A_MODULE, "host.load(")


def test_every_refusal_says_what_to_do(tmp_path):
    entry = _entry('match = { id = "test1" }')
    [*problems] = declared_problems(_project(tmp_path, entry))
    assert problems
    assert all("match `ubumod[12]-qemu`" in p and "LOADS_ELSEWHERE" in p for p in problems)
