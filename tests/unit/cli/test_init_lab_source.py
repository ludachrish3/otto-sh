"""``otto init --lab-source NAME=PATH``: reference a user lab source, declaring it if missing.

The project's settings get the reference alone (no example ``lab_data``
source, no example lab files); the user file gets a ``json`` entry through
the one user-file editor, unless it already declares *NAME*.
"""

from pathlib import Path

import pytest
import tomli

from otto.cli.init import init_command
from otto.config.user_settings import user_settings_path
from otto.init.next_steps import USER_LAB_SOURCE_HINT
from tests._fixtures.dispatch import DispatchRunner
from tests._fixtures.labdata import write_lab_json
from tests._fixtures.user_lab import one_host_in

runner = DispatchRunner()


def _squeezed(text: str) -> str:
    """*text* with panel borders and ALL whitespace removed.

    Rich wraps a message at its panel width and breaks a path longer than the
    width in the middle, so where the break lands depends on how long the temp
    directory is (a CI runner's is longer than a workstation's). Joining the
    lines with a space would put a space inside the path; removing whitespace on
    both sides compares what was printed without where it was wrapped.
    """
    return "".join(text.replace("│", "").replace("┃", "").split())


def _invoke(args, **kwargs):
    return runner.invoke(init_command, args, spec_name="init", **kwargs)


@pytest.fixture(autouse=True)
def _wide_console(monkeypatch: pytest.MonkeyPatch) -> None:
    # Long tmp paths must not fold inside asserted text (see test_init_render.py).
    monkeypatch.setenv("COLUMNS", "600")


@pytest.fixture
def labs(tmp_path: Path) -> Path:
    """A directory holding a one-host ``lab.json``: what a user lab source reads."""
    directory = tmp_path / "shared-labs"
    write_lab_json(directory / "lab.json", one_host_in("shared_lab"))
    return directory


@pytest.fixture
def proj(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    return root


def _settings(root: Path) -> dict:
    return tomli.loads((root / ".otto" / "settings.toml").read_text())


def test_lab_source_flag_writes_user_entry_and_scaffolds_the_reference_alone(user_file, labs, proj):
    r = _invoke(["--all", "--lab-source", f"site-labs={labs}", "--path", str(proj)])
    assert r.exit_code == 0, r.output
    wrote = f'wrote [[lab.sources]] name = "site-labs" to {user_settings_path()}'
    assert _squeezed(wrote) in _squeezed(r.output)
    data = _settings(proj)
    assert data["lab"]["sources"] == [{"key": "site-labs"}]
    assert "inventory" not in data
    assert "creds" not in data
    assert not (proj / "lab_data").exists()
    text = (proj / ".otto" / "settings.toml").read_text()
    assert "lab data coupled to this project" in text
    assert '#paths = ["lab_data"]' in text


def test_lab_source_scaffold_drops_try_it_and_probe_steps(user_file, labs, tmp_path, proj):
    # Control: without the flag the steps and the hint are there.
    plain = tmp_path / "plain"
    plain.mkdir()
    r = _invoke(["--all", "--path", str(plain)])
    assert r.exit_code == 0, r.output
    assert "otto --lab example_lab" in r.output
    assert "Probe your hosts" in r.output
    assert USER_LAB_SOURCE_HINT in r.output
    r = _invoke(["--all", "--lab-source", f"s={labs}", "--path", str(proj)])
    assert r.exit_code == 0, r.output
    assert "otto --lab example_lab" not in r.output
    assert "Probe your hosts" not in r.output
    assert USER_LAB_SOURCE_HINT not in r.output


def test_lab_source_flag_leaves_existing_entry_alone(user_file, labs, proj):
    body = f'# mine\n[[lab.sources]]\nname = "s"\nbackend = "json"\npaths = ["{labs}"]\n'
    p = user_file(body)
    r = _invoke(["--all", "--lab-source", f"s={labs}", "--path", str(proj)])
    assert r.exit_code == 0, r.output
    assert _squeezed(f'{p} already declares lab source "s"; left alone') in _squeezed(r.output)
    assert p.read_text() == body


def test_an_existing_entry_reading_other_paths_says_both_and_where_to_edit(
    user_file, labs, tmp_path, proj
):
    other = tmp_path / "other"
    other.mkdir()
    body = f'[[lab.sources]]\nname = "s"\nbackend = "json"\npaths = ["{labs}"]\n'
    p = user_file(body)
    r = _invoke(["--all", "--lab-source", f"s={other}", "--path", str(proj)])
    assert r.exit_code == 0, r.output
    said = (
        f'{p} already declares lab source "s" reading ["{labs}"], not ["{other}"]; '
        f"left alone: edit {p} to change it"
    )
    assert _squeezed(said) in _squeezed(r.output)
    assert p.read_text() == body


def test_lab_source_flag_relative_path_is_anchored_to_cwd_keeping_symlinks(
    user_file, tmp_path, proj, monkeypatch
):
    # The working directory is otto's (Path.cwd(), the physical path, as a relative
    # OTTOPATH entry is joined); PATH's own symlink is never resolved.
    (tmp_path / "real" / "labs").mkdir(parents=True)
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "link").symlink_to(tmp_path / "real")
    (tmp_path / "worklink").symlink_to(tmp_path / "work")
    monkeypatch.chdir(tmp_path / "worklink")
    r = _invoke(["--all", "--lab-source", "s=link/labs", "--path", str(proj)])
    expected = Path.cwd() / "link" / "labs"
    assert f'paths = ["{expected}"]' in user_settings_path().read_text()
    # An empty directory: the doctor fails the lab area, so init exits 1.
    assert r.exit_code == 1, r.output


@pytest.mark.parametrize("value", ["~/acme-labs", "{tmp}/abs-labs"])
def test_lab_source_flag_tilde_and_absolute_written_as_given(
    user_file, tmp_path, proj, monkeypatch, value
):
    monkeypatch.setenv("HOME", str(tmp_path))
    value = value.format(tmp=tmp_path)
    write_lab_json(Path(value).expanduser() / "lab.json", one_host_in("shared_lab"))
    r = _invoke(["--all", "--lab-source", f"s={value}", "--path", str(proj)])
    assert r.exit_code == 0, r.output
    assert f'paths = ["{value}"]' in user_settings_path().read_text()


@pytest.mark.parametrize("value", ["Bad=x", "no-equals", "=x", "s="])
def test_lab_source_flag_bad_value_is_a_usage_error_naming_the_flag(user_file, proj, value):
    r = _invoke(["--all", "--lab-source", value, "--path", str(proj)])
    assert r.exit_code == 2, r.output
    assert "--lab-source" in r.output
    assert not user_settings_path().exists()
    assert not (proj / ".otto").exists()


def test_a_path_that_does_not_exist_is_refused_before_anything_is_written(
    user_file, tmp_path, proj, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    r = _invoke(["--all", "--lab-source", "s=typo/labs", "--path", str(proj)])
    assert r.exit_code == 2, r.output
    assert "--lab-source" in r.output
    assert _squeezed(f"{tmp_path / 'typo' / 'labs'} does not exist") in _squeezed(r.output)
    assert not user_settings_path().exists()
    assert not (proj / ".otto").exists()


def test_a_source_matching_no_lab_file_names_the_user_file_and_entry(user_file, tmp_path, proj):
    empty = tmp_path / "empty"
    empty.mkdir()
    r = _invoke(["--all", "--lab-source", f"site-labs={empty}", "--path", str(proj)])
    assert r.exit_code == 1, r.output
    wanted = f"{user_settings_path()} (user lab source 'site-labs') matches no lab file"
    assert _squeezed(wanted) in _squeezed(r.output)


def test_lab_source_flag_broken_user_file_is_a_usage_error(user_file, labs, proj):
    p = user_file("[[\n")
    r = _invoke(["--all", "--lab-source", f"s={labs}", "--path", str(proj)])
    assert r.exit_code == 2, r.output
    assert "--lab-source" in r.output
    assert p.read_text() == "[[\n"
    assert not (proj / ".otto").exists()


def test_existing_settings_not_rewritten_and_reference_printed(user_file, labs, proj):
    settings = proj / ".otto" / "settings.toml"
    settings.parent.mkdir()
    body = 'name = "keep"\nversion = "1.0.0"\n'
    settings.write_text(body)  # scaffold-exempt: the pre-existing file is the subject
    r = _invoke(["--all", "--lab-source", f"s={labs}", "--path", str(proj)])
    assert settings.read_text() == body
    exists = f"{settings} already exists; add this reference to it:"
    assert _squeezed(exists) in _squeezed(r.output)
    assert '[[lab.sources]]\nkey = "s"' in r.output


def test_lab_source_flag_entry_seen_by_a_later_load_in_process(user_file, labs, proj):
    from otto.init.areas import lab_files
    from otto.init.doctor import check_project

    lab_files(proj)  # nothing yet: warms nothing the flag must invalidate by hand
    r = _invoke(["--all", "--lab-source", f"s={labs}", "--path", str(proj)])
    assert r.exit_code == 0, r.output
    # No memo is cleared here: the editor's own clear is what makes this hold.
    assert lab_files(proj) == [labs / "lab.json"]
    lab = next(v for v in check_project(proj).verdicts if v.name == "lab")
    assert lab.state == "ok", lab


def test_lab_source_and_inline_hosts_conflict(user_file, labs, proj):
    r = _invoke(["--inline-hosts", "--lab-source", f"s={labs}", "--path", str(proj)])
    assert r.exit_code == 2, r.output
    assert "--lab-source" in r.output


def test_the_next_steps_hint_is_one_line_before_the_steps_that_try_the_lab(user_file, proj):
    r = _invoke(["--all", "--path", str(proj)])
    assert r.exit_code == 0, r.output
    hint = [line for line in r.output.splitlines() if "--lab-source" in line]
    assert len(hint) == 1, r.output
    assert USER_LAB_SOURCE_HINT in hint[0]
    assert "http" not in hint[0]
    assert r.output.index(USER_LAB_SOURCE_HINT) < r.output.index("3. Try it:")
