# Dry runs

*Reference.*

See what a command would do without running anything on a device, and check
with `--probe` whether its hosts would answer. To check which of otto's
features work in your lab instead, see {doc}`check-verdicts`.

```console
$ otto --lab bench --dry-run run install
$ otto --lab bench -n test TestDevice
$ otto --lab bench -n --probe host router1 exec "make install"
```

By default a dry run validates and stops before the command runs, and a command may
opt in to a deeper, configuration-only preview; neither contacts a device.
Read {ref}`dry-run-probe` before using `--probe`: it opens, and logs in over, a
connection to each host the command names, and runs no command.

## The default: validate, print, stop

Under `--dry-run` (`-n`), otto's dispatch layer — not the command — does this,
and exits **0 before the command body runs** (the command body is the work
the command exists to do: an instruction, the tests, a host command):

- arguments parse and coerce, so a typo'd `--mode 789` still fails here
- the lab loads, and every host, link or tunnel the command names resolves
  against it
- the command's module imports
- for `otto run`, and for any other `@cli_command(options=)` leaf, the
  command's own options build and validate exactly as a real run would; for
  every command that accepts registered options, every class that covers
  the command builds and validates too (see below)
- it prints what would run: the command, its target, and the arguments you gave

```console
$ otto --lab example_lab -n host example-device exec uptime
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will
         be contacted.
dry run: no command body was run and no device was contacted
  would run: otto host example-device exec uptime
  options:
    ProjectOptions: acme_message='hello from acme'
  lab: example_lab (2 hosts); references resolve: host 'example-device'

Output directory: /home/you/.otto/otto-xdir/host/20261207_043507_169_exec
```

The `[DRY RUN]` banner is logged first, at `INFO`. The block that follows says
what would run, which options it would get ([below](#commands-build-and-show-their-options)),
and which lab and references resolved. The examples further down leave out the
banner and the `Output directory:` line where they add nothing.

No body executes, so nothing a body might do can happen. A command gets this
behavior without doing anything itself.

Resolution really happens, and its failures are still failures — the block is
printed *after* the references resolve, so a dry run never reports that a
command "would run" against a host that does not exist:

```console
$ otto --lab example_lab -n host nosuch exec uptime
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will
         be contacted.
No host with ID 'nosuch'.
Available hosts:
  - example-device
  - local

Output directory: /home/you/.otto/otto-xdir/host/20261207_043507_773_exec
```

That dry run exits 1, as the real command would.

`otto -n test` is the same rule, plus one listing: after the block it prints
the tests the run would run, from the run's own pytest collection with
`--collect-only`. Parametrizations are expanded and a `-m` expression is
evaluated. Collecting imports the test files and conftests it reaches, so
their module-level code runs, as it does for `--list-tests`; no test,
fixture or host is touched. [Dry run](test/index.md#dry-run) shows the output.

The listing is the active projects' only; a project left out has none, and the
command names it ([Tests and listings search only the active
projects](projects.md#tests-and-listings-search-only-the-active-projects)).

## Commands build and show their options

Every command that accepts *registered* options
(`@options(verbs=[...])` or `register_options`, see
{doc}`../setup/options-classes`) builds and shows them under `-n`; `otto run`
and `otto test` are the common case, and `otto host` commands take part too.
Under `run` they sit alongside each command's own options: a standalone `@instruction`, and every one of
otto's seven project instructions (`install`, `uninstall`, `cleanup`,
`get-logs`, `install-tools`, `uninstall-tools`, `status`) alike. `otto test` has no options class
of its own, only the registered ones. A dry run pays for them exactly as
a real run would: the command's own
options class and every class that covers the command build and validate from
the flags you gave, so a bad value fails here with the identical exit-2 error
a real run would give — and, once everything validates, the block shows the
*resolved* value of every option that applies to the command:

```console
$ otto --lab my_lab -n run install --ensure
dry run: no command body was run and no device was contacted
  would run: otto run install --ensure
  options:
    InstallOptions: ensure=True, recover_partial=True
  lab: my_lab (3 hosts)
```

`install` here is the real project instruction, and it also prints its plan
above this block ({ref}`the lab-level verbs <dry-run-lab-verbs>` shows it; the
plan is left out of this example to show the options). A project overriding it
with its own options class (inheriting `InstallOptions`, see
{doc}`../setup/customizing-project-instructions`) shows the same
way, its own fields included.

A host command takes the flags of the classes that cover it too, and a
dry run shows them the same way. Here the project's `Acme` class, registered
with `otto.EVERY_VERB`, covers `otto host`:

```console
$ otto --lab my_lab -n host router1 exec "make install" --debug-level 3
dry run: no command body was run and no device was contacted
  would run: otto host router1 exec 'make install' --debug-level 3
  options:
    Acme: debug_level=3
  lab: my_lab (3 hosts); references resolve: host 'router1'
```

The command's own options class is listed first, then the classes that
cover the command, in registration order. One rule decides what a field prints:
a field masks to `name=<hidden>` — never the raw value — when its type IS or
CONTAINS `pydantic.SecretStr`/`SecretBytes` anywhere (including inside
`Optional[...]`, a union, a container such as `list[...]`, or an `Annotated`
wrapper), or when the field is declared `repr=False`. Every other field
prints its real value. The `would run:` echo above masks that same flag's
value too, so no line in the block ever carries it. A command with no
options at all (its own or registered ones) prints no `options:` line.

A leaf built with `@cli_command(options=...)` on any OTHER top-level command
gets this same treatment — its own options class builds, validates and shows
under `-n` exactly as above. So does every class that covers a command that
accepts registered options, `otto cov`, `otto docker` and a plugin's command
included ([Naming commands](../setup/options-advanced.md#naming-commands)).

## Lab-free commands stop too

The stop applies to **lab-free** commands too. These print the block and exit 0
**without doing their work**:

```console
$ otto -n schema export
dry run: no command body was run and no device was contacted
  would run: otto schema export
  lab: not loaded (lab-free command)

$ otto -n init
dry run: no command body was run and no device was contacted
  would run: otto init
  lab: not loaded (lab-free command)

$ otto -n reservation whoami
dry run: no command body was run and no device was contacted
  would run: otto reservation whoami
  lab: not loaded (lab-free command)

$ otto --lab my_lab -n monitor --live
dry run: no command body was run and no device was contacted
  would run: otto monitor --live
  lab: not loaded (lab-free command)
```

So `otto -n schema export` writes no schemas and `otto -n init` scaffolds
nothing.

One thing is still written. A command that keeps a run directory, such as
`otto test`, creates it before the stop, as it does on a real run: the dry
run ends with its `Output directory:` line, and the directory stays, holding
that run's log.

`lab_free` means **"this command drives its own lifecycle"**, not "this command
touches no device" — `otto monitor --live` is registered lab-free and collects
metrics from every host in the lab.

If a command of your own should genuinely do work under `-n`, register it
with `dry_run_preview=True` — see
{doc}`../extend/dry-run-contract`.

(dry-run-probe)=

## Reachability: `--dry-run --probe`

A plain `--dry-run` contacts **nothing**: it parses the arguments, loads the
lab, resolves every host/link/tunnel the command names, prints what would run,
and stops.  Adding `--probe` buys exactly one extra thing — otto opens a
connection to each host in that resolved set and prints whether it answered:

```console
$ otto --lab my_lab --dry-run --probe host router1 exec "make install"
probe: a connection only -- no command was run
  router1: unreachable
dry run: no command body was run; --probe opened a connection only, and ran no command
  would run: otto host router1 exec 'make install'
  lab: my_lab (3 hosts); references resolve: host 'router1'
```

A host that answers is reported `reachable (connect <N> ms)` instead, and the
dry run exits 0 either way — **reachability is information, not a gate.**

- **A connection, never a command.**  `--probe` opens **and authenticates** the
  connections this invocation would use, and no command follows.
- **`--probe` requires `--dry-run`.**  On its own it is a usage error (exit 2).

With the full dry-run banner, the same probe reads:

```console
$ otto --lab my_lab -n --probe host router1 exec "make install"
[DRY RUN] Commands and file transfers will be skipped. --probe will open a
connection to each named host, and run no command.
probe: a connection only -- no command was run
  router1: unreachable
@router1   | [DRY RUN] Connection FAILED: [Errno 111] Connect call failed ('127.0.0.1', 23) — a real connection; no command was run
dry run: no command body was run; --probe opened a connection only, and ran no command
  would run: otto host router1 exec 'make install'
  lab: my_lab (3 hosts); references resolve: host 'router1'
```

Note the headline: once a socket is opened it no longer ends "and no device
was contacted".

On its own:

```console
$ otto --lab example_lab --probe host local exec uptime
Usage: otto [OPTIONS] COMMAND [ARGS]...
Try 'otto -h' for help.
╭─ Error ──────────────────────────────────────────────────────────────────────╮
│ Invalid value for --probe: --probe requires --dry-run/-n: it opens a         │
│ connection to each host the command names, which is only safe because a dry  │
│ run runs no command afterwards.                                              │
╰──────────────────────────────────────────────────────────────────────────────╯
```

### It opens *and authenticates*

The probe opens the connections the invocation would have used, and opening
includes logging in:

- the terminal channel (ssh or telnet), and
- the FTP control channel as well, when the host's transfer backend is `ftp` —
  so one probe of an FTP-configured host opens **two** sockets, not one.

```{warning}
**For telnet and FTP, authenticating puts the login credentials on the wire.**
```

The probe answers "would this run's connect phase succeed?", so a host that
accepts TCP and then refuses the login is reported `unreachable`. Each probe
is bounded at 10 s, except on a `console` host, whose probe waits out the
console's own login (its `login_timeout` waits) before it gives up.

`--term`, `--transfer` and `--hop` are honoured, so the probe dials the
transport the command would have dialed rather than the host's configured
default.

### What a probe reports

| state | meaning |
| ----- | ------- |
| `reachable` | a connection opened (and authenticated); the row carries `connect <N> ms` |
| `unreachable` | a connection was attempted and did not open — refused, timed out, or refused the login |
| `not probed` | no reachability question could be asked at all |

A Docker container host is `not probed`: it is reached through its parent's
shell and has no transport of its own, so otto never asks.

The built-in `local` host is reachable without a socket — otto is already
running there — and says so:

```console
$ otto --lab example_lab -n --probe host local exec uptime
INFO     [DRY RUN] Commands and file transfers will be skipped. --probe will
         open a connection to each named host, and run no command.
probe: a connection only -- no command was run
  local: reachable -- no transport to open
dry run: no command body was run and no device was contacted
  would run: otto host local exec uptime
  options:
    ProjectOptions: acme_message='hello from acme'
  lab: example_lab (2 hosts); references resolve: host 'local'

Output directory: /home/you/.otto/otto-xdir/host/20261207_043510_427_exec
```

The headline stayed at "no device was contacted", because none was: the block
counts **sockets, not rows**.

### Link and tunnel commands dial nothing

**No link or tunnel command lends the probe a reference resolver today.** Only
`otto host` does. So `--probe` on a link or tunnel command dials nothing, and
says so:

```console
$ otto --lab my_lab -n --probe link impair core --delay 50ms
[DRY RUN] Commands and file transfers will be skipped. --probe will open a
connection to each named host, and run no command.
probe: this command names no host to dial
dry run core: no device was contacted — nothing was read and nothing was changed
  would: a->b on router1/eth1: tc qdisc replace dev eth1 root handle 6f74: netem delay 50ms
  …
```

(dry-run-lab-verbs)=

## The lab-level verbs answer the same way

`otto -n run install`, `uninstall`, `cleanup`, `install-tools` and
`uninstall-tools` print the plan first: every step the real run would take, host by host, derived from configuration
alone, and then the standard block. A real run is unchanged.

```text
[DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
project1
  phase 1: test1
    stage (every wave)
      test1  agent  mkdir -p /opt/stage
                    PUT /work/project1/build/agent.tar.gz -> /opt/stage
      test1  kcov   mkdir -p <login home>
                    PUT /work/project1/build/kcov.ko -> <login home>
    wave 0 (the only wave)
      test1  agent  tar -xzf /opt/stage/agent.tar.gz -C /opt/agent && /opt/agent/install.sh
      test1  kcov   sudo insmod '<login home>/kcov.ko'
  not checked:
    test1: kcov: the login home — product 'kcov' declares no stage_dir and test1 no default_dest_dir
    test1: kcov: whether kcov is resident on test1 (cat /proc/modules): uninstall runs rmmod only then
    test1: kcov: sudo is assumed because the login user is not root; a real run measures how test1 elevates
    test1: already installed: each product's is_installed and is_current are read first; an installed, current product is neither staged nor installed
dry run: no command body was run and no device was contacted
  would run: otto run install
  options:
    InstallOptions: ensure=False, recover_partial=True
  lab: bench (3 hosts)
```

An entry with an `install_dir` ({ref}`install-dir-key`) shows the move after its
`PUT`, each command under `sudo` unless the session is root or the host is a
container:

```text
    stage (every wave)
      test1  agentctl  mkdir -p /opt/stage
                       PUT /work/project1/build/agentctl -> /opt/stage
                       sudo mkdir -p /usr/local/bin
                       sudo mv -f /opt/stage/agentctl /usr/local/bin/
```

A `kmod` product shows its `PUT` under the stage step and `sudo insmod` of the
final path under its wave, with no `rm -f`: the `.ko` stays.

`install` groups each project's hosts into phases, as the real run does
({ref}`stacks-that-are-products`), and lists a phase's `stage (every wave)`
step before its waves, then one `wave <order>` block per `install_order`,
lowest first ({ref}`install-waves`). A project that sets no `install_order`
shows `wave 0 (the only wave)`. With `db` at order 0 on one host and `web` and
`cache` at order 1 on two others ({ref}`install-waves`), `install` prints (the
`PUT` lines of the stage step are left out):

```text
  phase 1: host-a, host-b, host-c
    stage (every wave)
      host-a  db     mkdir -p /opt/demo
      host-b  web    mkdir -p /opt/demo
      host-c  cache  mkdir -p /opt/demo
    wave 0
      host-a  db  /opt/demo/db --start
    wave 1
      host-b  web    /opt/demo/web --start
      host-c  cache  /opt/demo/cache --start
```

A wave with no step to run reads `wave 0: no install step` (`no uninstall
step` for `uninstall` and `cleanup`), as when its products only copy files in
the stage step.

`uninstall` and `cleanup` list the phases and waves the other way round: the
stack's phase last, and the highest order first. A walk the real run would
refuse prints one `refused (phase 1: host-a): <the reason>` line and nothing
else; the rule is in {ref}`install-waves`.

`install-tools` keeps each tool's two
steps together, and `uninstall-tools` lists each dev tool's removal as a
`remove tool` line (with `--toolchain`, the `rm -f` of each toolchain tool
under `not checked:`). `cleanup` lists each project's products (`uninstall`)
and then its dev tools (`remove tool`). Under `not checked:` it names the
staged-file step (`staged files:`: the `rm -f` of each staged file, then the
`rmdir` of the declared stage directories). It closes with what it does once
after every project, whether or not any project applies:

```text
after every project
  test1
    debug logs   fetch /var/log/messages*
    toolchain    rm -f /usr/bin/gdb
  lab
    impairments  would attempt to clear otto-owned impairments on eligible links (live eligibility unchecked)
    tunnels      would remove otto tunnels on every tunnel-capable host
```

A project's `uninstall` override replaces `cleanup`'s product half (it calls
`uninstall`), so only that half goes unpreviewed; a `cleanup` override
replaces both. A host with nothing to do prints only its own line (the
example leaves out `bench`'s other two hosts), and a local path is anchored to
the project that declared it. The lines' vocabulary, `<login home>` included, is
{ref}`the product-kind contract's <product-kind-plan>`. Everything under `not checked:` is a fact a real run reads off the host (or a
decision it takes from a flag) that a dry run cannot: `--ensure`'s "is the lab
already installed" check, each product's installed check (which decides whether
`install` passes over it), a project or host class that replaces the default verb,
`--toolchain`, the log hauls, and each product's own unchecked reads, prefixed
with its name. A kernel-module load shows `sudo` only for a host whose
configured login user is not root, the same test the real `load` applies. A gap that holds for the whole lab prints
once, under the first project it applies to. `status`, the other first-party
instructions and every user-defined instruction keep the default stop.

`otto.project`'s verbs — what `otto run install` and the `ensure` marker's
steps call — compose the host verbs above, and inherit their answers. Two of
them have an answer of their own, and both are reached from a *library* caller:
`otto --lab my_lab -n run cleanup` prints its plan and the block and runs no body at all,
while a test marked `ensure("clean")` calls the converge directly.

- `cleanup()` finishes with two lab-wide steps, and neither pretends to have
  run: `otto.link.manage.repair_all` reads no netdev and
  `otto.tunnel.manage.remove_all_tunnels` scans no host, so each is reported
  `Status.NotRun` ("dry run: no link was read and no impairment was reset").
  Their empty reports look exactly like a real sweep of an already-clean lab,
  so check the status to tell them apart.
- `is_clean()` returns a `bool` and so, like `host.is_clean()`, raises rather
  than answering as soon as something it needs was not measured — the
  toolchain probe, a link whose impairment state was declined
  ({class}`~otto.link.hostio.LinkNotMeasuredError`), or a tunnel scan that
  asked nobody ({class}`~otto.tunnel.discovery.TunnelNotMeasuredError`).

## `otto docker` previews the exact command

`otto --dry-run docker compose up <usecase>` is a place a preview is *more* than
a description. Selection, env assembly and a project's compose adapter
are all pure — they contact no device — so otto runs the whole resolution and
declines at the first real touch, printing the resolved plan **and the exact
`docker compose` command it would have issued on the parent**, with the env
launcher it would run under.
For `up` that is the exact `up` command, carrying `--force-recreate` and
`--pull` when given; the build `--build` adds is not part of it — that is
`compose build`'s preview. `down` declines the same way with its resolved plan. See
{doc}`docker/use-cases` for what the plan's parts mean. `build` and
`compose build` preview the exact `docker build` per image, as
{doc}`docker/build` describes under its dry run.

`otto docker use-cases` opts out of the default stop as well, because it
is already a configuration-only inventory: under `--dry-run` it prints the same
tables, displacement lines and parent problems as without, and exits with
the same code. `otto docker image ls` (and its alias `images`), `image rm` and
`image prune` preview the exact docker command on each host they would run on,
and ask no daemon; see {doc}`docker/image/rm`. `otto docker ps` keeps the
default stop.

## See also

- {doc}`global-options`: `--dry-run` and `--probe` among the root options.
- {doc}`../extend/dry-run-contract`: making your own command preview its work.
- [Dry run](test/index.md#dry-run): what `otto -n test` lists.
