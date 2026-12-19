# Shell completion

*Reference.*

What TAB completes on the `otto` command line, and where it stays silent.

Setting it up is in {ref}`enabling-tab-completion`.

After `otto --install-completion`, tab completion covers the dynamic,
otto-specific values a static shell script couldn't know: test and
instruction names, host ids and their per-class verbs, transfer/term
backends, reservation usernames, and `--lab` names, `+`-combined lists
included. It is served from a cache in
[the workspace home](workspace-home.md), so a keystroke the cache answers
never runs your init modules or test code and never waits for the cache to be
brought up to date:
a TAB answers from what the cache holds, and a background process checks it
and rebuilds what changed for the TABs after it
({doc}`../architecture/subsystems/completion-cache`).

Completion, like help, offers only what the projects taking part contribute,
as `-l` (or `OTTO_LAB`), `-I` or `-E` decides them; what is left out, and how
to bring it back, is in {ref}`project-scope-help`.

In bash, the `otto` console script answers straight from the cache, without
loading otto's CLI. Any TAB it does not model runs the full path instead.
The candidates are the same either way: the fast path is only faster, never
a different or a shorter list.

`otto test`'s test names complete one per word, by base name, from what
pytest collected, dynamically generated tests included
([Tab-completing names](test/selection.md#tab-completing-names)).

What takes the full path: any shell but bash, tunnel ids, remote paths, a
`tunnel add --hosts` list past its first comma, a value written onto a flag
that takes none (`otto --debug=x <TAB>`), stacked short flags, and every
TAB while [the cache is off](cache/index.md#turning-the-cache-off).

## How soon a change shows up

A TAB answers from what the cache last recorded, and the cache notices a
change only when it next checks:

- **Commands, instructions, options, labs and hosts:** a change to a file
  they come from (a `settings.toml`, an init module or anything it imports,
  a lab file) shows up within about a minute, plus one TAB. The cache
  checks at most once a minute, counted from its last check, not from your
  edit: the first TAB after that minute still offers the old values and
  starts a check in the background; the TABs after the check offer the new
  ones.
- **Test names and markers:** a test you add, edit or delete shows up within
  about ten minutes, or at once after an `otto test` run or listing. An edit
  to `pytest.ini`, `pyproject.toml` or another pytest config file is picked up
  on the same ten-minute check.
- **The first TAB in a new workspace** waits a couple of seconds while the
  cache is built (up to 17 seconds for test names). If your init modules are
  slow to import it can answer nothing; press TAB again.
- **Hosts from a slow or networked source** are asked for again every five
  minutes, in the background.
- **Everything is rebuilt at least once a day**, whatever changed.

[`otto cache info`](cache/index.md#info) shows, for each part of the cache,
when it was last checked, what last made it rebuild, and any background
build that failed. [`otto cache clear`](cache/index.md#clear) drops the
cache; the next TABs build it again. The rare changes the cache cannot see
until its daily rebuild, and why, are on
{doc}`the cache's architecture page <../architecture/subsystems/completion-cache>`
("What it can miss, and for how long").

## Markers and host verbs

`-m`/`--markers` completes marker names inside an expression (`smoke and not
(sl<TAB>`), from the same collection test names use: every marker pytest
registered (declared in a config file, by a conftest or a plugin) or saw
applied to a test, plus otto's own.

Host verbs complete per host: `otto host <id> <TAB>` offers the verbs of that
host's class (from its `os_type`), warm or cold.

## Remote path completion

`otto host <HOST_ID> get` completes its source paths **on the remote host**,
and `otto host <HOST_ID> put` completes its destination the same way —
directories only, because that is the only thing a destination can be.  Every
other path on those commands is local, and your shell completes it as usual.

```console
$ otto --lab my_lab host dut1 get /var/log/<TAB>
/var/log/dmesg  /var/log/journal/  /var/log/syslog
```

Directories come back with a trailing `/`, so the next TAB descends into them.
Dotfiles appear only once the fragment you typed itself starts with `.` (the
usual shell convention), and a TAB with nothing typed lists the remote home
directory.  Completion resolves the same host the command would, honouring
`--hop` and `--term`, so it needs a lab selected (`--lab` or `OTTO_LAB`) just
like the command does.

Remote completion is narrow, and where it can't answer it stays
**silent** — a TAB never prints an error onto your prompt.  It offers nothing
when:

- **the host isn't reached over SSH.**  Serial and telnet hosts complete no
  remote paths in this release.
- **you don't hold the lab's reservations.**  The same required-resource set
  the command itself checks is verified *before* any host is contacted, and
  `-R` / `--skip-reservation-check` does **not** bypass it.  See
  {doc}`reservation/index`.
- **the listing didn't come back in time.**  The remote `ls` runs under a hard
  two-second budget; a slow or wedged host costs you the suggestions, not your
  prompt.
- **the directory can't be listed** — it doesn't exist, or you can't read it.
  A failed listing is never remembered, so fixing the cause and pressing TAB
  again asks the host afresh.

Two short-lived caches keep repeated TABs quick: a directory listing is reused
for 45 seconds per host and directory, and the reservation answer for up to
two minutes — less when a booking of yours starts or ends sooner, since
crossing a booking edge invalidates it immediately (see
[Reservation times](reservation/windows.md)).
Both live in `remote_completion_cache.json` in [the workspace
home](workspace-home.md), beside the main completion cache, and
[`otto cache clear`](cache/index.md) deletes both files.

The cached reservation answer is read by tab completion and by nothing else —
see {doc}`reservation/windows` for what the booking times every backend
reports are used for.
