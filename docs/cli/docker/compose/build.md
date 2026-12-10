# otto docker compose build

*Reference.*

Build the images a deployment of a use-case would use, on the parent it would
deploy to. To build a project's declared images by name, without a use-case,
see {doc}`../build`.

## Synopsis

```text
Usage: otto docker compose build [OPTIONS] [use_case] [image]...
```

```text
otto docker compose build [USE_CASE [IMAGE]...] [--parent HOST] [--provide CAP=PROJECT]...
                          [--no-cache] [--pull] [--build-arg KEY=VALUE]...
```

## Arguments and options

| Name | Type | Default | Description |
| ---- | ---- | ------- | ----------- |
| `USE_CASE` | text | the only declared use-case | The use-case whose images to build. When several are declared, you must name one. |
| `IMAGE...` | text, zero or more | every image of the winning fragments | Declared image names to build. Allowed only after an explicit `USE_CASE`. |
| `--parent HOST` | lab host id | the default parent | The docker-capable host to build on, resolved as {doc}`up` resolves it. Not docker's `-H`. |
| `--provide CAP=PROJECT` | text, repeatable | none | Break a provider tie for capability `CAP`, exactly as {doc}`up` does. |
| `--no-cache` | flag | off | Do not use docker's layer cache. |
| `--pull` | flag | off | Always pull newer versions of the base images. |
| `--build-arg KEY=VALUE` | text, repeatable | none | A build-time variable, passed to every image this builds and added to each entry's declared `build_args`. |
| `-h`, `--help` | flag | | Show the help and exit. |

`--no-cache`, `--pull` and `--build-arg` are `docker build`'s own flags; the
{doc}`../build` page describes them in full.

There is no `--tag` and no `--target`. Every image is tagged `<name>:latest`,
the name the compose file refers to, just as `docker compose build` has no
`--tag` either.

## What it builds

`compose build` runs the **same** provider competition {doc}`up` runs, and
builds only the winning fragments' images, on the parent `up` would deploy them
to. A displaced mock's image is not built, and an `IMAGE` that only a displaced
project declares is refused. So `compose build` followed by `compose up`
deploys exactly what was just built.

Everything else (the staging of each context, the `context_files` checks, the
report line per image, the refusals and the exit status) is the same as for
{doc}`../build`.

## Examples

Build every image the only declared use-case would deploy:

```console
$ otto --lab example_lab docker compose build
```

Build one image of `deliverable`, without the layer cache:

```console
$ otto --lab example_lab docker compose build deliverable deliverable-api --no-cache
```

Build what `up --provide edge=project2` would deploy, on a named host:

```console
$ otto --lab unix docker compose build integration --provide edge=project2 --parent test3
```

## Dry run

Under `--dry-run` (see {doc}`../../dry-run`) nothing is built. The plan names
the parent, its projects and their images, and the exact `docker build` for
each. This is the output for the {doc}`../deliverable` example project:

```console
$ otto --lab example_lab -n docker compose build deliverable deliverable-api --no-cache
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
'compose_build(deliverable)' was not run on host 'docker-host': this is a dry run, which contacts no
device. Build previews from configuration; if you need the device's answer, drop --dry-run. Build
plan: docker-host <- docker-deliverable[deliverable-api]. Would run: on docker-host:
BUILDX_NO_DEFAULT_ATTESTATIONS=1 docker build -t deliverable-api:latest -f
/tmp/otto-docker-admin/otto-docker-deliverable-me/build/deliverable-api/Dockerfile --no-cache
/tmp/otto-docker-admin/otto-docker-deliverable-me/build/deliverable-api. No context was staged and
no image was built.
```

The {doc}`../../../setup/tracks/docker` track previews a use-case with two images:

:::{admonition} `otto -n docker compose build quickstart`
:collapsible:
```{literalinclude} ../../../examples/captures/qs-docker-build-dry.txt
:language: text
```
:::

## Exit status

| Code | Meaning |
| ---- | ------- |
| 0 | Every image built, or this was a dry run. |
| 1 | An image failed to build or a declared path is missing; or a configuration refusal: no use-case or several are declared and none was named, the use-case is unknown, or a `--provide` does not apply. |
| 2 | A usage error or a build refusal (see {doc}`../build`), and nothing ran. |

## See also

- {doc}`up`: deploy what this built.
- {doc}`../build`: the build flags, the report and the refusals.
- {doc}`../use-cases`: the provider competition.
- Library: {func}`~otto.docker.compose_build`.
