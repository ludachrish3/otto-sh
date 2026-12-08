# Container-image products

*Reference.*

How a product shipped as a docker image gets its coverage counters out of the
container and onto a host otto fetches from. For a container that is itself
under test, brought up by compose, see {doc}`../../docker/deliverable`.

A `kind = "docker_image"` product is a docker image. Instead of being copied
onto the host and run there, it is started with `docker run -d` and removed
with `docker rm`. Its coverage uses the same `GCOV_PREFIX` variables as any
GCC build ({doc}`gcc`). The only new problem is getting the counter files out
of the container, and a bind mount solves it.

## Build an instrumented image

Build the binary with `--coverage` as on the {doc}`GCC page <gcc>`, then copy
it into the image. The docker track's `banner` tool
({doc}`../../../setup/tracks/docker`) is a static C++ build, copied into a small
Alpine image:

```{literalinclude} ../../../examples/quickstart-docker/docker/banner/Dockerfile
:language: docker
```

The project's top-level CMake file instruments its own code and links the
tools statically, because Alpine has no glibc:

```cmake
add_compile_options(--coverage -O0 -g)
add_link_options(--coverage)
# ...
target_link_options(banner PRIVATE -static)
```

The project's settings name the Dockerfile and use the binary's build
directory as the build context, so building the tools and then the image is
two commands:

```console
$ cmake -S . -B build && cmake --build build
$ otto --lab example_lab docker compose build quickstart
```

The `.gcno` files stay in the build tree on the build machine
(`build/src/banner/CMakeFiles/banner.dir/main.cpp.gcno`); only the binary goes
into the image.

(coverage-container-bind-mount)=
## The bind mount

`install` runs the container with `-v <cov_dir>:<cov_dir>`: the same path,
inside and outside. A process inside the container that writes its counters
under `GCOV_PREFIX=<cov_dir>` is, from the daemon host's point of view,
writing ordinary files under `<cov_dir>` on its own filesystem. Nothing
downstream needs to know the writer was in a container: the fetcher and
`otto cov get` see a directory. `GCOV_PREFIX` and `GCOV_PREFIX_STRIP` mean
exactly what they mean for any GCC build; a container only changes *where* the
two variables are set, never what they do. See
{doc}`../../../configuration/declared-products-tools` for every parameter this
kind takes, including why an entry must say `instrumented = true`.

The `banner` image is declared by reference:

```{literalinclude} ../../../examples/quickstart-docker/.otto/settings.toml
:language: toml
:start-after: "# doc: begin image-product"
:end-before: "# doc: end image-product"
```

The entry sets neither gcov variable. For an instrumented product (the
`instrumented = true` above), otto adds both to the `docker run` it issues,
with `<n>` counted from the entry's `build_root`
({ref}`build_root <declared-build-root>`):

```bash
docker run -d --name quickstart-banner \
  -v /tmp/quickstart-docker/banner:/tmp/quickstart-docker/banner \
  -e GCOV_PREFIX=/tmp/quickstart-docker/banner -e GCOV_PREFIX_STRIP=<n> \
  quickstart-banner:latest
```

A few rules follow from where those flags sit:

- They come after `run_args`, just before the image, so they win over an
  `--env-file` in `run_args` and over an `ENV` the image sets.
- A `run_args` that sets either variable itself is refused when the lab loads.
- Every process in the container has them: the image's `CMD`, and each
  `docker exec` the tests run, which inherits the container's environment.
- An entrypoint script that exports its own value still overrides otto's, so
  leave both variables to otto.
- An uninstrumented product gets neither flag, because nothing would clean or
  fetch what it wrote.

With the default `build_root` (the project root) the counters land at their
project-relative paths under `cov_dir`, for example
`/tmp/quickstart-docker/banner/build/src/banner/CMakeFiles/banner.dir/main.cpp.gcda`.

(coverage-container-stopped-read)=
### Reading a stopped container

A product whose image's `CMD` runs for the container's whole lifetime writes
its counters only when that process exits;
{ref}`coverage-container-stop-to-flush` gives the order for a coverage run of
one. Two things write nothing: an exec-form `CMD` runs as PID 1, which ignores
a SIGTERM it does not handle, and `uninstall`'s `docker rm -f -v` kills the
container outright.

For an image named by reference, the report reads the product's objects from
its container, running or stopped ({ref}`coverage-unit-filter`). A stopped
container is read through a short-lived copy of it, so what the stopped
container no longer has is not read: its tmpfs mounts and anything its process
mounted at run time. A dead container, or one being removed, is refused with
its remedy. The read leaves nothing behind: the copy's `otto-scan:*` image and
`otto-scan-*` container are removed when it ends, or, if that removal is cut
short, by the next read's expiry sweep.

## Tarball or reference

`image` is either a `docker save` tarball path or a `registry/name:tag`
reference, told apart by suffix alone: a value ending in `.tar`, `.tar.gz` or
`.tgz` is a tarball. See {doc}`../../../configuration/declared-products-tools`
for the full parameter list.

| `image` | What `install` does |
|---|---|
| a tarball | stages it under `stage_dir`, loads it with `docker load -i`, then removes the staged file |
| a reference, `pull = false` (the default) | checks it is present with `docker image inspect`; an absent image fails `install`, naming itself |
| a reference, `pull = true` | runs `docker pull` on every install |

::::{md-tab-set}
:::{md-tab-item} Reference
```toml
[[products]]
name = "banner"
kind = "docker_image"
image = "quickstart-banner:latest"
instrumented = true
match = { id = "docker-host" }
```
:::
:::{md-tab-item} Tarball
```toml
[[products]]
name = "banner"
kind = "docker_image"
image = "build/banner-image.tar"   # from: docker save -o build/banner-image.tar quickstart-banner:latest
stage_dir = "/tmp"
instrumented = true
match = { id = "docker-host" }
```
:::
::::

`pull = true` is refused on a tarball. Keep the default `pull = false` for a
lab that cannot reach a registry, and set `pull = true` only where one is
reachable. `banner` uses the reference form: `otto docker compose build`
builds `quickstart-banner:latest` on the parent host, so the image is already
in the daemon's cache. The tarball form, with its staging, is described under
{ref}`docker-image-kind`.

A reference has no local file to read the image's objects from, so capturing
its counters logs one DEBUG line, visible with `--log-level debug`:

```text
<product>: object list unavailable: image <ref> is a reference, not a local tarball
```

It needs no action: each `.gcda` file is then paired with its notes by its own
path, under the project root ({ref}`coverage-pairing-errors` lists what can go
wrong there).

## What is removed

`uninstall` removes the container (`docker rm -f -v`) and never the image, for
a tarball product as for a reference one. The staged tarball under the entry's
`stage_dir` is removed right after a successful `docker load`. See
{doc}`../../../configuration/declared-products-tools` for the exact rule.

## Logs

`docker logs <container_name>` is saved as
`logs/<host_id>/<product>/debug/container.log` whenever product logs are
collected: `otto host <id> get-product-logs` and `Host.uninstall`'s own
collect-then-remove sequence both do this.

```console
$ otto --lab mylab host docker-host get-product-logs
```

- `otto test` calls neither one, so a test module that installs and removes its
  own products must collect the container's logs itself before it removes the
  container: `docker logs` needs the container to still exist.
- `docker logs` captures only the container's PID 1. Whatever a test runs
  against it separately, with `docker exec`, never reaches `container.log`.
- A container that is already gone (an earlier `otto run uninstall` removed it)
  has no logs to collect. The collection notes it,
  `container <name> is gone; no docker logs to collect`, and carries on, so a
  `cleanup` after an `uninstall`, or a second `cleanup`, succeeds. Any other
  `docker logs` failure (an unreachable daemon, for example) is still
  reported.

(coverage-container-root-owned-files)=
## Root-owned files

A container commonly writes its counters as whichever user its own process
runs as, not the lab's SSH user: often root, inside a minimal image with no
user management of its own. That is why the counter reset deletes through
`sudo`, the same elevated delete a `kmod` product's kernel-written counters use
({doc}`kernel-modules`).

The write side needs the same care. Docker creates a missing bind-mount source
directory itself, owned by `root:root` with mode `0755`. A container whose own
process is not root then cannot write under `GCOV_PREFIX=<cov_dir>`, silently:
no error appears anywhere otto reports, only an empty fetch afterward. Either
run the container as root, or create `<cov_dir>` writable for the container's
user before `install`:

```console
$ otto --lab mylab host docker-host exec --sudo 'install -d -m 777 /tmp/quickstart-docker/banner'
```

## Compose is the other path

A container can also be the thing *under test* rather than the vehicle for a
product: a service your tests talk to, running in a container the lab brought
up with `docker compose`. That case is `[docker.use_cases]`. The container
becomes an ordinary lab host, and a `shell` product is declared for it exactly
as for any Unix host (with an absolute `stage_dir`), because the image itself
carries no product of otto's own.

- No kind declares a tool already built into the image: a `shell` product
  copies its `artifact` in on every install. To skip that copy, give the entry
  a `class` whose `stage` does nothing ({ref}`class-entries`), and keep
  `artifact` naming the local build the image's binary came from, which
  coverage reads the product's objects from.
- `otto run install` installs into a project's own container once its stack is
  up, as the track does
  ({ref}`a project's own containers <fleet-owned-containers>`). To have
  `otto run install` bring the stack up as well, declare the use case as a
  `docker_compose` product ({ref}`docker-compose-kind`; the order is in
  {ref}`stacks-that-are-products`).
- otto does not start the process a compose service's `CMD` runs, so it sets no
  gcov variable for it. To have otto set them, make that image a
  `docker_image` product.

{doc}`../../docker/deliverable` is the worked example, with a product's
`cov_dir` in a directory the compose file mounts, and
{doc}`../../docker/use-cases` is the compose reference. `docker_image` is the
opposite shape: the image *is* the deliverable, run as a product on a host
that already exists.

(coverage-container-host-example)=
### Collecting from the container

A container host is an ordinary coverage host, so `[coverage] hosts` may name
it. The docker track installs two `shell` products, `wordcount` and `shout`,
into its compose container:

```{literalinclude} ../../../examples/quickstart-docker/.otto/settings.toml
:language: toml
:start-after: "# doc: begin compose-products"
:end-before: "# doc: end compose-products"
```

```{literalinclude} ../../../examples/quickstart-docker/.otto/settings.toml
:language: toml
:start-after: "# doc: begin coverage"
:end-before: "# doc: end coverage"
```

- `match` selects the container by its host ID
  ({ref}`host identity <host-identity>`).
- `stage_dir` is absolute, for the reason
  [Declare the products](../../../setup/tracks/docker.md#declare-the-products)
  gives.
- `cov_dir` is left at its default, `/tmp/<name>`, which any user can create.
- `hosts` names the parent too, for the image product
  ([Coverage](../../../setup/tracks/docker.md#coverage) says why).

A project with only container products names only the container in `hosts`.

The track builds its tools on the build machine. A product can instead be
compiled in a builder container with the project mounted at `/build`. Its
counters then carry `/build/...` paths, which pair with their `.gcno` files by
path even though `/build` exists nowhere in the lab
({ref}`coverage-build-requirement`). Declare `build_root = "/build"` on the
entry, so `{gcov_prefix_strip}` drops exactly that directory
({ref}`build_root <declared-build-root>`):

```console
$ docker run --rm -v "$PWD":/build -w /build gcc:13 \
    sh -c 'cmake -S . -B build && cmake --build build'
```

```toml
[[products]]
name = "wordcount"
kind = "shell"
artifact = "build/src/wordcount/wordcount"
build_root = "/build"
stage_dir = "/opt/quickstart"
match = { id = "docker-host\\.quickstart\\.tools" }
```

`otto run install` stages and installs the products into the container and
creates `stage_dir`, as on any host. It never creates a `cov_dir`: the tool's
own process creates it as it writes its first counters, so a `cov_dir` that
user cannot create (one under `/var` for a user that is not root, for example)
must be made writable first. The default `/tmp/<name>` needs nothing. The tests
then run each tool with `GCOV_PREFIX` and `GCOV_PREFIX_STRIP` set, through one
helper:

```{literalinclude} ../../../examples/quickstart-docker/pylib/quickstart_docker/tools.py
:language: python
:pyobject: run_tool
```

One thing differs from a bare host: the stack must be up when coverage is
fetched. otto does not start containers on use. A stopped container fails the
fetch of every product on it, each reported as a failed product:

```text
<id>/<product>: fetch failed: Container '<id>' is not running: ...
```

The message names the remedy, `otto docker compose up <use-case>`.
`otto cov get` then exits `1` naming it ({doc}`../get`); `otto test --cov`
warns and still passes ({doc}`../during-tests`).

A compose container host's counters stay inside the container, so stop a
long-running product's process there, not the container. If the container was
stopped, bring the stack back up with a plain `otto docker compose up
<use-case>` and an unchanged compose configuration, which starts the stopped
container again with its files, then fetch. A changed configuration recreates
the container instead, and its counters are lost. The track's tools exit after
each run, so they need none of this.

## See also

- {doc}`gcc`: the build flags and the `GCOV_PREFIX` rules a container shares.
- {doc}`../../../setup/tracks/docker`: the docker track, end to end.
- {doc}`../../../configuration/declared-products-tools`: every
  `docker_image` parameter.
