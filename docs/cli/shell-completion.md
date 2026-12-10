# Shell completion

*Reference.*

Find out what TAB completes on the `otto` command line, how fast it answers,
and where it stays silent. To install completion in your shell, see
{ref}`enabling-tab-completion`.

## Turning it on

`otto --install-completion` installs completion for your current shell, and
`otto --show-completion` prints the script so you can install it yourself:

```console
$ otto --install-completion
$ source ~/.bash_completions/otto.sh
```

```console
$ otto --show-completion
_otto_completion() {
    local IFS=$'
'
    COMPREPLY=( $( env COMP_WORDS="${COMP_WORDS[*]}" \
                   COMP_CWORD=$COMP_CWORD \
                   _OTTO_COMPLETE=complete_bash $1 ) )
    return 0
}

complete -o default -F _otto_completion otto
```

Never put `otto --install-completion` itself in a startup file: it edits your
`~/.bashrc` each time it runs. Put the `source` line there instead.

## What TAB completes

Besides commands and options, TAB completes the values a static shell script
could not know:

| You type | TAB offers |
| --- | --- |
| `otto --lab <TAB>` | The labs your projects apply to; after a `+`, the next lab |
| `otto -I <TAB>`, `otto -E <TAB>` | The project names otto discovered |
| `otto --holder <TAB>` | The user names the reservation backend knows |
| `otto --log-level deb<TAB>` | `debug` (lower case for a lower-case start) |
| `otto --lab bench host <TAB>` | The host IDs in the lab |
| `otto --lab bench host router1 <TAB>` | The verbs of that host's class |
| `otto --lab bench run <TAB>` | The instructions your projects register |
| `otto test <TAB>` | Test names, by base name, dynamically generated tests included |
| `otto test -m "smoke and not (sl<TAB>"` | Marker names inside the expression |
| `otto --lab bench host dut1 get /var/log/<TAB>` | Paths on the remote host ([below](#remote-path-completion)) |

Completion, like help, offers only what the projects taking part contribute,
as `-l` (or `OTTO_LAB`), `-I` or `-E` decides them; what is left out, and how
to bring it back, is in {ref}`project-scope-help`.

Host verbs complete per host: `otto host <id> <TAB>` offers the verbs of that
host's class (from its `os_type`), whether the cache is warm or cold.

`-m`/`--markers` completes marker names inside an expression from the same
collection test names use: every marker pytest registered (declared in a
config file, by a conftest or by a plugin) or saw applied to a test, plus
otto's own.

## How completion stays fast

Completion is served from a cache in [the workspace home](workspace-home.md),
so a keystroke answered from the cache never runs your init modules or test
code. A TAB that finds the cache missing or out of date runs them once, to
rebuild it, and the TABs after it are fast again. Ordinary commands never read
or rebuild the cache ({doc}`../architecture/subsystems/completion-cache`).

When every file and directory the cache entry depends on is unchanged since it
was written, the `otto` command answers straight from the cache, without
loading otto's CLI. Any TAB that check cannot answer runs the full path
instead. The candidates are the same either way: the fast path is only
faster, never a different or a shorter list.

After a successful check, otto trusts it for 60 seconds, so a burst of TABs
costs one check, and an edit made inside that minute can be missed for at most
that minute. On NFS, the client's attribute cache can delay a change by a few
seconds more. A couple of other small, known gaps between the fast answer and
the full one are listed beside that window on
{doc}`the architecture page <../architecture/subsystems/completion>`.

**Test names** complete one per word, by base name, from what pytest
collected. The first test-name TAB in a workspace waits once for a bounded
collection. After that a TAB answers at once from what pytest last collected,
and changes to your test files are picked up by a background check at most
every ten minutes, or at once by any `otto test` run or listing (see
[Tab-completing names](test/selection.md#tab-completing-names)).
[`otto cache clear`](cache/index.md) drops the cache if it ever goes stale.

When a host source must be asked for its hosts to rebuild the cache, a TAB
waits for it for at most 2 seconds; set `OTTO_COMPLETION_HOST_TIMEOUT` to wait
longer for a source that is slow rather than broken.

These always take the full path: any shell but bash, tunnel IDs, remote paths,
a `tunnel add --hosts` list past its first comma, a value written onto a flag
that takes none (`otto --debug=x <TAB>`), an inventory backend that cannot
report which files it read, a test name or marker for a project whose
test-names cache must first be collected whole (the first time, for instance),
and any entry [`otto cache info`](cache/index.md#info) reports as
`handing over`.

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
  remote paths.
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

## See also

- {ref}`enabling-tab-completion`: installing completion in your shell.
- {doc}`cache/index`: inspecting and clearing the completion cache.
- {doc}`workspace-home`: where the cache files live.
