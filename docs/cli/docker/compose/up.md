# otto docker compose up

*Reference.*

Deploy a use-case: run one merged compose stack on its parent and register
every resulting container as a lab host. To deploy a first image step by step,
see {doc}`../first-deploy`.

## Synopsis

```text
Usage: otto docker compose up [OPTIONS] [use_case] [service]...
```

```text
otto docker compose up [USE_CASE [SERVICE]...] [--parent HOST] [--build] [--force-recreate]
                       [--pull POLICY] [--provide CAP=PROJECT]... [--env KEY=VALUE]...
                       [--env-file PATH]...
```

## Arguments and options

| Name | Type | Default | Description |
| ---- | ---- | ------- | ----------- |
| `USE_CASE` | text | the only declared use-case | The use-case to deploy. When several are declared, you must name one. |
| `SERVICE...` | text, zero or more | every service | Deploy only these services. Allowed only after an explicit `USE_CASE`. |
| `--parent HOST` | lab host id | the default parent | The docker-capable host every fragment deploys on. Not docker's `-H`. |
| `--build` | flag | off | Build the participating projects' declared `[[docker.images]]` first, with otto's build ({doc}`build`). docker's own `--build` is not passed. |
| `--force-recreate` | flag | off | Recreate containers even if their configuration is unchanged. Passed to docker. |
| `--pull POLICY` | text | docker's default | docker's `--pull` policy (for example `always`, `missing` or `never`), passed through unchanged. docker judges the value. |
| `--provide CAP=PROJECT` | text, repeatable | none | Break a provider tie: give capability `CAP` to `PROJECT` for this run. |
| `--env KEY=VALUE` | text, repeatable | none | An extra variable for the compose run. Wins over every other source of values. |
| `--env-file PATH` | local file, repeatable | none | A `KEY=VALUE` file on the machine running otto, read there and merged under `--env`. The file must exist. |
| `-h`, `--help` | flag | | Show the help and exit. |

`--env`, `--provide` and `--env-file` may each be given several times. A
`KEY=VALUE` or `CAP=PROJECT` value is split on its first `=`, so a value may
contain more of them.

There is no `--project` option. A merged deployment is not per project, so you
narrow it by use-case and service; `--project` belongs to the image-level
{doc}`../build`.

## Before you start

- A lab must be selected, with a docker-capable host
  ({doc}`../../../configuration/lab/docker`).
- The parent's lab entry needs `creds` for the account that runs docker: otto
  names its staging directory on the parent after that login
  ({ref}`docker-staging`).
- The images the compose files name must be on the parent already, available
  for docker to pull, or built with `--build`.

## What it does

`up` resolves which fragments take part, assembles the environment, stages the
compose files and an env launcher on the parent, and runs one
`docker compose up -d --remove-orphans` over the merged file set. otto builds
nothing on its own: without `--build`, the `up` is docker's, with docker's own
build and pull policy, and a service whose image is missing fails with docker's
own error. `--force-recreate` and `--pull` are handed to docker unchanged.

`up` converges. Running a broader deployment again adds the newly active
projects' services to a live stack, and `--remove-orphans` removes what a
provider swap left behind. {doc}`../use-cases` describes which fragments take
part, how the environment is assembled from the use-case's `env`, `pass_env`,
the project adapter, `--env-file` and `--env`, and what a dry run shows.

One failure is retried rather than reported: docker's transient "failed to set
up container networking: network … not found", which clears once a
just-created network settles. otto runs the same `up` once more after a short
pause. Any other failure, or that error twice in a row, is reported with
docker's own text.

## What it prints

After the stack is up, otto prints what it registered on each host: the
use-case, the host, the compose project, then one line per container host with
the first 12 characters of the docker container id:

```text
quickstart on docker-host (example_lab-quickstart-docs): 1 container(s) registered:
  - docker-host.quickstart.tools  →  <id>
```

Each service is now a lab host named `<parent>.<use-case>.<service>`, which
every `otto host` verb accepts ({ref}`Container hosts <docker-container-hosts>`).

## Examples

Deploy the only declared use-case on the default parent:

```console
$ otto --lab example_lab docker compose up
```

Build the declared images first, then deploy:

```console
$ otto --lab example_lab docker compose up --build deliverable
```

Deploy two services only, on a named host:

```console
$ otto --lab unix docker compose up integration api db --parent test3
```

Swap a mock for the real provider of `edge` for this run:

```console
$ otto --lab unix docker compose up integration --provide edge=project2
```

Pass extra values to the compose run, from a file and from the command line:

```console
$ otto --lab example_lab docker compose up --env-file docker/api/deliverable.env --env LOG_LEVEL=debug deliverable
```

Recreate every container and always pull newer base images:

```console
$ otto --lab example_lab docker compose up deliverable --force-recreate --pull always
```

This is a full deployment of the {doc}`../../../setup/tracks/docker` track's
stack, with otto's log of each command it ran on the parent:

:::{admonition} `otto docker compose up quickstart`
:collapsible:
```{literalinclude} ../../../examples/captures/qs-docker-up.txt
:language: text
```
:::

## Dry run

Under `--dry-run` (see {doc}`../../dry-run`), `up` builds nothing, stages
nothing and starts nothing. It prints the resolved plan, the env launcher with
every value shown as `<redacted>`, and the exact compose command it would run,
and exits 0. This is the output for the {doc}`../deliverable` example project,
with every optional flag set:

```console
$ otto --lab example_lab -n docker compose up deliverable api --force-recreate --pull always --env LOG_LEVEL=debug
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
'deploy(deliverable)' was not run on host 'docker-host': this is a dry run, which contacts no
device. Build previews from configuration; if you need the device's answer, drop --dry-run. Resolved
plan: docker-host <- docker-deliverable[api]. Fragment env keys: ['EDGE_ADDR', 'EDGE_DATA_ADDR',
'EDGE_VLAN', 'PARENT_ADDR']. No image was built, no file was staged and no container was started.
The adapters ran (plain data; the only thing one may write is its own scratch dir), so this is the
command itself, not a description of it. On docker-host, with the env launcher `exec env
'EDGE_ADDR=<redacted>' 'EDGE_DATA_ADDR=<redacted>' 'EDGE_VLAN=<redacted>' 'LOG_LEVEL=<redacted>'
'PARENT_ADDR=<redacted>' "$@"` (values redacted), would run: sh
/tmp/otto-docker-admin/example_lab-deliverable-me/compose/otto-env.sh docker compose -p
example_lab-deliverable-me -f /tmp/otto-docker-admin/example_lab-deliverable-me/compose/0/api.yml up
-d --remove-orphans --force-recreate --pull always api
```

The compose project and staging directory end in `me` here because the run set
`OTTO_COMPOSE_SUFFIX=me`; without it, the suffix is your user name
({ref}`Naming <docker-use-case-naming>`).

## Errors

| Message (or its start) | Exit | Cause |
| ---------------------- | ---- | ----- |
| `no active project declares use-case 'nope'; declared: deliverable` | 1 | The named use-case is not declared by any active project. |
| `otto docker: 2 use-cases are declared (…) — name the one you mean` | 1 | No `USE_CASE` was named and several are declared. |
| `otto docker: no active project declares [[docker.use_cases]]` | 1 | No `USE_CASE` was named and none is declared. |
| `use-case '…': no participating fragment declares service(s) […]` | 1 | A `SERVICE` is not in any participating compose file; the message lists those that are. |
| `--provide names capability x that no fragment of use-case '…' provides` | 1 | A `--provide` capability does not apply to this use-case. |
| `Invalid value: 'BAD' is not a KEY=VALUE pair; write it as --env KEY=VALUE.` | 2 | An `--env` (or `--provide`) value has no `=`, or an empty key. |
| `Invalid value for '--env-file': file 'missing.env' does not exist.` | 2 | An `--env-file` path is missing or is a directory. |
| `Invalid value for --parent: …` | 2 | `--parent` is not a docker-capable unix host of the lab, is outside the project scope, or the default-parent rule cannot pick a host. |
| `docker compose up failed for <project> on <host>: …` | 1 | docker's own failure, with docker's text. Whatever this `up` started is taken down again before the error is reported. |

A `${otto:...}` reference in the use-case's `env` that does not resolve stops
the deployment while it is planned, a dry run included; the messages are listed
in {ref}`docker-fact-reference-errors`.

## See also

- {doc}`down`: take the stack down.
- {doc}`build`: build the images `up` would use.
- {doc}`../use-cases`: fragments, provider competition and the env channels.
- {doc}`../first-deploy` and {doc}`../deliverable`: worked examples.
- Library: {func}`~otto.docker.deployment.deploy`.
