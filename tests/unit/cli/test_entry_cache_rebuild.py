import os
import subprocess
import sys
from pathlib import Path

import pytest

from otto._shim_complete import CACHE_FILENAME
from otto.config.env import is_otto_env_var
from tests._fixtures.generated_project import generate_project

_ENTRY = [sys.executable, "-c", "from otto.cli.main import entry; entry()"]

# `otto host --help`, not `otto --help`. THE ARGV IS LOAD-BEARING: root help
# and completion are the only readers of the completion cache (spec §4.2), so
# they are the only paths that check its validity or rebuild it. Ordinary
# dispatch — this subcommand's help included — never touches the cache at
# all: it neither reads nor writes it, valid or stale. A top-level edit is
# repaired by the next root `--help`; a nested one by a stale bash TAB (see
# `test_stale_tab_repair.py`) — never by ordinary dispatch.
_SUBCOMMAND_HELP = ["host", "--help"]
_ROOT_HELP = ["--help"]


def _run(env, argv=None) -> "subprocess.CompletedProcess[str]":
    p = subprocess.run(
        [*_ENTRY, *(_SUBCOMMAND_HELP if argv is None else argv)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert p.returncode == 0, p.stderr
    return p


@pytest.fixture
def project_env(tmp_path):
    project = generate_project(tmp_path, files=30, dirs=3)
    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env["OTTOPATH"] = str(project)
    env["OTTO_HOME"] = str(tmp_path / "home")
    return project, env


def _cache_file(env) -> Path:
    caches = list(Path(env["OTTO_HOME"]).rglob(CACHE_FILENAME))
    assert caches, "the first invocation wrote no cache at all"
    return caches[0]


def test_ordinary_dispatch_writes_no_cache(project_env):
    """Ordinary dispatch (spec §4.2) performs no completion-cache I/O at all.

    Migrated from ``test_second_invocation_does_not_rewrite_the_cache``: that
    test's premise — an ordinary command's SECOND run must not rewrite the
    cache the first run wrote — no longer holds, because an ordinary command
    never writes the cache in the first place. This asserts the stronger
    invariant directly: a single ordinary dispatch leaves no cache file at
    all.
    """
    _project, env = project_env
    _run(env)  # `otto host --help`: a subcommand, not root help
    assert not list(Path(env["OTTO_HOME"]).rglob("completion_cache.json")), (
        "ordinary dispatch wrote the completion cache"
    )


def test_ordinary_dispatch_leaves_a_stale_cache_alone(project_env):
    """Ordinary dispatch never repairs a stale cache either.

    Migrated from ``test_editing_a_test_file_still_rebuilds_the_cache``: that
    test's premise — an ordinary command repairs the cache it just staled —
    no longer holds, since ordinary dispatch never checks or rebuilds it.
    Root help seeds the cache here; the edit stales the ``tests`` section,
    so any read of the whole cache would have to notice. Ordinary dispatch
    reads nothing, so the entry is untouched. Repair for a test-file edit is a
    stale bash TAB (``test_stale_tab_repair.py``); repair for an init-module
    edit is the next root ``--help``.
    """
    project, env = project_env
    _run(env, argv=_ROOT_HELP)
    cache = _cache_file(env)
    first = cache.stat().st_mtime_ns
    top = next((project / "tests").glob("test_*.py"))
    top.write_text(top.read_text() + "\n# edit\n")  # the tests section is now stale
    _run(env)
    assert cache.stat().st_mtime_ns == first, "ordinary dispatch rebuilt the cache"


def test_second_root_help_does_not_rewrite_the_cache(project_env):
    """A valid entry read by root help must not be rebuilt.

    Migrated from ``test_second_invocation_does_not_rewrite_the_cache``,
    which drove the seeding invocation through ordinary dispatch (subcommand
    help). Ordinary dispatch is no longer a cache reader at all, so this now
    seeds and re-checks through root ``--help`` instead, one of the two
    surviving readers (spec §4.2).
    """
    _project, env = project_env
    _run(env, argv=_ROOT_HELP)
    cache = _cache_file(env)
    first = cache.stat().st_mtime_ns
    _run(env, argv=_ROOT_HELP)
    assert cache.stat().st_mtime_ns == first, "cache was rewritten on a valid hit"


def test_root_help_does_not_rebuild_after_a_nested_corpus_edit(project_env):
    """Root help is O(names): a nested test file is not its business.

    The counterpart to the test above, and the reason that one had to move off
    ``otto --help``. A test file cannot register a command, so it keys the
    ``tests`` section and not the ``names`` one. Root help reads ``names``,
    hits, and neither walks the corpus nor rewrites the entry. The ``tests``
    section is refreshed by a stale TAB on ``otto test``'s NAMES, whose
    completer reads that section itself.
    """
    project, env = project_env
    _run(env, _ROOT_HELP)
    cache = _cache_file(env)
    first = cache.stat().st_mtime_ns

    edited = next(project.rglob("sub*/test_*.py"))
    edited.write_text("def test_x():\n    pass\n\ndef test_added():\n    pass\n")

    _run(env, _ROOT_HELP)
    assert cache.stat().st_mtime_ns == first, "root help rebuilt for a corpus it never reads"


def test_editing_a_top_level_test_file_does_not_rebuild_for_root_help(project_env):
    """...and a TOP-LEVEL test file is no different: no test file keys ``names``.

    Test files are never imported to register anything, so no edit to one can
    change the command list. The control is an init-module edit, which does
    move the ``names`` digest: without it, "root help ignores a test edit"
    would be indistinguishable from "root help ignores every edit".
    """
    project, env = project_env
    _run(env, _ROOT_HELP)
    cache = _cache_file(env)
    first = cache.stat().st_mtime_ns

    top = project / "tests" / "test_top0.py"
    top.write_text("def test_x():\n    pass\n\ndef test_added():\n    pass\n")
    _run(env, _ROOT_HELP)
    assert cache.stat().st_mtime_ns == first, "a top-level test edit invalidated names"

    init = project / "pylib" / "genproject_instructions.py"
    init.write_text(init.read_text() + "\n# edited\n")
    _run(env, _ROOT_HELP)
    assert cache.stat().st_mtime_ns != first, "an init-module edit did not invalidate names"


def test_a_rebuild_writes_no_test_table(project_env):
    """Root help's rebuild never reads a test file: the per-file test table stays unwritten.

    Only a pytest collection writes the table (a run, or the collect child a
    test-name TAB starts), so the rebuild neither seeds nor refreshes it.
    """
    import json

    from otto.config.completion_cache import COLLECTED_TESTS_KEY

    project_root, env = project_env
    _run(env, argv=_ROOT_HELP)
    namespace = json.loads(_cache_file(env).read_text()).get(COLLECTED_TESTS_KEY, {})
    assert str(project_root) not in namespace


def test_the_collect_child_seeds_a_table_this_process_finds_current(project_env):
    """The collect child's table is one any other otto process on this install trusts.

    The ``env`` it stored (python, pytest and otto versions, the
    site-packages stat) is the one a ``classify`` in THIS process computes,
    and the child writes nothing to stdout, the shell's channel.
    """
    import json

    from otto.config import collected_tests as ct
    from otto.config.completion_cache import COLLECTED_TESTS_KEY, DUMP_TESTS_ENV_VAR
    from otto.config.project import Project

    project_root, env = project_env
    _run(env, argv=_ROOT_HELP)  # a cache home for the child to write into
    child = _run({**env, DUMP_TESTS_ENV_VAR: "1"}, argv=[])
    assert child.stdout == ""
    raw = json.loads(_cache_file(env).read_text())[COLLECTED_TESTS_KEY][str(project_root)]
    project = Project(root=project_root)
    table = ct.table_from_json(project.root, raw)
    assert table is not None
    test_files = sorted(k for k in table.files if Path(k).name != "conftest.py")
    assert test_files == sorted(str(p) for p in (project_root / "tests").rglob("test_*.py"))
    assert ct.classify(project, table).is_current


def test_the_collect_child_collects_as_a_run_does(project_env):
    """The child sets the project up as ``otto test`` does before collecting.

    A test module that imports a module from the project's ``libs`` is collected
    like any other, not recorded as a ``ModuleNotFoundError``: the table must
    hold what a run would find.
    """
    import json

    from otto.config.completion_cache import COLLECTED_TESTS_KEY, DUMP_TESTS_ENV_VAR

    project_root, env = project_env
    (project_root / "pylib" / "genrepo_helpers.py").write_text("GREETING = 'hi'\n")
    uses_lib = project_root / "tests" / "test_uses_lib.py"
    uses_lib.write_text("from genrepo_helpers import GREETING\n\n\ndef test_greets():\n    pass\n")
    _run(env, argv=_ROOT_HELP)
    _run({**env, DUMP_TESTS_ENV_VAR: "1"}, argv=[])
    raw = json.loads(_cache_file(env).read_text())[COLLECTED_TESTS_KEY][str(project_root)]
    record = raw["files"][str(uses_lib)]
    assert record["error"] is None
    assert [name for _classes, name in record["tests"]] == ["test_greets"]


def test_a_cold_rebuild_never_imports_a_broken_test_file(tmp_path):
    """A rebuild parses test files statically; a broken one neither warns nor taints.

    The rebuild used to import the top-level test files to register suites,
    so a file that failed to import tainted the ``names`` section. Nothing
    registers from a test file any more, and the static parse skips a file it
    cannot parse, so the entry is stored clean.
    """
    import json

    from tests._fixtures.paths import CHECKOUT_ROOT

    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env.update(
        OTTOPATH=str(CHECKOUT_ROOT / "tests" / "project_broken"),
        OTTO_HOME=str(tmp_path / "home"),
    )
    p = _run(env, argv=_ROOT_HELP)
    assert "test_syntax_error.py" not in p.stderr, p.stderr
    data = json.loads(_cache_file(env).read_text())
    assert data["sections"]["names"]["tainted"] is False


def test_a_rebuild_writes_no_bytecode_into_the_tests_tree(project_env):
    """A root-help rebuild never imports a test file, so it creates no ``tests/__pycache__``.

    With bytecode writing on (a real shell; see
    ``argv_writing_test_file_bytecode``) an import of a test file would create
    ``tests/__pycache__``, moving the mtime of a directory the ``tests`` key
    set stats, and the entry just stored would be stale on arrival. The
    rebuild is triggered by an init-module edit; the control is that it did
    rebuild.
    """
    import shutil

    from tests._fixtures.generated_project import argv_writing_test_file_bytecode

    project, env = project_env
    env = {k: v for k, v in env.items() if k != "PYTHONDONTWRITEBYTECODE"}
    entry = "from otto.cli.main import entry; entry()"
    argv = [*argv_writing_test_file_bytecode(entry), *_ROOT_HELP]

    def root_help() -> None:
        p = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)
        assert p.returncode == 0, p.stderr

    root_help()
    cache = _cache_file(env)
    first = cache.stat().st_mtime_ns
    for pycache in (project / "tests").rglob("__pycache__"):
        shutil.rmtree(pycache)

    init = project / "pylib" / "genproject_instructions.py"
    init.write_text(init.read_text() + "\n# edited\n")
    root_help()  # stale names: rebuilds
    assert cache.stat().st_mtime_ns != first, "the init edit did not rebuild the cache"
    assert not (project / "tests" / "__pycache__").exists(), "the rebuild imported a test file"
    rebuilt = cache.stat().st_mtime_ns

    root_help()
    assert cache.stat().st_mtime_ns == rebuilt, "the rebuild stored an entry it had already staled"


_UNCACHEABLE_INIT = '''\
from otto.inventory import register_inventory_backend
from otto.models import InventoryRecord
from otto.models.base import OttoModel


class UncacheableConfig(OttoModel, frozen=True):
    pass


class Uncacheable:
    """Cannot report freshness: the networked-CMDB case, so no entry can be stored."""

    label = "uncacheable:test"
    supplies = frozenset({"ip"})

    def lookup(self, key):
        return InventoryRecord(ip="10.0.0.1")

    def list_keys(self):
        return ["dut-1"]

    def fingerprint(self):
        return None


register_inventory_backend(
    "uncacheable", config=UncacheableConfig, factory=lambda configured: Uncacheable()
)
'''


@pytest.mark.parametrize("cacheable", [True, False], ids=["cacheable", "uncacheable"])
def test_root_help_never_imports_test_files(tmp_path, cacheable):
    """Root help imports no test file, whether or not a rebuild can be stored.

    With an inventory that cannot report freshness, no cache entry is ever
    written, so EVERY root help and TAB takes the full path; with one that
    can, root help rebuilds. Neither imports a test file (or pytest): names
    come from a static parse, and nothing registers from a test file.
    """
    from tests._fixtures.project_scaffold import make_project

    sentinel = tmp_path / "imported"
    extra = 'libs = ["pylib"]\ninit = ["uninit"]\n'
    if not cacheable:
        extra += '\n[inventory]\nbackend = "uncacheable"\n'
    project = make_project(
        tmp_path / "unrepo",
        name="unrepo",
        version="0.1.0",
        tests=["tests"],
        extra=extra,
        files={
            "pylib/uninit.py": _UNCACHEABLE_INIT,
            "tests/test_top0.py": (
                f"from pathlib import Path\nPath({str(sentinel)!r}).write_text('x')\n"
                "def test_x():\n    pass\n"
            ),
        },
    )
    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env["OTTOPATH"] = str(project)
    env["OTTO_HOME"] = str(tmp_path / "home")

    _run(env, argv=_ROOT_HELP)
    assert not sentinel.exists(), "root help imported a test file"
    if cacheable:
        _cache_file(env)  # the control: this root help did rebuild the cache
    else:
        # The control: the init module loaded and its backend answers, so the
        # absence of a cache is the backend's missing fingerprint, not a broken init.
        lookup = _run(env, argv=["inventory", "lookup", "dut-1"])
        assert "10.0.0.1" in lookup.stdout, lookup.stdout
        assert not list(Path(env["OTTO_HOME"]).rglob(CACHE_FILENAME)), (
            "an inventory without a fingerprint stored a cache entry"
        )


_AUDITED_ENTRY = """\
import sys
seen = []
def hook(event, args):
    if event == "open" and isinstance(args[0], str):
        seen.append(("open", args[0]))
    elif event in ("os.scandir", "os.listdir") and args and isinstance(args[0], str):
        seen.append((event, args[0]))
sys.addaudithook(hook)
from otto.cli.main import entry
try:
    entry()
finally:
    with open({out!r}, "w") as fh:
        fh.write("\\n".join(f"{{e}} {{p}}" for e, p in seen))
"""


def test_a_cold_rebuild_opens_and_lists_nothing_under_the_tests_dirs(project_env, tmp_path):
    """The rebuild does no corpus I/O: test names come only from pytest's collections.

    Root help on a cold home rebuilds every section; not one of them reads a
    test file or lists a tests directory. (Stats are not audited; the tests
    site's cost is pinned in the import-budget tests.)
    """
    project, env = project_env
    seen_file = tmp_path / "audit.txt"
    argv = [sys.executable, "-c", _AUDITED_ENTRY.format(out=str(seen_file)), *_ROOT_HELP]
    p = subprocess.run(argv, env=env, capture_output=True, text=True, check=False)
    assert p.returncode == 0, p.stderr
    _cache_file(env)  # the control: this root help did rebuild the cache
    tests_dir = str(project / "tests")
    under = [line for line in seen_file.read_text().splitlines() if tests_dir in line]
    assert under == [], under[:10]


def _settings_off(env):
    home = Path(env["OTTO_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / "settings.toml").write_text("[cache]\nenabled = false\n")  # scaffold-exempt: user-level


def _file_digests(root):
    import hashlib

    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


def test_the_full_path_keeps_a_workspace_cache_once_the_cache_is_off(project_env):
    """Off bypasses the cache and deletes nothing: the workspace is left byte-for-byte."""
    _project, env = project_env
    _run(env, argv=_ROOT_HELP)
    workspace = _cache_file(env).parent
    (workspace / ".completion_collect.failed").write_text("x")
    before = _file_digests(workspace)

    _settings_off(env)
    _run(env, argv=_ROOT_HELP)

    assert _file_digests(workspace) == before


def test_the_full_path_writes_no_cache_when_off(project_env):
    _project, env = project_env
    _run(env, argv=_ROOT_HELP)  # control: the same run with the cache ON writes one
    _cache_file(env)
    for cache in Path(env["OTTO_HOME"]).rglob("completion_cache.json"):
        cache.unlink()
    _settings_off(env)
    _run(env, argv=_ROOT_HELP)
    assert not list(Path(env["OTTO_HOME"]).rglob("completion_cache.json"))


@pytest.mark.parametrize("enabled", [True, False], ids=["on", "off"])
def test_root_help_without_a_project_keeps_the_project_free_entry_while_the_cache_is_on(
    tmp_path, enabled
):
    """No root on ``OTTOPATH``: root help writes otto's built-in commands to the empty set's
    home, and only there, while the cache is on; with it off it writes nothing."""
    from otto.config.home import workspace_key

    env = {k: v for k, v in os.environ.items() if not is_otto_env_var(k)}
    env["OTTO_HOME"] = str(tmp_path / "home")
    if not enabled:
        _settings_off(env)
    _run(env, argv=_ROOT_HELP)
    written = list(Path(env["OTTO_HOME"]).rglob(CACHE_FILENAME))
    if enabled:
        # <workspace home>/<the install's directory>/completion_cache.json
        assert [p.parent.parent.name for p in written] == [workspace_key([])]
    else:
        assert written == []


def _shim_tab(env):
    """A bash TAB (`otto ho<TAB>`) through the shim's validator, with the names marker backdated.

    Backdating forces the stat pass: a fresh marker would be trusted without looking at
    the key set, which is exactly what this test must not rely on.
    """
    import time

    from otto import _shim_complete as sc

    tab_env = {**env, "_OTTO_COMPLETE": "complete_bash", "COMP_WORDS": "otto ho", "COMP_CWORD": "1"}
    marker = Path(sc.locate_cache(tab_env)).parent / sc.MARKER_FILENAMES["names"]
    if marker.exists():
        old = time.time() - 10 * sc.WINDOW_SECONDS
        os.utime(marker, (old, old))
    return sc.answer_or_reason(tab_env)


@pytest.mark.parametrize("edit", ["create", "change"])
def test_a_settings_edit_is_repaired_by_the_full_path_and_the_next_tab_is_served(project_env, edit):
    """The shim hands over on a settings.toml edit; the full path must make that the LAST time.

    Whatever the shim's stat pass can fail on, the Python stale check must fail on too:
    otherwise `entry` sees a fresh digest, never rewrites the stored triple, and every
    later TAB hands over to the full path.
    """
    _project, env = project_env
    home = Path(env["OTTO_HOME"])
    settings = home / "settings.toml"
    if edit == "change":
        home.mkdir(parents=True, exist_ok=True)
        settings.write_text("[cache]\nenabled = true\n")  # scaffold-exempt: user-level
    _run(env, argv=_ROOT_HELP)
    cache = _cache_file(env)
    assert _shim_tab(env).items is not None  # warm: served

    home.mkdir(parents=True, exist_ok=True)
    settings.write_text("[cache]\nenabled = true\n\n# edited\n")  # scaffold-exempt: user-level
    out = _shim_tab(env)
    assert out.items is None
    assert out.stale is True

    before = cache.stat().st_mtime_ns
    _run(env, argv=_ROOT_HELP)
    assert cache.stat().st_mtime_ns != before, "the full path did not rebuild for a settings edit"
    assert _shim_tab(env).items is not None, "the next TAB was handed over again"


@pytest.mark.parametrize("when", ["before the first write", "after the first write"])
def test_an_unreadable_lab_root_is_served_after_one_rebuild(project_env, tmp_path, when):
    """Cache on, a key path that cannot be stat'ed (ELOOP): one rebuild, then the shim serves.

    The writer stores the key as unreadable, distinct from missing, and the shim
    compares the class it sees now with the stored one. A loop that is still a loop
    is unchanged; reading it as "changed" would hand over every TAB while the full
    path, seeing a fresh digest, never rewrote.
    """
    project, env = project_env
    labs = tmp_path / "loop" / "labs"
    labs.parent.mkdir()
    settings = project / ".otto" / "settings.toml"
    settings.write_text(  # scaffold-exempt: a lab source whose glob root loops
        settings.read_text() + f'\n[[lab.sources]]\nbackend = "json"\npaths = ["{labs}/*.json"]\n'
    )
    if when == "before the first write":
        labs.symlink_to(labs)
    _run(env, argv=_ROOT_HELP)
    if when == "after the first write":
        assert _shim_tab(env).items is not None  # warm, with the root absent
        labs.symlink_to(labs)
        out = _shim_tab(env)
        assert out.items is None, "absent -> unreadable is a change"
        assert out.stale is True
        _run(env, argv=_ROOT_HELP)
    cache = _cache_file(env)
    assert _shim_tab(env).items is not None, "a still-unreadable key must be served"
    before = cache.stat().st_mtime_ns
    _run(env, argv=_ROOT_HELP)
    assert cache.stat().st_mtime_ns == before, "the full path rewrote a valid cache"
    assert _shim_tab(env).items is not None


def test_an_inventory_file_whose_parent_turns_unsearchable_is_served_after_one_rebuild(
    project_env, tmp_path
):
    """A json inventory file, absent, then under a parent it cannot search: one rebuild.

    The shim stats the inventory file and sees absent turn unreadable, a change; the
    full path's digest must see the same change, or it never rewrites and every TAB
    hands over for good.
    """
    if os.geteuid() == 0:
        pytest.skip("root ignores directory modes")
    project, env = project_env
    parent = tmp_path / "inv"
    parent.mkdir()
    settings = project / ".otto" / "settings.toml"
    settings.write_text(  # scaffold-exempt: a json inventory whose file is absent
        settings.read_text()
        + f'\n[inventory]\nbackend = "json"\npath = "{parent / "inventory.json"}"\n'
    )
    _run(env, argv=_ROOT_HELP)
    assert _shim_tab(env).items is not None  # warm, with the file absent
    parent.chmod(0)
    try:
        out = _shim_tab(env)
        assert out.items is None, "absent -> unreadable is a change"
        assert out.stale is True
        cache = _cache_file(env)
        before = cache.stat().st_mtime_ns
        _run(env, argv=_ROOT_HELP)
        assert cache.stat().st_mtime_ns != before, "the full path did not see the change"
        assert _shim_tab(env).items is not None, "the next TAB was handed over again"
        before = cache.stat().st_mtime_ns
        _run(env, argv=_ROOT_HELP)
        assert cache.stat().st_mtime_ns == before, "the full path rewrote a valid cache"
    finally:
        parent.chmod(0o700)


# A cold host enumeration that misses the completion deadline (#744): project1's
# FIRST enumeration in the process never answers, as a cold start under a slow
# tracer may not; any later one is prompt. So a collector that missed the memo
# would enumerate project1 again, in time, and the payload's `hosts` and
# `hosts_by_lab` would disagree. Every other project's enumeration is prompt.
_SLOW_PROJECT1_ENTRY = """\
import threading
import otto.config.completion_cache as cc
real = cc._enumerate_host_summaries
never = threading.Event()
project1_calls = []
def slow_first_project1(project, *args, **kwargs):
    if project.root.name == "project1":
        project1_calls.append(1)
        if len(project1_calls) == 1:
            never.wait()
    return real(project, *args, **kwargs)
cc._enumerate_host_summaries = slow_first_project1
from otto.cli.main import entry
entry()
"""

# The first child's deadline. It is one process-wide env var, so it cannot be
# set per project: project1's first enumeration blocks with no end, and the
# deadline is what ends it, while the healthy project2 (tens of ms on 3.10, a
# few times that under 3.14's coverage tracer) must answer inside the same
# deadline. 5 s gives project2 a margin of 25x or more even under that
# slowdown; the test pays it once, as the wait on project1.
_FIRST_CHILD_DEADLINE = "5"


def _host_tab(env) -> set[str]:
    """``otto host <TAB>`` as bash runs it: the console script, shim first."""
    tab_env = {
        **env,
        "_OTTO_COMPLETE": "complete_bash",
        "COMP_WORDS": "otto host ",
        "COMP_CWORD": "2",
    }
    otto = Path(sys.executable).with_name("otto")
    tab = subprocess.run([str(otto)], env=tab_env, capture_output=True, text=True, check=False)
    assert tab.returncode == 0, tab.stderr
    return set(tab.stdout.split())


def test_a_host_enumeration_past_the_deadline_is_served_on_the_short_ttl_then_recovers(
    tmp_path,
):
    """A deadline answer is served for at most the short TTL; the next rebuild replaces it.

    Stored for the normal TTL (a day for a file lab), one slow cold start left
    ``otto host <TAB>`` offering only ``local`` for a day (#744). Now the drop
    stays in ``host_drops`` for ``otto cache info``, ``hosts`` agrees with
    ``hosts_by_lab`` (one enumeration answers both), every TAB is served from
    the cache, partial, for at most
    :data:`~otto.config.completion_cache.UNFINGERPRINTED_CACHE_TTL_SECONDS`, and
    once that has passed the next rebuild, in time, stores a full answer on the
    normal TTL.
    """
    import json

    import otto.config.completion_cache as cc
    from tests._fixtures.paths import CHECKOUT_ROOT
    from tests.e2e._otto_subprocess import otto_subprocess_env

    project1 = CHECKOUT_ROOT / "tests" / "project1"
    project2 = CHECKOUT_ROOT / "tests" / "project2"
    ottopath = {"OTTOPATH": os.pathsep.join([str(project1), str(project2)])}
    # The recovery legs get the generous child deadline; only the first child probes it.
    env = otto_subprocess_env(xdir=tmp_path, roots=None, extra_env=ottopath)
    first = otto_subprocess_env(
        xdir=tmp_path,
        roots=None,
        extra_env={**ottopath, cc.HOST_SUMMARY_DEADLINE_ENV_VAR: _FIRST_CHILD_DEADLINE},
    )
    p = subprocess.run(
        [sys.executable, "-c", _SLOW_PROJECT1_ENTRY, *_ROOT_HELP],
        env=first,
        capture_output=True,
        text=True,
        check=False,
    )
    assert p.returncode == 0, p.stderr
    cache = _cache_file(env)
    sections = json.loads(cache.read_text())["sections"]
    payload = sections["names"]["payload"]
    bucketed = {host for ids in payload["hosts_by_lab"].values() for host in ids}
    assert set(payload["hosts"]) - {"local"} == bucketed, "one payload, two enumerations"
    assert [(d["where"], d["timed_out"]) for d in payload["host_drops"]] == [
        (str(project1), True)
    ], payload["host_drops"]
    assert {"alt1", "alt2", "alt3"} <= bucketed, "control: the healthy project answered"
    assert "test1" not in bucketed, "control: project1 missed its deadline"
    for name in ("names", "shim"):
        assert sections[name]["tainted"] is False, name
        assert sections[name]["ttl_seconds"] <= cc.UNFINGERPRINTED_CACHE_TTL_SECONDS, name

    assert _shim_tab(env).items is not None, "the shim does not serve the short-TTL answer"
    offered = _host_tab(env)
    assert {"local", "alt1"} <= offered
    assert "test1" not in offered, "control: the TAB was served from the cache"

    # Let the short TTL run out without waiting for it: backdate every entry.
    data = json.loads(cache.read_text())
    for entry in data["sections"].values():
        entry["generated_at"] -= cc.UNFINGERPRINTED_CACHE_TTL_SECONDS + 1
    cache.write_text(json.dumps(data))

    _run(env, argv=_ROOT_HELP)
    sections = json.loads(cache.read_text())["sections"]
    assert sections["names"]["payload"]["host_drops"] == [], "the rebuild did not replace it"
    assert {"test1", "alt1"} <= set(sections["names"]["payload"]["hosts"])
    for name in ("names", "shim"):
        assert sections[name]["ttl_seconds"] == cc.CACHE_TTL_SECONDS, name
    assert _shim_tab(env).items is not None, "the shim does not serve the clean rebuild"
    assert {"local", "test1", "alt1"} <= _host_tab(env)
