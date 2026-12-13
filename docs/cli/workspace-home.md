# The workspace home

*Reference.*

Where otto keeps the state it derives and can rebuild: the workspace home under `~/.otto`.

Three directories carry the `.otto` name, and each holds exactly one kind of
thing:

- a project's `.otto/` holds **source config** — `settings.toml`, coverage
  overrides, the schemas `otto init` scaffolds.  Committed, shared by the team.
- the xdir holds **run outputs** — the per-invocation
  {doc}`output directories <output-directories>`; by default
  `$OTTO_HOME/otto-xdir/`.
- the **workspace home** holds everything otto derived and can rebuild.

The third is otto's user-level home (`~/.otto`, relocatable wholesale with
`OTTO_HOME`), sharded by *workspace* — the normalized `OTTOPATH` set — so
one directory serves every invocation against the same projects, from wherever
you run them:

```text
~/.otto/
  <hash8>-<slug>/                   # the workspace home
    install-<hash8>/                # one per install of otto that used this workspace
      completion_cache.json
      remote_completion_cache.json
    pycache/                        # bytecode of what otto's pytest sessions import
    pytest-cache/                   # pytest's cache for otto test runs
  otto-xdir/                        # the default xdir: run outputs, not derived state
  tls/                              # a convention, not derived state — see below
```

`<hash8>` is the first eight hex digits of a SHA-256 over the workspace's
resolved paths, so two different workspaces never share a directory, even
when their directories share basenames. `<slug>` is those basenames joined
with `-` and normalized, cut to 40 characters.

Each install of otto keeps its completion caches in its own `install-<hash8>/`
directory, the hash taken over the directory otto is imported from, the venv
(`sys.prefix`) and the Python version. Two checkouts with a virtual environment each,
a copy installed with its own tool and another otto version can share one home: each completes from what
it wrote itself, and none rebuilds the others' caches. An install's directory is
written the first time that install completes in the workspace, and goes with its
cache files under [`otto cache`](cache/index.md).

`pycache/` and `pytest-cache/` exist so that otto's pytest sessions write
nothing into your project: every pytest session otto starts (a run, a listing, a
dry run, or the background collection behind a TAB) writes the bytecode of
what it imports under `pycache/` (unless you set `PYTHONPYCACHEPREFIX`, which
otto uses instead), and a run keeps pytest's cache in `pytest-cache/` rather
than a `.pytest_cache/` in pytest's rootdir. That covers the sessions, not
all of `otto test`: your project's init modules, which otto imports when it
starts, compile into a `__pycache__` beside themselves as any Python module
does, unless you set `PYTHONPYCACHEPREFIX`; and a run's output directory is
in the xdir, `$OTTO_HOME/otto-xdir` unless you choose another
([Output directories](output-directories.md)).

Everything under a workspace home is derived, so the whole directory is
disposable — delete it and otto rebuilds what it needs on the next run.
`OTTO_HOME` moves all of it at once.

Two things under the home are not derived state: `otto-xdir/` and `tls/`
(below). `otto-xdir/` holds your runs' logs and artifacts. No `otto cache`
command and no environment rebuild touches it (a workspace key starts with eight hex digits, so it can
never be `otto-xdir`); only `--log-days` retention prunes it, inside itself.

Nothing here shrinks on its own: every distinct `OTTOPATH` set gets its
own workspace directory, and none is ever removed automatically.
[`otto cache`](cache/index.md) is how you inspect, clear, and bound that
growth — see {doc}`../architecture/startup-performance` for what it costs to keep this
home on a network filesystem instead of local disk.

`tls/` is the other exception, and on both counts.  otto never creates it and never
rebuilds it: it is the conventional per-user location a committed
`[monitor]` table points its `tls_cert` / `tls_key` at (see
{doc}`monitor/serving`).  Those settings spell the path `~/.otto/tls/`
literally, so they follow `$HOME` — setting `OTTO_HOME` relocates otto's
derived state and leaves them where they were.

```{note}
The completion caches used to live under `$OTTO_XDIR/.otto/`, one copy per
directory you invoked otto from.  There is no migration, because a cache is
rebuilt on demand: stale `$OTTO_XDIR/.otto/completion_cache.json` and
`remote_completion_cache.json` files have no remaining reader and may be
deleted by hand.
```
