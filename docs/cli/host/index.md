# otto host

*Reference.*

Run commands, move files, open a shell and use a host's capabilities from the
command line, without writing a test or an instruction. To define a host in
`lab.json`, see {doc}`../../configuration/lab-config`. The rules and
walkthroughs for `otto host` are under `otto host` in {doc}`../topics`.

```{raw} html
:file: ../../_static/generated/termynal/help-host.html
```
## Syntax

The host ID comes before the subcommand, so all host-level options apply to every
action:

```text
otto host <host_id> <command> [ARGS...] [OPTIONS]
```

```text
otto host <HOST_ID> exec [--sudo] [--timeout SECS] [--user NAME] [--terminal | --no-terminal] "COMMAND"
otto host <HOST_ID> put [--mode TEXT] [--user NAME] [-r] [--concurrent | --no-concurrent] <SRC...> <DEST>
otto host <HOST_ID> get [--user NAME] [-r] [--concurrent | --no-concurrent] <SRC...> <DEST>
otto host <HOST_ID> login [--user NAME] [--force]
otto host <HOST_ID> logout
otto host <HOST_ID> reboot [--hard] [--wait] [--timeout SECS] [--down-timeout SECS] [--poll-interval SECS]
otto host <HOST_ID> install [--stage-only]
otto host <HOST_ID> power [STATE]
otto host <HOST_ID> ls [PATH] [--all]
otto host <HOST_ID> describe [--depth N]
```

The target is **scoped** ({ref}`project-scope-hosts`): `otto host <id>` on a
lab host this run's projects do not target prints the refusal and exits 1,
before any connection and under `--dry-run` too.  Its help is the refusal as
well: `otto host test3 --help`, a bare `otto host test3` and `otto host test3
exec --help` print that one line and no menu, and exit 1.  A verb that opts
out of scoping ({ref}`extending-cli-scope`) is the exception: it runs on such
a host, its `--help` prints, and that host's menu lists only those verbs.  An
id no host has prints `No host with ID`, and the "Available hosts" listing
under it names only the hosts the run may target.  `otto host local` always
resolves.

A `--hop` is **not** scoped: it may be any host in the loaded lab, because a
host reached as a hop needs only lab membership.  An unknown hop lists every
host in the lab.

Reservations follow the hosts you name, not the scope.  A `--hop` outside your
project's fleet has its own element- and host-level identifiers checked before
the command runs, on top of the fleet's, so hopping through a host still means
holding the hop ({doc}`../reservation/index`).

## The host verb model

Every `otto host` action is a **verb** on the host, backed by an
`@cli_exposed` host method. `exec`, `put`, `get` and `login` are the ones
every host class carries; anything else is a **capability verb**, scoped to the
host's class, so `otto host <host_id> --help` lists exactly what the chosen host
supports and nothing more.

See {doc}`capabilities/index` for the capability families and which host types
expose them, {doc}`netcat` and {doc}`connections` for transport, and
{doc}`../../configuration/host-options` for per-host tuning. Authoring a verb of
your own is {doc}`../../extend/cli-exposed-verbs`.

### Persistent and stateless verbs

The host API splits between the CLI's `exec` and the Python-only `run`:

- **`exec`** — one command on a shell session apart from `run`'s, whose
  changes reach no later command ({doc}`exec`).
  `run`, the persistent-session verb, is Python-only: a CLI invocation ends,
  so a session it kept would end with it.
- **`put`** / **`get`** — files up and down ({doc}`put`, {doc}`get`).

(host-exec-as)=
### Who a command runs as

Both verbs take `user=`, and what it does is a question about the *family*,
not the verb: unix switches the session to the named user, containers
`chown` (files already landed, or the channel opened as that user), and
embedded and local refuse. {doc}`families` is the authority for exactly
which family does what — this page does not restate its cells. What a
command's result means on each family is on {ref}`Command contracts <command-contracts>`.

`exec` additionally inherits an enclosing `as_user()`'s identity ambiently,
when called from Python with no explicit `user=` of its own.

## Subcommands

| Subcommand | Description |
| ---------- | ----------- |
| `exec` | Execute one command on the host |
| `describe` | Show the host's id, kind, address, transports and products, contacting no host ({ref}`host-describe`) |
| `put` | Upload local files to the host |
| `get` | Download files from the host |
| `login` | Open an interactive shell session on the host |
| `logout` | Reset a serial console to its login prompt (console hosts only; {ref}`host-logout`) |
| `reboot` | Reboot the host (soft or hard power-cycle) |
| `shutdown` | Power off the host from its own shell |
| `power` | Turn the host on/off or toggle (requires a power controller) |
| `stage` | Stage products onto the host without installing |
| `install` | Stage then install products |
| `uninstall` | Uninstall products |
| `is-installed` | Print `True` if all products are installed, else `False`; `False` on a host with no products (exit 0 if `True`, 1 if `False`, see {ref}`exit codes <host-exit-codes>`) |
| `is-uninstalled` | Print `True` if no product is installed, else `False`; `True` on a host with no products. A partly installed host is neither installed nor uninstalled, so `is-installed` and `is-uninstalled` both print `False` for it (exit 0 if `True`, 1 if `False`) |
| `cleanup` | Uninstall products, remove their coverage data, then remove dev tools, the files staged for products and tools, and toolchain tools |
| `is-clean` | Print `True` if no product, coverage data, dev tool, staged file, or toolchain tool is present, else `False` (exit 0 if `True`, 1 if `False`) |
| `remove-coverage-dirs` | Remove each instrumented product's `.gcda` counters and the directories they leave empty ({ref}`the coverage lifecycle <cov-dir-lifecycle>`) |
| `coverage-dirs-clean` | Print `True` if no instrumented product has a counter or an empty coverage directory left, else `False` (exit 0 if `True`, 1 if `False`) |
| `remove-staged-files` | Remove the file each product and dev tool staged, then each declared `stage_dir` that is empty ({ref}`the staged-file lifecycle <staged-file-lifecycle>`) |
| `staged-files-absent` | Print `True` if every staged file `cleanup` removes is gone, else `False`; an empty directory does not count (exit 0 if `True`, 1 if `False`) |
| `get-logs` | Retrieve product and debug logs into `logs/<host_id>/` ({ref}`the run tree <run-tree>`) |
| `get-product-logs` | Retrieve each product's logs, and its own `debug_log_globs`, into `logs/<host_id>/<product>/` |
| `get-debug-logs` | Fetch the host's `debug_log_globs` into `logs/<host_id>/debug/` |
| `install-tools` | Install the host's dev tools, and its toolchain tools with `--toolchain` |
| `install-dev-tools` | Stage then install every dev tool attached to the host |
| `uninstall-dev-tools` | Remove every dev tool attached to the host (best-effort) |
| `install-toolchain-tools` | Put each declared toolchain tool, renamed and chowned |
| `remove-toolchain-tools` | Remove every declared toolchain tool from the host |
| `exists` | Print `True` if a path exists on the host, else `False` (exit 0 if `True`, 1 if `False`) |
| `ls` | List directory contents on the host |
| `glob` | Expand a pattern on the host and print the matching paths |
| `mkdir` | Create a directory on the host |
| `rm` | Remove a path on the host |
| `cp` | Copy a path on the host |
| `mv` | Move/rename a path on the host |
| `read-file` | Print a file's text contents |
| `write-file` | Write text to a file on the host |
| `probe` | Measure the host's userland capabilities and its protocols, declared values included, and print one pin to paste; exit 3 when the lab data declares something that cannot work on the host ({ref}`probe-exit-code`). Run it once per Unix host, BusyBox included, while setting up a lab ({ref}`probing-hosts`) |
| `impair` | Add delay, packet loss or another impairment to one interface of the host ({doc}`capabilities/impairments`) |
| `repair` | Clear otto's impairments on the host's interfaces, whoever placed them ([Clear impairments](capabilities/impairments.md#clear-impairments)) |
| `impairments` | List otto's network impairments on the host's interfaces, whoever placed them ([List them](capabilities/impairments.md#list-them)) |
| `forget-key` | Remove the host's SSH host-key entries so the next connection records its new key ({ref}`forget-key`) |

## Listing hosts

To see which host IDs this run may target, show the lab at depth 1
({ref}`lab-show`):

```bash
otto lab show my_lab --depth 1
```

It lists each host in scope ({ref}`project-scope-hosts`) with its kind, and the
built-in `local` host.

(host-describe)=

## Describing one host

```text
otto host <HOST_ID> describe [--depth N]
```

`describe` shows one host's details: the block `otto lab show` draws for that
host, on its own, in a panel. It contacts no host, so it needs no
reservation, and `otto -n host <HOST_ID> describe` prints the same panel.
`--depth` opens the same levels as `otto lab show --depth`: `1` is the id and
kind, `2` adds the address, transports and products, and `0`, the default,
opens every level. Here is the same host at depth 1 and in full, from the
example lab on {doc}`../lab/index`:

```{raw} html
:file: ../../_static/generated/termynal/host-describe-depth-1.html
```

```{raw} html
:file: ../../_static/generated/termynal/host-describe.html
```

`describe` does not say how otto reaches the host through the rest of the lab;
`otto lab show --graph` draws that ({ref}`lab-show-graph`). Because it opens
no connection, `--probe` with `describe` is a usage error (exit 2):
`describe contacts no host; --probe has nothing to check`.

In Python, `await host.describe()` returns a
`HostOverview` record (`otto.host.host`), whose fields hold the same details.
`rich.print()` of it draws the panel above.

## Tab completion

Host ids tab-complete from the loaded lab, including the built-in `local`
host:

```{raw} html
:file: ../../_static/generated/termynal/complete-host-ids.html
```

Once a host id is typed, the verb candidates narrow to that host's class —
only the verbs the chosen host actually supports:

```{raw} html
:file: ../../_static/generated/termynal/complete-host-verbs.html
```

`--user` completes to the logins the host's record declares, filtered to
what the verb accepts: `exec`, `login`, `probe`, `get` and `put` offer every
login (`exec` and `login` replay proxy hops; `get` and `put` elevate to reach
root or a login with no direct credential), and `--term` drops credentials
scoped to a different protocol;
credentials with no protocol scope are always offered. A host family that
refuses `--user` offers nothing. Only login names reach the completion
cache — never passwords.

See {doc}`../../architecture/subsystems/hosts` for how completion is
synthesized from the same class-scoped mechanism as the verbs themselves.
## Host-level options

| Option | Description |
| ------ | ----------- |
| `HOST_ID` (argument) | Host ID to operate on (`otto lab show --depth 1` lists them) |
| `--hop HOST_ID` | Route through an intermediate SSH hop host |
| `--term TYPE` | Override the terminal protocol for this session |
| `--transfer TYPE` | Override the file transfer protocol for this session |

A project can add flags to host commands. A host command offers the flags of
every options class that covers it, after its own, and they come after the
command: `otto host router1 install --debug-level 3`
({doc}`../../setup/options-classes` shows the class). The flags above are
the host group's own, parsed before the command, and no registered field is
refused for spelling them. The flags are validated before the command runs,
so a bad value is a usage error (exit 2), and TAB offers the ones that apply
to the host's class. Which classes cover which host command is
[Naming commands](../../setup/options-advanced.md#naming-commands).

## Dry run

Like all otto commands, `--dry-run` (or `-n`) previews what would happen without
executing commands or transferring files:

```bash
otto --lab my_lab --dry-run host router1 exec "make install"
```

Add `--probe` to also learn whether the host is up before committing to a real
run.  That opens a connection and nothing else — no command is issued over it,
and an unreachable host is reported rather than treated as a failure.  See
{ref}`dry-run-probe` for the full rules.

A host command's registered option flags are validated under `-n` and shown in
the dry-run block, a secret field masked
([an example](../dry-run.md#commands-build-and-show-their-options)).

(host-exit-codes)=
## Exit codes

Every `otto host <name> <verb>` invocation derives its exit code from the
verb's returned {class}`~otto.result.Result` family, via `Result.exit_code`.
Command results are ssh-like: the shell's retcode when the command ran,
255 when it never ran.  (`exec` only — see
[Persistent and stateless verbs](#persistent-and-stateless-verbs) above.)
{ref}`The exec contract page <command-contract-exec>` says on which kinds of host
and routes this exit code, the command's output and its timeout hold, and the
declared exceptions.

| Situation | Exit code |
| --- | --- |
| Verb succeeded (incl. `Status.Skipped`) | 0 |
| `exec`: the command failed | that command's shell retcode (ssh-like: `exec 'exit 42'` exits 42) |
| `exec`: the command never returned one (a timeout, a dropped connection) | 255 (matches ssh's convention) |
| Any other verb: `Status.Failed` | 1 |
| Any other verb: `Status.Error` | 2 (note: Click also uses 2 for CLI usage errors) |
| Any other verb: `Status.Unstable` | 3 |
| Verb refused its own arguments ({class}`~otto.errors.InvalidOptionError`) | 2 |
| Predicate verb returned `False` | 1 |

The predicate verbs (`exists`, `is-installed`, `is-uninstalled`, `is-clean`)
return a plain `True` or `False`, not a `Result`: the CLI prints the value and
exits 0 for `True`, 1 for `False`, so a script may test either. Custom verbs
on third-party host classes that return a `bool` behave the same way; other
plain values print and exit 0.

## Beyond the CLI

Every verb here is a method on {class}`~otto.host.host.BaseHost` first (see
{doc}`../../api/host/index`) — calling
them from an instruction or a test is shown under *From Python* on {doc}`exec`
and {doc}`put`.
Hosts are also otto's most extensible area: register new connection or transfer
backends ({doc}`../../extend/extending-backends`) and bring up embedded
targets otto doesn't ship support for
({doc}`../../extend/extending-embedded`). The registry machinery behind every
seam is described in
{doc}`../../architecture/subsystems/extension-points`.

```{toctree}
:caption: Subcommands
:hidden:

exec
put
get
login
```
