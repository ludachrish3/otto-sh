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


def _run_tab(*, home, xdir, roots=PROJECT1):
    """Have a TAB build the workspace's sub-caches, and wait for the refresher to let go.

    A TAB is the reader that builds what it misses (ordinary dispatch performs
    no completion-cache I/O at all, spec §4.2). Its bounded build is given room,
    so the records are there when it answers.
    """
    from otto.subcache import BUILD_TIMEOUT_ENV_VAR
    from tests._fixtures.recorded_tab import settle

    env = {"OTTOPATH": str(roots), "OTTO_HOME": str(home)}
    result = run_otto(
        [],
        xdir=xdir,
        roots=None,
        extra_env={
            **env,
            "_OTTO_COMPLETE": "complete_bash",
            "COMP_WORDS": "otto ",
            "COMP_CWORD": "1",
            BUILD_TIMEOUT_ENV_VAR: "60",
        },
    )
    settle(env)
    return result


def _workspaces(home):
    """Each workspace home under *home* that holds a ``registered`` record."""
    return sorted({p.parents[2] for p in home.rglob("registered.json")})


class TestCacheLandsInTheWorkspaceHome:
    def test_a_cache_warm_writes_under_the_home_and_leaves_the_xdir_clean(self, tmp_path):
        """A TAB has its sub-caches built under the workspace home (spec §4.2).

        The original premise -- an ordinary subcommand writes the cache -- no
        longer holds: ordinary dispatch performs no completion-cache I/O at
        all. A TAB is the reader that builds what it misses, so it seeds here.
        """
        home, xdir = tmp_path / "home", tmp_path / "xdir"
        xdir.mkdir()
        result = _run_tab(home=home, xdir=xdir)
        assert result.returncode == 0, result.stderr

        workspaces = _workspaces(home)
        assert workspaces, f"no sub-cache written under {home}; tree: {list(home.rglob('*'))}"
        assert workspaces[0].parent == home, workspaces[0]

        assert not (xdir / ".otto").exists(), (
            f"the xdir must stay clean of caches; found {list(xdir.rglob('*'))}"
        )

    def test_one_workspace_keeps_one_cache_however_many_xdirs(self, tmp_path):
        """The deduplication the relocation buys, and could not be tested before.

        The cache's content was always a pure function of the workspace --
        each record's inputs are each project's settings, init modules and lab
        files and nothing else -- but its LOCATION was the xdir, so invoking otto from N
        directories against the same projects maintained N byte-identical caches.
        Keyed by the workspace instead, two xdirs share one cache.

        Not a restatement of the unit tests: those pin the key as a pure
        function, this pins that the running binary actually stores by it.

        Seeded from each xdir by a TAB (spec §4.2): ordinary dispatch does not
        write the caches.
        """
        home = tmp_path / "home"
        first, second = tmp_path / "x1", tmp_path / "x2"
        first.mkdir()
        second.mkdir()

        for xdir in (first, second):
            result = _run_tab(home=home, xdir=xdir)
            assert result.returncode == 0, result.stderr

        workspaces = _workspaces(home)
        assert len(workspaces) == 1, f"expected one cache for one workspace, got {workspaces}"
        for xdir in (first, second):
            assert not (xdir / ".otto").exists(), f"{xdir} still holds a cache"
