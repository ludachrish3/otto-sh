# otto docker compose logs

*Reference.*

Print `docker compose logs` for one use-case's compose project on its parent,
exactly as docker printed it. To read one container's log by its docker name,
see {doc}`../logs`.

## Synopsis

```text
Usage: otto docker compose logs [OPTIONS] [use_case] [service]...
```

```text
otto docker compose logs [USE_CASE [SERVICE]...] [--tail N] [--since WHEN] [-t|--timestamps]
                         [-f|--follow] [--parent HOST] [--provide CAP=PROJECT]...
```

## Arguments and options

| Name | Type | Default | Description |
| ---- | ---- | ------- | ----------- |
| `USE_CASE` | text | the only declared use-case | The use-case whose logs to print. When several are declared, you must name one. |
| `SERVICE...` | text, zero or more | every service | Print only these services' logs. Allowed only after an explicit `USE_CASE`. |
| `--tail N` | text | all lines | Number of lines from the end of each log. docker's `--tail`. |
| `--since WHEN` | text | the whole log | Logs since a timestamp or a relative time such as `10m`. docker's `--since`. |
| `-t`, `--timestamps` | flag | off | Show timestamps. docker's `-t`. |
| `-f`, `--follow` | flag | off | Follow the logs live until you end it. Needs a parent reached over SSH. |
| `--parent HOST` | lab host id | the default parent | The docker-capable host to read the logs from. Not docker's `-H`. |
| `--provide CAP=PROJECT` | text, repeatable | none | Break a provider tie for capability `CAP`, exactly as {doc}`up` does. |
| `-h`, `--help` | flag | | Show the help and exit. |

## How it finds the stack

`USE_CASE`, `--parent` and `--provide` pick the same compose project on that
host as {doc}`up` and {doc}`down` do, and otto runs
`docker compose -p <project> logs` there.

The command reads one host. Without `--parent`, that is the lab's default
parent ({ref}`Which host <docker-which-host>`); when the rule cannot pick one,
the command refuses and names the tied hosts. A follow streams from one
terminal, which is why this verb never reads the whole lab.

Naming no service prints every service's log, docker's own meaning. A service
that no participating fragment declares is refused, and the message lists the
services that are declared:

```text
use-case 'deliverable': no participating fragment declares service(s) ['nosuch']; declared services: ['api']
```

## What it prints

One `== <host-id> ==` line, then docker's lines, unchanged. A parent whose
daemon refuses prints docker's error under the header.

## Examples

Print every service's log of the only declared use-case:

```console
$ otto --lab example_lab docker compose logs
```

Print the last 20 lines of the `api` service of `deliverable`:

```console
$ otto --lab example_lab docker compose logs deliverable api --tail 20
```

Print the last hour of two services, with timestamps, from a named host:

```console
$ otto --lab unix docker compose logs integration api db --since 1h -t --parent test3
```

Follow every service live; press Ctrl-C to stop:

```console
$ otto --lab example_lab docker compose logs deliverable -f
```

## Following the logs

`--follow` uses the same SSH terminal bridge as {doc}`../logs`. That page
describes how a follow ends, what the pseudo-terminal does to the stream, and
which exit status it reports. A parent that is not reached over SSH is refused
with exit 2.

## Dry run

`compose logs` has no preview of its own. Under `--dry-run` (see
{doc}`../../dry-run`) it asks no daemon, prints the command it would have run,
and exits 0:

```console
$ otto --lab example_lab -n docker compose logs deliverable api --tail 20
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
dry run: no command body was run and no device was contacted
  would run: otto docker compose logs deliverable api --tail 20
  lab: example_lab (4 hosts)
```

## Exit status

| Code | Meaning |
| ---- | ------- |
| 0 | docker printed the logs. |
| 1 | The parent's daemon refused or could not be reached; or a configuration refusal: no use-case or several are declared and none was named, the use-case is unknown, a service is not declared, or a `--provide` does not apply. |
| 2 | A usage error, and nothing ran: no lab is selected, a `--provide` value is not `CAP=PROJECT`, `--parent` is not a docker-capable unix host of the lab or is outside the project scope, the default-parent rule cannot pick a host, or `--follow` was asked of a parent not reached over SSH. |

With `--follow`, the exit status is docker's, as {doc}`../logs` describes.

## See also

- {doc}`../logs`: one container's log.
- {doc}`ps`: the stack's containers.
- {doc}`../use-cases`: how a use-case is resolved.
- Library: {func}`~otto.docker.observe.compose_logs`.
