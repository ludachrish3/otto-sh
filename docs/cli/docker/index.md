# otto docker

*Reference.*

`otto docker` builds container images and deploys **use-case** stacks on the
lab's docker-capable hosts. To mark which hosts can run containers, see
{doc}`../../configuration/lab/docker`. The rules and walkthroughs for `otto
docker` are under `otto docker` in {doc}`../topics`.

The containers it brings up become first-class lab hosts: they appear in
`otto lab show` and accept every `otto host` verb.

A use-case is one named deployment that several active projects contribute
fragments to; `compose build`, `compose up`, `compose down`, `compose ps` and
`compose logs` all speak it.
{doc}`use-cases` is the reference for that model; read it after
{ref}`First deploy <docker-first-deploy>` for the cross-project side.

Every `otto docker` command that contacts a host runs the
[reservation gate](../reservation/index.md) first; `use-cases` reads only
configuration and is not gated.

```{raw} html
:file: ../../_static/generated/termynal/help-docker.html
```

(docker-verbs)=
## Verbs

| otto | docker analogue | scope | `--parent` omitted means |
| --- | --- | --- | --- |
| `otto docker build [--parent HOST] [--project NAME] [IMAGE...] [-t REF]... [--no-cache] [--pull] [--build-arg K=V]... [--target STAGE]` | `docker build` | the selected projects' images, on one parent | the default parent |
| `otto docker ps [-a] [--parent HOST]` | `docker ps` | containers per host, as docker prints them | every docker-capable host |
| `otto docker image ls [-a] [--parent HOST]` (alias `otto docker images`) | `docker image ls` | images per host, as docker prints them | every docker-capable host |
| `otto docker image rm IMAGE... [-f] [--no-prune] [--parent HOST]` | `docker image rm` | remove images, docker's lines per host | every docker-capable host |
| `otto docker image prune -f [-a] [--filter F]... [--parent HOST]` | `docker image prune` | remove unused images, docker's lines per host | every docker-capable host |
| `otto docker logs CONTAINER [--tail N] [--since T] [-t] [-f|--follow] [--parent HOST]` | `docker logs` | one container's log, a docker name or id on the parent | the default parent |
| `otto docker use-cases [USE_CASE]` | none | declared inventory, config only | no `--parent` flag; shows the default parent |
| `otto docker compose build [USE_CASE [IMAGE]...] [--parent HOST] [--provide CAP=PROJECT]... [--no-cache] [--pull] [--build-arg K=V]...` | `docker compose build` | the images `up` would deploy, on the parent | the default parent |
| `otto docker compose up [USE_CASE [SERVICE]...] [--parent HOST] [--build] [--force-recreate] [--pull POLICY] [--provide]... [--env]... [--env-file]...` | `docker compose up` | deploy a use-case on the parent | the default parent |
| `otto docker compose down [USE_CASE [SERVICE]...] [--parent HOST] [--provide]...` | `docker compose down` | tear a use-case down on the parent | the default parent |
| `otto docker compose ps [USE_CASE] [-a] [--parent HOST] [--provide]...` | `docker compose ps` | the use-case's containers per host, as docker prints them | every docker-capable host |
| `otto docker compose logs [USE_CASE [SERVICE]...] [--tail N] [--since WHEN] [-t] [-f|--follow] [--parent HOST] [--provide]...` | `docker compose logs` | the use-case's logs on the parent, as docker prints them | the default parent |

`build` builds images and nothing else: it needs a parent, not a
use-case. Everything use-case-scoped is a `compose` verb, mirroring docker's
own `docker build` / `docker compose` split.

Both build verbs take `docker build`'s own flags; {doc}`build` is the one home for them.

A curated verb exists only where otto adds something docker cannot do from the host's shell: resolving a use-case ({doc}`compose/ps`, {doc}`compose/logs`) to the real project, choosing the host for you ({doc}`logs`), or fanning out over the lab's docker hosts ({doc}`ps`, {doc}`image/ls`, {doc}`image/rm`, {doc}`image/prune`). Each prints what docker printed: every verb that may reach several hosts prints it under one `== host ==` line per host (whether one host or ten answered); `logs`, one container on one host, prints docker's lines alone. Everything else is `otto host <HOST> exec "docker …"`:

```text
otto host test3 exec "docker ps --format '{{.ID}} {{.Names}}'"
```

(docker-which-host)=
## Which host

Every docker verb runs on one **parent** — a docker-capable lab host, the
one whose daemon holds the containers. Name it with `--parent HOST`. When
you omit it, otto uses the only docker-capable host the run may target, or,
when there are several, the one whose `docker_priority` in `lab.json` is
strictly highest. A tie at the top (every host at the default `0` counts) is refused
with the tied hosts named — otto never picks a host by file order. A use-case
deploys on one parent; a deployment that spans hosts is two use-cases, each
brought up with its own `--parent`.

The candidates are the hosts the run may target: when a project declares a
`[project]` scope ({ref}`project-scope`), a docker-capable host outside it is
never the default, and `--parent` naming one is refused with exit 2 and the
scope's own out-of-scope text ({ref}`project-scope-hosts`). When the lab's
only docker-capable hosts are all outside the scope, the verb refuses with
exit 2, naming them and the settings files to widen:

```text
no docker-capable host in lab 'bench' is in scope; capable but outside: test3; widen host_patterns in /home/me/proj/.otto/settings.toml
```

`ps`, `compose ps` and the `image` verbs (`image ls`/`images`, `image rm`,
`image prune`) are the exception: without `--parent` they run on every
docker-capable host the run may target.

A `docker_image` product ({ref}`docker-image-kind`) runs its image on the
host its [`match`](../../configuration/declared-products-tools.md#matching)
selects, so build that image there: `otto docker build --parent <that host>`. Without
`--parent` the build goes to the default parent, which in a lab with
several docker hosts may be another one.

A `docker_compose` product ({ref}`docker-compose-kind`) deploys its use-case
on the host its `match` selects. The verbs keep the rules above. Without
`--parent`, `otto docker compose up`, `down` and `logs` act on the default
parent only, so pass `--parent <that host>` when the product's host is not
the default parent. `otto docker compose ps` asks every docker-capable host
without it, so it finds the stack either way.

`--parent` is otto's flag, not docker's `-H/--host`: it names the lab host,
never a daemon socket.

(docker-completion)=
## Completion

TAB offers the names each project that takes part declares
({ref}`project-scope-help`): the images in `[[docker.images]]`, the use-cases,
the services of the use-case already on the line, the project names, and the
lab's container host ids. It adds what a docker daemon last said, once a verb
has asked it: `ps`, `compose ps`, `compose up` and `compose down` record that
host's containers, `image ls`/`images`, `image rm`, `image prune`, `build` and
`compose build` its images, and only for the host it asked. Those names are offered at
`logs CONTAINER` ({doc}`logs`) and `build --tag` ({doc}`build`) for the parent the
verb would use: the host `--parent` names, or without it the default of
{ref}`Which host <docker-which-host>`. Where that rule refuses, TAB offers none — the
verb would refuse too. TAB judges that default over the whole lab and every
project, while the verb judges it over the hosts the run's projects target, so
when the two differ TAB reads another host's names; name the host with
`--parent` then ([#1457](https://github.com/ludachrish3/otto-sh/issues/1457)). `image rm IMAGE` ({doc}`image/rm`) runs on every docker-capable
host without `--parent`, so after the declared images its TAB offers what any of them
last listed: the references of each docker-capable host of the selected labs, each
reference once. With `--parent` it offers that host's alone. It never consults the
default-parent rule, so a lab whose rule refuses still gets them. A TAB never
contacts a host; it reads what the last verb recorded. `otto cache info`
({doc}`../cache/index`) shows which hosts still have something vouched for, and
{doc}`../../architecture/subsystems/completion-cache` is the home for which
verb records what, for how long, and how the record is kept.

## Synopsis

```text
otto docker build     [--parent HOST] [--project NAME] [IMAGE...] [-t/--tag REF]... [--no-cache]
                      [--pull] [--build-arg K=V]... [--target STAGE]
otto docker ps        [-a|--all] [--parent HOST]
otto docker image ls  [-a|--all] [--parent HOST]
otto docker images    [-a|--all] [--parent HOST]
otto docker image rm  IMAGE... [-f|--force] [--no-prune] [--parent HOST]
otto docker image prune -f|--force [-a|--all] [--filter FILTER]... [--parent HOST]
otto docker logs      CONTAINER [--tail N] [--since T] [-t|--timestamps] [-f|--follow]
                      [--parent HOST]
otto docker use-cases [USE_CASE]
otto docker compose build [USE_CASE [IMAGE]...] [--parent HOST] [--provide CAP=PROJECT]...
                          [--no-cache] [--pull] [--build-arg K=V]...
otto docker compose up    [USE_CASE [SERVICE]...] [--parent HOST] [--build] [--force-recreate]
                          [--pull POLICY] [--provide CAP=PROJECT]... [--env K=V]...
                          [--env-file PATH]...
otto docker compose down  [USE_CASE [SERVICE]...] [--parent HOST] [--provide CAP=PROJECT]...
otto docker compose ps    [USE_CASE] [-a|--all] [--parent HOST] [--provide CAP=PROJECT]...
otto docker compose logs  [USE_CASE [SERVICE]...] [--tail N] [--since WHEN]
                          [-t|--timestamps] [-f|--follow] [--parent HOST]
                          [--provide CAP=PROJECT]...
```

(docker-container-hosts)=
## Container hosts

After `otto docker compose up`, the resulting containers appear in `otto lab show`
under ids of the form `<parent>.<usecase>.<service>` (e.g.
`test3.integration.api`), where `<parent>` is the lab id of the docker-capable
host the stack runs on. Use them anywhere a host id is expected:

```text
otto host test3.integration.api login
otto host test3.integration.api exec "uname -a"
otto host test3.integration.api put ./local /remote/path
otto host test3.integration.api get /etc/os-release ./
```

A declared container's id exists before any `otto docker compose up`: otto
derives it when the lab loads, so `otto lab show` and tab completion show it
at once. Every declared use-case gets ids under the default parent, unless
the default-parent rule ({ref}`Which host <docker-which-host>`) refuses; a
lab whose rule refuses has none of these until a stack is up. A use-case
declared as a `docker_compose` product ({ref}`docker-compose-kind`) also
gets ids under the product's host, whatever the rule says.

Which projects get these ids is judged from the loaded labs and the `-I` /
`-E` switches, before the lab's hosts are read: a project outside the loaded
lab's `lab_patterns`, or switched off with `-E`, gets none, and
`-I <project>` brings one back. So a project whose `host_patterns` match no
host in the loaded lab still gets ids, under the parent another project puts
in scope. It takes part while the lab is built, and stops taking part once its
hosts are known to match none, so the docker verbs do not deploy it
({ref}`project-scope-active`).

Using a container whose stack is not running fails at once, because otto
never starts a container for you ({ref}`docker-start-first`).

A container host has no connection of its own: each command and file transfer
runs on its parent as `docker exec` or `docker cp`.
{doc}`../../architecture/subsystems/docker-hosts` explains why, and
{ref}`docker-exec-logging` says which host's log a command's lines land in.

Configuration lives with the rest of the project's settings: the per-project
`[docker]` block in {doc}`../../configuration/settings`, and the per-lab
`docker_capable`/`docker_priority` host fields in {doc}`../../configuration/lab/docker`.

(docker-start-first)=
## Starting containers before you use them

otto never starts a container because you used it. A container host whose
stack is not running, declared but not brought up by this process, fails with a
{class}`~otto.host.errors.ContainerNotRunningError` that names the container
and the ways to start it, and nothing is brought up. Start the stack
explicitly (`otto docker compose up <use-case>`), before anything touches its containers. A container that stops
after its id is cached fails from `docker exec` itself. If the `docker ps`
probe fails on the parent (the daemon down, no permission on the socket), the
same error carries Docker's own text. If the parent cannot complete the probe
at all, the error is a {class}`~otto.host.errors.HostUnreachableError` naming
the container and its parent.

When `up` succeeds but no container is running and otto registers no host
for it, the image's main process exited as soon as it started: an image
with no `CMD` of its own does that. Give it a long-running process, as
{ref}`docker-first-deploy` shows.

Deploying the use-case from the shell, or once for a whole test run from a
fixture, is in
[Deploy a use-case for a test run](../../setup/test-recipes.md#deploy-a-use-case-for-a-test-run).

(docker-persistent-shell-state)=
## Persistent shell state

`run()` preserves shell state (`cd`, environment variables, shell
variables) across separate calls — same as `LocalHost` and `UnixHost`:

```python
await api.run(["cd /tmp", "pwd"])  # prints /tmp
await api.run("export FOO=bar")
await api.run("echo $FOO")  # prints bar
```

`exec()` is the stateless, concurrent-safe counterpart — each call
spawns a fresh `docker exec` against the parent; its lines are logged on
the container ({ref}`docker-exec-logging`). Use `exec()` when
you want to fan out independent commands; use `run()` when you need
stateful or interactive flows. A container `exec()` that times out or is
cancelled leaves its command running in the container
({ref}`docker-exec-stop`).

## Shared directories

A bind mount or named volume in the product's compose file gives one
directory two names: one inside the container, one on the parent running
the docker daemon. A `DockerContainerHost` knows that pairing and can
translate a path from either side to the other — the motivating case is a
test that knows a path *inside* the container and wants it fetched through
the parent, where otto already has a fully capable {class}`~otto.host.host.Host`.

These mounts are declared in the product's own compose file, under each
service's `volumes:` — there is no `mounts` setting in `settings.toml`. otto
reads what the compose file and the daemon agree on.

Use {attr}`~otto.host.docker_host.DockerContainerHost.mounts` and its three
helpers:

- `mount_for(container_path=...)` — returns the covering
  {class}`~otto.host.mount.Mount`, or `None` if the path isn't shared. Use
  this to ask.
- `parent_path(container_path)` — translates a container-side path to the
  parent. Raises {class}`~otto.host.errors.MountNotFoundError` if the path
  isn't under any known mount.
- `container_path(parent_path=...)` — the reverse translation, same exception
  on no match.

Each {class}`~otto.host.mount.Mount` also carries `kind` (`"bind"` or
`"volume"`) and `read_only`. Named volumes are included, with
`kind="volume"` and docker's own `/var/lib/docker/volumes/<name>/_data`
as their parent-side path — usually `root`-owned, so reaching a named
volume's contents through the parent generally needs a parent user with
root or `sudo`, where a bind source is owned by whoever created it. A
`tmpfs` mount is never included, since it has no parent-side path to
translate to. `read_only` describes only the **container's** view — the
parent side of a read-only mount stays fully writable, which is what makes
a mount usable for seeding fixture data into a container before it starts
reading, not just for collecting data out of one.

A worked, self-contained artifact-collection example: a test knows the
container writes its log to `/var/log/app/run.log` and wants that file
fetched locally. {func}`~otto.docker.compose.get_container_host` returns
the registered `DockerContainerHost` for a container-host id (the same id
`otto lab show --depth 1` prints), raising `KeyError` if no container host by that
id is registered.

```python
from pathlib import Path

from otto.docker import get_container_host

ctr = get_container_host("test3.integration.api")
parent_log = ctr.parent_path("/var/log/app/run.log")  # -> PosixPath on test3
local_dir = Path("./artifacts")
result = await ctr.parent.get([parent_log], local_dir)
assert result.is_ok, result.msg
```

`parent_path`/`container_path` match by **longest prefix**: when one mount
is nested inside another (say `/var/lib/app` and `/var/lib/app/logs` both
declared), the more specific mount always wins (see
{func}`~otto.host.mount.mount_for`). Matching is also **component-wise**,
not a string prefix: a mount at `/var/lib/app` answers for
`/var/lib/app/logs/x.txt`, but never for `/var/lib/application/x` — a
sibling directory that merely shares a longer name is never captured.

Going through the mount is worth it when the parent can do something the
container cannot: fetching a directory tree in one transfer, reading a file
an image without a shell or `tar` cannot hand to `docker cp`, or seeding
data before the service starts reading it. For a single file out of a
running container, `ctr.get(...)` is simpler and needs no mount at all —
`parent_path` exists for the cases where you want otto's full `Host` API
pointed at the same bytes.

### The table is per-process

The mount table is read from the docker daemon (`docker inspect`) when the
stack comes up, whichever way it came up — `otto docker compose up`, or a use-case
deploy — populates it identically. It is **in-memory state belonging to the
otto process that ran that bring-up**, and nothing writes it to `lab.json`
or anywhere else on disk. A *later* otto invocation re-registers each
declared container host as a placeholder with an empty `mounts`, even while
the stack is up and healthy — so bringing the stack up from the CLI and
then translating a path from a separate `pytest` process does not work.
Touching the container first is no workaround either:
`exec`/`run`/`put`/`get` on a placeholder only resolve its container id (and
fail when the stack is down), so no mount table is ever read, and the
placeholder object you are holding keeps its empty `mounts`.

To translate paths, the process doing the translating must be the one that
brought the stack up — a test that deploys through `compose_up` or a
use-case deploy and then translates is the supported shape, and is what the
example above assumes. On a placeholder, `mount_for` returns `None` and the
translators raise a `MountNotFoundError` naming both causes (the stack is
down, or it came up under a different invocation) rather than reading like
a genuinely mount-less container.

### The relative bind-source trap

Compose lets a service declare a bind source relative to the compose
file's own directory, e.g. `./data:/var/lib/app`. otto's staging
relocates the rendered compose file into a directory it deletes and
recreates on every deploy — so a relative source like this points at a
directory whose contents are wiped on the *next* `otto docker compose up`, with
nothing in the product's compose file hinting at it. When `otto docker compose up`
stages such a file, it warns, naming the resolved staging path and noting
that it is wiped per stage. The fix is either an absolute path on the
parent or a named volume. The warning does not fire under `--dry-run`,
since nothing is actually staged then.

The one gap in the warning: a source containing `$`, e.g.
`${DATA_DIR}/data:/var/lib/app`, draws **no warning**, relative or not.
Compose only interpolates such a value at `up` time from the env file, so
otto's static walk over the rendered compose text cannot evaluate it and says
nothing. If a variable-driven source resolves to something relative, it is
wiped exactly like a literal `./data` source — otto just can't tell you so in
advance.

#### Files a container left there that you cannot delete

Docker creates a relative bind's directory itself, owned by `root`, and a
container that writes into it as `root` leaves files your login on the
parent cannot delete. otto removes its staging as that login, so the plain
removal is refused. When that happens, and the stack has no running
container, otto deletes what is left through docker and carries on, with one
warning naming the path and the image it used. That covers the next
`otto docker compose up` or deploy, `otto docker compose down` of a stopped
stack, and cleanup once the stack has no container left.

otto runs only an image it can tie to the stack for this: the image of one
of the stack's own containers, an image the project declares under
`[[docker.images]]`, or an image named outright in the compose files it was
just asked to bring up. An image name holding `$` does not count, because
otto does not interpolate it. At cleanup only the declared images apply: as
before, cleanup keeps the staging of a stack that still has a container,
running or stopped, and warns that it did.

What it will not do:

- **Delete under a running stack.** A container whose bind directory is
  deleted keeps running against a directory that is gone. An
  `otto docker compose up`, a deploy or an `otto docker compose down` fails
  and names the `docker compose -p <project> down` to run on the parent,
  which removes every container under the project's label. Run it, then
  repeat the command. `otto docker compose down` is in that list because it
  stages the compose files before it takes the stack down.
- **Run an image it cannot tie to the stack.** When no such image is on the
  parent (cleanup of a stack that only used pulled images, for example),
  otto does not delete through docker; see below.

Deleting through docker needs docker 25 or later on the parent, and has been
measured on a rootful daemon.

When otto cannot delete the directory through docker (no image it can tie
to the stack, a docker older than 25, an image whose `rm` does not run, or
files still left afterwards), it deletes the directory as root, if your
login can elevate on the parent: sudo or su is installed, and either the
password it asks for is in the parent's creds or sudo asks no password.
That is the same sudo or su otto uses for any other root work on the
parent. The warning then says otto deleted it as root. Before it does,
otto checks what it checked for docker: the directory is the stack's own
and owned by your login, and no container of the stack is running. It also
checks that nothing is mounted at or beneath the directory, so root's
removal stays inside it.

When your login cannot elevate, or one of those checks fails, the command
fails as before. It says why otto did not delete the directory as root,
and names the directory for someone with root on the parent to delete.

An absolute bind source or a named volume avoids all of this: neither lives
in the directory otto deletes.

### Docker's auto-create behavior

A missing **absolute** bind source is not an error: docker creates it on
the parent, owned `root:root` and empty. This is normal docker behavior,
not something otto second-guesses — so if a service comes up healthy but
finds an unexpectedly empty directory where it expected pre-seeded data,
the usual cause is that the directory does not exist yet on the parent,
not that the image is broken.

The permissions variant of the same trap is worth naming separately: if
the image runs as a non-root `USER`, that user has no write access to a
`root`-owned auto-created directory, and the resulting failure is a plain
permission-denied error at write time — it points nowhere near the mount
that caused it. otto does not warn about a missing absolute bind source.

## Where docker runs

- Otto users typically don't have local root. Builds and compose runs
  happen on a **remote** docker-capable host that *can* run as root
  (or have its user in the `docker` group).
- All docker invocations are routed through the parent host's existing
  SSH connection (`parent.run("docker ...")`) — no local docker daemon
  is required.

## Limits

- Builds run on the parent only; there is no local-build path.
- Cross-host networking between containers on different parents is not
  managed.
- `run()`, `open_session()`, `send()`, and `expect()` require an
  SSH-based `UnixHost` parent — they open a persistent
  `docker exec -it` channel multiplexed on the parent's SSH
  connection. Telnet parents and `LocalHost` parents are rejected with
  `NotImplementedError`. `exec()` still works through any parent that is
  not itself a container; `get` / `put` need a unix host parent.
- The container must provide `/bin/sh`. Distroless or minimal images
  without a shell will fail at session-open time.
- `login()` requires `parent.term == 'ssh'`. Telnet parents are
  rejected.

```{toctree}
:caption: Subcommands
:hidden:

build
ps
images
logs
```

```{toctree}
:caption: Image
:hidden:

image/ls
image/rm
image/prune
```

```{toctree}
:caption: Compose
:hidden:

compose/build
compose/up
compose/down
compose/ps
compose/logs
```
