"""Moving a project's ``[[products]]`` / ``[[dev_tools]]`` arrays into list files (#2118).

:func:`otto.config.declared_migrate.migrate` writes each array as
``.otto/<seam>.jsonnet`` (``.json`` without a Jsonnet binding), checks the
files read back as the same entries, and only then removes the arrays from
``settings.toml``. A failure anywhere leaves ``settings.toml`` as it was and
removes only the files the run created.
"""

import json
import shutil
import textwrap
from pathlib import Path

import pytest
import tomli

from otto.config import declared_lists
from otto.config import declared_migrate as dm
from otto.config.declared_lists import declared_check
from otto.config.project import compile_settings
from otto.models.base import load_toml_settings
from otto.templating.errors import TemplatingUnavailableError
from tests._fixtures.declared_lists import BOARD_ENTRIES, toml_arrays
from tests._fixtures.paths import TESTS_ROOT
from tests._fixtures.project_scaffold import make_project

FIXTURES = TESTS_ROOT / "_fixtures" / "declared_legacy"
LEGACY = sorted(FIXTURES.glob("*/.otto/settings.toml"))
"""Every example and test project that declared a TOML array, as it was before Task 8 moved
the examples to list files: copied verbatim, so the round trip covers each one's entries."""

TOOLS = [{"name": "probe", "kind": "shell", "artifact": "tools/probe.sh"}]


def _settings(root: Path) -> Path:
    return root / ".otto" / "settings.toml"


def _toml_entries(root: Path) -> dict[str, list]:
    """The entries *root*'s ``settings.toml`` arrays declare, as the loader compiles them."""
    compiled = compile_settings(load_toml_settings(_settings(root).read_text()), root)
    return {"products": compiled.declared_products, "dev_tools": compiled.declared_dev_tools}


def _file_entries(root: Path) -> dict[str, list]:
    """The entries *root*'s list files declare, read as the doctor reads them."""
    check = declared_check(root, load_toml_settings(_settings(root).read_text()))
    assert check is not None, "no list file was located"
    read = check.read_all()
    return {seam: read.get(seam, []) for seam in ("products", "dev_tools")}


def _board_project(root: Path, *, extra: str = "") -> Path:
    arrays = toml_arrays({"products": BOARD_ENTRIES, "dev_tools": TOOLS})
    return make_project(root, name="acme", extra=f"{extra}\n{arrays}")


def _no_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    from otto.templating import render

    def unavailable() -> None:
        raise TemplatingUnavailableError("no Jsonnet binding is installed")

    monkeypatch.setattr(render, "load_binding", unavailable)


@pytest.mark.parametrize("legacy", LEGACY, ids=[p.parents[1].name for p in LEGACY])
def test_migrate_round_trips_legacy_fixtures(tmp_path: Path, legacy: Path) -> None:
    root = tmp_path / legacy.parents[1].name
    (root / ".otto").mkdir(parents=True)
    shutil.copy(legacy, _settings(root))
    before = _toml_entries(root)
    assert before["products"] or before["dev_tools"]

    report = dm.migrate(root, dry_run=False)

    assert report.format == "jsonnet"
    declared = tomli.loads(legacy.read_text())
    assert set(report.written) == {s for s in ("products", "dev_tools") if s in declared}
    for seam, path in report.written.items():
        assert path == root / ".otto" / f"{seam}.jsonnet"
        assert path.read_text() == report.text[seam]
    data = load_toml_settings(_settings(root).read_text())
    assert "products" not in data
    assert "dev_tools" not in data
    assert _file_entries(root) == before


def test_migrate_keeps_secret_values_as_written(tmp_path: Path) -> None:
    root = make_project(
        tmp_path / "p",
        name="acme",
        extra=toml_arrays(
            {"products": [{"name": "fw", "kind": "shell", "artifact": "a", "password": "s3"}]}
        ),
    )
    before = _toml_entries(root)

    report = dm.migrate(root, dry_run=False)

    assert json.loads(report.text["products"])[0]["password"] == "s3"
    assert _file_entries(root) == before
    assert before["products"][0].params["password"].get_secret_value() == "s3"


def test_report_redacts_what_it_may_print(tmp_path: Path) -> None:
    """The list text written keeps each secret; the copy and the diff a dry run prints do not."""
    context = '[host_preferences."dut".ssh_options]\npassphrase = """ctx-\ns3cret"""\n\n'
    secret_entry = {"name": "fw", "kind": "shell", "artifact": "a", "password": "hunter2"}
    root = make_project(
        tmp_path / "p", name="acme", extra=context + toml_arrays({"products": [secret_entry]})
    )

    report = dm.migrate(root, dry_run=True)

    assert json.loads(report.text["products"])[0]["password"] == "hunter2"
    assert json.loads(report.shown["products"]) == [{**secret_entry, "password": "<redacted>"}]
    assert "hunter2" not in report.settings_diff
    assert "s3cret" not in report.settings_diff
    assert "-password = <redacted>\n" in report.settings_diff
    assert " passphrase = <redacted>\n" in report.settings_diff


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ('a = 1\npassword = "x"\n', "a = 1\npassword = <redacted>\n"),
        ('creds.password = "x" # c\n', "creds.password = <redacted>\n"),
        ('auth = {password = "x"}\n', "auth = <redacted>\n"),
        ('pw = [\n  {password = "x"},\n]\nb = 2\n', "pw = <redacted>\nb = 2\n"),
        (
            '[t.password]\nanything = "x"\n[u]\nc = 3\n',
            "[t.password]\nanything = <redacted>\n[u]\nc = 3\n",
        ),
        ('"q=k" = 1\n', '"q=k" = 1\n'),
    ],
)
def test_redacted_settings_lines(text: str, shown: str) -> None:
    assert "".join(dm._redacted(dm._lines(text))) == shown


def test_migrate_writes_indented_json_in_toml_order(tmp_path: Path) -> None:
    root = _board_project(tmp_path / "p")

    report = dm.migrate(root, dry_run=True)

    assert report.text["dev_tools"] == json.dumps(TOOLS, indent=2) + "\n"
    assert json.loads(report.text["products"]) == BOARD_ENTRIES
    as_written = tomli.loads(_settings(root).read_text())["products"]
    assert [list(e) for e in json.loads(report.text["products"])] == [list(e) for e in as_written]


def test_migrate_keeps_other_lines_and_comments(tmp_path: Path) -> None:
    root = tmp_path / "p"
    settings = textwrap.dedent(
        """\
        # The project.
        name = "acme"   # its name
        version = "1.0.0"

        # The firmware, one entry.
        [[products]]
        name = "fw"
        # inside the entry
        kind = "shell"
        artifact = "build/fw.bin"
        [products.match]
        id = "dut1"

        # Belongs to [project], below.
        [project]
        lab_patterns = [".*"]

        [[dev_tools]]
        name = "probe"
        kind = "shell"
        artifact = "tools/probe.sh"
        # last words
        """
    )
    (root / ".otto").mkdir(parents=True)
    _settings(root).write_text(settings)

    dm.migrate(root, dry_run=False)

    assert _settings(root).read_text() == textwrap.dedent(
        """\
        # The project.
        name = "acme"   # its name
        version = "1.0.0"

        # The firmware, one entry.

        # Belongs to [project], below.
        [project]
        lab_patterns = [".*"]

        # last words
        """
    )


def test_migrate_keeps_a_top_level_inline_array_s_neighbours(tmp_path: Path) -> None:
    root = tmp_path / "p"
    (root / ".otto").mkdir(parents=True)
    _settings(root).write_text(
        'name = "acme"\nproducts = [\n  {name = "fw", kind = "shell"},\n]\nversion = "1.0.0"\n'
    )

    report = dm.migrate(root, dry_run=False)

    assert _settings(root).read_text() == 'name = "acme"\nversion = "1.0.0"\n'
    assert json.loads(report.text["products"]) == [{"name": "fw", "kind": "shell"}]


def test_migrate_refuses_existing_target(tmp_path: Path) -> None:
    root = _board_project(tmp_path / "p")
    existing = root / ".otto" / "products.json"
    existing.write_text("[]\n")
    original = _settings(root).read_bytes()

    with pytest.raises(ValueError, match=r"products: declared in both .*products\.json"):
        dm.migrate(root, dry_run=False)

    assert _settings(root).read_bytes() == original
    assert existing.read_text() == "[]\n"
    assert not (root / ".otto" / "products.jsonnet").exists()
    assert not (root / ".otto" / "dev_tools.jsonnet").exists()


def test_migrate_leaves_settings_without_arrays_alone(tmp_path: Path) -> None:
    root = make_project(tmp_path / "p", name="acme")
    original = _settings(root).read_bytes()

    report = dm.migrate(root, dry_run=False)

    assert report.written == {}
    assert report.settings == _settings(root)
    assert _settings(root).read_bytes() == original
    assert sorted(p.name for p in (root / ".otto").iterdir()) == ["settings.toml"]


def test_list_files_get_the_settings_mode(tmp_path: Path) -> None:
    root = _board_project(tmp_path / "p")
    _settings(root).chmod(0o640)

    report = dm.migrate(root, dry_run=False)

    for path in report.written.values():
        assert path.stat().st_mode & 0o7777 == 0o640
    assert _settings(root).stat().st_mode & 0o7777 == 0o640


def test_failure_after_the_settings_replace_keeps_the_lists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from otto import utils

    root = _board_project(tmp_path / "p")
    before = _toml_entries(root)
    real_write = utils.atomic_write_bytes

    def interrupted_after(path: Path, payload: bytes, **kwargs: object) -> None:
        real_write(path, payload, **kwargs)
        if path.name == "settings.toml":
            raise KeyboardInterrupt

    monkeypatch.setattr(utils, "atomic_write_bytes", interrupted_after)

    with pytest.raises(KeyboardInterrupt):
        dm.migrate(root, dry_run=False)

    assert "[[products]]" not in _settings(root).read_text()
    assert _file_entries(root) == before, "the lists the new settings rely on were removed"


def test_an_interrupt_after_a_list_is_published_still_rolls_it_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The list is in place but its write never returned: the run still removes what it wrote."""
    from otto import utils

    root = _board_project(tmp_path / "p")
    original = _settings(root).read_bytes()
    real_write = utils.atomic_write_bytes

    def interrupted_after_the_link(path: Path, payload: bytes, **kwargs: object) -> None:
        real_write(path, payload, **kwargs)
        if path.name == "products.jsonnet":
            raise KeyboardInterrupt

    monkeypatch.setattr(utils, "atomic_write_bytes", interrupted_after_the_link)

    with pytest.raises(KeyboardInterrupt):
        dm.migrate(root, dry_run=False)

    assert _settings(root).read_bytes() == original
    assert sorted(p.name for p in (root / ".otto").iterdir()) == ["settings.toml"]


def test_a_settings_edit_during_the_migration_is_never_overwritten(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An edit made while the lists were written and read back stops the run before the replace."""
    root = _board_project(tmp_path / "p")
    real_read = declared_lists.read_list
    edited = _settings(root).read_text() + "# an edit made meanwhile\n"

    def edits_the_settings(*args: object, **kwargs: object) -> list:
        _settings(root).write_text(edited)
        return real_read(*args, **kwargs)

    monkeypatch.setattr(declared_lists, "read_list", edits_the_settings)

    with pytest.raises(
        ValueError, match=r"settings\.toml changed during migration; nothing migrated"
    ):
        dm.migrate(root, dry_run=False)

    assert _settings(root).read_text() == edited
    assert sorted(p.name for p in (root / ".otto").iterdir()) == ["settings.toml"]


def test_new_settings_that_do_not_parse_are_a_check_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = _board_project(tmp_path / "p")
    original = _settings(root).read_bytes()
    monkeypatch.setattr(dm, "_without_arrays", lambda text, seams: "name = \n")

    with pytest.raises(ValueError, match=r"migration check failed: .*does not load"):
        dm.migrate(root, dry_run=False)

    assert _settings(root).read_bytes() == original
    assert sorted(p.name for p in (root / ".otto").iterdir()) == ["settings.toml"]


ARRAYS = ("products", "dev_tools")


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        pytest.param(
            'name = "a"\n[[products]]\nname = "fw"\ncheck = """\n[project]\nx = 1\n"""\n'
            "[project]\nlab_patterns = []\n",
            'name = "a"\n[project]\nlab_patterns = []\n',
            id="multi-line-string-holding-header-text",
        ),
        pytest.param(
            "[[products]]\nname = 'fw'\ncheck = '''\n[[dev_tools]]\n'''\n[project]\nx = 1\n",
            "[project]\nx = 1\n",
            id="literal-multi-line-string-holding-header-text",
        ),
        pytest.param(
            '[[products]]\ncheck = ["""say "hi"""", "b"]\nname = "fw"\n[project]\nx = 1\n',
            "[project]\nx = 1\n",
            id="basic-string-closing-on-extra-quotes",
        ),
        pytest.param(
            "[[products]]\ncheck = ['''say 'hi'''', 'b']\nname = 'fw'\n[project]\nx = 1\n",
            "[project]\nx = 1\n",
            id="literal-string-closing-on-extra-quotes",
        ),
        pytest.param(
            'name = "a"\r\n\r\n[[products]]\r\nname = "fw"\r\n\r\n[project]\r\nx = 1\r\n',
            'name = "a"\r\n\r\n[project]\r\nx = 1\r\n',
            id="crlf",
        ),
        pytest.param(
            '[[products]]\nname = "fw"\n[[products.sub]]\nk = 1\n[products.match]\nid = "d"\n'
            "[project]\nx = 1\n",
            "[project]\nx = 1\n",
            id="sub-tables",
        ),
        pytest.param(
            '[[ "products" ]]\nname = "fw"\n[ products . match ]\nid = "d"\n[project]\nx = 1\n',
            "[project]\nx = 1\n",
            id="quoted-and-spaced-headers",
        ),
        pytest.param(
            '[docker]\nproducts = ["x"]\n[[products]]\nname = "fw"\n',
            '[docker]\nproducts = ["x"]\n',
            id="a-table-s-own-products-key-kept",
        ),
        pytest.param(
            'name = "a"\nproducts = [\n  {name = "fw"},  # one ]\n  {name = "x]"},\n]\nv = "1"\n',
            'name = "a"\nv = "1"\n',
            id="top-level-array-removed",
        ),
        pytest.param(
            'name = "a"\n[project]\nlab_patterns = ["a\u2028b"]\n[[products]]\nname = "fw"\n',
            'name = "a"\n[project]\nlab_patterns = ["a\u2028b"]\n',
            id="line-separator-inside-a-string",
        ),
        pytest.param(
            '# a\x85[[products]]\nname = "a"\n[[products]]\nname = "fw"\n',
            '# a\x85[[products]]\nname = "a"\n',
            id="next-line-inside-a-comment",
        ),
    ],
)
def test_scanner_removes_only_the_arrays(text: str, kept: str) -> None:
    assert dm._without_arrays(text, seams=ARRAYS) == kept
    assert tomli.loads(kept) == {k: v for k, v in tomli.loads(text).items() if k not in ARRAYS}


def test_target_race_is_refused(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = _board_project(tmp_path / "p")
    original = _settings(root).read_bytes()
    target = root / ".otto" / "products.jsonnet"
    real_check = dm._staged_check

    def then_a_writer_wins(*args: object, **kwargs: object) -> None:
        real_check(*args, **kwargs)
        target.write_text("[]\n")  # appears between the check and the write

    monkeypatch.setattr(dm, "_staged_check", then_a_writer_wins)

    with pytest.raises(FileExistsError):
        dm.migrate(root, dry_run=False)

    assert _settings(root).read_bytes() == original
    assert target.read_text() == "[]\n", "the other writer's file was replaced or removed"
    assert not (root / ".otto" / "dev_tools.jsonnet").exists()


def test_second_file_write_failure_rolls_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from otto import utils

    root = _board_project(tmp_path / "p")
    original = _settings(root).read_bytes()
    real_write = utils.atomic_write_bytes
    writes: list[Path] = []

    def second_fails(path: Path, payload: bytes, **kwargs: object) -> None:
        writes.append(path)
        if len(writes) == 2:
            raise OSError("disk full")
        real_write(path, payload, **kwargs)

    monkeypatch.setattr(utils, "atomic_write_bytes", second_fails)

    with pytest.raises(OSError, match="disk full"):
        dm.migrate(root, dry_run=False)

    assert len(writes) == 2
    assert _settings(root).read_bytes() == original
    assert sorted(p.name for p in (root / ".otto").iterdir()) == ["settings.toml"]


def test_failed_staged_check_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = _board_project(tmp_path / "p")
    original = _settings(root).read_bytes()
    real = declared_lists.entries_from_objects

    def drops_the_last(objects: object, **kwargs: object) -> list:
        return real(objects, **kwargs)[:-1]

    monkeypatch.setattr(declared_lists, "entries_from_objects", drops_the_last)

    with pytest.raises(ValueError, match=r"migration check failed: .*products\.jsonnet"):
        dm.migrate(root, dry_run=False)

    assert _settings(root).read_bytes() == original
    assert sorted(p.name for p in (root / ".otto").iterdir()) == ["settings.toml"]


def test_failed_staged_compile_writes_nothing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from otto.config import project

    root = _board_project(tmp_path / "p")
    original = _settings(root).read_bytes()
    real = project.compile_settings

    def refuses_the_new_settings(data: dict, at: Path):
        if "products" not in data:
            raise ValueError("refused for the test")
        return real(data, at)

    monkeypatch.setattr(project, "compile_settings", refuses_the_new_settings)

    with pytest.raises(ValueError, match=r"migration check failed: .*refused for the test"):
        dm.migrate(root, dry_run=False)

    assert _settings(root).read_bytes() == original
    assert sorted(p.name for p in (root / ".otto").iterdir()) == ["settings.toml"]


def test_failed_real_render_check_leaves_settings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = _board_project(tmp_path / "p")
    original = _settings(root).read_bytes()

    def broken(*args: object, **kwargs: object) -> list:
        raise ValueError("the render disagreed")

    monkeypatch.setattr(declared_lists, "read_list", broken)

    with pytest.raises(ValueError, match="the render disagreed"):
        dm.migrate(root, dry_run=False)

    assert _settings(root).read_bytes() == original
    assert sorted(p.name for p in (root / ".otto").iterdir()) == ["settings.toml"]


def test_real_render_that_differs_is_a_check_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    root = _board_project(tmp_path / "p")
    original = _settings(root).read_bytes()
    real = declared_lists.read_list

    def one_short(*args: object, **kwargs: object) -> list:
        return real(*args, **kwargs)[1:]

    monkeypatch.setattr(declared_lists, "read_list", one_short)

    with pytest.raises(ValueError, match=r"migration check failed: .*products\.jsonnet"):
        dm.migrate(root, dry_run=False)

    assert _settings(root).read_bytes() == original
    assert sorted(p.name for p in (root / ".otto").iterdir()) == ["settings.toml"]


def test_settings_replace_failure_removes_created_files(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from otto import utils

    root = _board_project(tmp_path / "p")
    original = _settings(root).read_bytes()
    real_write = utils.atomic_write_bytes

    def settings_fails(path: Path, payload: bytes, **kwargs: object) -> None:
        if path.name == "settings.toml":
            raise OSError("read-only file system")
        real_write(path, payload, **kwargs)

    monkeypatch.setattr(utils, "atomic_write_bytes", settings_fails)

    with pytest.raises(OSError, match="read-only file system"):
        dm.migrate(root, dry_run=False)

    assert _settings(root).read_bytes() == original
    assert sorted(p.name for p in (root / ".otto").iterdir()) == ["settings.toml"]


def test_writes_json_without_binding(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    root = _board_project(tmp_path / "p")
    before = _toml_entries(root)
    _no_binding(monkeypatch)

    report = dm.migrate(root, dry_run=False)

    assert report.format == "json"
    assert report.written == {
        "products": root / ".otto" / "products.json",
        "dev_tools": root / ".otto" / "dev_tools.json",
    }
    assert sorted(p.name for p in (root / ".otto").iterdir()) == [
        "dev_tools.json",
        "products.json",
        "settings.toml",
    ]
    assert _file_entries(root) == before


def test_dry_run_reports_and_writes_nothing(tmp_path: Path) -> None:
    root = _board_project(tmp_path / "p")
    original = _settings(root).read_bytes()

    report = dm.migrate(root, dry_run=True)

    assert report.written == {
        "products": root / ".otto" / "products.jsonnet",
        "dev_tools": root / ".otto" / "dev_tools.jsonnet",
    }
    assert "-[[products]]" in report.settings_diff
    assert "-[[dev_tools]]" in report.settings_diff
    assert _settings(root).read_bytes() == original
    assert sorted(p.name for p in (root / ".otto").iterdir()) == ["settings.toml"]
