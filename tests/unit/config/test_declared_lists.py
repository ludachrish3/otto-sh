"""Locating where each declared list (products, dev tools) comes from (#2118)."""

import copy
import dataclasses
import textwrap
from pathlib import Path

import pytest
import tomli
from pydantic import ValidationError

from otto.config.declared_lists import ListSource, locate_list
from otto.config.project import compile_settings
from otto.config.scope import Seam, default_candidates, present_defaults
from tests._fixtures.declared_lists import BOARD_ENTRIES, BOARD_LIST
from tests._fixtures.project_scaffold import make_project


def _touch(root: Path, rel: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[]\n", encoding="utf-8")
    return path


def _locate(
    root: Path, seam: Seam, *, toml_key_present: bool = False, override: Path | None = None
) -> ListSource | None:
    """:func:`locate_list` over one listing of ``.otto/``, as compile_settings asks."""
    return locate_list(
        root,
        seam=seam,
        toml_key_present=toml_key_present,
        override=override,
        present=present_defaults(root),
    )


def _compile(root: Path, extra: str = "", files: tuple[str, ...] = ()):
    make_project(root, name="acme", version="1.0.0", extra=textwrap.dedent(extra))
    for rel in files:
        _touch(root, rel)
    data = tomli.loads((root / ".otto" / "settings.toml").read_text(encoding="utf-8"))
    return compile_settings(data, root)


def test_default_jsonnet_file_is_found(tmp_path: Path) -> None:
    path = _touch(tmp_path, ".otto/products.jsonnet")
    found = _locate(tmp_path, "products")
    assert found == ListSource("products", "jsonnet", path)


def test_default_json_file_is_found(tmp_path: Path) -> None:
    path = _touch(tmp_path, ".otto/dev_tools.json")
    found = _locate(tmp_path, "dev_tools")
    assert found == ListSource("dev_tools", "json", path)


def test_no_file_and_no_key_is_none(tmp_path: Path) -> None:
    assert _locate(tmp_path, "products") is None


def test_toml_key_alone_is_the_toml_source(tmp_path: Path) -> None:
    found = _locate(tmp_path, "products", toml_key_present=True)
    assert found == ListSource("products", "toml", tmp_path / ".otto" / "settings.toml")


def test_json_and_toml_key_refused(tmp_path: Path) -> None:
    _touch(tmp_path, ".otto/dev_tools.json")
    with pytest.raises(
        ValueError, match=r"dev_tools: declared in both .*dev_tools\.json and .*settings\.toml"
    ):
        _locate(tmp_path, "dev_tools", toml_key_present=True)


def test_empty_toml_array_beside_file_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"products: declared in both"):
        _compile(tmp_path, "products = []\n", files=(".otto/products.jsonnet",))


def test_jsonnet_and_json_together_refused(tmp_path: Path) -> None:
    _touch(tmp_path, ".otto/products.jsonnet")
    _touch(tmp_path, ".otto/products.json")
    with pytest.raises(
        ValueError, match=r"products: declared in both .*\.jsonnet and .*\.json; keep one"
    ):
        _locate(tmp_path, "products")


def test_override_must_exist_and_have_a_known_suffix(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="is not a file"):
        _locate(tmp_path, "products", override=tmp_path / "nope.json")
    bad = _touch(tmp_path, "list.yaml")
    with pytest.raises(ValueError, match="must end in"):
        _locate(tmp_path, "products", override=bad)
    good = _touch(tmp_path, "elsewhere/list.jsonnet")
    found = _locate(tmp_path, "products", override=good)
    assert found == ListSource("products", "jsonnet", good)


def test_default_candidates_are_jsonnet_then_json(tmp_path: Path) -> None:
    assert default_candidates(tmp_path, seam="dev_tools") == [
        tmp_path / ".otto" / "dev_tools.jsonnet",
        tmp_path / ".otto" / "dev_tools.json",
    ]


def test_present_defaults_lists_the_directory_once(tmp_path: Path, monkeypatch) -> None:
    """One listing of ``.otto/`` answers for all four candidates: no stat per candidate."""
    jsonnet = _touch(tmp_path, ".otto/products.jsonnet")
    json_path = _touch(tmp_path, ".otto/dev_tools.json")
    _touch(tmp_path, ".otto/settings.toml")
    (tmp_path / ".otto" / "dev_tools.jsonnet").mkdir()  # a directory is not a list file
    monkeypatch.setattr(Path, "is_file", lambda self: pytest.fail(f"stat of {self}"))
    assert present_defaults(tmp_path) == {jsonnet, json_path}


def test_present_defaults_follows_a_symlink_as_is_file_does(tmp_path: Path) -> None:
    target = _touch(tmp_path, "lists/p.json")
    (tmp_path / ".otto").mkdir()
    link = tmp_path / ".otto" / "products.json"
    link.symlink_to(target)
    (tmp_path / ".otto" / "dev_tools.json").symlink_to(tmp_path / "missing.json")
    assert present_defaults(tmp_path) == {link}


def test_present_defaults_without_a_dot_otto_is_empty(tmp_path: Path) -> None:
    assert present_defaults(tmp_path) == frozenset()


def test_products_and_dev_tools_decided_independently(tmp_path: Path) -> None:
    compiled = _compile(
        tmp_path, '[[dev_tools]]\nname = "t"\nkind = "x"\n', files=(".otto/products.jsonnet",)
    )
    assert set(compiled.declared_sources) == {"products"}


def test_declared_table_wires_override_and_import_paths(tmp_path: Path) -> None:
    compiled = _compile(
        tmp_path,
        '[declared]\nproducts = "lists/p.json"\nimport_paths = ["jlib"]\n',
        files=("lists/p.json",),
    )
    assert compiled.declared_sources["products"].path == tmp_path / "lists" / "p.json"
    assert compiled.declared_import_paths == [tmp_path / "jlib"]


def test_declared_table_unknown_key_refused(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match="product"):
        _compile(tmp_path, '[declared]\nproduct = "x.json"\n')


@pytest.mark.parametrize("import_path", [".", ".otto", ".otto/", "./.otto", "lib/../.otto"])
def test_an_import_path_holding_dot_otto_is_refused(tmp_path: Path, import_path: str) -> None:
    """Every file under an import path is walked on every command, and otto writes under .otto/."""
    with pytest.raises(
        ValidationError, match=r"import_paths: .* is or contains the project's \.otto"
    ):
        _compile(tmp_path, f'[declared]\nimport_paths = ["{import_path}"]\n')


@pytest.mark.parametrize("import_path", [".otto/lib", ".otto/jsonnet", "jsonnet", ".otto-lib"])
def test_an_import_path_beside_or_under_dot_otto_is_kept(tmp_path: Path, import_path: str) -> None:
    compiled = _compile(tmp_path, f'[declared]\nimport_paths = ["{import_path}"]\n')
    assert compiled.declared_import_paths == [tmp_path / import_path]


def test_one_file_for_both_lists_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValidationError, match=r"products and dev_tools both name .*lists\.json"):
        _compile(
            tmp_path,
            '[declared]\nproducts = "lists.json"\ndev_tools = "./lists.json"\n',
            files=("lists.json",),
        )


def test_default_file_beside_override_refused(tmp_path: Path) -> None:
    default = _touch(tmp_path, ".otto/products.jsonnet")
    other = _touch(tmp_path, "lists/p.json")
    with pytest.raises(
        ValueError, match=r"products: declared in both .*p\.json and .*products\.jsonnet"
    ):
        _locate(tmp_path, "products", override=other)
    assert default.is_file()


# --- one validation path: entries_from_objects and the TOML branch ----------

ENTRIES = [
    {
        "name": "fw",
        "kind": "shell",
        "artifact": "build/fw-rev2.bin",
        "match": {"hw_version": "rev2"},
        "password": "s3cret",
    },
    {"name": "fw", "kind": "shell", "artifact": "build/fw.bin"},
]


def _toml_entries(root: Path, seam: str, entries: list[dict] = ENTRIES):
    """The entries ``settings.toml`` declares, as ``compile_settings`` builds them."""
    import tomlkit

    from otto.models.base import load_toml_settings

    doc = tomlkit.document()
    doc["name"] = "acme"
    doc["version"] = "1.0.0"
    array = tomlkit.aot()
    for entry in entries:
        table = tomlkit.table()
        for key, value in entry.items():
            table[key] = value
        array.append(table)
    doc[seam] = array
    compiled = compile_settings(load_toml_settings(tomlkit.dumps(doc)), root)
    return compiled.declared_products if seam == "products" else compiled.declared_dev_tools


def test_toml_and_file_give_identical_runtime_entries(tmp_path: Path) -> None:
    from pydantic import SecretStr

    from otto.config.declared_lists import entries_from_objects

    from_file = entries_from_objects(
        copy.deepcopy(ENTRIES),
        seam="products",
        owner="acme",
        root=tmp_path,
        origin=tmp_path / ".otto" / "products.json",
    )
    from_toml = _toml_entries(tmp_path, "products")
    assert from_file == from_toml
    assert [e.name for e in from_file] == ["fw", "fw"]
    assert isinstance(from_file[0].params["password"], SecretStr)
    assert from_file[0].params["password"].get_secret_value() == "s3cret"
    assert isinstance(from_toml[0].params["password"], SecretStr)


def test_non_array_refused(tmp_path: Path) -> None:
    from otto.config.declared_lists import entries_from_objects

    origin = tmp_path / ".otto" / "products.jsonnet"
    with pytest.raises(
        ValueError,
        match=r"^\.otto/products\.jsonnet: must evaluate to an array of objects, got object",
    ):
        entries_from_objects(
            {"name": "fw"}, seam="products", owner="acme", root=tmp_path, origin=origin
        )
    with pytest.raises(
        ValueError, match=r"^\.otto/products\.jsonnet: .*got an array of non-objects"
    ):
        entries_from_objects(["fw"], seam="products", owner="acme", root=tmp_path, origin=origin)


def test_bad_entry_names_file_and_index(tmp_path: Path) -> None:
    from otto.config.declared_lists import entries_from_objects

    with pytest.raises(
        ValueError, match=r"^\.otto/products\.json\[1\]: .*exactly one of `kind` or `class`"
    ):
        entries_from_objects(
            [{"name": "ok", "kind": "shell"}, {"name": "bad"}],
            seam="products",
            owner="acme",
            root=tmp_path,
            origin=tmp_path / ".otto" / "products.json",
        )


def test_install_order_refused_for_dev_tools_from_file(tmp_path: Path) -> None:
    from otto.config.declared_lists import entries_from_objects

    with pytest.raises(
        ValueError, match=r"^\.otto/dev_tools\.json\[0\]: .*install_order is for products only"
    ):
        entries_from_objects(
            [{"name": "t", "kind": "shell", "install_order": 2}],
            seam="dev_tools",
            owner="acme",
            root=tmp_path,
            origin=tmp_path / ".otto" / "dev_tools.json",
        )


def test_empty_array_is_an_empty_list(tmp_path: Path) -> None:
    from otto.config.declared_lists import entries_from_objects

    assert (
        entries_from_objects(
            [], seam="products", owner="acme", root=tmp_path, origin=tmp_path / "p.json"
        )
        == []
    )


def test_kind_param_error_names_file_origin(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from otto.config.declared_lists import entries_from_objects
    from otto.host.product import ShellProduct

    bad = [{"name": "fw", "kind": "shell", "artifact": "build/fw.bin", "bogus": 1}]
    (from_file,) = entries_from_objects(
        bad,
        seam="products",
        owner="acme",
        root=tmp_path,
        origin=tmp_path / ".otto" / "products.json",
    )
    assert from_file.origin == ".otto/products.json[0]"
    host = SimpleNamespace(id="h1")
    with pytest.raises(ValueError, match=r"\.otto/products\.json\[0\] 'fw'"):
        ShellProduct.from_entry(from_file, host)
    (from_toml,) = _toml_entries(tmp_path, "products", bad)
    with pytest.raises(ValueError, match=r"\[\[products\]\] 'fw'"):
        ShellProduct.from_entry(from_toml, host)


def test_defined_twice_names_a_file_entry_by_file_and_index(tmp_path: Path) -> None:
    from types import SimpleNamespace

    from otto.config.declared_lists import entries_from_objects
    from otto.host.product import defined_twice

    (entry,) = entries_from_objects(
        [{"name": "fw", "kind": "shell", "artifact": "build/fw.bin"}],
        seam="products",
        owner="acme",
        root=tmp_path,
        origin=tmp_path / ".otto" / "products.json",
    )
    holder = SimpleNamespace(name="fw", owner="acme", source_entry=entry)
    message = defined_twice("products", holder, len, "other")
    assert message.startswith(".otto/products.json[0] 'fw' (project acme)")
    (toml_entry,) = _toml_entries(tmp_path, "products", ENTRIES[1:])
    toml_holder = SimpleNamespace(name="fw", owner="acme", source_entry=toml_entry)
    assert defined_twice("products", toml_holder, len, None).startswith("[[products]] 'fw'")


# --- read_list: a list file read under the declared lists' view --------------


@pytest.fixture
def list_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A private ``OTTO_HOME``: the render cache and the user settings file live there."""
    from otto.config.user_settings import clear_user_settings_memo

    home = tmp_path / "home"
    monkeypatch.setenv("OTTO_HOME", str(home))
    clear_user_settings_memo()
    yield home
    clear_user_settings_memo()


def _list_project(root: Path, files: dict[str, str]):
    """A project ``acme`` whose ``.otto`` holds *files*, loaded as discovery loads it."""
    from otto.config.project import Project

    make_project(root, name="acme", files={f".otto/{rel}": text for rel, text in files.items()})
    return Project(root=root)


def _read(project, seam="products", view=None):
    from otto.config.declared_lists import lazy_declared_view, read_list

    return read_list(
        project.declared_sources[seam],
        owner=project.name,
        root=project.root,
        import_paths=project.declared_import_paths,
        view=view if view is not None else lazy_declared_view([project]),
    )


def test_json_and_jsonnet_parity(tmp_path: Path, list_home: Path) -> None:
    import json

    rendered = _read(_list_project(tmp_path / "a", {"products.jsonnet": BOARD_LIST}))
    from_json = _read(_list_project(tmp_path / "b", {"products.json": json.dumps(BOARD_ENTRIES)}))
    assert len(rendered) == 6
    assert [dataclasses.replace(e, base_dir=Path("/x")) for e in rendered] == [
        dataclasses.replace(e, base_dir=Path("/x")) for e in from_json
    ]
    assert [e.origin for e in rendered] == [f".otto/products.jsonnet[{i}]" for i in range(6)]
    assert [e.origin for e in from_json] == [f".otto/products.json[{i}]" for i in range(6)]


def test_memo_hit_after_edit_stores_no_record(tmp_path: Path, list_home: Path) -> None:
    from otto.config.declared_lists import lazy_declared_view

    project = _list_project(tmp_path / "p", {"products.jsonnet": "[{name: 'a', kind: 'shell'}]"})
    view = lazy_declared_view([project])
    assert [e.name for e in _read(project, view=view)] == ["a"]
    written = _cache_records(list_home)
    assert len(written) == 1
    before = written[0].read_bytes()
    (project.root / ".otto" / "products.jsonnet").write_text("[{name: 'b', kind: 'shell'}]")
    # The same operation's memo serves A's evaluation again: nothing this call
    # observed backs A's text, so no record pairs it with B's fingerprints.
    assert [e.name for e in _read(project, view=view)] == ["a"]
    assert written[0].read_bytes() == before
    # A new operation renders B and stores it.
    assert [e.name for e in _read(project)] == ["b"]
    assert written[0].read_bytes() != before


def _cache_records(home: Path) -> "list[Path]":
    """The render cache's records, under *home*."""
    from otto.config.home import declared_cache_dir

    directory = declared_cache_dir()
    assert directory.is_relative_to(home)
    return sorted(directory.glob("*.json"))


def test_jsonnet_without_binding_names_json_alternative(
    tmp_path: Path, list_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from otto.templating import render
    from otto.templating.errors import TemplatingUnavailableError

    def unavailable():
        raise TemplatingUnavailableError("Jsonnet templating is not available here.")

    monkeypatch.setattr(render, "load_binding", unavailable)
    project = _list_project(tmp_path / "p", {"products.jsonnet": "[]"})
    with pytest.raises(TemplatingUnavailableError) as e:
        _read(project)
    assert str(e.value) == (
        "Jsonnet templating is not available here. Or write this list as plain JSON in "
        f"{project.root / '.otto' / 'products.json'}."
    )


def test_json_list_that_is_not_json_names_the_file(tmp_path: Path, list_home: Path) -> None:
    project = _list_project(tmp_path / "p", {"dev_tools.json": "[{"})
    with pytest.raises(ValueError, match=r"^\.otto/dev_tools\.json: not valid JSON"):
        _read(project, seam="dev_tools")


def test_json_list_that_is_not_utf8_names_the_file_relative(
    tmp_path: Path, list_home: Path
) -> None:
    project = _list_project(tmp_path / "p", {"dev_tools.json": "[]"})
    (project.root / ".otto" / "dev_tools.json").write_bytes(b"[\xff]")
    with pytest.raises(ValueError, match=r"^\.otto/dev_tools\.json: .*codec"):
        _read(project, seam="dev_tools")


def test_a_toml_source_is_not_a_list_file_and_is_named_relative(tmp_path: Path) -> None:
    from otto.config.declared_lists import read_list

    settings = tmp_path / ".otto" / "settings.toml"
    source = ListSource(seam="products", format="toml", path=settings)
    with pytest.raises(
        ValueError, match=r"^\.otto/settings\.toml: not a list file; the settings hold this list"
    ):
        read_list(
            source, owner="acme", root=tmp_path, import_paths=[], view=lambda: pytest.fail("built")
        )


def test_fresh_record_is_decoded_and_validated_like_a_render(
    tmp_path: Path, list_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from otto.templating import render

    project = _list_project(tmp_path / "p", {"products.jsonnet": BOARD_LIST})
    rendered = _read(project)

    def no_evaluation(*args, **kwargs):
        raise AssertionError("a fresh record reached the evaluator")

    monkeypatch.setattr(render, "_evaluate", no_evaluation)
    monkeypatch.setattr(render, "load_binding", no_evaluation)
    assert _read(project) == rendered


def test_lazy_view_is_built_once_and_keeps_its_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from otto.config import declared_lists
    from otto.inventory.errors import InventoryError

    calls: list[object] = []

    def broken(projects: object) -> None:
        calls.append(projects)
        raise InventoryError("the view cannot be built")

    monkeypatch.setattr(declared_lists, "declared_view", broken)
    view = declared_lists.lazy_declared_view([])
    for _ in range(2):
        with pytest.raises(InventoryError, match="cannot be built"):
            view()
    assert calls == [[]]


_IMPORTING = "[{name: 'fw', kind: 'shell', variant: v} for v in import 'boards.libsonnet']"


def test_a_jsonnet_list_imports_from_dot_otto_lib(tmp_path: Path, list_home: Path) -> None:
    """``.otto/lib`` is the default import root; editing a file there re-renders the list."""
    project = _list_project(
        tmp_path / "p",
        {"products.jsonnet": _IMPORTING, "lib/boards.libsonnet": "['field']"},
    )
    assert [e.variant for e in _read(project)] == ["field"]
    lib = project.root / ".otto" / "lib" / "boards.libsonnet"
    lib.write_text("['field', 'debug']")
    assert [e.variant for e in _read(project)] == ["field", "debug"]


def test_a_libsonnet_beside_the_list_is_not_importable(tmp_path: Path, list_home: Path) -> None:
    """The list's own directory is not an import root: the render says where it looked."""
    from otto.templating.errors import TemplatingError

    project = _list_project(
        tmp_path / "p", {"products.jsonnet": _IMPORTING, "boards.libsonnet": "['field']"}
    )
    with pytest.raises(
        TemplatingError, match=r"boards\.libsonnet.*not found under the import roots"
    ):
        _read(project)


def test_a_coverage_write_under_dot_otto_keeps_the_render_record(
    tmp_path: Path, list_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What otto writes under ``.otto/`` (the coverage store) is outside every import root."""
    import os

    from otto.templating import render

    project = _list_project(
        tmp_path / "p",
        {"products.jsonnet": _IMPORTING, "lib/boards.libsonnet": "['field']"},
    )
    rendered = _read(project)
    store = project.root / ".otto" / "coverage" / "manual"
    store.mkdir(parents=True)
    (store / "capture.gcda").write_bytes(b"gcda")
    otto_dir = project.root / ".otto"
    before = otto_dir.stat().st_mtime_ns
    os.utime(otto_dir, ns=(before + 2_000_000_000, before + 2_000_000_000))

    def no_evaluation(*args, **kwargs):
        raise AssertionError("the coverage write made the render record stale")

    monkeypatch.setattr(render, "_evaluate", no_evaluation)
    monkeypatch.setattr(render, "load_binding", no_evaluation)
    assert _read(project) == rendered


def test_an_edit_to_the_entry_during_the_render_makes_the_next_lookup_miss(
    tmp_path: Path, list_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fingerprints stored are the ones taken before the evaluation, not after it."""
    from otto.config import declared_cache
    from otto.templating import guarded

    project = _list_project(tmp_path / "p", {"products.jsonnet": "[{name: 'a', kind: 'shell'}]"})
    entry = project.root / ".otto" / "products.jsonnet"
    real_render = guarded.render_guarded

    def edited_while_rendering(*args, on_evaluate, **kwargs):
        def then_edit() -> None:
            on_evaluate()
            entry.write_text("[{name: 'b', kind: 'shell'}, {name: 'c', kind: 'shell'}]")

        return real_render(*args, on_evaluate=then_edit, **kwargs)

    monkeypatch.setattr(guarded, "render_guarded", edited_while_rendering)
    _read(project)
    assert len(_cache_records(list_home)) == 1, "the render stored its record"
    monkeypatch.setattr(guarded, "render_guarded", real_render)
    real_lookup = declared_cache.lookup
    answers: list[object] = []

    def recorded(*args, **kwargs):
        answers.append(real_lookup(*args, **kwargs))
        return answers[-1]

    monkeypatch.setattr(declared_cache, "lookup", recorded)
    assert [e.name for e in _read(project)] == ["b", "c"]
    assert answers == [None], "the record paired the edited file with the old fingerprints"


def test_a_list_holding_a_secret_is_never_cached(tmp_path: Path, list_home: Path) -> None:
    """A rendered secret is never written to the cache: such a list renders every time."""
    secret = "[{name: 'fw', kind: 'shell', creds: {password: 'hunter2'}}]"
    project = _list_project(tmp_path / "p", {"products.jsonnet": secret})
    (entry,) = _read(project)
    assert entry.params["creds"]["password"].get_secret_value() == "hunter2"
    assert _cache_records(list_home) == []
    assert [e.name for e in _read(project)] == ["fw"]
    assert _cache_records(list_home) == []
    # A list with no secret is still cached, in the same home.
    plain = _list_project(tmp_path / "q", {"products.jsonnet": "[{name: 'a', kind: 'shell'}]"})
    _read(plain)
    assert len(_cache_records(list_home)) == 1
