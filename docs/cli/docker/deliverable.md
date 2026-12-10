(docker-deliverable)=
# A built image with lab data

*How-to guide.*

Build one image and deploy it with values from the lab, then make the stack a
product with a program under test inside. For the smallest deployment, one
image and no lab values, see {doc}`first-deploy`.

The page covers four jobs:

- your Dockerfile `ADD`s a tarball that lives elsewhere in your project, outside
  the image's build context;
- your compose file needs values from the lab, such as the address of the
  device the container talks to, or a value in that device's `metadata`;
- `otto run install` should build the image and bring the stack up, and
  `otto run cleanup` should take it down;
- a program under test is installed into the container, and its coverage
  counters are written to a directory the compose file mounts.

Steps 1 to 3 deploy the stack by hand with `otto docker compose up`. Steps 4
to 7 make it a product, so the ordinary `otto run` commands do it.

Download {download}`docker-deliverable.tar.gz </_static/generated/examples/docker-deliverable.tar.gz>`
and unpack it:

```bash
tar xzf docker-deliverable.tar.gz && cd docker-deliverable
```

Its layout:

```text
docker-deliverable/
├── .otto/settings.toml
├── lab_data/lab.json            # docker-host (the parent: it runs the containers), edge
├── docker/api/
│   ├── Dockerfile
│   ├── compose.yml
│   └── deliverable.env          # more env for the stack (step 4)
├── src/agent/agent.c            # the program under test (step 5)
├── output/                      # what the previews in steps 3, 4 and 7 print
├── pylib/deliverable/           # not used here: the kind's customization example
└── third_party/sdk/sdk-1.0.tar.gz
```

The image's build context is `docker/api/`. The tarball is in
`third_party/sdk/`, which is outside the context.

The example ships its own lab: `[[lab.sources]]` in its settings points otto
at `lab_data/` ({ref}`A source declared in the project <project-declared-lab-sources>`),
and `lab.json` is an ordinary lab file ({doc}`../../configuration/lab-config`).
A lab you already use works the same way; the host ids below are the only
thing this page takes from it.

## 1. Put a file from elsewhere into the build context

The Dockerfile names the tarball by a path *inside* its context, as every
`ADD` and `COPY` must:

```{literalinclude} ../../examples/docker-deliverable/docker/api/Dockerfile
:language: dockerfile
```

`docker/api/vendor/sdk.tar.gz` does not exist in the project. The
`[[docker.images]]` entry's `context_files` puts it there when otto stages the
context:

```{literalinclude} ../../examples/docker-deliverable/.otto/settings.toml
:language: toml
:start-after: "# doc: begin image"
:end-before: "# doc: end image"
```

Each **key** is the path inside the context: the path the Dockerfile uses.
Each **value** is a file or a directory on the machine running otto. Like
`dockerfile` and `context`, a relative value is anchored to the project root
(the directory holding `.otto/`). A directory value places the whole tree under
its key. Symlinks in a value are followed, so the build host gets the files
they point to, never the links.

Your project is never changed: otto adds the files to the copy of the context it
sends to the build host. Every build gets them: `otto docker build`,
`otto docker compose build` and `otto docker compose up --build`.

Whenever otto builds the image, it checks `context_files` before the first
image builds, under `--dry-run` too. The two refusals you are most likely to
meet are a value that is not on disk (a tarball you have not built yet) and a
key that names a file the context already holds: otto never replaces a file
you committed. The complete list is in
{ref}`Files from outside the context <docker-build-context-files>`.

An archive `context` takes no `context_files`
([Tarball contexts](build.md#tarball-contexts)).

The context's `.dockerignore` still applies on the build host, to the added
files too. A key it excludes is not available to `ADD` or `COPY`.

The full rules for the key are in {doc}`../../configuration/settings`
("Docker images and compose stacks").

## 2. Get lab data into the compose file

Lab data reaches a compose file in two halves, and each half is written in
its own file.

**The compose file** reads ordinary compose variables: `${EDGE_ADDR}`,
`${EDGE_DATA_ADDR}`, `${EDGE_VLAN}` and `${PARENT_ADDR}`. It has no otto
syntax in it. (`${LOG_LEVEL}` and the
`volumes` entry are for steps 4 and 5.)

```{literalinclude} ../../examples/docker-deliverable/docker/api/compose.yml
:language: yaml
```

The service's `image: deliverable-api:latest` is the image the
`[[docker.images]]` entry above builds: its `name`, `deliverable-api`, plus
the tag `latest` that a build gives it when no `--tag` is passed (see
{doc}`build`). `pull_policy: never` tells docker compose to use that image as
built on the parent and never to try pulling it from a registry, where it does
not exist. The `extra_hosts` line reads `${EDGE_ADDR}` a second time, so
the name `edge` resolves to the same address inside the container.

**The settings file** gives those variables their values, in the use-case's
`env` table. A use-case is otto's name for a set of compose files deployed
together on one host ({doc}`use-cases`):

```{literalinclude} ../../examples/docker-deliverable/.otto/settings.toml
:language: toml
:start-after: "# doc: begin compose"
:end-before: "# doc: end compose"
```

Each `${otto:...}` value is a **fact reference**. Otto replaces it with a
value from the lab when it previews (`-n`) and when it deploys. The result
goes into the compose run's environment under the key's name, where
compose's own `${EDGE_ADDR}` reads it.

(docker-deliverable-lab-data)=
### Using lab data in the compose file

A reference is the path of a field in the lab file, written the way the lab
file spells it. This is the example's lab file; the highlighted lines are the
ones the references read:

```{literalinclude} ../../examples/docker-deliverable/lab_data/lab.json
:language: json
:emphasize-lines: 8, 16-18
```

| Env key | Reference | What it reads | Value |
| ------- | --------- | ------------- | ----- |
| `EDGE_ADDR` | `${otto:host.edge.ip}` | the `ip` of the host `edge` | `192.0.2.20` |
| `EDGE_DATA_ADDR` | `${otto:host.edge.interfaces.eth1.ip}` | the address of `edge`'s interface `eth1` | `198.51.100.20` |
| `EDGE_VLAN` | `${otto:host.edge.metadata.vlan}` | the `vlan` value in `edge`'s `metadata` | `100` |
| `PARENT_ADDR` | `${otto:parent.ip}` | the `ip` of the parent, `docker-host` | `192.0.2.10` |

Read a reference left to right:

- `host.edge` names the lab host whose id is `edge`. Each lab element here
  has one host, which takes the element's `name` as its id. An element with
  boards or slots forms its ids differently ({ref}`host-identity`);
  `otto host --list-hosts` prints every id.
- The rest is the path inside that host's lab entry, with a `.` between the
  keys: `ip`, `metadata.vlan`. The interface `eth1` is written in its short
  form, an address alone, which is the same as a table whose `ip` is that
  address, so its path is `interfaces.eth1.ip`.
- `parent` stands for the host the stack is deployed on: the one `--parent`
  names or, without it, the one the lab's default rule picks
  ({ref}`Which host <docker-which-host>`). In this example that is
  `docker-host`, the lab's only `docker_capable` host (a lab host field:
  {doc}`../../configuration/lab/host-fields`). `parent.ip` reads the same
  value as `host.docker-host.ip`.

A number in the lab file arrives as its digits, so `EDGE_VLAN` is `100`.
Only fields the lab entry writes can be referenced, and credentials never
can. {ref}`docker-fact-references` has every rule, the element form, and
what each refusal means. The forms this example does not use are there too:
{ref}`an element's fields <docker-fact-references-elements>`, and
{ref}`a list item or an interface whose name contains a dot
<docker-fact-references-paths>`.

To pass another lab value to the container, add its key in two places: in
the use-case's `env` table in `.otto/settings.toml`, with the reference as
its value, and in the compose file's `environment:` block, as a plain
`${KEY}`.

:::{important}
Write `${otto:...}` only in the `env` table in `.otto/settings.toml`. Never
write it in the compose YAML: otto does not substitute anything in a compose
file, and docker compose does not know the syntax.
:::

Because the compose file reads only plain variables, it also runs without otto: set
`EDGE_ADDR`, `EDGE_DATA_ADDR`, `EDGE_VLAN`, `PARENT_ADDR` and `LOG_LEVEL` in
your shell and run
`docker compose up` from `docker/api/`.

## 3. Preview, then deploy

Otto finds the project through `OTTOPATH`, not the current directory, so set
it first (`export OTTOPATH=$PWD` from the project root; see
[Tell your shell where the project is](../../setup/shared-setup.md#tell-your-shell-where-the-project-is)).

Preview the deployment with `-n` (`--dry-run`). It builds nothing and
contacts no host, so it works with the example as shipped:

```{literalinclude} ../../examples/docker-deliverable/output/compose-up-dry-run.txt
:language: console
```

The preview lists the env keys and shows the exact compose command. It
replaces each value with `<redacted>`, because env values can be secrets,
and no option shows them. A preview that finishes still tells you every
reference resolved: one that does not stops it with a message naming the
key and the reference. Each value is the text at that path of the lab entry
({ref}`how a value is written as text <docker-fact-references-paths>`), so
the lab file tells you what it is. After a real deploy, the container's own
environment shows what it got (below).
Because this preview passes `--build`, it checks the image's
`context_files` too (a plain `up` builds and checks nothing). A wrong
`context_files` entry or a fact reference that does not resolve stops the preview here
with one line naming the cause, before anything runs. To see the build
command too, preview `otto -n docker compose build <use-case>` ({doc}`build`).

A real deploy needs your own hosts: the example lab's addresses are
documentation placeholders (`192.0.2.x`), and so is its login. The parent's
lab entry needs `creds`. They are optional on a lab host in general
({doc}`../../configuration/lab/host-fields`), but otto names its staging
directory on the parent after the login they give, and an empty login is
refused ({ref}`docker-staging`).

Before you deploy for real, you can also preview the image build on its own.
It prints the exact `docker build` command, with the staged context the
tarball is added to:

```console
$ otto --lab example_lab -n docker build
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
'build_on(docker-host)' was not run on host 'docker-host': this is a dry run, which contacts no
device. Build previews from configuration; if you need the device's answer, drop --dry-run. Build
plan: docker-host <- docker-deliverable[deliverable-api]. Would run: on docker-host:
BUILDX_NO_DEFAULT_ATTESTATIONS=1 docker build -t deliverable-api:latest -f
/tmp/otto-docker-admin/otto-docker-deliverable-me/build/deliverable-api/Dockerfile
/tmp/otto-docker-admin/otto-docker-deliverable-me/build/deliverable-api. No context was staged and
no image was built.
```

Then deploy for real. `--build` builds the image on the parent first, with
the tarball in its context. `--env-file` gives the compose file its
`LOG_LEVEL` (step 4 says where that file comes in):

```console
$ otto --lab example_lab docker compose up --build --env-file docker/api/deliverable.env deliverable
```

The container sees `EDGE_ADDR=192.0.2.20`, `EDGE_DATA_ADDR=198.51.100.20`,
`EDGE_VLAN=100` and `PARENT_ADDR=192.0.2.10`, the values in
`lab_data/lab.json`. To check, print the container's environment; the
container is a host of its own, `docker-host.deliverable.api`
({ref}`docker-container-hosts`):

```console
$ otto --lab example_lab host docker-host.deliverable.api exec "env"
```

:::{tip}
Use your own lab's name and host ids in place of `example_lab`,
`docker-host` and `edge`, here and in the settings of steps 4 and 5. Change
`[project] lab_patterns` in `.otto/settings.toml` to match your lab too: it
names `example_lab`, and a project whose `lab_patterns` match no loaded lab
is inactive ({doc}`../projects`).
:::

Take the stack down again before step 4:

```console
$ otto --lab example_lab docker compose down deliverable
```

(docker-deliverable-product)=
## 4. Make the stack a product

Deploying by hand is fine while you work on the stack. To have
`otto run install` build and bring it up, and `otto run cleanup` take it
down, declare it as a `docker_compose` product of the host that runs it:

```{literalinclude} ../../examples/docker-deliverable/.otto/settings.toml
:language: toml
:start-after: "# doc: begin products"
:end-before: "# doc: end products"
```

`api-stack` is the stack:

- `use_case` names the use-case of step 2. Its own project must declare it.
  Every key of the entry is described in {ref}`docker-compose-kind`.
- `match` puts the product on `docker-host`, which must be
  `docker_capable` in the lab file. The stack is deployed there, whatever
  the default parent is.
- `env_files` is a list of `KEY=VALUE` files that go into the stack's
  environment, as `--env-file` did in step 3. A relative path is anchored to
  the project root. Here it gives `LOG_LEVEL`:

  ```{literalinclude} ../../examples/docker-deliverable/docker/api/deliverable.env
  :language: text
  ```

- The product builds the images by default, as `--build` did. Set
  `build = false` to bring the stack up with the images already on the host.

`agent` is the program under test. Step 5 explains it.

Every key the kind takes, and what it refuses when the lab loads, is in
{ref}`docker-compose-kind`.

Preview the install. Like step 3's preview, it contacts no host:

```{literalinclude} ../../examples/docker-deliverable/output/run-install.dry-run.out
:language: console
```

`docker-host` comes first. The `api-stack` lines are the build and the same
`up` as step 3. The `not checked:` lines name what the preview cannot know
without the host. They include the files the install sends there first, and
whether a stack that is already running is current. Then `docker-host.deliverable.api`
gets the agent. That host is the stack's `api` container: otto names a
container `<parent>.<use_case>.<service>`, and it is a lab host from the
moment the lab loads, before the stack has ever run. `edge` has no products,
so it has no lines.

## 5. Put a program under test in the container

The container is an ordinary lab host, so the program under test is an
ordinary `shell` product matched to it ({doc}`../../configuration/declared-products-tools`).
Otto adds no coverage machinery for containers. The `agent` entry in step 4:

- `match` names the container's host id (a regex, so the dots are escaped).
- `stage_dir` is set so the agent lands at a known path,
  `/opt/deliverable`, which the `install`, `check` and `uninstall` commands
  name.
- `instrumented = true` says the agent is built with coverage, so `cleanup`
  sweeps its counters and the previews show that whether or not
  `build/agent` is built yet ({ref}`the coverage lifecycle <cov-dir-lifecycle>`).
- `cov_dir = "/cov/agent"` is where its counters go. `/cov` is the
  directory `compose.yml` mounts from the docker host
  (`/tmp/deliverable-cov:/cov`), so the counters are files on
  `docker-host` as well as in the container. Put `cov_dir` in a directory
  *under* the mount, never the mount point itself: `cleanup` removes the
  emptied `cov_dir`.
- `install` runs the agent once with `GCOV_PREFIX` and `GCOV_PREFIX_STRIP`
  set from the `{cov_dir}` and `{gcov_prefix_strip}`
  [placeholders](../../configuration/declared-products-tools.md#placeholders), so there
  are counters to fetch right after the install. In your project, your tests
  run the program with the same two variables ({doc}`../cov/instrumenting/gcc`).

`[coverage] hosts` names the container, so `otto cov get` collects from it:

```{literalinclude} ../../examples/docker-deliverable/.otto/settings.toml
:language: toml
:start-after: "# doc: begin coverage"
:end-before: "# doc: end coverage"
```

Build the agent with coverage on. The container runs alpine, which has no
glibc, so link it statically, on a machine of the docker host's
architecture:

```console
$ mkdir -p build
$ gcc --coverage -O0 -static -o build/agent src/agent/agent.c
```

Then install:

```console
$ otto --lab example_lab run install
```

`docker-host` installs first: otto builds the image, sends the compose file
and an env launcher to the host, and runs `docker compose up`. Then the rest
of the fleet, including the `api` container that just started: otto creates
`/opt/deliverable` in the container, copies `build/agent` there, and runs
the `install` command ({ref}`the order <stacks-that-are-products>`). The agent prints `agent: ok` and writes its counters
under `/cov/agent`.

`otto --lab example_lab run status` now reports the project installed, and
exits 0.

Fetch the coverage while the stack is up, and before `cleanup`, which
removes the counters ({ref}`the coverage lifecycle <cov-dir-lifecycle>`). `otto cov get` needs the project
in a git repository ({doc}`../cov/get`); with no tiers declared it writes
to the implicit `e2e` tier ({doc}`../cov/three-tiers`). Commit the example
first:

```console
$ git init -q && git add -A && git commit -qm "docker deliverable example"
$ otto --lab example_lab cov get
```

Otto reads `/cov/agent` through the container host, as it reads any file in
a container, and writes one `capture.json` for `docker-host.deliverable.api`
/ `agent` ({doc}`../cov/get`). The mount is not what otto reads. It is what
keeps the counters when the container goes: `otto run uninstall`, or an
update that recreates the container (step 6), leaves them in
`/tmp/deliverable-cov` on `docker-host`. Otto still reads them only through
the container, so `otto cov get` fails for the agent while the stack is down
({ref}`coverage-container-host-example`):
bring the stack back with `otto run install`, then fetch.

## 6. Change an input, and install again

Otto keeps a receipt of what it deployed ({ref}`docker-compose-kind`). Change something the stack is
built or deployed from, for example `LOG_LEVEL=debug` in
`docker/api/deliverable.env`, and ask for the status:

```console
$ otto --lab example_lab run status
```

The project is still installed and the exit code is still 0, with one more
line after the table ({ref}`run-status`):

```text
  docker-host/api-stack: installed, out of date (run install to update)
```

Install again:

```console
$ otto --lab example_lab run install
```

An installed product is normally skipped; one that is not current is
updated instead ({ref}`class-entries`, ground rule 3). Otto builds and runs
`up` again. Compose recreates the container, because its
environment changed. The new container does not have the agent, so the
agent's `check` fails and it is installed again. The counters from the first
install are still in the mount, and the agent adds to them.

Which changes make a stack out of date, and which ones otto cannot see, are
listed in {ref}`docker-compose-kind`, with when a stack brought up by hand
counts as the product's.

## 7. Clean up

Preview the cleanup:

```{literalinclude} ../../examples/docker-deliverable/output/run-cleanup.dry-run.out
:language: console
```

The container and the other hosts go first, together: the agent is
uninstalled, and its counters and staged file are removed. `docker-host`
goes last: the product's logs are collected, each service's
`docker compose logs` as `<service>.log`, then the stack goes down, then the
files otto staged for the project there are removed
({ref}`the order <stacks-that-are-products>`).

```console
$ otto --lab example_lab run cleanup
```

`otto run uninstall` takes the agent and the stack down in the same order,
and keeps the counters and the files otto staged on `docker-host`.

`cleanup` removes `/cov/agent`, which is `/tmp/deliverable-cov/agent` on
`docker-host`, but not the mount source `/tmp/deliverable-cov` itself:
otto never removes it; docker creates it when the container starts
({ref}`cleanup-leaves`). Remove it with
`otto --lab example_lab host docker-host exec --sudo 'rm -rf /tmp/deliverable-cov'`
when you no longer want it.

The image stays on `docker-host`: otto removes no image ({ref}`cleanup-leaves`).
{ref}`customize-docker-compose-product` is a subclass of this product's
class that removes it.

See also: {doc}`build` (what a build stages and refuses), {doc}`use-cases`
(the use-case model and its env channels), {ref}`docker-compose-kind` (the
product kind), {doc}`../run/defaults` (the install and cleanup order).
