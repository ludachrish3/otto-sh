(docker-deliverable)=
# A built image with lab data

*How-to guide.*

This page builds one image and deploys it with values from the lab. It covers
two jobs:

- your Dockerfile `ADD`s a tarball that lives elsewhere in your project, outside
  the image's build context;
- your compose file needs a lab host's address, such as the device the
  container talks to.

Download {download}`docker-deliverable.tar.gz </_static/generated/examples/docker-deliverable.tar.gz>`
and unpack it:

```bash
tar xzf docker-deliverable.tar.gz && cd docker-deliverable
```

Its layout:

```text
docker-deliverable/
├── .otto/settings.toml
├── lab_data/lab.json            # docker-host (the parent) and edge (a unix host)
├── docker/api/
│   ├── Dockerfile
│   └── compose.yml
├── output/compose-up-dry-run.txt # what the preview in step 3 prints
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

An archive `context` (a `.tar.gz` and the like) is sent to docker unopened, so
`context_files` with one is refused when settings load.

The context's `.dockerignore` still applies on the build host, to the added
files too. A key it excludes is not available to `ADD` or `COPY`.

The full rules for the key are in {doc}`../../configuration/settings`
("Docker images and compose stacks").

## 2. Get lab data into the compose file

Lab data reaches a compose file in two halves, and each half is written in
its own file.

**The compose file** reads ordinary compose variables, `${EDGE_ADDR}` and
`${PARENT_ADDR}`. It has no otto syntax in it:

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
`env` table:

```{literalinclude} ../../examples/docker-deliverable/.otto/settings.toml
:language: toml
:start-after: "# doc: begin compose"
:end-before: "# doc: end compose"
```

`${otto:host.edge.addr}` and `${otto:parent.addr}` are fact references. A
fact is a value otto derives from the lab and the deployment for a
use-case's `env`. Otto replaces each one with a value from the lab when it
previews (`-n`) and when it deploys. The result goes into the compose run's environment under the
key's name, where compose's own `${EDGE_ADDR}` reads it.

### How a reference becomes a value

The words in a reference are otto's **fact names**, not lab field names. A
reference has a namespace, then for `host` a host id, then a fact:

- `host.edge.addr`: `host` is the namespace, `edge` is the id of a lab host,
  and `addr` is the fact. The `addr` fact reads that host's `ip` field.
- `parent.addr`: `parent` is not an entry in the lab file. It stands for the
  host the stack is deployed on: the one `--parent` names or, without it,
  the one the lab's default rule picks ({ref}`Which host <docker-which-host>`).
  In this example that is `docker-host`, the lab's only `docker_capable`
  host. Its `addr` is again that host's `ip`.

This is the example's lab file. Each lab element here has one host, which
takes the element's `name` as its id. That is the simple case: an element
with boards or slots forms its ids differently ({ref}`host-identity`), and
`host.<id>` needs the real id. The host must also be a **unix** lab host in
the project's scope. The highlighted lines are the two `ip`
fields the references read:

```{literalinclude} ../../examples/docker-deliverable/lab_data/lab.json
:language: json
:emphasize-lines: 8, 16
```

| Env key | Reference | Lab host it reads | Value |
| ------- | --------- | ----------------- | ----- |
| `EDGE_ADDR` | `${otto:host.edge.addr}` | `edge`, its `ip` | `192.0.2.20` |
| `PARENT_ADDR` | `${otto:parent.addr}` | the parent, `docker-host`, its `ip` | `192.0.2.10` |

Compose then reads each key as a plain variable: the `${EDGE_ADDR}` and
`${PARENT_ADDR}` in `compose.yml` above.

Only the facts listed in
{ref}`The fact-reference namespace <docker-fact-references>` exist. No other
lab host field (`creds`, `os_type` and the rest) can be referenced, and the
lab field name is not accepted in place of the fact name:
`${otto:host.edge.ip}` is refused as an unknown fact reference, with an error
that names the known forms and the hosts available.

:::{important}
Write `${otto:...}` only in the `env` table in `.otto/settings.toml`. Never
write it in the compose YAML: otto does not substitute anything in a compose
file, and docker compose does not know the syntax.
:::

Because the compose file reads only plain variables, it also runs without otto: set
`EDGE_ADDR` and `PARENT_ADDR` in your shell and run `docker compose up` from
`docker/api/`.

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
replaces each value with `<redacted>`, because env values can be secrets.
Because this preview passes `--build`, it checks the image's
`context_files` too (a plain `up` builds and checks nothing). A wrong
`context_files` entry or an unknown fact reference stops the preview here
with one line naming the cause, before anything runs. To see the build
command too, preview `otto -n docker compose build <use-case>` ({doc}`build`).

A real deploy needs your own hosts: the example lab's addresses are
documentation placeholders (`192.0.2.x`), and so is its login. The parent's
lab entry needs `creds`. They are optional on a lab host in general
({doc}`../../configuration/lab/host-fields`), but otto names its staging
directory on the parent after the login they give, and an empty login is
refused ({ref}`docker-staging`).

Then deploy for real. `--build` builds the image on the parent first, with
the tarball in its context:

```console
$ otto --lab example_lab docker compose up --build deliverable
```

The container sees `EDGE_ADDR=192.0.2.20` and `PARENT_ADDR=192.0.2.10`, the
addresses in `lab_data/lab.json`. Use your own lab's name and host ids in
place of `example_lab` and `edge`, and change `[project] lab_patterns` in
`.otto/settings.toml` to match your lab: it names `example_lab`, and a
project whose `lab_patterns` match no loaded lab is inactive
({doc}`../projects`).

See also: {doc}`build` (what a build stages and refuses), {doc}`use-cases`
(the use-case model and its env channels).
