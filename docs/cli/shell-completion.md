# Shell completion

*Reference.*

What TAB completes on the `otto` command line, and where it stays silent.

Setting it up is in {ref}`enabling-tab-completion`.

After `otto --install-completion`, tab completion covers the dynamic,
otto-specific values a static shell script couldn't know: test and
instruction names, host ids and their per-class verbs, transfer/term
backends, reservation usernames, and `--lab` names, `+`-combined lists
included.  It is served
from a cache in [the workspace home](workspace-home.md), so a keystroke
answered from the cache never runs your init modules or test code. A TAB that
finds the cache missing or out of date runs them once, to rebuild it, and the
TABs after it are fast again; ordinary commands never read or rebuild the
cache ({doc}`../architecture/subsystems/completion-cache`).

Completion, like help, offers only what the projects taking part contribute,
as `-l` (or `OTTO_LAB`), `-I` or `-E` decides them; what is left out, and how
to bring it back, is in {ref}`project-scope-help`.

When every file and directory the entry depends on still stats the same as
when it was written, the `otto` console script answers straight from that
cache, without loading otto's CLI.  Any TAB that check can't answer runs the
full path instead.
The candidates are the same either way: the fast path is only faster, never
a different or a shorter list.

With no project on `OTTOPATH` (unset, or naming no directory), completion
works the same way: the cache then holds otto's own commands, in the
workspace home of an empty `OTTOPATH`.
An otto imported from a zip archive has no module file to check, keeps no
such cache, and every TAB with no project runs the full path.

Every cache also records the code its commands were built from: otto's own
module files and Typer's, by content. After you upgrade, downgrade or edit
either one in place, completion is rebuilt within ten minutes, the most time
that can pass between two checks of that code.

Each install of otto keeps its own caches, so installs that share a home
(a virtual environment per checkout, a copy installed with its own tool, another
otto version) never answer a TAB with
another install's commands ([the workspace home](workspace-home.md)). A directory on `OTTOPATH` that does not
exist is not this case: its TAB runs the full path, which reports the
directory.

`otto test`'s test names complete one per word, by base name, from what
pytest collected, dynamically generated tests included. The first test-name
TAB in a workspace waits once for a bounded collection; after that a TAB
answers at once from what pytest last collected, and changes to your test
files are picked up by a background check at most every ten minutes, or at
once by any `otto test` run or listing (see
[Tab-completing names](test/selection.md#tab-completing-names)).
[`otto cache clear`](cache/index.md) drops the cache if it ever goes stale.

For every other value, after a successful check the script leaves a marker
beside the cache and trusts it for sixty seconds, so a burst of TABs costs
one check; an edit inside that minute can be missed by at most that minute.
On NFS the client's attribute cache can delay a change by a few seconds more.  A couple of other
small, known gaps between the shim's answer and the framework's are listed
next to the window on
{doc}`the architecture page <../architecture/subsystems/completion>`.

What hands over: any shell but bash, tunnel ids, remote paths, a `tunnel add
--hosts` list past its first comma, a value written onto a flag that takes
none (`otto --debug=x <TAB>`), an inventory backend that cannot report
which files it read, a test name or marker for a project whose test-names cache must
first be collected whole (the first time, for instance), and any entry
[`otto cache info`](cache/index.md#info) reports as `handing over`.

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
