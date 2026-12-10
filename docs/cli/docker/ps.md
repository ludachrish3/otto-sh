# otto docker ps

*Reference.*

Print `docker ps` from every docker-capable host in the lab, exactly as docker
printed it. To list only one use-case's containers, see {doc}`compose/ps`.

## Synopsis

```text
Usage: otto docker ps [OPTIONS]
```

```text
otto docker ps [-a|--all] [--parent HOST]
```

## Options

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `-a`, `--all` | flag | off | Show every container, not only the running ones. Passed to docker as `-a`. |
| `--parent HOST` | lab host id | every docker-capable host | Ask this one docker-capable host only. This is otto's flag, not docker's `-H`: it names a lab host, never a daemon socket. |
| `-h`, `--help` | flag | | Show the help and exit. |

Like every `otto docker` verb, `ps` needs a lab, from the global `--lab`
option or `OTTO_LAB`. It reads no environment variables of its own.

## What it prints

For each host it asks, otto prints one header line, `== <host-id> ==`, then
docker's output for that host, unchanged. Every container id is as long as
docker printed it and every column sits where docker put it. A blank line
separates two hosts. The header appears even when only one host answers, so a
script that reads the output sees the same shape every time:

```text
== <host-id> ==
<the output of docker ps on that host>

== <next host-id> ==
<the output of docker ps on that host>
```

Without `--parent`, otto asks every docker-capable host the run may target, in
lab order. A host outside the project scope is never asked
({ref}`Which host <docker-which-host>`).

A host whose daemon refuses (the daemon is down, or your login has no access
to its socket) prints docker's own error under its header. A host otto cannot
reach prints otto's error there instead, in the form
`otto: host '<host-id>' unreachable: <reason>`. Either way the command goes on
to the next host.

After it prints, otto records the container names and ids of each host that
answered, so that TAB can offer them to {doc}`logs` for the next 15 minutes
({ref}`Completion <docker-completion>`).

## Examples

List the running containers on every docker-capable host:

```console
$ otto --lab example_lab docker ps
```

Include stopped containers:

```console
$ otto --lab example_lab docker ps -a
```

Ask one host only:

```console
$ otto --lab example_lab docker ps --parent docker-host
```

`ps` takes only these flags. For any other `docker ps` option, run docker
yourself through {doc}`../host/exec`:

```console
$ otto --lab example_lab host docker-host exec "docker ps --format '{{.ID}} {{.Names}}'"
```

`ps` reports what is running now. To see every container host id the lab
declares, running or not, use the global `--list-hosts` option.

## Dry run

`ps` has no preview of its own. Under `--dry-run` (see {doc}`../dry-run`) it
asks no daemon, prints the command it would have run, and exits 0. This is
the output for the {doc}`deliverable` example project:

```console
$ otto --lab example_lab -n docker ps
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
dry run: no command body was run and no device was contacted
  would run: otto docker ps
  lab: example_lab (4 hosts)
```

## Exit status

| Code | Meaning |
| ---- | ------- |
| 0 | Every host answered. |
| 1 | At least one host's daemon refused, or a host could not be reached. Every other host was still asked. |
| 2 | A usage error, and nothing ran: no lab is selected; `--parent` names a host that is not a docker-capable unix host of the lab (the message lists the ones that are) or that is outside the project scope; or the lab has no docker-capable host in scope. |

## See also

- {doc}`compose/ps`: the containers of one use-case.
- {doc}`image/ls`: the images on the same hosts.
- {doc}`../../configuration/lab/docker`: marking a host `docker_capable`.
- Library: {func}`~otto.docker.observe.list_containers`.
