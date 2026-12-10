# otto docker compose ps

*Reference.*

Print `docker compose ps` for one use-case's compose project on each
docker-capable host, exactly as docker printed it. To list every container on
the lab's docker hosts, whatever started it, see {doc}`../ps`.

## Synopsis

```text
Usage: otto docker compose ps [OPTIONS] [use_case]
```

```text
otto docker compose ps [USE_CASE] [-a|--all] [--parent HOST] [--provide CAP=PROJECT]...
```

## Arguments and options

| Name | Type | Default | Description |
| ---- | ---- | ------- | ----------- |
| `USE_CASE` | text | the only declared use-case | The use-case whose containers to list. When several are declared, you must name one. |
| `-a`, `--all` | flag | off | Show every container of the compose project, not only the running ones. docker's `-a`. |
| `--parent HOST` | lab host id | every docker-capable host | Ask this one docker-capable host only. Not docker's `-H`. |
| `--provide CAP=PROJECT` | text, repeatable | none | Break a provider tie for capability `CAP`, exactly as {doc}`up` does. |
| `-h`, `--help` | flag | | Show the help and exit. |

## How it finds the stack

`USE_CASE`, `--parent` and `--provide` resolve to the same compose project that
{doc}`up` and {doc}`down` use on that host, so `compose ps` never looks at a
different stack than the one deployed. The compose project name is
`<lab>-<use-case>-<suffix>` ({ref}`Naming <docker-use-case-naming>`), and otto
runs `docker compose -p <project> ps` on the host.

Where the plain {doc}`../ps` lists every container a daemon holds, this lists
only that compose project's.

Without `--parent`, otto asks every docker-capable host the run may target,
because a stack may have been brought up on any of them. This is the one
compose verb that does not need the default-parent rule to pick a host, so a
lab with several docker hosts at the same priority is not refused here.

## What it prints

One `== <host-id> ==` line per host, then docker's output, unchanged:

```text
== <host-id> ==
<the output of docker compose -p <project> ps on that host>
```

A host whose daemon refuses prints docker's error under its header, and a host
otto cannot reach prints otto's error. The command goes on to the next host.
Afterwards otto records the containers each answering host listed, for TAB.

## Examples

List the running containers of the only declared use-case, on every
docker-capable host:

```console
$ otto --lab example_lab docker compose ps
```

List every container of `integration`, stopped ones included, on one host:

```console
$ otto --lab unix docker compose ps integration -a --parent test3
```

List the stack that `up --provide edge=project2` deployed:

```console
$ otto --lab unix docker compose ps integration --provide edge=project2
```

## Dry run

`compose ps` has no preview of its own. Under `--dry-run` (see
{doc}`../../dry-run`) it asks no daemon, prints the command it would have run,
and exits 0:

```console
$ otto --lab example_lab -n docker compose ps
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
dry run: no command body was run and no device was contacted
  would run: otto docker compose ps
  lab: example_lab (4 hosts)
```

## Exit status

| Code | Meaning |
| ---- | ------- |
| 0 | Every host answered. |
| 1 | A host's daemon refused or could not be reached; or a configuration refusal: no use-case or several are declared and none was named, the use-case is unknown, or a `--provide` names a capability or project that does not take part. |
| 2 | A usage error, and nothing ran: no lab is selected, a `--provide` value is not `CAP=PROJECT`, or `--parent` is not a docker-capable unix host of the lab or is outside the project scope. |

## See also

- {doc}`up` and {doc}`down`: bring the stack up and take it down.
- {doc}`logs`: the stack's logs.
- {doc}`../use-cases`: how a use-case is resolved.
- Library: {func}`~otto.docker.observe.compose_ps`.
