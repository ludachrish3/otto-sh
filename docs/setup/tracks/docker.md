# Docker track: tools in containers

*Tutorial.*

Build, install and test tools in containers on a docker host, ending with one
coverage report. For the same tools on a plain Linux host, see {doc}`shell`.

## What you will build

This {term}`track` puts the shell track's tools in containers on a Linux host
that runs Docker, the **docker parent**. It ships the tools two ways:

- `wordcount` and `shout` are copied into a running container that a compose
  **use-case** brings up. A use-case is a named set of compose files that otto
  deploys together.
- `banner`, a third tool, is baked into an image of its own and runs in its
  own container.

otto builds both images on the docker parent, brings the stack up, and
installs and tests the tools from your build machine. By the end you will
have:

- built two images and deployed a compose stack with `otto docker`;
- installed the tools with `otto run install`, and seen a container become a
  lab host of its own;
- run end-to-end tests in the containers and unit tests on the build machine;
- produced one coverage report that combines three
  {term}`tiers <coverage tier>`: the end-to-end tests, the unit tests and a
  session by hand;
- driven the tools with command-line flags of your own, and taken the whole
  stack down again.

The track takes these steps, in this order:

1. [Get the example](#get-the-example) and point it at your docker host.
2. [Build the project](#build-the-project).
3. [Declare the images and the use-case](#declare-the-images-and-the-use-case),
   build them and bring the stack up.
4. [Declare the products](#declare-the-products) and install them.
5. [Review the end-to-end tests](#review-the-end-to-end-tests).
6. [Run the unit tests](#run-the-unit-tests).
7. [Collect coverage](#coverage) from all three tiers and report it.
8. [Drive the tools with your own flags](#options).
9. [Clean up](#clean-up).

The shell track's monitoring step does not apply here; [Monitoring](#monitoring)
says why.

## What you need

- **A Linux host you can reach over SSH that runs Docker with Compose**, where
  your login may run `docker` ([Where docker
  runs](../../cli/docker/index.md#where-docker-runs)). This is the docker
  parent.
  - The buildx plugin is recommended, not required. otto runs plain
    `docker build`, and without buildx docker falls back to its legacy
    builder, which builds these images too but prints a deprecation warning.
    On Debian and Ubuntu, buildx is a package of its own, `docker-buildx`;
    `docker buildx version` answers when it is there.
  - Your login also needs `sudo` there. `banner`'s container writes its
    counters as root, and otto clears them with `sudo` ({ref}`root-owned
    files <coverage-container-root-owned-files>`). Without it,
    `otto cov clean` and the clean before an end-to-end run's first test fail
    on `banner`. otto answers `sudo`'s prompt with the login's password from
    `lab.json`, so either a password or `NOPASSWD` works
    ({doc}`../../cli/host/capabilities/privilege`).
- **The same CPU architecture on that host as on the build machine.** The
  tools are built on the build machine as static binaries and copied into the
  containers; nothing is compiled on the host.
- **`alpine:3.20` on the host**, or a registry it can pull it from: both
  images start from it.
- **On the build machine:** CMake 3.24 or newer, g++ with its static C and C++
  libraries (Debian and Ubuntu install them with g++), and git.
  [Coverage's prerequisites](../../cli/cov/index.md#prerequisites) list what
  the coverage commands need there.
- **GoogleTest**, installed (`libgtest-dev` on Debian and Ubuntu) or
  downloaded by the build. If the build machine is offline, install it first;
  {doc}`../../installation` covers installing otto itself offline.
- **The shared setup done:** {doc}`../shared-setup`.

The captures on this page were taken with these versions:

```{literalinclude} ../../examples/captures/qs-docker-versions.txt
:language: text
```

The `fleet of interest` line is explained under [Preview the
install](#preview-the-install).

## Get the example

Download {download}`quickstart-docker.tar.gz </_static/generated/examples/quickstart-docker.tar.gz>`
and unpack it:

```console
$ tar xzf quickstart-docker.tar.gz && cd quickstart-docker
```

`lab_data/lab.json` declares one placeholder host, `docker-host`. Replace its
address and login with your docker host's, the same edit as [one host,
written inline](../shared-setup.md#one-host-written-inline). Keep its
`docker_capable: true`, which lets otto build and deploy there
({doc}`../../configuration/lab/docker`).

Then make the project a git repository and tell your shell where it is. If
git asks who you are, set `git config user.name` and `git config user.email`
first:

```console
$ git init && git add -A && git commit -m "quickstart-docker"
$ export OTTOPATH=$PWD
$ export OTTO_XDIR=~/otto-runs
```

The project is a git repository because coverage records the commit each run
measured. `OTTOPATH` tells otto where the project is, and `OTTO_XDIR` puts
each command's output under `~/otto-runs/`
({ref}`invocation-output-directory`).

Check that otto reaches your host, as in {ref}`the shared setup's first
success <shared-setup-first-success>`. `--list-hosts` already lists
`docker-host.quickstart.tools`: a declared container host exists as an id
before its stack is up ([Container
hosts](../../cli/docker/index.md#container-hosts)), but using it before `up`
fails.

```{important}
**Probe `docker-host`, the Unix parent, and paste the pin it prints into its
entry in `lab_data/lab.json`:** `otto --lab example_lab host docker-host probe`.
Unpinned, each otto command that needs its userland probes it again. Its
container hosts need no userland pin.
{doc}`../../configuration/lab/probing-hosts` shows what the pin looks like and
where it goes. Then commit the change: `git commit -am "pin docker-host"`.
```

## Build the project

Configure and build with CMake:

```console
$ cmake -S . -B build && cmake --build build
```

```{literalinclude} ../../examples/quickstart-docker/CMakeLists.txt
:language: cmake
:caption: CMakeLists.txt
```

```{literalinclude} ../../examples/quickstart-docker/src/banner/CMakeLists.txt
:language: cmake
:caption: src/banner/CMakeLists.txt
```

The build is {doc}`the shell track's <shell>`, plus `banner`, a third tool
that links the same library. The tools link statically because alpine has no
glibc. CMake compiles with absolute source and object paths, so the three
`main.cpp` files stay apart. That is all {ref}`the one build requirement
<coverage-build-requirement>` asks.

Build before the images: `banner`'s image copies its binary out of the build
directory.

## Declare the images and the use-case

The `[docker]` table declares the two images, the compose file and the
use-case that names it:

```{literalinclude} ../../examples/quickstart-docker/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin docker"
:end-before: "# doc: end docker"
```

- Each `[[docker.images]]` entry names an image, its `Dockerfile` and its
  build context. otto tags each one `<name>:latest`.
- `[[docker.composes]]` names a compose file and the services otto deploys
  from it.
- `[[docker.use_cases]]` groups compose files under one name, `quickstart`,
  that the `otto docker compose` commands take.

The compose service runs the runtime image:

```{literalinclude} ../../examples/quickstart-docker/docker/runtime/Dockerfile
:language: docker
:caption: docker/runtime/Dockerfile
```

```{literalinclude} ../../examples/quickstart-docker/docker/runtime/compose.yml
:language: yaml
:caption: docker/runtime/compose.yml
```

`banner`'s image carries its binary:

```{literalinclude} ../../examples/quickstart-docker/docker/banner/Dockerfile
:language: docker
:caption: docker/banner/Dockerfile
```

Three rules these files follow:

- `banner`'s build context is the build directory that holds its binary, so
  the tools must be built before the image.
- A long-running process belongs in the image's `CMD`, never in a command
  backgrounded with `&` ({ref}`a long-running product
  <declared-long-running>`). A container whose main process exits stops, and
  otto then registers no host for it.
- Docker reads a `.dockerignore` only at the root of a build context. Neither
  context here is the {term}`project root`, so the example needs none
  ({ref}`invocation-output-directory` says when one does).

### Preview the build and the deployment

List what the use-case holds, then preview the build and the deployment. A
dry run contacts no host:

```console
$ otto --lab example_lab docker use-cases quickstart
$ otto --lab example_lab -n docker compose build quickstart
$ otto --lab example_lab -n docker compose up quickstart
```

```{literalinclude} ../../examples/captures/qs-docker-use-cases.txt
:language: text
```

```{literalinclude} ../../examples/captures/qs-docker-build-dry.txt
:language: text
```

```{literalinclude} ../../examples/captures/qs-docker-up-dry.txt
:language: text
```

The `Output directory` lines are the docs build's, under `/tmp/otto-gs`;
yours are your own. The `/tmp/otto-docker-<login>/...` paths are otto's
staging on the parent, in the private directory of the account the parent
logs in as ({ref}`docker-staging`). Yours differ in that login and in the
suffix explained below.

### Build the images and bring the stack up

Run the same two commands without `-n`. The build prints docker's own log,
which is not shown here:

```console
$ otto --lab example_lab docker compose build quickstart
$ otto --lab example_lab docker compose up quickstart
```

```{literalinclude} ../../examples/captures/qs-docker-up.txt
:language: text
```

The last lines are what matters: the `tools` service's container is now the
lab host `docker-host.quickstart.tools`. Its id joins the parent, the
use-case and the service ([Container
hosts](../../cli/docker/index.md#container-hosts)).

The captures' compose project ends in `docs` because they were taken with
`OTTO_COMPOSE_SUFFIX=docs`. Yours ends in your login name
({ref}`docker-use-case-naming`).

`up` staged its compose files in the parent's private staging directory and
keeps them there; [Clean up](#clean-up) removes them. The build removes its
own staged inputs once it has run. {ref}`docker-first-deploy` is the same
sequence for a project of your own.

:::{admonition} Check your work
:class: tip

`up` ends with `1 container(s) registered` and names
`docker-host.quickstart.tools`. If it registers no container, the service's
main process exited; check the image's `CMD`.
:::

## Declare the products

`wordcount` and `shout` are `shell` products on the container host:

```{literalinclude} ../../examples/quickstart-docker/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin compose-products"
:end-before: "# doc: end compose-products"
```

Their `stage_dir` is absolute because a container host has no default
staging directory and no login home. `match` selects the container by its
host id, with each dot escaped.

`banner` is the image itself, a `docker_image` product on the parent:

```{literalinclude} ../../examples/quickstart-docker/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin image-product"
:end-before: "# doc: end image-product"
```

`image` names the image by the exact reference the build tagged it with: an
entry's `name` plus `:latest` ({ref}`docker-build-naming`), here
`quickstart-banner:latest`. That reference is the only link between the
product and its `[[docker.images]]` entry. The install looks the reference up
on the host that the product's
[`match`](../../configuration/declared-products-tools.md#matching) selects,
so the image must be built there, unless the entry sets `pull = true`
({ref}`docker-image-kind`). `compose build` above built it along with the
use-case's images. A project with a `docker_image` product and no use-case
builds it with `otto docker build --parent <host>`, naming that host
({doc}`../../cli/docker/build`).

`otto run install` reaches the container because the project owns products on
it ({ref}`a project's own containers <fleet-owned-containers>`). It never
starts the stack, which is why the stack went up first
({ref}`docker-start-first`).

### Preview the install

The dry run contacts no host:

```console
$ otto --lab example_lab -n run install
```

```{literalinclude} ../../examples/captures/qs-docker-install-dry.txt
:language: text
```

The lab-wide commands log `fleet of interest: 2 of 3 lab hosts`: the parent
and its container. The third host is otto's {ref}`built-in local host
<overview-local-host>`, which lab-wide commands leave out.

### Install the tools

```console
$ otto --lab example_lab run install
```

```{literalinclude} ../../examples/captures/qs-docker-install.txt
:language: text
```

Reading the output:

- **`banner`:** the `docker container inspect` line is its installed check,
  and the daemon's "No such container" is its "not installed yet" answer.
  otto then runs the image with `docker run -d`.
- **`wordcount` and `shout`:** their `test -x` checks fail in the container,
  so otto copies each tool to the parent and from there into the container
  with `docker cp`.

Lines tagged `@docker-host:tools` are the container host's own; the tag joins
the parent's id and the service. They include each command it runs in the
container and what the command prints ({ref}`docker-exec-logging`). The steps
that carry out a file transfer on the parent, `docker cp` among them, are
tagged `@docker-host`. otto works on the parent and the container at once, so
their lines interleave differently on each run.

:::{admonition} Check your work
:class: tip

Run `otto --lab example_lab run install` again. It prints
`banner: skipped — already installed` instead of running `docker run` again,
and passes over the two tools the same way.
:::

{ref}`docker-image-kind` documents every field of a `docker_image` entry, and
{ref}`customize-docker-image-product` adds a step to one with a subclass.
{doc}`../../configuration/declared-products-tools` documents those of a
`shell` entry.

## Review the end-to-end tests

Three settings keys make the project's Python code available
({doc}`../../configuration/settings`):

```{literalinclude} ../../examples/quickstart-docker/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin libs"
:end-before: "# doc: end libs"
```

`libs` puts `pylib` on the import path, and `tests` is where `otto test` finds
this page's tests. `init` imports `quickstart_docker` at startup, which
registers the project's options classes and defines two instructions
([Options](#options)).

The tests run each tool through one helper, `run_tool`:

```{literalinclude} ../../examples/quickstart-docker/pylib/quickstart_docker/tools.py
:language: python
:caption: pylib/quickstart_docker/tools.py
```

```{literalinclude} ../../examples/quickstart-docker/tests/test_tools.py
:language: python
:caption: tests/test_tools.py
```

The helper finds which host has the product, then runs the tool there:

- `wordcount` and `shout` run in the compose container with `GCOV_PREFIX`
  and `GCOV_PREFIX_STRIP` set, as in {doc}`the shell track <shell>` ({ref}`a
  tool run once per test <coverage-run-per-test-case>`). Each writes its
  counters as it exits.
- `banner` runs in its own container through `docker exec` on the parent.
  otto set both variables on `banner`'s own `docker run`, so its container
  already has them, and the helper adds nothing
  ({doc}`../../cli/cov/instrumenting/containers`).

The last test walks the {term}`fleet` with `include_containers=True`:
containers join the walk only on request ({doc}`../selecting-hosts`).

You run these tests, with coverage on, in the [Coverage](#coverage) step.

## Run the unit tests

The unit tests exercise the library on the build machine:

```{literalinclude} ../../examples/quickstart-docker/tests/unit/test_text.cpp
:language: cpp
:caption: tests/unit/test_text.cpp
```

The build already compiled them. Run the binary:

```console
$ ./build/tests/unit/unit_tests
```

```{literalinclude} ../../examples/captures/qs-docker-unit.txt
:language: text
```

The first line names the GoogleTest the build used, so its path can differ
from yours. The run's counters stay in `build/`, where the report reads them
as the unit tier.

## Coverage

The project declares three tiers:

```{literalinclude} ../../examples/quickstart-docker/.otto/settings.toml
:language: toml
:caption: .otto/settings.toml
:start-after: "# doc: begin coverage"
:end-before: "# doc: end coverage"
```

`hosts` names both hosts ({ref}`coverage-configuration`), because the
counters land in two places:

- `wordcount` and `shout` write theirs in the container.
- `banner` writes its counters under its `cov_dir`, which the bind mount puts
  on the parent, so the parent is where they are fetched from.

Collect the tiers in the order below. {doc}`../../cli/cov/three-tiers`
explains the order, and {doc}`../../cli/cov/report` the rules the report
applies. The stack must be up whenever coverage is fetched
({ref}`coverage-container-host-example`).

### Zero the counters

```console
$ otto --lab example_lab cov clean
```

This zeroes every product's counters, on the parent and in the container
({doc}`../../cli/cov/clean`).

### Exercise a tool by hand

Run `wordcount` twice in the container, with `GCOV_PREFIX` alone.
`/tmp/wordcount` is its `cov_dir`, the default `/tmp/<name>`. With no strip,
its counters keep their whole path, and {ref}`the shell track
<manual-run-no-strip>` says why that pairs:

```console
$ otto --lab example_lab host docker-host.quickstart.tools exec 'GCOV_PREFIX=/tmp/wordcount /opt/quickstart/wordcount by hand; GCOV_PREFIX=/tmp/wordcount /opt/quickstart/wordcount once more'
```

```{literalinclude} ../../examples/captures/qs-docker-manual-run.txt
:language: text
```

### Record the session as the manual tier

Fetch the counters and record them under a ticket:

```console
$ otto --lab example_lab cov get --tier manual --ticket QS-1 --tester-name docs --tester-email docs@example.invalid
```

```{literalinclude} ../../examples/captures/qs-docker-cov-get-manual.txt
:language: text
```

As with the install, the parent's lines and the container's interleave
differently on each run. Reading the output:

- Only `wordcount` ran, so only `wordcount` is captured.
- `otto-no-cov-dir` means `shout` has no counters in the container.
- `banner`'s `cov_dir` exists, because docker made it for the bind mount, but
  holds no counters yet, so its archive is empty.
- The `skipped` line counts the system headers the tool compiled in, which
  are not the project's sources.

`--tester-name` and `--tester-email` record who did the testing. Leave them
out to record your own login and git email ({doc}`../../cli/cov/get`, which
also covers a product whose counters cannot be fetched).

`otto cov get` stored the capture under `.otto/coverage/manual/`. Commit it:

```console
$ git add .otto/coverage/manual && git commit -m "manual coverage QS-1"
```

This commit comes before the end-to-end run because a report only takes an
end-to-end capture taken at `HEAD` ({ref}`the report's commit rule
<coverage-capture-commit>`). Commit any other change, a settings edit
included, before the run too: a commit made after it leaves the capture at an
older commit, and the report refuses it.

### Run the end-to-end tests with coverage

Run the tests with coverage on, into a directory of your choosing.
`--no-random` keeps the test order stable:

```console
$ otto --lab example_lab test --cov --cov-dir ~/otto-runs/quickstart-docker/e2e --no-random TestTools
```

```{literalinclude} ../../examples/captures/qs-docker-test-cov.txt
:language: text
```

The summary reads `6 passed`. Along the way:

- The run cleared every product's counters before the first test and again
  after collection. `banner`'s were cleared through `sudo`, because its
  container wrote them as root.
- Here too the parent's lines and the container's interleave differently on
  each run.
- With `--log-level debug`, a DEBUG line `object list unavailable` appears
  for `banner`. It is expected: the report reads `banner`'s binary from its
  container instead, as the next step explains.

`--cov-dir` refuses a run whose `cov/` is not empty, so a second run adds
`--overwrite-cov-dir` or names a new directory ({ref}`coverage-cov-dir`).

### Report all three tiers

The unit run's counters are already in `build/`. Report all three tiers
({doc}`../../cli/cov/report`):

```console
$ otto --lab example_lab cov report ~/otto-runs/quickstart-docker/e2e --dir ~/otto-runs/quickstart-docker/report
```

```{literalinclude} ../../examples/captures/qs-docker-report.txt
:language: text
```

The `unit unit/banner:` line is the unit tier and its one view, named for
`banner`. The view keeps only that product's sources, `textlib`'s among them
since `banner` links `textlib` ({ref}`what the unit report counts
<coverage-unit-filter>`). The log names no line for the other two tiers, but
the report loads both.

`banner` is declared by an image reference, so it has no local artifact to
read its object list from. The report needs that list to know which sources
are `banner`'s, so it finds the binary in the container, running or stopped,
and copies it out to read the list. A container you stopped to flush a
long-running process's counters needs no restart
({ref}`coverage-container-stopped-read`). With neither the container nor its
image on the parent, the report refuses (`image-missing`), so report before
you remove the image.

:::{admonition} Check your work
:class: tip

The report ends with `Coverage: 100.0% overall (4 files)`. Open
`~/otto-runs/quickstart-docker/report/index.html` to see all three tiers, and
which tier covered each line.
:::

## Monitoring

This track skips monitoring. Its tools run in containers, and `otto monitor`
leaves container hosts out of its walk ({ref}`a project's own containers
<fleet-owned-containers>`). Monitor the parent like any Linux host:
{doc}`../../cli/monitor/live`, and {doc}`../../extend/custom-parsers` for a
metric of your own; {doc}`shell` shows one.

## Options

A project adds command-line flags of its own to otto's commands by declaring
options classes. This project declares four, one of each kind
([Options](../shared-setup.md#options)), and each one drives the tools:

```{literalinclude} ../../examples/quickstart-docker/pylib/quickstart_docker/options.py
:language: python
:caption: pylib/quickstart_docker/options.py
:start-after: "# doc: begin option-kinds"
:end-before: "# doc: end option-kinds"
```

| Class                | Flag               | Offered by                   |
|----------------------|--------------------|------------------------------|
| `DockerOptions`      | `--docker-timeout` | every otto command           |
| `DockerSuiteOptions` | `--docker-rounds`  | `otto test`                  |
| `DockerRunOptions`   | `--docker-json`    | every `otto run` instruction |
| `DockerBannerOptions` | `--docker-text`   | `otto run docker-banner` only |

`--docker-timeout` is read by `run_tool`, the helper in [Review the
end-to-end tests](#review-the-end-to-end-tests), which passes it to `exec` on
the container or the parent. The class is registered for every command, but
only `otto test` and `otto run` reach the helper; other commands accept the
flag and ignore it. [Which commands run which
hook](../options-advanced.md#which-commands-run-which-hook) shows how a flag
reaches every command for real.

The init module registers the classes by name, and defines two instructions
that run the tools. Both read `--docker-json`; only `docker-banner` takes
`--docker-text`:

```{literalinclude} ../../examples/quickstart-docker/pylib/quickstart_docker/__init__.py
:language: python
:caption: pylib/quickstart_docker/\_\_init\_\_.py
:start-after: "# doc: begin option-registrations"
:end-before: "# doc: end option-registrations"
```

### Give an instruction its own flag

Hand `banner` a line in its container:

```console
$ otto --lab example_lab run docker-banner --docker-text "hello docker"
```

```{literalinclude} ../../examples/captures/qs-docker-options-banner.txt
:language: text
```

`banner` printed the word count in brackets, then the words.

### Combine flags of different kinds

Check all three tools, with the result as JSON and a longer timeout:

```console
$ otto --lab example_lab run docker-check --docker-json --docker-timeout 60
```

```{literalinclude} ../../examples/captures/qs-docker-options-check.txt
:language: text
```

`--docker-text` belongs to `docker-banner` alone: `otto run docker-check
--docker-text x` stops with `No such option`.

### Read a flag in a test

A test reads the `otto test` class:

```{literalinclude} ../../examples/quickstart-docker/tests/test_option_kinds.py
:language: python
:caption: tests/test_option_kinds.py
```

```console
$ otto --lab example_lab test --no-cov --no-random --docker-rounds 2 TestOptionKinds
```

```{literalinclude} ../../examples/captures/qs-docker-options-test.txt
:language: text
```

{doc}`../options-classes` explains each way to read a value.

## Clean up

{ref}`teardown-recipe` is the order for taking any lab down. This track skips
its two uninstall steps: `wordcount` and `shout` live only in the stack's
container and go with it, and `cleanup` uninstalls `banner` itself. So the
order here is:

1. Take the stack down.
2. Run `cleanup`.
3. Remove the images, and `banner`'s counter directory, by hand.

### Take the stack down

```console
$ otto --lab example_lab docker compose down quickstart
```

`down` first lists the files it staged on the parent (the shell function and
the `d` and `f` lines), then runs `docker compose down` on exactly those
files:

```{literalinclude} ../../examples/captures/qs-docker-down.txt
:language: text
```

`down` never removes the files otto staged on the parent, because the next
`down` reads them back to scope what it stops ([what `down`
removes](../../cli/docker/use-cases.md#what-down-removes)).

### Run cleanup

`cleanup` removes the staged files once the stack has no containers. It also
removes `banner`'s container ([what `cleanup` takes off the
lab](../../cli/run/defaults.md#what-cleanup-takes-off-the-lab)). `wordcount`
and `shout` went with their container, so `cleanup` finds nothing of theirs
to remove:

```console
$ otto --lab example_lab run cleanup --no-reset-impairments --no-remove-tunnels
```

```{literalinclude} ../../examples/captures/qs-docker-cleanup.txt
:language: text
```

`cleanup` acts on the whole lab, not only this project. The two flags are the
recipe's opt-outs for a shared lab: they keep it off every impairment and
otto {term}`tunnel` in the lab, other people's included. On the parent,
`cleanup` saves `banner`'s `docker logs` with the run's output, removes its
container, and removes the stack's staging; the removal checks again, in the
same command, that the stack has no containers. The closing `skipped` line is
the container host it passed over, which the recipe explains.

### Remove the images and the counter directory

`cleanup` leaves the two images, because otto removes no product image
({ref}`what cleanup leaves behind <cleanup-leaves>`). Remove them
({doc}`../../cli/docker/image/rm`):

```console
$ otto --lab example_lab docker image rm quickstart-runtime:latest quickstart-banner:latest
```

It prints docker's own `Untagged:` and `Deleted:` lines for each image.

Docker created `banner`'s `cov_dir` as root for the bind mount, and it stays.
Remove it with `sudo`:

```console
$ otto --lab example_lab host docker-host exec --sudo 'rm -rf /tmp/quickstart-docker'
```

It logs the command and prints nothing else when it succeeds.

## Next steps

- {doc}`../coverage`: coverage for your own products.
- {doc}`../writing-tests`: tests of your own.
- {doc}`../defining-products-and-tools`: products and tools of your own.
- {doc}`../../cli/cov/instrumenting/containers`: coverage from a
  `docker_image` product, and a product compiled in a builder container.
- {doc}`../../cli/docker/use-cases`: use-cases that several projects
  contribute to.
- {doc}`../../cli/docker/first-deploy`: the build-and-deploy sequence for a
  project of your own.
