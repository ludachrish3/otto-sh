# otto docker

*Reference.*

`otto docker` builds container images and deploys **use-case** stacks on the
lab's docker-capable hosts, and turns each container it brings up into a lab
host. To mark which hosts can run containers, see
{doc}`../../configuration/lab/docker`.

The containers it brings up appear in `--list-hosts` and accept every
`otto host` verb. The walkthroughs for `otto docker` are listed under
`otto docker` in {doc}`../topics`: start with
{ref}`First deploy <docker-first-deploy>`, then read {doc}`use-cases` for how
several projects contribute to one deployment.

A **use-case** is one named deployment that several active projects contribute
fragments to. The `compose` commands (`build`, `up`, `down`, `ps` and `logs`)
all take a use-case.

Every `otto docker` command that contacts a host runs the
[reservation gate](../reservation/index.md) first. `use-cases` reads only
configuration and is not gated.

```{raw} html
:file: ../../_static/generated/termynal/help-docker.html
```

(docker-verbs)=
## Commands

| Command | docker analogue | What it does | Without `--parent` |
| ------- | --------------- | ------------ | ------------------ |
| {doc}`build` | `docker build` | Build the selected projects' declared images on one host | the default parent |
| {doc}`ps` | `docker ps` | List containers, per host, as docker prints them | every docker-capable host |
| {doc}`image/ls` (alias {doc}`images`) | `docker image ls` | List images, per host, as docker prints them | every docker-capable host |
| {doc}`image/rm` | `docker image rm` | Remove images, per host | every docker-capable host |
| {doc}`image/prune` | `docker image prune` | Remove unused images, per host | every docker-capable host |
| {doc}`logs` | `docker logs` | Print one container's log, by its docker name or id | the default parent |
| `use-cases` ({doc}`use-cases`) | none | List the declared use-cases, from configuration only | no `--parent` option; shows the default parent |
| {doc}`compose/build` | `docker compose build` | Build the images `compose up` would deploy | the default parent |
| {doc}`compose/up` | `docker compose up` | Deploy a use-case and register its containers as lab hosts | the default parent |
| {doc}`compose/down` | `docker compose down` | Take a use-case down and unregister its container hosts | the default parent |
| {doc}`compose/ps` | `docker compose ps` | List a use-case's containers, per host | every docker-capable host |
| {doc}`compose/logs` | `docker compose logs` | Print a use-case's logs | the default parent |

`build` builds images and nothing else: it needs a host, not a use-case.
Everything that takes a use-case is a `compose` command, mirroring docker's own
split between `docker build` and `docker compose`. Both build commands take
`docker build`'s own flags; {doc}`build` describes them.

otto has a command of its own only where it adds something docker cannot do
from the host's shell: resolving a use-case to the real compose project
({doc}`compose/ps`, {doc}`compose/logs`), choosing the host for you
({doc}`logs`), or asking every docker host in the lab at once ({doc}`ps`,
{doc}`image/ls`, {doc}`image/rm`, {doc}`image/prune`). Each prints what docker
printed. A command that may reach several hosts prints docker's output under
one `== <host-id> ==` line per host, whether one host answered or ten;
`logs`, one container on one host, prints docker's lines alone.

For everything else, run docker yourself on the host:

```console
$ otto --lab unix host test3 exec "docker ps --format '{{.ID}} {{.Names}}'"
$ otto --lab unix host test3 exec "docker system df"
```

## Synopsis

```text
otto docker build         [IMAGE...] [--parent HOST] [--project NAME] [-t|--tag REF]...
                          [--no-cache] [--pull] [--build-arg KEY=VALUE]... [--target STAGE]
otto docker ps            [-a|--all] [--parent HOST]
otto docker image ls      [-a|--all] [--parent HOST]
otto docker images        [-a|--all] [--parent HOST]
otto docker image rm      IMAGE... [-f|--force] [--no-prune] [--parent HOST]
otto docker image prune   -f|--force [-a|--all] [--filter FILTER]... [--parent HOST]
otto docker logs          CONTAINER [--tail N] [--since T] [-t|--timestamps] [-f|--follow]
                          [--parent HOST]
otto docker use-cases     [USE_CASE]
otto docker compose build [USE_CASE [IMAGE]...] [--parent HOST] [--provide CAP=PROJECT]...
                          [--no-cache] [--pull] [--build-arg KEY=VALUE]...
otto docker compose up    [USE_CASE [SERVICE]...] [--parent HOST] [--build] [--force-recreate]
                          [--pull POLICY] [--provide CAP=PROJECT]... [--env KEY=VALUE]...
                          [--env-file PATH]...
otto docker compose down  [USE_CASE [SERVICE]...] [--parent HOST] [--provide CAP=PROJECT]...
otto docker compose ps    [USE_CASE] [-a|--all] [--parent HOST] [--provide CAP=PROJECT]...
otto docker compose logs  [USE_CASE [SERVICE]...] [--tail N] [--since WHEN]
                          [-t|--timestamps] [-f|--follow] [--parent HOST]
                          [--provide CAP=PROJECT]...
```

Every command needs a lab, from the global `--lab` option or `OTTO_LAB`. Every
command takes `-h` or `--help`.

(docker-which-host)=
## Which host

Every docker command runs on a **parent**: a docker-capable lab host, the one
whose daemon holds the containers. Name it with `--parent HOST`. When you omit
it, otto uses:

1. the only docker-capable host the run may target, or
2. when there are several, the one whose `docker_priority` in `lab.json` is
   strictly highest.

A tie at the top is refused, with the tied hosts named; every host at the
default priority of `0` counts as a tie. otto never picks a host by file
order:

```text
lab 'bench' has 2 docker-capable hosts at priority 0 (test1, test3) — name one with --parent, or rank one higher with "docker_priority" in lab.json
```

A `--parent` that names a host that cannot run docker is refused too, with the
hosts that can:

```text
'edge' is not a docker-capable unix host in lab 'example_lab'; docker-capable hosts here: ['docker-host']
```

A use-case deploys on one parent. A deployment that spans hosts is two
use-cases, each brought up with its own `--parent`.

The candidates are the hosts the run may target. When a project declares a
`[project]` scope ({ref}`project-scope`), a docker-capable host outside it is
never the default, and a `--parent` naming one is refused with exit 2 and the
scope's own out-of-scope text ({ref}`project-scope-hosts`). When the lab's only
docker-capable hosts are all outside the scope, the command refuses with exit 2,
naming them and the settings files to widen:

```text
no docker-capable host in lab 'bench' is in scope; capable but outside: test3; widen host_patterns in /home/me/proj/.otto/settings.toml
```

`ps`, `compose ps` and the `image` commands (`image ls` or `images`,
`image rm`, `image prune`) are the exception: without `--parent` they run on
every docker-capable host the run may target.

A `docker_image` product ({ref}`docker-image-kind`) runs its image on the host
its [`match`](../../configuration/declared-products-tools.md#matching) selects,
so build that image there: `otto docker build --parent <that host>`. Without
`--parent` the build goes to the default parent, which in a lab with several
docker hosts may be another one.

A `docker_compose` product ({ref}`docker-compose-kind`) deploys its use-case on
the host its `match` selects. The commands keep the rules above: without
`--parent`, `otto docker compose up`, `down` and `logs` act on the default
parent only, so pass `--parent <that host>` when the product's host is not the
default parent. `otto docker compose ps` asks every docker-capable host without
it, so it finds the stack either way.

`--parent` is otto's option, not docker's `-H` or `--host`: it names a lab
host, never a daemon socket.

(docker-completion)=
## Completion

TAB offers the names that each participating project declares
({ref}`project-scope-help`): the images in `[[docker.images]]`, the use-cases,
the services of the use-case already on the line, the project names, and the
lab's container host ids.

It also offers what a docker daemon last said, once a command has asked it.
`ps`, `compose ps`, `compose up` and `compose down` record that host's
containers; `image ls` (or `images`), `image rm`, `image prune`, `build` and
`compose build` record its images. Each records only for the host it asked.
Container names are kept for 15 minutes and image references for a day.

Those names are offered at `logs CONTAINER` ({doc}`logs`) and `build --tag`
({doc}`build`) for the parent the command would use: the host `--parent` names,
or without it the default of {ref}`Which host <docker-which-host>`. Where that
rule refuses, TAB offers none, because the command would refuse too. TAB
judges the default over the whole lab and every project, while the command
judges it over the hosts the run's projects target. When the two differ, TAB
reads another host's names; name the host with `--parent` then.

`image rm IMAGE` ({doc}`image/rm`) runs on every docker-capable host without
`--parent`, so after the declared images its TAB offers what any of them last
listed: the references of each docker-capable host of the selected labs, each
reference once. With `--parent` it offers that host's alone. It never consults
the default-parent rule, so a lab whose rule refuses still gets them.

A TAB never contacts a host; it reads what the last command recorded.
`otto cache info` ({doc}`../cache/index`) shows which hosts still have
something recorded, and
{doc}`../../architecture/subsystems/completion-cache` describes which command
records what, for how long, and how the record is kept.

(docker-container-hosts)=
## Container hosts

After `otto docker compose up`, the resulting containers appear in
`--list-hosts` under ids of the form `<parent>.<use-case>.<service>`, for
example `test3.integration.api`, where `<parent>` is the lab id of the
docker-capable host the stack runs on. Use them anywhere a host id is
expected:

```console
$ otto --lab unix host test3.integration.api login
$ otto --lab unix host test3.integration.api exec "uname -a"
$ otto --lab unix host test3.integration.api put ./local /remote/path
$ otto --lab unix host test3.integration.api get /etc/os-release ./
```

A declared container's id exists before any `otto docker compose up`: otto
derives it when the lab loads, so `--list-hosts` and tab completion show it at
once. Every declared use-case gets ids under the default parent, unless the
default-parent rule ({ref}`Which host <docker-which-host>`) refuses; a lab whose
rule refuses has none of these until a stack is up. A use-case declared as a
`docker_compose` product ({ref}`docker-compose-kind`) also gets ids under the
product's host, whatever the rule says.

Which projects get these ids is decided from the loaded labs and the `-I` and
`-E` switches, before the lab's hosts are read. A project outside the loaded
lab's `lab_patterns`, or switched off with `-E`, gets none, and
`-I <project>` brings one back. So a project whose `host_patterns` match no host
in the loaded lab still gets ids, under the parent another project puts in
scope. Such a project takes part while the lab is built, and stops taking part
once its hosts are known to match none, so the docker commands do not deploy it
({ref}`project-scope-active`).

Using a container whose stack is not running fails at once, because otto never
starts a container for you ({ref}`docker-start-first`).

A container host has no connection of its own: each command and file transfer
runs on its parent as `docker exec` or `docker cp`.
{doc}`../../architecture/subsystems/docker-hosts` explains why, and
{ref}`docker-exec-logging` says which host's log a command's lines land in.

Configuration lives with the rest of the project's settings: the per-project
`[docker]` tables in {doc}`../../configuration/settings`, and the per-lab
`docker_capable` and `docker_priority` host fields in
{doc}`../../configuration/lab/docker`.

(docker-start-first)=
## Starting containers before you use them

otto never starts a container because you used it. Using a container host
whose stack is not running (declared, but not brought up) fails with a
{class}`~otto.host.errors.ContainerNotRunningError` that names the container
and the ways to start it, and nothing is brought up. Start the stack
explicitly, before anything touches its containers:

```console
$ otto --lab unix docker compose up integration
```

A container that stops after otto has looked up its id fails from
`docker exec` itself. If the `docker ps` check on the parent fails (the daemon
is down, or your login has no permission on its socket), the same error carries
docker's own text. If the parent cannot complete the check at all, the error is
a {class}`~otto.host.errors.HostUnreachableError` naming the container and its
parent.

Deploying the use-case from the shell, or once for a whole test run from a
fixture, is described in
[Deploy a use-case for a test run](../../setup/test-recipes.md#deploy-a-use-case-for-a-test-run).

(docker-persistent-shell-state)=
## Persistent shell state

`run()` on a container host keeps shell state (the working directory,
environment variables and shell variables) across separate calls, the same as
on a `LocalHost` or a `UnixHost`:

```python
await api.run(["cd /tmp", "pwd"])  # prints /tmp
await api.run("export FOO=bar")
await api.run("echo $FOO")  # prints bar
```

`exec()` is the stateless counterpart, safe to call concurrently: each call
starts a fresh `docker exec` on the parent, and its lines are logged on the
container ({ref}`docker-exec-logging`). Use `exec()` to fan out independent
commands, and `run()` when you need state or an interactive flow. A container
`exec()` that times out or is cancelled leaves its command running in the
container ({ref}`docker-exec-stop`).

## Shared directories

A bind mount or named volume in the product's compose file gives one directory
two names: one inside the container, one on the parent that runs the docker
daemon. A `DockerContainerHost` knows that pairing and can translate a path
from either side to the other. The typical case is a test that knows a path
*inside* the container and wants it fetched through the parent, where otto
already has a fully capable {class}`~otto.host.host.Host`.

These mounts are declared in the product's own compose file, under each
service's `volumes:`. There is no `mounts` setting in `settings.toml`: otto
reads what the compose file and the daemon agree on.

Use {attr}`~otto.host.docker_host.DockerContainerHost.mounts` and its three
helpers:

- `mount_for(container_path=...)` returns the covering
  {class}`~otto.host.mount.Mount`, or `None` if the path is not shared. Use
  this to ask.
- `parent_path(container_path)` translates a container-side path to the
  parent. It raises {class}`~otto.host.errors.MountNotFoundError` if the path
  is not under any known mount.
- `container_path(parent_path=...)` is the reverse translation, with the same
  exception when nothing matches.

Each {class}`~otto.host.mount.Mount` also carries `kind` (`"bind"` or
`"volume"`) and `read_only`.

- **Named volumes** are included, with `kind="volume"` and docker's own
  `/var/lib/docker/volumes/<name>/_data` as their parent-side path. That path
  is usually owned by `root`, so reaching a named volume's contents through the
  parent generally needs a parent user with root or `sudo`. A bind source is
  owned by whoever created it.
- **A `tmpfs` mount** is never included, since it has no parent-side path to
  translate to.
- **`read_only`** describes only the **container's** view. The parent side of
  a read-only mount stays fully writable, which makes a mount useful for
  seeding fixture data into a container before it starts reading, not just for
  collecting data out of one.

### Fetch a file through the parent

A test knows that the container writes its log to `/var/log/app/run.log` and
wants that file fetched locally.
{func}`~otto.docker.compose.get_container_host` returns the registered
`DockerContainerHost` for a container host id (the same id
`otto --list-hosts` prints), and raises `KeyError` if no container host by that
id is registered:

```python
from pathlib import Path

from otto.docker import get_container_host

ctr = get_container_host("test3.integration.api")
parent_log = ctr.parent_path("/var/log/app/run.log")  # -> PosixPath on test3
local_dir = Path("./artifacts")
result = await ctr.parent.get([parent_log], local_dir)
assert result.is_ok, result.msg
```

`parent_path` and `container_path` match by **longest prefix**: when one mount
is nested inside another (say `/var/lib/app` and `/var/lib/app/logs` are both
declared), the more specific mount always wins (see
{func}`~otto.host.mount.mount_for`). Matching is also **by path component**,
not by string prefix: a mount at `/var/lib/app` answers for
`/var/lib/app/logs/x.txt`, but never for `/var/lib/application/x`.

Going through the mount is worth it when the parent can do something the
container cannot: fetching a directory tree in one transfer, reading a file
from an image that has no shell or `tar` for `docker cp` to use, or seeding
data before the service starts reading it. For a single file out of a running
container, `ctr.get(...)` is simpler and needs no mount at all.

### The table is per-process

The mount table is read from the docker daemon (`docker inspect`) when the
stack comes up, the same way whether `otto docker compose up` or a use-case
deploy from Python brought it up. It is **in-memory state of the otto process
that brought the stack up**; nothing writes it to `lab.json` or anywhere else
on disk.

A later otto invocation registers each declared container host as a
placeholder with an empty `mounts`, even while the stack is up and healthy. So
bringing the stack up from the CLI and then translating a path from a separate
`pytest` process does not work. Touching the container first does not help
either: `exec`, `run`, `put` and `get` on a placeholder only look up its
container id (and fail when the stack is down), so no mount table is ever
read, and the placeholder object you hold keeps its empty `mounts`.

To translate paths, the process doing the translating must be the one that
brought the stack up: a test that deploys through `compose_up` or a use-case
deploy and then translates, as the example above assumes. On a placeholder,
`mount_for` returns `None`, and the translators raise a `MountNotFoundError`
that names both possible causes (the stack is down, or it came up under a
different invocation).

### The relative bind-source trap

Compose lets a service declare a bind source relative to the compose file's
own directory, for example `./data:/var/lib/app`. otto stages the rendered
compose file in a directory that it deletes and creates again on every deploy.
A relative source like this therefore points at a directory whose contents are
wiped on the *next* `otto docker compose up`, with nothing in the product's
compose file hinting at it.

When `otto docker compose up` stages such a file, it warns, naming the resolved
staging path and noting that it is wiped each time. The fix is an absolute path
on the parent or a named volume. The warning does not fire under `--dry-run`,
since nothing is staged then.

A source that contains `$`, for example `${DATA_DIR}/data:/var/lib/app`, draws
**no warning**, relative or not. Compose interpolates such a value only at `up`
time, and otto's check reads the compose text without evaluating it. If a
variable-driven source resolves to something relative, it is wiped exactly like
a literal `./data` source; otto just cannot tell you so in advance.

#### Files a container left there that you cannot delete

Docker creates a relative bind's directory itself, owned by `root`, and a
container that writes into it as `root` leaves files your login on the parent
cannot delete. otto removes its staging as that login, so the plain removal is
refused (`Permission denied`). When that happens, and the stack has no running
container, otto deletes what is left through docker and carries on, with one
warning naming the path and the image it used. That covers the next
`otto docker compose up` or deploy, `otto docker compose down` of a stopped
stack, and cleanup once the stack has no container left.

For this, otto runs only an image it can tie to the stack: the image of one of
the stack's own containers, an image the project declares under
`[[docker.images]]`, or an image named outright in the compose files it was
just asked to bring up. An image name holding `$` does not count, because otto
does not interpolate it. At cleanup only the declared images apply, and cleanup
keeps the staging of a stack that still has a container, running or stopped,
and warns that it did.

What it will not do:

- **Delete under a running stack.** A container whose bind directory is
  deleted keeps running against a directory that is gone. An
  `otto docker compose up`, a deploy or an `otto docker compose down` fails
  and names the `docker compose -p <project> down` to run on the parent, which
  removes every container under the project's label. Run it, then repeat the
  command. `otto docker compose down` is in that list because it stages the
  compose files before it takes the stack down.
- **Run an image it cannot tie to the stack.** When no such image is on the
  parent (cleanup of a stack that used only pulled images, for example), the
  command fails, says so, and names the directory for someone with root on the
  parent to delete.

This needs docker 25 or later on the parent, and has been tested on a rootful
daemon. With an older docker, the command fails with docker's own message and
names the same directory to delete by hand.

An absolute bind source or a named volume avoids all of this: neither lives in
the directory otto deletes.

### Docker's auto-create behavior

A missing **absolute** bind source is not an error: docker creates it on the
parent, owned by `root:root` and empty. This is normal docker behavior, and
otto does not second-guess it. If a service comes up healthy but finds an
unexpectedly empty directory where it expected seeded data, the usual cause is
that the directory does not exist yet on the parent, not that the image is
broken.

The permissions variant of the same trap: if the image runs as a non-root
`USER`, that user cannot write to a `root`-owned auto-created directory. The
failure is a plain permission-denied error at write time, which points nowhere
near the mount that caused it. otto does not warn about a missing absolute bind
source.

## Where docker runs

- otto users typically do not have local root. Builds and compose runs happen
  on a **remote** docker-capable host whose login can run docker: root, or a
  user in the `docker` group.
- Every docker command runs on the parent over otto's existing connection to
  it, as any `otto host` command does. No local docker daemon is needed.

## Limits

- Builds run on the parent only; there is no local build.
- Networking between containers on different parents is not managed.
- `run()`, `open_session()`, `send()` and `expect()` on a container host need
  an SSH-based `UnixHost` parent: they open a persistent `docker exec -it`
  channel over the parent's SSH connection. A telnet parent or a `LocalHost`
  parent raises `NotImplementedError`. `exec()` still works through any parent
  that is not itself a container; `get` and `put` need a unix host parent.
- The container must provide `/bin/sh`. Distroless or minimal images without a
  shell fail when the session opens.
- `login()` needs an SSH parent (`parent.term == 'ssh'`). A telnet parent is
  refused.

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
