# otto docker logs

*Reference.*

Print one container's `docker logs` from its docker host, exactly as docker
printed it. To read the logs of a use-case's services, see {doc}`compose/logs`.

## Synopsis

```text
Usage: otto docker logs [OPTIONS] {container}
```

```text
otto docker logs CONTAINER [--tail N] [--since T] [-t|--timestamps] [-f|--follow] [--parent HOST]
```

## Arguments and options

| Name | Type | Default | Description |
| ---- | ---- | ------- | ----------- |
| `CONTAINER` | text | required | A docker container name or id on the parent. |
| `--tail N` | text | all lines | Number of lines from the end of the log. docker's `--tail`, passed through as typed. |
| `--since T` | text | the whole log | Logs since a timestamp or a relative time such as `10m`. docker's `--since`. |
| `-t`, `--timestamps` | flag | off | Show timestamps. docker's `-t`. |
| `-f`, `--follow` | flag | off | Follow the log live until you end it. Needs a parent reached over SSH. |
| `--parent HOST` | lab host id | the default parent | The docker-capable host `CONTAINER` is on. Not docker's `-H`. |
| `-h`, `--help` | flag | | Show the help and exit. |

## Which container, on which host

`CONTAINER` is docker's name or id for the container, and otto hands it to
`docker logs` on the parent unchanged. A lab container host id such as
`docker-host.deliverable.api` is not looked up: use the name docker gave the
container, which {doc}`ps` and {doc}`compose/ps` print. Compose names a
service's container `<compose project>-<service>-<n>`, for example
`example_lab-quickstart-docs-tools-1` in the
{doc}`../../setup/tracks/docker` track.

A container that has exited still gives up its logs. A name the daemon does
not know is docker's own error, printed as docker printed it.

The command reads one host. Without `--parent`, that is the lab's default
parent: its only docker-capable host, or the one with the strictly highest
`docker_priority` ({ref}`Which host <docker-which-host>`). When the rule
cannot pick one, the command refuses and names the tied hosts.

TAB on `CONTAINER` offers the container names and ids a verb saw on that
parent in the last 15 minutes ({ref}`Completion <docker-completion>`).

## What it prints

Docker's lines, and nothing else. One container on one host needs no
`== <host-id> ==` header, so otto adds none.

## Examples

Show the last 20 lines of a container's log:

```console
$ otto --lab example_lab docker logs example_lab-quickstart-docs-tools-1 --tail 20
```

Show the last 10 minutes, with timestamps, from a named host:

```console
$ otto --lab example_lab docker logs example_lab-quickstart-docs-tools-1 --parent docker-host --since 10m -t
```

Follow the log live; press Ctrl-C to stop:

```console
$ otto --lab example_lab docker logs example_lab-quickstart-docs-tools-1 -f
```

For any other `docker logs` option, run docker yourself through
{doc}`../host/exec`:

```console
$ otto --lab example_lab host docker-host exec "docker logs --details example_lab-quickstart-docs-tools-1"
```

## Following a log

`--follow` runs `docker logs -f` in the foreground over the host's SSH
connection, the way {doc}`../host/login` bridges a terminal. Lines arrive as
docker writes them, and the transcript is written to the run's `session.log`.
Nothing is printed after the stream ends.

A follow ends when any of these happens:

- docker's process ends on its own;
- you press Ctrl-C at a terminal;
- standard input reaches its end, so `</dev/null` or a non-interactive runner
  returns at once;
- you press Ctrl+].

The stream runs on a pseudo-terminal, so docker's standard error is merged into
it and lines end in CRLF.

A parent that otto reaches over telnet, or any way other than SSH, cannot be
followed. The command refuses with exit 2:

```text
follow needs an SSH parent; <host-id> is reached by telnet
```

## Dry run

`logs` has no preview of its own. Under `--dry-run` (see {doc}`../dry-run`) it
asks no daemon, prints the command it would have run, and exits 0. A follow
stops there too:

```console
$ otto --lab example_lab -n docker logs foo
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
dry run: no command body was run and no device was contacted
  would run: otto docker logs foo
  lab: example_lab (4 hosts)
```

## Exit status

Without `--follow`:

| Code | Meaning |
| ---- | ------- |
| 0 | docker printed the log. |
| docker's own status | docker failed, for example for a container it does not know (1). A failure always exits with 1 or more. |
| 2 | A usage error, and nothing ran: no lab is selected, `--parent` is not a docker-capable unix host of the lab or is outside the project scope, or the default-parent rule cannot pick a host. |

With `--follow`, otto exits with what docker reports:

| Code | Meaning |
| ---- | ------- |
| docker's own status | docker ended on its own. A container docker does not know prints docker's error and exits 1. |
| 128 plus the signal number | A signal ended the stream. Ctrl-C ends with 130, as in any shell. |
| 0 | You pressed Ctrl+], or standard input reached its end. |
| 2 | The parent is not reached over SSH, or one of the usage errors above. |

## See also

- {doc}`compose/logs`: every service of a use-case at once.
- {doc}`ps`: find a container's name.
- {doc}`../host/login`: the terminal bridge a follow uses.
- Library: {func}`~otto.docker.observe.container_logs`.
