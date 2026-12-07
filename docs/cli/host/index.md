# otto host

*Reference.*

Run a command, move files, open a shell or use any other capability of one lab
host from the command line, without writing a test or an instruction. To
define a host in `lab.json`, see {doc}`../../configuration/lab-config`; the
walkthroughs for `otto host` are listed under `otto host` in {doc}`../topics`.

```{raw} html
:file: ../../_static/generated/termynal/help-host.html
```

## Synopsis

```text
Usage: otto host [OPTIONS] [host_id] COMMAND [ARGS]...
```

The host ID comes first and the command, called a *verb*, comes after it. The
host-level options go before the verb, and the verb's own options and arguments
go after it:

```text
otto [GLOBAL OPTIONS] host [--hop ID] [--term TYPE] [--transfer TYPE] HOST_ID VERB [VERB OPTIONS] [ARGS]
otto [GLOBAL OPTIONS] host --list-hosts
```

A few typical calls:

```console
$ otto --lab bench1 host router1 exec "uname -a"
$ otto --lab bench1 host router1 put ./firmware.bin /tmp
$ otto --lab bench1 host router1 get /var/log/syslog ./logs
$ otto --lab bench1 host router1 login
$ otto --lab bench1 host --hop jumpbox router1 exec "ip addr"
```

`otto host` with no host ID, or a host ID with no verb, prints the help and
exits 0.

## Host-level options

These options belong to the `otto host` group, so they apply to whichever verb
follows. They match `otto host --help`:

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `HOST_ID` (argument) | text | none | The host to act on. It must be a host in this run's scope; see [Which hosts you can name](#which-hosts-you-can-name) and `--list-hosts`. |
| `--hop ID` | text | the host's own `hop` | Reach the target through this host as an SSH jump host. Any host in the loaded lab may be the hop, in scope or not. See {doc}`connections`. |
| `--term TYPE` | text | the host's `term` | Use this terminal protocol for this invocation only. The value must be in the host's `valid_terms`. See {doc}`connections`. |
| `--transfer TYPE` | text | the host's `transfer` | Use this file transfer protocol for this invocation only. The value must be in the host's `valid_transfers`. See {doc}`connections`. |
| `--list-hosts` | flag | off | Print the host IDs this run may target, then exit. |
| `-h`, `--help` | flag | off | Print the help and exit. |

`--list-hosts` needs a lab (`--lab` or `OTTO_LAB`), and it prints the same
listing as the top-level `otto --list-hosts`:

```console
$ otto --lab example_lab host --list-hosts
• example-device
• local
```

### Flags that a project adds

A project can add flags of its own to host verbs through an options class. A
verb offers the flags of every options class that covers it, after its own
options, and they go after the verb:

```console
$ otto --lab bench1 host router1 install --debug-level 3
```

{doc}`../../setup/options-classes` shows how to write the class, and
[Naming commands](../../setup/options-advanced.md#naming-commands) says which
classes cover which host verb. The flags in the table above belong to the
`otto host` group and are parsed before the verb, so no options class is
refused for using the same name. Project flags are validated before the verb
runs: a bad value is a usage error (exit 2), and pressing TAB offers only the
flags that apply to the chosen host's class.

## The verb model

Every verb is a method of the host's Python class that is marked as exposed on
the command line (`@cli_exposed`). The verbs you see therefore depend on the
host: `otto host <id> --help` lists exactly the verbs that host's class has,
and TAB completion offers the same list. Without a lab, or for an ID otto
cannot resolve, the help lists every verb of every registered host class.

To write a verb of your own, see {doc}`../../extend/cli-exposed-verbs`.

### Persistent and stateless verbs

A host keeps one persistent shell session for Python's `host.run(...)`, where
a `cd` or an exported variable carries over to the next command. The command
line has no use for that session, because each `otto host` invocation ends when
its verb returns. So the CLI offers the stateless verbs:

- **`exec`** runs one command on a session apart from `run`'s, and nothing it
  changes reaches a later command ({doc}`exec`).
- **`put`** and **`get`** move files up to and down from the host ({doc}`put`,
  {doc}`get`).

`run` itself is available only from Python.

(host-exec-as)=
### Who a command runs as

`exec`, `put` and `get` take `--user NAME`, and what it does depends on the
host's *family* (unix, embedded, container or local), not on the verb. A unix
host switches its session to that user, a container uses `docker exec -u` or a
`chown` on the files that landed, and embedded and local hosts refuse.
{doc}`families` is the complete, generated table of what each family does with
each verb. What a command's result means on each family is on
{ref}`Command contracts <command-contracts>`.

From Python, `exec` with no `user=` of its own also inherits the identity of an
enclosing `async with host.as_user(...)` block.

## Verbs

The table lists every verb otto ships, with the page that documents it. A
check mark in a class column means that class's `--help` lists the verb.
Being listed is not a promise that the call succeeds: a verb the family cannot
carry out reports `host '<id>' does not support '<verb>': ...` and exits 1
(for example `login` and `shutdown` on the `local` host).

| Verb | What it does | Unix | Local | Embedded, Zephyr | Container | Documented on |
| ---- | ------------ | :--: | :---: | :--------------: | :-------: | ------------- |
| `exec` | Run one command and exit with its status | ✓ | ✓ | ✓ | ✓ | {doc}`exec` |
| `put` | Upload local files to the host | ✓ | ✓ | ✓ | ✓ | {doc}`put` |
| `get` | Download files from the host | ✓ | ✓ | ✓ | ✓ | {doc}`get` |
| `login` | Open an interactive shell | ✓ | ✓ | ✓ | ✓ | {doc}`login` |
| `logout` | Reset a serial console to its `login:` prompt | ✓ | ✓ | ✓ | ✓ | {ref}`host-logout` |
| `forget-key` | Remove the host's SSH host-key entries | ✓ | | | | {ref}`forget-key` |
| `probe` | Report userland capabilities and survey protocols | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/userland`, {doc}`capabilities/protocols` |
| `power` | Power on, off or toggle through a power controller | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/power` |
| `reboot` | Reboot, soft or hard, and optionally wait | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/power` |
| `shutdown` | Power off from the host's own shell | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/power` |
| `stage` | Stage every product without installing | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `install` | Stage, then install products in waves | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `uninstall` | Fetch product logs, uninstall, fetch debug logs | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `cleanup` | Uninstall, then remove coverage data, dev tools, staged files and toolchain tools | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `is-installed` | Print `True` when every product is installed | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `is-uninstalled` | Print `True` when no product is installed | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `is-clean` | Print `True` when nothing `cleanup` removes is left | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `remove-coverage-dirs` | Remove `.gcda` counters and the directories they leave empty | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `coverage-dirs-clean` | Print `True` when no counter or empty coverage directory is left | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `remove-staged-files` | Remove the files products and dev tools staged | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `staged-files-absent` | Print `True` when every staged file is gone | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `get-logs` | Fetch product logs and debug logs | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `get-product-logs` | Fetch each product's logs | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `get-debug-logs` | Fetch the host's `debug_log_globs` | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/products` |
| `install-tools` | Install dev tools, and toolchain tools on request | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/dev-tools` |
| `install-dev-tools` | Stage, then install every dev tool | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/dev-tools` |
| `uninstall-dev-tools` | Remove every dev tool | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/dev-tools` |
| `install-toolchain-tools` | Install the declared toolchain tools | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/dev-tools` |
| `remove-toolchain-tools` | Remove the declared toolchain tools | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/dev-tools` |
| `exists` | Print `True` when a path exists | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/files` |
| `ls` | List a directory | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/files` |
| `glob` | Expand a pattern and list the matches | ✓ | ✓ | | ✓ | {doc}`capabilities/files` |
| `mkdir` | Create a directory | ✓ | ✓ | | ✓ | {doc}`capabilities/files` |
| `rm` | Remove a path | ✓ | ✓ | ✓ | ✓ | {doc}`capabilities/files` |
| `cp` | Copy a path on the host | ✓ | ✓ | | ✓ | {doc}`capabilities/files` |
| `mv` | Move or rename a path on the host | ✓ | ✓ | | ✓ | {doc}`capabilities/files` |
| `read-file` | Print a file's text | ✓ | ✓ | | ✓ | {doc}`capabilities/files` |
| `write-file` | Write text to a file | ✓ | ✓ | | ✓ | {doc}`capabilities/files` |
| `lsmod` | List loaded kernel modules | ✓ | | | | {doc}`capabilities/modules` |
| `load` | Load a kernel module (Unix) or a binary (embedded) | ✓ | | ✓ | | {doc}`capabilities/modules`, {doc}`embedded` |
| `unload` | Unload a kernel module (Unix) or a binary (embedded) | ✓ | | ✓ | | {doc}`capabilities/modules`, {doc}`embedded` |

A class that a project registers adds its own verbs to this list.

### Verb synopses

Each line below is the usage line of that verb's `--help`. Arguments in braces
are required, arguments in square brackets are optional, and `...` means the
argument repeats.

```text
otto host [host_id] exec [OPTIONS] {COMMAND}
otto host [host_id] put [OPTIONS] {src_files}... {dest_dir}
otto host [host_id] get [OPTIONS] {src_files}... {dest_dir}
otto host [host_id] login [OPTIONS]
otto host [host_id] logout [OPTIONS]
otto host [host_id] forget-key [OPTIONS]
otto host [host_id] probe [OPTIONS]
otto host [host_id] power [OPTIONS] [state]
otto host [host_id] reboot [OPTIONS]
otto host [host_id] shutdown [OPTIONS]
otto host [host_id] stage [OPTIONS]
otto host [host_id] install [OPTIONS]
otto host [host_id] uninstall [OPTIONS]
otto host [host_id] cleanup [OPTIONS]
otto host [host_id] is-installed [OPTIONS]
otto host [host_id] is-uninstalled [OPTIONS]
otto host [host_id] is-clean [OPTIONS]
otto host [host_id] remove-coverage-dirs [OPTIONS]
otto host [host_id] coverage-dirs-clean [OPTIONS]
otto host [host_id] remove-staged-files [OPTIONS]
otto host [host_id] staged-files-absent [OPTIONS]
otto host [host_id] get-logs [OPTIONS]
otto host [host_id] get-product-logs [OPTIONS]
otto host [host_id] get-debug-logs [OPTIONS]
otto host [host_id] install-tools [OPTIONS]
otto host [host_id] install-dev-tools [OPTIONS]
otto host [host_id] uninstall-dev-tools [OPTIONS]
otto host [host_id] install-toolchain-tools [OPTIONS]
otto host [host_id] remove-toolchain-tools [OPTIONS]
otto host [host_id] exists [OPTIONS] {path}
otto host [host_id] ls [OPTIONS] [path]
otto host [host_id] glob [OPTIONS] {pattern}
otto host [host_id] mkdir [OPTIONS] {path}
otto host [host_id] rm [OPTIONS] {path}
otto host [host_id] cp [OPTIONS] {src} {dst}
otto host [host_id] mv [OPTIONS] {src} {dst}
otto host [host_id] read-file [OPTIONS] {path}
otto host [host_id] write-file [OPTIONS] {path}
otto host [host_id] lsmod [OPTIONS]
otto host [host_id] load [OPTIONS] {file}
otto host [host_id] unload [OPTIONS] {name}
```

Every verb also takes `-h`/`--help`. The options of each verb are listed on the
page the table above names.

## Which hosts you can name

The target is **scoped** ({ref}`project-scope-hosts`): you can name only a host
that one of this run's projects targets. For a lab host outside that scope,
`otto host <id>` prints the refusal, which says why and how to fix it, and
exits 1 before any connection is made, under `--dry-run` too. The refusal also
replaces the help: `otto host test3 --help`, a bare `otto host test3` and
`otto host test3 exec --help` each print that one message and exit 1.

The exception is a verb that opts out of scoping ({ref}`extending-cli-scope`).
It runs on an out-of-scope host, its `--help` prints, and that host's help lists
only such verbs.

An ID that no host has prints the IDs this run may target and exits 1:

```console
$ otto --lab example_lab host nosuch exec "true"
No host with ID 'nosuch'.
Available hosts:
  - example-device
  - local
```

The built-in `local` host, the machine otto runs on, always resolves.

A `--hop` is **not** scoped. It may be any host in the loaded lab, because a
host used only as a hop needs nothing but membership in the lab. An unknown
hop lists every host in the lab.

Reservations follow the hosts you name, not the scope. When a `--hop` is outside
your project's fleet, otto checks its element-level and host-level reservation
identifiers before the command runs, in addition to the fleet's, so going
through a host still means holding it ({doc}`../reservation/index`).

## Tab completion

Host IDs complete from the loaded lab, including the built-in `local` host:

```{raw} html
:file: ../../_static/generated/termynal/complete-host-ids.html
```

Once a host ID is typed, the verb candidates narrow to the verbs that host's
class supports:

```{raw} html
:file: ../../_static/generated/termynal/complete-host-verbs.html
```

`--user` completes to the logins declared in the host's record, filtered to
what the verb accepts:

- `exec`, `login` and `probe` offer every login, because proxy hops are
  replayed;
- `get` and `put` offer every login too, because they elevate to reach root
  or a login with no direct credential ({ref}`put-user-elevation`);
- with `--term`, credentials scoped to a different protocol are left out, and
  credentials with no protocol scope are always offered.

A host family that refuses `--user` offers nothing. Only login names reach
the completion cache, never passwords. Remote paths complete too; see
[Remote path completion](../shell-completion.md#remote-path-completion).
{doc}`../../architecture/subsystems/hosts` explains how completion is built
from the same class-scoped mechanism as the verbs.

## Dry run

Like every otto command, `--dry-run` (or `-n`) previews what would happen
without running a command or moving a file. The host and any `--hop`,
`--term` and `--transfer` are still resolved, so an unknown host fails here
just as it would in a real run:

```console
$ otto --lab example_lab -n host local exec "rm -rf /tmp/x"
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be
         contacted.
dry run: no command body was run and no device was contacted
  would run: otto host local exec 'rm -rf /tmp/x'
  options:
    ProjectOptions: scratch_message='hello from scratch'
  lab: example_lab (2 hosts); references resolve: host 'local'
```

Add `--probe` to also find out whether the host is up. That opens a connection
and nothing else: no command is sent over it, and an unreachable host is
reported rather than treated as a failure. {ref}`dry-run-probe` has the rules.

A verb's project flags are validated under `-n` too and shown in the dry-run
block, with secret fields masked
([an example](../dry-run.md#commands-build-and-show-their-options)).

(host-exit-codes)=
## Exit codes

The exit code comes from what the verb returns. A {class}`~otto.result.Result`
supplies its own `Result.exit_code`. A command result follows the `ssh`
convention: the command's own exit status when it ran, and 255 when it never
returned one. {ref}`The exec contract page <command-contract-exec>` says on which
kinds of host and routes this holds, and lists the declared exceptions.

| Situation | Exit code |
| --- | --- |
| The verb succeeded, or was skipped (`Status.Skipped`) | 0 |
| A dry run declined the verb (`Status.NotRun`) | 0, and the decline is printed |
| `exec`: the command failed | the command's own exit status (`exec 'exit 42'` exits 42) |
| `exec`: the command never returned a status (a timeout, a dropped connection) | 255 |
| `exec`: the command exited 0 but otto marked it failed (an expect mismatch, output a `parse` rejected) | 1 |
| Any other verb: `Status.Failed` | 1 |
| Any other verb: `Status.Error` | 2 |
| Any other verb: `Status.Unstable` | 3 |
| A predicate verb printed `False` | 1 |
| The host is out of scope, unknown, unreachable, or does not support the verb | 1 |
| A usage error: an unknown option, a missing argument, a value outside the host's menu | 2 |

Exit code 2 therefore means either a usage error or `Status.Error`; the message
printed says which.

The **predicate verbs** (`exists`, `is-installed`, `is-uninstalled`, `is-clean`,
`coverage-dirs-clean`, `staged-files-absent`) return a plain `True` or `False`.
The CLI prints the value and exits 0 for `True` and 1 for `False`, so a script
can branch on either:

```console
$ otto --lab example_lab host local exists /tmp/demo/notes.txt
INFO     @localhost   | test -e /tmp/demo/notes.txt
True
$ echo $?
0
```

```bash
if otto --lab bench1 host router1 is-installed; then
    echo "already deployed"
fi
```

A verb on a project's own host class that returns a `bool` behaves the same
way. Any other plain value is printed and exits 0.

When the host cannot be reached, or refuses the login or the host key, the verb
prints one line that names the host and the verb, and exits 1:

```text
host 'router1' exec: <the connection error>
```

## Beyond the command line

Every verb is a method on {class}`~otto.host.host.BaseHost` or one of its
subclasses first ({doc}`../../api/host/index`). The *From Python* sections of
{doc}`exec` and {doc}`put` show how to call them from an instruction or a test.

Hosts are also otto's most extensible area. You can register new connection or
transfer backends ({doc}`../../extend/extending-backends`) and support
embedded targets otto does not ship ({doc}`../../extend/extending-embedded`).
{doc}`../../architecture/subsystems/extension-points` describes the registries
behind every seam.

## See also

- {doc}`connections`: hops and one-off protocol overrides.
- {doc}`families`: what each host family does with `--user`.
- {doc}`capabilities/index`: every capability beyond the core verbs.
- {doc}`../../configuration/host-options`: per-host tuning in `lab.json`.

```{toctree}
:caption: Subcommands
:hidden:

exec
put
get
login
```
