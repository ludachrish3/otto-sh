# otto docker compose down

*Reference.*

Take a use-case's stack down on its parent and unregister its container hosts.
To bring a stack up, see {doc}`up`.

## Synopsis

```text
Usage: otto docker compose down [OPTIONS] [use_case] [service]...
```

```text
otto docker compose down [USE_CASE [SERVICE]...] [--parent HOST] [--provide CAP=PROJECT]...
```

## Arguments and options

| Name | Type | Default | Description |
| ---- | ---- | ------- | ----------- |
| `USE_CASE` | text | the only declared use-case | The use-case to take down. When several are declared, you must name one. |
| `SERVICE...` | text, zero or more | the whole deployment | Stop and remove only these services. Allowed only after an explicit `USE_CASE`. |
| `--parent HOST` | lab host id | the default parent | The docker-capable host to take the stack down on. Not docker's `-H`. |
| `--provide CAP=PROJECT` | text, repeatable | none | Break a provider tie for capability `CAP`. |
| `-h`, `--help` | flag | | Show the help and exit. |

`--parent` and `--provide` are resolved exactly as {doc}`up` resolves them, so
a teardown never addresses a different compose project than the deployment it
undoes. Without `--parent` the command acts on the lab's default parent
({ref}`Which host <docker-which-host>`). A stack that a `docker_compose`
product deployed on another host needs `--parent <that host>`.

Like `up`, `down` has no `--project` option: you narrow by use-case and
service ({doc}`../use-cases`).

## What it removes

Without service names, `down` removes only the services the deployment's own
compose files declare, with the networks compose created for them. It reads
those files back from the parent, where the last `up` staged them, and never
renders them again. What that does and does not reach, and what happens when
the files are gone, is under "What `down` removes" in {doc}`../use-cases`.

With service names, `down` stops and removes just those services' containers,
leaving the rest of the stack and its network standing.

Volumes and bind-mounted data stay: `down` never passes `-v`.

Container hosts are unregistered whether the teardown succeeded or failed.
Their ids still exist afterwards, because otto derives them from the lab
declaration, not from what is running: completion keeps offering them, and
using one fails until the stack is brought up again
({ref}`docker-start-first`).

The files the deployment staged on the parent stay after a `down`, because
the next `down` reads them back. `otto run cleanup` removes them (see
[What `cleanup` takes off the lab](../../run/defaults.md#what-cleanup-takes-off-the-lab)).

## What it prints

One line per host:

```text
docker-host: quickstart torn down
```

With service names, they follow the use-case in parentheses
(`docker-host: integration (api) torn down`). A failed teardown prints the
first failed command and its output instead:

```text
<host-id>: FAILED — <command>: <output>
```

When otto cannot read back the files the deployment staged, or cannot trust
the directory they are in ({ref}`docker-staging`), `down` stops nothing. It
exits with an error naming the staging directory and leaves the container
hosts registered, since their containers are still up.

## Examples

Take down the only declared use-case on the default parent:

```console
$ otto --lab example_lab docker compose down
```

Take down one service of `integration`, leaving the rest running:

```console
$ otto --lab unix docker compose down integration api
```

Take down a stack that runs on a host other than the default parent:

```console
$ otto --lab unix docker compose down integration --parent test3
```

This is a full teardown of the {doc}`../../../setup/tracks/docker` track's
stack, with otto's log of each command it ran on the parent:

:::{admonition} `otto docker compose down quickstart`
:collapsible:
```{literalinclude} ../../../examples/captures/qs-docker-down.txt
:language: text
```
:::

## Dry run

Under `--dry-run` (see {doc}`../../dry-run`), `down` resolves the use-case,
prints the plan, stops nothing and unregisters nothing, and exits 0. This is
the output for the {doc}`../deliverable` example project:

```console
$ otto --lab example_lab -n docker compose down deliverable
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
'teardown(deliverable)' was not run on host 'docker-host': this is a dry run, which contacts no
device. Build previews from configuration; if you need the device's answer, drop --dry-run. Resolved
plan: docker-host <- docker-deliverable[api]. Fragment env keys: ['EDGE_ADDR', 'EDGE_DATA_ADDR',
'EDGE_VLAN', 'PARENT_ADDR']. No image was built, no file was staged and no container was started. No
container was stopped and no host was unregistered from the lab.
```

## Exit status

| Code | Meaning |
| ---- | ------- |
| 0 | The stack was taken down, or this was a dry run. |
| 1 | The teardown failed on the host; or a configuration refusal: no use-case or several are declared and none was named, the use-case or a service is unknown, a `--provide` does not apply, or otto cannot read back or trust the staged files. |
| 2 | A usage error, and nothing ran: no lab is selected, a `--provide` value is not `CAP=PROJECT`, `--parent` is not a docker-capable unix host of the lab or is outside the project scope, or the default-parent rule cannot pick a host. |

## See also

- {doc}`up`: bring the stack up.
- {doc}`../use-cases`: what `down` removes, in full.
- {doc}`../../run/defaults`: what `otto run cleanup` removes.
- Library: {func}`~otto.docker.deployment.teardown`, which returns a
  {class}`~otto.docker.reports.TeardownReport`.
