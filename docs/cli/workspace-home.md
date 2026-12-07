# The workspace home

*Reference.*

Find out what otto keeps under `~/.otto`, which parts are safe to delete, and
how to move it. To inspect or clear those caches with a command, see
{doc}`cache/index`.

## Three places named `.otto`

Three directories carry the `.otto` name, and each holds one kind of thing:

| Directory | Holds | Who writes it | Safe to delete |
| --- | --- | --- | --- |
| A project's `.otto/` | **Source configuration**: `settings.toml`, coverage overrides, the schemas `otto init` writes | You, and `otto init` | No. Commit it and share it with your team |
| The xdir, `$OTTO_HOME/otto-xdir/` by default | **Run output**: each run's logs and artifacts ({doc}`output-directories`) | Every run | Yes, but it is your run history |
| A **workspace home** under `$OTTO_HOME` | **Derived state** otto can rebuild: caches | otto | Yes. otto rebuilds what it needs |

## What lives under `~/.otto`

`~/.otto` is otto's user-level home. Set `OTTO_HOME` to move all of it at
once. Inside it, otto keeps one *workspace home* per *workspace*, the set of
project roots your `OTTOPATH` names, so every command against the same projects
shares one directory, wherever you run it from.

```text
~/.otto/
  settings.toml                     # your user settings file
  <hash8>-<slug>/                   # a workspace home
    completion_cache.json
    remote_completion_cache.json
    pycache/                        # bytecode of what otto's pytest sessions import
    pytest-cache/                   # pytest's cache for otto test runs
    env/                            # the orchestration environment, if you made one
  inventory-cache/                  # inventory snapshots
  lab-names/                        # the lab names each jsonnet source last declared
  otto-xdir/                        # the default xdir: run output, not derived state
  tls/                              # a convention, not derived state: see below
```

```console
$ ls -A ~/.otto
26d0f774-acme  otto-xdir  settings.toml
```

## How a workspace home is named

`<hash8>` is the first eight hex digits of a SHA-256 over the workspace's
resolved paths, so two different workspaces never share a directory, even when
their directories share names. `<slug>` is the directories' base names joined
with `-` and normalized, cut to 40 characters, so you can tell which workspace
a directory belongs to at a glance.

`otto cache info` names the workspace you are in:

```console
$ otto cache info
cache: on (default)
home: /home/you/.otto (default)
╭───────────────┬────────────┬───────────┬──────┬───────────────╮
│ key           │ cache size │ cache age │ env? │ extra entries │
├───────────────┼────────────┼───────────┼──────┼───────────────┤
│ 26d0f774-acme │    185.4KB │        0s │      │             0 │
╰───────────────┴────────────┴───────────┴──────┴───────────────╯
1 workspace(s), 185.4KB total, 0 older than 60d
this workspace: 26d0f774-acme
...
```

Every distinct `OTTOPATH` set gets its own workspace home, and otto never
removes one by itself, so the home grows as you work with new combinations of
projects. [`otto cache`](cache/index.md) is how you inspect, clear and bound
that growth.

## What each part is for

**The completion caches.** `completion_cache.json` and
`remote_completion_cache.json` hold what TAB completion offers, so a keystroke
does not have to load your projects ({doc}`shell-completion`).

**`pycache/` and `pytest-cache/`.** These keep otto's pytest sessions from
writing into your project. Every pytest session otto starts (a run, a listing,
a dry run, or the background collection behind a TAB) writes the bytecode of
what it imports under `pycache/`, unless you set `PYTHONPYCACHEPREFIX`, which
otto then uses instead. A run keeps pytest's cache in `pytest-cache/` rather
than in a `.pytest_cache/` in pytest's root directory.

That covers the pytest sessions, not everything `otto test` touches. Your
project's init modules, which otto imports when it starts, compile into a
`__pycache__` beside themselves as any Python module does, unless you set
`PYTHONPYCACHEPREFIX`. A run's output goes to the xdir
([Output directories](output-directories.md)).

**`env/`.** The virtual environment `otto env create` builds for this
workspace ({doc}`env/index`). `otto cache` never removes it.

## What is safe to delete

Everything in a workspace home except `env/` is derived, so you can delete it
at any time; otto rebuilds what it needs on the next run, at the cost of a
slower first command.

```console
$ otto cache clear
removed /home/you/.otto/26d0f774-acme/completion_cache.json
removed /home/you/.otto/26d0f774-acme/completion_cache.names.ok
```

Two things under the home are not derived state:

- **`otto-xdir/`** holds your runs' logs and artifacts. No `otto cache`
  command and no environment rebuild touches it (a workspace home's name
  starts with eight hex digits, so it can never be `otto-xdir`). Only
  `--log-days` retention prunes it, from inside.
- **`tls/`** is never created or rebuilt by otto. It is the conventional
  per-user place for the `tls_cert` and `tls_key` a committed `[monitor]` table
  points at (see {doc}`monitor/serving`). Those settings spell the path
  `~/.otto/tls/` literally, so they follow `$HOME`: setting `OTTO_HOME` moves
  otto's derived state and leaves them where they were.

## Moving the home

Set `OTTO_HOME` to put otto's home somewhere else, for example on a local disk
when your home directory is on a network filesystem:

```console
$ export OTTO_HOME=/scratch/$USER/otto
```

An empty `OTTO_HOME` counts as unset. What keeping this home on a network
filesystem costs is measured in {doc}`../architecture/startup-performance`.

```{tip}
Older versions of otto kept the completion caches under `$OTTO_XDIR/.otto/`,
one copy per directory you ran otto from. Nothing reads those files any more:
delete any stale `completion_cache.json` and `remote_completion_cache.json`
you find there.
```

## See also

- {doc}`cache/index`: inspect, clear and prune the workspace homes.
- {doc}`output-directories`: the layout of the xdir.
- {doc}`environment-variables`: `OTTO_HOME`, `OTTOPATH` and the rest.
