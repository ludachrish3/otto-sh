"""The Jsonnet binding shim: one fixed try-order, one "no binding" error, one import site."""

import ast
import json
import platform
import subprocess
import sys
from collections.abc import Iterator
from types import ModuleType

import pytest
import tomli
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

from otto.templating import binding
from otto.templating.errors import TemplatingError, TemplatingUnavailableError
from tests._fixtures.paths import CHECKOUT_ROOT

_BINDING_MODULES = frozenset({"_gojsonnet"})
_SHIM = "src/otto/templating/binding.py"


@pytest.fixture
def fresh_binding_cache() -> Iterator[None]:
    """Clear load_binding's memo around a test that changes which bindings import."""
    binding.load_binding.cache_clear()
    yield
    binding.load_binding.cache_clear()


def _fake_binding(name: str) -> ModuleType:
    module = ModuleType(name)
    module.evaluate_snippet = lambda *_args, **_kwargs: json.dumps({"from": name})
    return module


def test_load_binding_names_the_platform_and_python_when_none_is_installed(
    monkeypatch: pytest.MonkeyPatch, fresh_binding_cache: None
) -> None:
    monkeypatch.setitem(sys.modules, "_gojsonnet", None)
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "ppc64le")
    major, minor = sys.version_info.major, sys.version_info.minor

    with pytest.raises(TemplatingUnavailableError) as raised:
        binding.load_binding()

    assert isinstance(raised.value, TemplatingError)
    assert str(raised.value) == (
        f"Jsonnet templating is not available on Linux ppc64le (Python {major}.{minor}): "
        "otto renders templates with `gojsonnet`, which is not installed here. otto installs it "
        "on CPython 3.10 to 3.14 on Linux x86_64 and aarch64. "
        "Render on one of those."
    )


def test_a_usable_c_binding_is_not_used_in_gojsonnets_place(
    monkeypatch: pytest.MonkeyPatch, fresh_binding_cache: None
) -> None:
    """Only gojsonnet renders: a working ``_jsonnet`` on the path changes nothing."""
    monkeypatch.setitem(sys.modules, "_gojsonnet", None)
    monkeypatch.setitem(sys.modules, "_jsonnet", _fake_binding("_jsonnet"))

    with pytest.raises(TemplatingUnavailableError):
        binding.load_binding()


@pytest.mark.parametrize(("system", "says"), [("Darwin", True), ("Linux", False)])
def test_the_message_says_where_otto_runs_on_another_platform_only(
    monkeypatch: pytest.MonkeyPatch, fresh_binding_cache: None, system: str, says: bool
) -> None:
    """Off Linux the cause is the platform, not a package that is missing."""
    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setitem(sys.modules, "_gojsonnet", None)
    with pytest.raises(TemplatingUnavailableError) as raised:
        binding.load_binding()
    assert ("otto runs on Linux only." in str(raised.value)) is says


def test_pyproject_declares_no_other_jsonnet_binding() -> None:
    """``jsonnet`` is in no dependency list: not the runtime's, an extra's or a group's."""
    project = tomli.loads((CHECKOUT_ROOT / "pyproject.toml").read_text())
    lists = [
        project["project"]["dependencies"],
        *project["project"].get("optional-dependencies", {}).values(),
        *project.get("dependency-groups", {}).values(),
    ]
    named = {
        canonicalize_name(Requirement(spec).name)
        for specs in lists
        for spec in specs
        if isinstance(spec, str)  # an {include-group = ...} table names no package
    }
    assert "gojsonnet" in named
    assert "jsonnet" not in named


def test_the_go_binding_loads_when_it_imports(
    monkeypatch: pytest.MonkeyPatch, fresh_binding_cache: None
) -> None:
    monkeypatch.setitem(sys.modules, "_gojsonnet", _fake_binding("_gojsonnet"))
    assert binding.load_binding().name == "gojsonnet"


def test_load_binding_is_memoized(
    monkeypatch: pytest.MonkeyPatch, fresh_binding_cache: None
) -> None:
    monkeypatch.setitem(sys.modules, "_gojsonnet", _fake_binding("_gojsonnet"))
    first = binding.load_binding()
    monkeypatch.setitem(sys.modules, "_gojsonnet", None)
    assert binding.load_binding() is first


def test_the_installed_binding_evaluates_with_tlas_and_the_import_callback() -> None:
    """The contract the binding honours: TLA codes, the import callback, the limits.

    It evaluates with the binding this platform installed, so on a platform
    with none (Python 3.15, or any architecture no marker selects)
    it fails with TemplatingUnavailableError. That is deliberate: the suite never skips
    for a missing binding, and the template tests are not expected to pass
    where templating is unavailable.
    """
    served: list[tuple[str, str]] = []

    def import_callback(directory: str, rel: str) -> tuple[str, bytes]:
        served.append((directory, rel))
        return f"{directory}{rel}", b'{ greeting: "hi" }'

    out = binding.load_binding().evaluate_snippet(
        "/lab/entry.jsonnet",
        'function(count) (import "lib.libsonnet") + { count: count }',
        tla_codes={"count": "3"},
        import_callback=import_callback,
        max_stack=500,
        max_trace=20,
    )

    assert json.loads(out) == {"greeting": "hi", "count": 3}
    assert served == [("/lab/", "lib.libsonnet")]


def _binding_imports(tree: ast.Module) -> "list[tuple[int, bool]]":
    """``(line, inside_a_function)`` for every import of a binding module in *tree*.

    It sees ``import X``, ``from X import ...`` and ``import_module("X")`` with
    a literal name. It does not see ``__import__("X")``, a computed name, or
    loading through ``importlib.util`` (``find_spec`` / ``module_from_spec``);
    a binding imported that way would pass this scan.
    """
    hits: list[tuple[int, bool]] = []

    def visit(node: ast.AST, in_function: bool) -> None:
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name.split(".")[0] for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            names = [node.module.split(".")[0]]
        elif (
            isinstance(node, ast.Call)
            and (
                (isinstance(node.func, ast.Attribute) and node.func.attr == "import_module")
                or (isinstance(node.func, ast.Name) and node.func.id == "import_module")
            )
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            names = [node.args[0].value.split(".")[0]]
        if _BINDING_MODULES.intersection(names):
            hits.append((getattr(node, "lineno", 0), in_function))
        inner = in_function or isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda))
        for child in ast.iter_child_nodes(node):
            visit(child, inner)

    visit(tree, in_function=False)
    return hits


def test_only_the_shim_imports_a_binding() -> None:
    """``_gojsonnet`` is imported in binding.py alone, inside a function."""
    sites: dict[str, list[tuple[int, bool]]] = {}
    for path in sorted((CHECKOUT_ROOT / "src" / "otto").rglob("*.py")):
        hits = _binding_imports(ast.parse(path.read_text(), filename=str(path)))
        if hits:
            sites[path.relative_to(CHECKOUT_ROOT).as_posix()] = hits

    assert set(sites) == {_SHIM}, f"a Jsonnet binding is imported outside {_SHIM}: {sites}"
    assert len(sites[_SHIM]) == len(_BINDING_MODULES)
    assert all(in_function for _, in_function in sites[_SHIM]), (
        f"{_SHIM} imports a binding at module scope: {sites[_SHIM]}"
    )


def test_importing_the_package_loads_no_binding() -> None:
    """The facade and the error classes are import-light: no binding, no shim."""
    probe = (
        "import sys\n"
        "import otto.templating\n"
        "from otto.templating import TemplatingError, RenderError\n"
        "watched = {'_gojsonnet', 'otto.templating.binding'}\n"
        "loaded = sorted(watched & set(sys.modules))\n"
        "print(loaded)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe], check=True, capture_output=True, text=True
    ).stdout
    assert out.strip() == "[]"


def test_the_bindings_runtime_opens_no_descriptor_a_test_would_be_charged_for() -> None:
    """What the installed binding's runtime opens is what the leak bracket takes out.

    A fresh interpreter loads the binding and evaluates once. The Go runtime
    inside ``gojsonnet`` opens its network poller
    when it chooses (at once on aarch64, later or not yet on x86_64); when it
    has, the bracket's recogniser
    (:func:`tests._fixtures.fd_watermark.go_runtime_poller`) must name exactly
    those descriptors. A runtime that opened anything else, or a poller of
    another shape, would be charged to whichever test was running, and fails
    here instead.
    """
    probe = (
        "import json\n"
        "from otto.templating import binding\n"
        "from tests._fixtures.fd_watermark import go_runtime_poller, open_fds\n"
        "known = open_fds()\n"
        "loaded = binding.load_binding()\n"
        "loaded.evaluate_snippet(\n"
        "    'probe', '1 + 1', tla_codes={},\n"
        "    import_callback=lambda directory, rel: (rel, b''),\n"
        "    max_stack=200, max_trace=20,\n"
        ")\n"
        "new = {fd: target for fd, target in open_fds().items() if fd not in known}\n"
        "poller = go_runtime_poller(new)\n"
        "print(json.dumps({\n"
        "    'binding': loaded.name,\n"
        "    'new': {str(fd): target for fd, target in new.items()},\n"
        "    'charged': {str(fd): t for fd, t in new.items() if fd not in poller},\n"
        "}))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", probe],
        check=True,
        capture_output=True,
        text=True,
        cwd=CHECKOUT_ROOT,
    ).stdout
    seen = json.loads(out.strip().splitlines()[-1])
    assert seen["binding"] == "gojsonnet"
    assert seen["charged"] == {}, seen
