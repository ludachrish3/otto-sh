# otto docker image ls

*Reference.*

Print `docker image ls` from every docker-capable host in the lab, exactly as
docker printed it. To list containers instead, see {doc}`../ps`.

`otto docker images` ({doc}`../images`) is the same command, the way
`docker images` is docker's own alias for `docker image ls`.

## Synopsis

```text
Usage: otto docker image ls [OPTIONS]
```

```text
otto docker image ls [-a|--all] [--parent HOST]
otto docker images   [-a|--all] [--parent HOST]
```

## Options

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `-a`, `--all` | flag | off | Show every image, intermediate ones too. Passed to docker as `-a`. |
| `--parent HOST` | lab host id | every docker-capable host | Run on this one docker-capable host only. This is otto's flag, not docker's `-H`: it names a lab host, never a daemon socket. |
| `-h`, `--help` | flag | | Show the help and exit. |

The command needs a lab (`--lab` or `OTTO_LAB`) and reads no environment
variables of its own.

## What it prints

For each host, otto prints one header line, `== <host-id> ==`, then docker's
output for that host, unchanged: every image id is as short as docker prints
it and every column sits where docker put it. A blank line separates two
hosts, and the header appears even when only one host answers:

```text
== <host-id> ==
<the output of docker image ls on that host>

== <next host-id> ==
<the output of docker image ls on that host>
```

Without `--parent`, otto asks every docker-capable host the run may target, in
lab order ({ref}`Which host <docker-which-host>`).

A host whose daemon refuses prints docker's own error under its header. A host
otto cannot reach prints otto's error there instead
(`otto: host '<host-id>' unreachable: <reason>`). The command goes on to the
next host either way.

After it prints, otto records each answering host's image references so that
TAB can offer them, for a day, to `otto docker build --tag` and
`otto docker image rm` ({ref}`Completion <docker-completion>`).

`image ls` lists what each daemon holds now, not what a build would produce.

## Examples

List the images on every docker-capable host:

```console
$ otto --lab example_lab docker image ls
```

Include intermediate images, on one host only:

```console
$ otto --lab example_lab docker image ls -a --parent docker-host
```

For any other `docker image ls` option, run docker yourself through
{doc}`../../host/exec`:

```console
$ otto --lab example_lab host docker-host exec "docker image ls --digests"
```

## Dry run

Under `--dry-run` (see {doc}`../../dry-run`) the verb asks no daemon. It
prints the exact command it would run, one `on <host>: docker image ls` line
per host, then "No daemon was asked.", and exits 0. This is the output for the
{doc}`../deliverable` example project:

```console
$ otto --lab example_lab -n docker image ls
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
'list_images(docker-host)' was not run on host 'docker-host': this is a dry run, which contacts no
device. Build previews from configuration; if you need the device's answer, drop --dry-run. Would
run:
on docker-host: docker image ls
No daemon was asked.
```

## Exit status

| Code | Meaning |
| ---- | ------- |
| 0 | Every host answered, or this was a dry run. |
| 1 | At least one host's daemon refused, or a host could not be reached. Every other host was still asked. |
| 2 | A usage error, and nothing ran: no lab is selected, `--parent` is not a docker-capable unix host of the lab or is outside the project scope, or the lab has no docker-capable host in scope. |

## See also

- {doc}`../build`: build images.
- {doc}`rm` and {doc}`prune`: remove images.
- Library: {func}`~otto.docker.observe.list_images`.
