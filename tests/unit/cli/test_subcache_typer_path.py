"""The Typer completion path and root help read the sub-caches the shim reads, the same way.

A Typer TAB (zsh, fish, or a bash TAB the shim handed over) reads the words'
sub-caches through the shim's own bounded read (``otto._shim_complete.answer_words``),
then click answers from that view (``otto.cli.main._cached_names_payload``); root
help reads the records its screen needs and loads live when one is missing. Both
serve a record whatever its age and queue the stale ones after the answer. Each
case runs ``otto`` in a subprocess against sub-caches the real refresher built
(``tests/_fixtures/warm_tab.py`` says why in-process would prove nothing).
"""

import re
import subprocess
import sys
import time
from pathlib import Path

import pytest

from otto import subcache
from otto.cli.main import DELEGATED_NAMES_KEYS, RAW_ITERATED_NAMES_KEYS
from otto.config import completion_cache as cc
from otto.home_root import USER_SETTINGS_FILENAME, cache_disabled, write_cache_disabled
from tests._fixtures.recorded_tab import settle
from tests._fixtures.shim_project import make_shim_project
from tests._fixtures.subcache_records import rewrite_record, warm_subcaches
from tests._fixtures.warm_tab import cli_env, shim_tab, tab_env, typer_tab, without_installers

DIFFERENTIAL_SAMPLE = [
    "otto ",  # verbs
    "otto -l ",  # lab names
    "otto host ",  # host ids
    "otto host dut1 ",  # a host's verbs, by its class
    "otto host dut1 exec --user ",  # a host's logins
    "otto run ",  # instruction names
    "otto run --",  # options
    "otto plug --",  # a project command's options, registered ones included
    "otto docker compose up ",  # declared use-cases
    "otto test T",  # test names
    "otto test -m ",  # markers
]
"""One TAB per kind of the shim's sub-cache table (``tests/unit/shim/test_subcache_tab.py``)."""

PROBED_ENTRY = """
import os, sys
sys.argv = ["otto", *sys.argv[1:]]
import otto.bootstrap as bs
real = bs.bootstrap
def counted(*args, **kwargs):
    with open(os.environ["BOOTSTRAP_MARK"], "a") as f:
        f.write("ran\\n")
    return real(*args, **kwargs)
bs.bootstrap = counted
from otto.cli.main import entry
entry()
"""
"""``entry()`` with every bootstrap in this process noted in ``$BOOTSTRAP_MARK``.

``entry()`` and the composition initiator both look ``bootstrap`` up on the
module when they call it, so the note sees each. The refresher is a process of
its own and notes nothing."""


@pytest.fixture
def shim_ws(tmp_path) -> "dict[str, str]":
    """The shim project's environment, every sub-cache and its test table built and settled."""
    env = cli_env(make_shim_project(tmp_path), tmp_path / "home")
    warm_subcaches(env)
    return env


def _record_file(env: "dict[str, str]", sub_id: str) -> Path:
    directory = subcache.schema_dir(subcache.locate_workspace_dir(env))
    return Path(subcache.record_path(directory, sub_id))


def _probed(env: "dict[str, str]", mark: Path, *argv: str) -> "tuple[str, bool]":
    """Run ``otto <argv>`` under *env* via :data:`PROBED_ENTRY`: stdout, and if it bootstrapped."""
    mark.unlink(missing_ok=True)
    done = subprocess.run(
        [sys.executable, "-c", PROBED_ENTRY, *argv],
        env={**env, "BOOTSTRAP_MARK": str(mark)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Traceback" not in done.stderr, done.stderr
    return done.stdout, mark.exists()


SHIM_ENTRY = "import sys; sys.argv = ['otto']; from otto._shim import main; main()"
"""The console script under a bash TAB: the shim, then the full CLI it hands the TAB over to."""


def _host_ids(words: "list[str]") -> "set[str]":
    return {"dut1", "dut2", "box"} & set(words)


@pytest.mark.parametrize("words", DIFFERENTIAL_SAMPLE)
def test_the_shim_and_the_typer_path_answer_one_site_through_one_view(shim_ws, words):
    """The same words, the same records: both paths read them through one NamesView."""
    assert shim_tab(shim_ws, words) == without_installers(typer_tab(shim_ws, words))


def test_a_warm_typer_tab_never_bootstraps(shim_ws, tmp_path):
    stdout, bootstrapped = _probed(tab_env(shim_ws, "otto host "), tmp_path / "mark")
    assert _host_ids(stdout.split()) == {"dut1", "dut2", "box"}
    assert not bootstrapped


def test_root_help_with_registered_missing_loads_live(shim_ws, tmp_path):
    _record_file(shim_ws, "registered").unlink()
    stdout, bootstrapped = _probed(shim_ws, tmp_path / "mark", "--help")
    assert "plug" in stdout, "the project's command is listed"
    assert bootstrapped, "nothing to serve the screen from: the full load rendered it"
    settle(shim_ws)


def test_root_help_with_registered_stale_is_served_and_queued(shim_ws, tmp_path):
    directory = str(_record_file(shim_ws, "registered").parent)
    stamp = time.time() - subcache.spec_of("registered").window_seconds - 1
    rewrite_record("registered", directory=directory, checked_at=stamp)
    stdout, bootstrapped = _probed(shim_ws, tmp_path / "mark", "--help")
    assert "plug" in stdout
    assert not bootstrapped, "served from the record it had"
    settle(shim_ws)
    record = subcache.read_record(str(_record_file(shim_ws, "registered")))
    assert record is not None
    assert record.checked_at > stamp, "the refresher checked it behind the screen"


def test_a_zsh_tab_with_labs_hosts_missing_builds_it_within_the_deadline(shim_ws, tmp_path):
    _record_file(shim_ws, "labs_hosts").unlink()
    zsh = {**shim_ws, "_OTTO_COMPLETE": "complete_zsh", "_TYPER_COMPLETE_ARGS": "otto host "}
    stdout, bootstrapped = _probed(zsh, tmp_path / "mark")
    assert _host_ids(re.findall(r'"([^"]+)"', stdout)) == {"dut1", "dut2", "box"}  # zsh quotes
    assert not bootstrapped, "the refresher built it; this process ran no project code"
    settle(shim_ws)


def test_the_typer_tab_never_bootstraps_after_a_missed_deadline(shim_ws, tmp_path):
    _record_file(shim_ws, "labs_hosts").unlink()
    hurried = {**tab_env(shim_ws, "otto host "), subcache.BUILD_TIMEOUT_ENV_VAR: "0.01"}
    stdout, bootstrapped = _probed(hurried, tmp_path / "mark")
    assert _host_ids(stdout.split()) == set(), "answered from what is present: no host ids"
    assert not bootstrapped
    settle(shim_ws)
    assert _record_file(shim_ws, "labs_hosts").is_file(), "the build finished behind the TAB"


def test_a_typer_tab_with_the_cache_off_answers_live(shim_ws, tmp_path):
    home = Path(shim_ws["OTTO_HOME"])
    settings = home / USER_SETTINGS_FILENAME
    settings.write_text("[cache]\nenabled = false\n")
    st = settings.stat()
    write_cache_disabled(str(home), st.st_mtime_ns, st.st_size)
    stdout, bootstrapped = _probed(tab_env(shim_ws, "otto host "), tmp_path / "mark")
    assert _host_ids(stdout.split()) == {"dut1", "dut2", "box"}
    assert bootstrapped, "no cache to read: the full load answered"


@pytest.mark.parametrize(
    ("edited", "off_after"),
    [
        pytest.param("[cache]\nenabled = false\n# an unrelated edit\n", True, id="still-off"),
        pytest.param("[cache]\nenabled = true\n", False, id="turned-on"),
    ],
)
def test_a_stale_switch_off_is_resolved_by_the_tab_it_is_handed_to(shim_ws, edited, off_after):
    """The shim finds the sentinel stale, removes it and hands over: the full CLI of the same
    TAB resolves the setting before it reads a record, so a setting still off is mirrored
    again, and never taken for on because the sentinel is gone."""
    home = Path(shim_ws["OTTO_HOME"])
    settings = home / USER_SETTINGS_FILENAME
    settings.write_text("[cache]\nenabled = false\n")
    st = settings.stat()
    write_cache_disabled(str(home), st.st_mtime_ns, st.st_size)
    settings.write_text(edited)  # the sentinel is stale now

    done = subprocess.run(
        [sys.executable, "-c", SHIM_ENTRY],
        env=tab_env(shim_ws, "otto host "),
        capture_output=True,
        text=True,
        check=False,
    )

    assert done.returncode == 0, done.stderr
    assert _host_ids(done.stdout.split()) == {"dut1", "dut2", "box"}
    assert cache_disabled(str(home)) is off_after
    settle(shim_ws)


def test_a_typer_tab_whose_refresher_finds_the_cache_off_answers_live(shim_ws, tmp_path):
    """The setting is off but no sentinel says so yet: the refresher resolves it, and the TAB
    that asked answers live rather than from the nothing it built."""
    _record_file(shim_ws, "labs_hosts").unlink()
    (Path(shim_ws["OTTO_HOME"]) / USER_SETTINGS_FILENAME).write_text("[cache]\nenabled = false\n")
    stdout, bootstrapped = _probed(tab_env(shim_ws, "otto host "), tmp_path / "mark")
    assert _host_ids(stdout.split()) == {"dut1", "dut2", "box"}
    assert bootstrapped, "the cache is off: the full load answered"
    settle(shim_ws)


def test_the_two_key_sets_together_are_the_one_key_list():
    """Every completion payload key is in exactly one of main's two sets (``NAMES_KEYS``)."""
    raw = set(RAW_ITERATED_NAMES_KEYS)
    assert not raw & DELEGATED_NAMES_KEYS
    assert raw | DELEGATED_NAMES_KEYS == set(cc.NAMES_KEYS)


def test_a_malformed_commands_record_offers_nothing_then_is_rebuilt(shim_ws):
    """``commands`` reaches click raw: checked as read, a malformed one reads as empty.

    And the record it came from is unreadable by this otto, as an absent one is:
    the refresher rebuilds it, so the next TAB offers the command again rather
    than nothing until the record's TTL.
    """
    directory = str(_record_file(shim_ws, "registered").parent)
    assert "plug" in typer_tab(shim_ws, "otto p"), "control: offered from a sound record"
    rewrite_record(
        "registered", lambda payload: payload.update(commands=["plug", 3]), directory=directory
    )
    assert "plug" not in typer_tab(shim_ws, "otto p")
    settle(shim_ws)
    assert "plug" in typer_tab(shim_ws, "otto p"), "the unreadable record was rebuilt"


def test_a_list_no_reader_can_use_is_rebuilt_within_the_tab_that_read_it(shim_ws):
    """A ``labs`` list of a non-name: the view refuses it as the shim reads it, the record is
    built as an absent one is, and the same TAB answers from the rebuilt record."""
    from tests._fixtures.warm_tab import shim_answer

    directory = str(_record_file(shim_ws, "labs_hosts").parent)
    sound = shim_answer(shim_ws, "otto -l ").items
    assert sound, "control: the shim answers lab names"
    rewrite_record(
        "labs_hosts",
        lambda payload: payload.update(labs=["east", 3], offered_labs=["east", 3]),
        directory=directory,
    )
    assert shim_answer(shim_ws, "otto -l ").items == sound, "answered from the rebuilt record"
    settle(shim_ws)
    rebuilt = subcache.read_record(str(_record_file(shim_ws, "labs_hosts")))
    assert rebuilt is not None
    assert subcache.unreadable_key(rebuilt.payload) is None


def test_a_handed_over_list_tab_builds_its_missing_record_within_the_deadline(shim_ws):
    """Past a list's first separator the shim hands over before reading the value's record.

    The Typer pass must still find that record missing and build it within the
    deadline, as for any absent record, rather than answer from nothing.
    """
    _record_file(shim_ws, "labs_hosts").unlink()
    words = typer_tab(shim_ws, "otto tunnel add --hosts dut1,")
    assert any(w.startswith("dut1,") and w != "dut1," for w in words), words
    settle(shim_ws)
