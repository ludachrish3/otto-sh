"""``otto init --migrate-declared``: move the TOML arrays into list files, from the shell (#2118).

Driven through the console script (``otto_cli``), as a user types it, so the
root ``-n`` and the shipped ``init`` registration (``dry_run_preview=True``)
are the real ones. The library half is ``tests/unit/config/test_declared_migrate.py``.
"""

from pathlib import Path

from otto.utils import DRY_RUN_HEADLINE
from tests._fixtures.declared_lists import toml_arrays
from tests._fixtures.project_scaffold import make_project

PRODUCTS = [{"name": "fw", "kind": "shell", "artifact": "build/fw.bin"}]


def _project(tmp_path: Path) -> Path:
    return make_project(tmp_path / "proj", name="acme", extra=toml_arrays({"products": PRODUCTS}))


def _home(tmp_path: Path) -> dict[str, str]:
    return {"OTTO_HOME": str(tmp_path / "home")}


def test_cli_dry_run_prints_and_changes_nothing(otto_cli, tmp_path: Path) -> None:
    root = _project(tmp_path)
    settings = root / ".otto" / "settings.toml"
    original = settings.read_bytes()

    run = otto_cli(["-n", "init", "--migrate-declared", "--path", str(root)], **_home(tmp_path))

    assert run.code == 0, run.text
    assert f"would write {root / '.otto' / 'products.jsonnet'}" in run.text
    assert '"artifact": "build/fw.bin"' in run.stdout
    assert "-[[products]]" in run.stdout
    assert "nothing was written" in run.text
    assert settings.read_bytes() == original
    assert sorted(p.name for p in (root / ".otto").iterdir()) == ["settings.toml"]


def test_cli_dry_run_never_prints_a_secret(otto_cli, tmp_path: Path) -> None:
    """``-n`` shows each secret as ``<redacted>``: the moved entry's, and the diff's context."""
    secret_entry = {**PRODUCTS[0], "password": "hunter2"}
    context = '[host_preferences."dut".ssh_options]\npassphrase = "ctx-s3cret"\n\n'
    root = make_project(
        tmp_path / "proj", name="acme", extra=context + toml_arrays({"products": [secret_entry]})
    )

    run = otto_cli(["-n", "init", "--migrate-declared", "--path", str(root)], **_home(tmp_path))

    assert run.code == 0, run.text
    assert "hunter2" not in run.stdout + run.stderr
    assert "ctx-s3cret" not in run.stdout + run.stderr
    assert '"password": "<redacted>"' in run.stdout
    assert "-password = <redacted>" in run.stdout
    assert " passphrase = <redacted>" in run.stdout
    assert "-[[products]]" in run.stdout


def test_cli_migrate_writes_the_list_and_says_which_format(otto_cli, tmp_path: Path) -> None:
    root = _project(tmp_path)

    run = otto_cli(["init", "--migrate-declared", "--path", str(root)], **_home(tmp_path))

    assert run.code == 0, run.text
    written = root / ".otto" / "products.jsonnet"
    assert f"wrote {written} (Jsonnet)" in run.text
    assert written.is_file()
    assert "[[products]]" not in (root / ".otto" / "settings.toml").read_text()


def test_cli_migrate_failure_is_an_error_naming_the_file(otto_cli, tmp_path: Path) -> None:
    root = _project(tmp_path)
    (root / ".otto" / "products.json").write_text("[]\n")

    run = otto_cli(["init", "--migrate-declared", "--path", str(root)], **_home(tmp_path))

    assert run.code == 1, run.text
    assert "declared in both" in run.text
    assert "products.json" in run.text


def test_cli_plain_init_dry_run_still_scaffolds_nothing(otto_cli, tmp_path: Path) -> None:
    root = tmp_path / "fresh"
    root.mkdir()

    run = otto_cli(["-n", "init", "--all", "--path", str(root)], **_home(tmp_path))

    assert run.code == 0, run.text
    assert DRY_RUN_HEADLINE in run.text
    assert list(root.iterdir()) == []


def test_cli_migrate_with_scaffold_flag_is_usage_error(otto_cli, tmp_path: Path) -> None:
    root = _project(tmp_path)
    original = (root / ".otto" / "settings.toml").read_bytes()

    run = otto_cli(["init", "--migrate-declared", "--lab", "--path", str(root)], **_home(tmp_path))

    assert run.code == 2, run.text
    assert "--migrate-declared" in run.text
    assert "--lab" in run.text
    assert (root / ".otto" / "settings.toml").read_bytes() == original
    assert sorted(p.name for p in (root / ".otto").iterdir()) == ["settings.toml"]


def test_cli_rerun_on_a_migrated_project_has_nothing_to_do(otto_cli, tmp_path: Path) -> None:
    root = _project(tmp_path)
    assert (
        otto_cli(["init", "--migrate-declared", "--path", str(root)], **_home(tmp_path)).code == 0
    )
    migrated = (root / ".otto" / "settings.toml").read_bytes()

    again = otto_cli(["init", "--migrate-declared", "--path", str(root)], **_home(tmp_path))

    assert again.code == 0, again.text
    assert "nothing to migrate" in again.text
    assert (root / ".otto" / "settings.toml").read_bytes() == migrated
