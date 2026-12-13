"""The relocation, observed through the real binary.

The discriminator is the same invocation writing to a different place: before
this change it wrote under ``$OTTO_XDIR/.otto/``, after it writes under the
workspace home and leaves the xdir clean.
"""

import pytest

from tests.e2e._otto_subprocess import PROJECT1, run_otto

pytestmark = pytest.mark.hostless


def _run(argv, *, home, xdir, roots=PROJECT1):
    return run_otto(
        argv,
        xdir=xdir,
        roots=None,
        extra_argv_prefix=["-R"],
        extra_env={"OTTOPATH": str(roots), "OTTO_HOME": str(home)},
    )


def _run_root_help(*, home, xdir, roots=PROJECT1):
    """Seed/refresh the cache through root ``--help``, one of the two readers.

    Migrated off ``run --list-instructions`` (spec §4.2): ordinary dispatch no
    longer performs any completion-cache I/O, so an invocation that seeds the
    cache must go through a reader — completion or root help. Root help needs
    the bare ``["--help"]`` argv tail (``ROOT_HELP_ARGV`` is an exact-match
    check against ``sys.argv[1:]``), so this skips ``_run``'s ``-R`` prefix,
    which the reservation gate that root help never reaches doesn't need
    anyway.
    """
    return run_otto(
        ["--help"],
        xdir=xdir,
        roots=None,
        extra_env={"OTTOPATH": str(roots), "OTTO_HOME": str(home)},
    )


class TestCacheLandsInTheWorkspaceHome:
    def test_a_cache_warm_writes_under_the_home_and_leaves_the_xdir_clean(self, tmp_path):
        """Migrated off ``run --list-instructions`` to root ``--help`` (spec §4.2).

        The original premise -- an ordinary subcommand writes the cache -- no
        longer holds: ordinary dispatch performs no completion-cache I/O at
        all. Root help is one of the two remaining readers/writers, so it
        seeds the cache here instead.
        """
        home, xdir = tmp_path / "home", tmp_path / "xdir"
        xdir.mkdir()
        result = _run_root_help(home=home, xdir=xdir)
        assert result.returncode == 0, result.stderr

        caches = list(home.rglob("completion_cache.json"))
        assert caches, f"no cache written under {home}; tree: {list(home.rglob('*'))}"
        # <home>/<workspace key>/<the install's directory>/completion_cache.json
        assert caches[0].parent.parent.parent == home, caches[0]

        assert not (xdir / ".otto").exists(), (
            f"the xdir must stay clean of caches; found {list(xdir.rglob('*'))}"
        )

    def test_one_workspace_keeps_one_cache_however_many_xdirs(self, tmp_path):
        """The deduplication the relocation buys, and could not be tested before.

        The cache's content was always a pure function of the workspace --
        the names digest hashes each project's settings, init modules and lab
        files and nothing else -- but its LOCATION was the xdir, so invoking otto from N
        directories against the same projects maintained N byte-identical caches.
        Keyed by the workspace instead, two xdirs share one cache.

        Not a restatement of the unit tests: those pin the key as a pure
        function, this pins that the running binary actually stores by it.

        Migrated off ``run --list-instructions`` to root ``--help`` (spec
        §4.2): ordinary dispatch no longer writes the cache, so seeding it
        from each xdir now goes through root help, one of the two readers.
        """
        home = tmp_path / "home"
        first, second = tmp_path / "x1", tmp_path / "x2"
        first.mkdir()
        second.mkdir()

        for xdir in (first, second):
            result = _run_root_help(home=home, xdir=xdir)
            assert result.returncode == 0, result.stderr

        caches = sorted(home.rglob("completion_cache.json"))
        assert len(caches) == 1, f"expected one cache for one workspace, got {caches}"
        for xdir in (first, second):
            assert not (xdir / ".otto").exists(), f"{xdir} still holds a cache"
