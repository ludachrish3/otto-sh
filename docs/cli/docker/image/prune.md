# otto docker image prune

*Reference.*

Run `docker image prune` on every docker-capable host in the lab, and print
what docker printed on each. To remove specific images by name, see
{doc}`rm`.

## Synopsis

```text
Usage: otto docker image prune [OPTIONS]
```

```text
otto docker image prune -f|--force [-a|--all] [--filter FILTER]... [--parent HOST]
```

## Options

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `-f`, `--force` | flag | off | **Required.** docker asks for confirmation without it, and otto never prompts, so `-f` is how you say yes. |
| `-a`, `--all` | flag | off | Remove every image no container uses, not only the dangling ones. docker's own `-a`. |
| `--filter FILTER` | text, repeatable | none | docker's filter, passed through as typed: `until=24h`, `label=KEY=VALUE`, `label!=KEY`. |
| `--parent HOST` | lab host id | every docker-capable host | Run on this one docker-capable host only. Not docker's `-H`. |
| `-h`, `--help` | flag | | Show the help and exit. |

## How it runs

Without `-f`, nothing runs on any host and the command exits 2 with this
error:

```text
Invalid value for --force: image prune needs -f: docker would ask for confirmation, and otto never prompts
```

With `-f`, otto runs `docker image prune -f` (with `-a` and each `--filter`
when you give them) on every docker-capable host of the lab that the run may
target. Name one host with `--parent` to prune one daemon only.

Each `--filter` value goes to docker as typed, quoted for the host's shell.
docker, not otto, judges whether the value is valid.

## What it prints

otto prints one `== <host-id> ==` line per host and changes nothing in
docker's lines beneath it. A failing host prints docker's error under its
header, or otto's error for a host otto could not reach, and the command goes
on to the next host. Afterwards otto asks each host it reached for its images
again, so that TAB stops offering what was removed.

## Examples

Remove the dangling images on every docker-capable host:

```console
$ otto --lab example_lab docker image prune -f
```

Remove the dangling images older than a day, on one host:

```console
$ otto --lab example_lab docker image prune -f --filter until=24h --parent docker-host
```

Remove every unused image that does not carry the label `keep`:

```console
$ otto --lab example_lab docker image prune -a -f --filter 'label!=keep'
```

## Dry run

Under `--dry-run` (see {doc}`../../dry-run`) the verb removes nothing. It
prints the exact command it would run on each host, then
"No image was removed.", and exits 0. `-f` is still required, so a dry run
without it is refused the same way. These are the outputs for the
{doc}`../deliverable` example project:

```console
$ otto --lab example_lab -n docker image prune -f --filter until=24h
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
'prune_images(docker-host)' was not run on host 'docker-host': this is a dry run, which contacts no
device. Build previews from configuration; if you need the device's answer, drop --dry-run. Would
run:
on docker-host: docker image prune -f --filter until=24h
No image was removed.
```

```console
$ otto --lab example_lab -n docker image prune -a -f --filter label!=keep --parent docker-host
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
'prune_images(docker-host)' was not run on host 'docker-host': this is a dry run, which contacts no
device. Build previews from configuration; if you need the device's answer, drop --dry-run. Would
run:
on docker-host: docker image prune -a -f --filter 'label!=keep'
No image was removed.
```

## Exit status

| Code | Meaning |
| ---- | ------- |
| 0 | Every host's prune succeeded, or this was a dry run. |
| 1 | At least one host's docker failed, or a host could not be reached. Every other host still ran. |
| 2 | A usage error, and nothing ran: `-f` is missing, no lab is selected, `--parent` is not a docker-capable unix host of the lab or is outside the project scope, or the lab has no docker-capable host in scope. |

## See also

- {doc}`rm`: remove images by name.
- {doc}`ls`: see what each host holds.
- Library: {func}`~otto.docker.image_verbs.prune_images`.
