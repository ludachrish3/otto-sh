# otto docker image rm

*Reference.*

Run `docker image rm` on every docker-capable host in the lab, and print what
docker printed on each. To remove every unused image at once, see
{doc}`prune`.

## Synopsis

```text
Usage: otto docker image rm [OPTIONS] {image}...
```

```text
otto docker image rm IMAGE... [-f|--force] [--no-prune] [--parent HOST]
```

## Arguments and options

| Name | Type | Default | Description |
| ---- | ---- | ------- | ----------- |
| `IMAGE...` | text, one or more | required | The images to remove: a reference (`deliverable-api:latest`) or an id, short or full, as docker takes them. |
| `-f`, `--force` | flag | off | Remove an image a container still uses, or untag a reference several images share. docker's own `-f`, passed through. |
| `--no-prune` | flag | off | Keep the removed image's untagged parent images. docker's own `--no-prune`. |
| `--parent HOST` | lab host id | every docker-capable host | Run on this one docker-capable host only. Not docker's `-H`. |
| `-h`, `--help` | flag | | Show the help and exit. |

## How it runs

Without `--parent`, the removal runs on **every** docker-capable host of the
lab that the run may target. Name one host to touch one daemon only.

Like docker's, the default also deletes the removed image's untagged parent
images. On a docker host other people share, pass `--no-prune` to leave those
in place, and `--parent` so that the command reaches only the host you mean.

Each `IMAGE` goes to docker as you typed it, quoted for the host's shell,
after docker's `--`. So a name that starts with `-` is never read as a docker
flag. To pass such a name on otto's command line, end otto's options with
`--` too:

```console
$ otto --lab example_lab docker image rm -- -odd-name
```

docker never asks before `image rm`, so `-f` is not a confirmation: it is
docker's own flag, passed through unchanged.

## What it prints

otto prints one `== <host-id> ==` line per host and changes nothing in
docker's `Untagged:` and `Deleted:` lines beneath it. A host that does not hold
the image prints docker's own error under its header (`No such image`). A host
otto cannot reach prints otto's error there
(`otto: host '<host-id>' unreachable: <reason>`). The command goes on to the
next host either way.

Afterwards otto asks every host it reached for its images again, a host whose
daemon refused included, so that TAB stops offering an image that is gone.

## Completion

TAB on `IMAGE` offers the images the active projects declare in
`[[docker.images]]`, then the references the daemons listed last: with
`--parent`, that host's; without it, those of every docker-capable host in the
selected labs, each reference once, since that is where the verb runs. See
{ref}`Completion <docker-completion>`.

## Examples

Remove an image from every docker-capable host:

```console
$ otto --lab example_lab docker image rm deliverable-api
```

Remove it from one host only, and keep its untagged parent layers:

```console
$ otto --lab example_lab docker image rm deliverable-api --parent docker-host --no-prune
```

Remove two images by reference and by id, even if a container uses them:

```console
$ otto --lab example_lab docker image rm -f deliverable-api:latest sha256:cbd8571d4b6e
```

## Dry run

Under `--dry-run` (see {doc}`../../dry-run`) the verb removes nothing. It
prints the exact command it would run on each host, one host per line, then
"No image was removed.", and exits 0. These are the outputs for the
{doc}`../deliverable` example project:

```console
$ otto --lab example_lab -n docker image rm deliverable-api
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
'remove_images(docker-host)' was not run on host 'docker-host': this is a dry run, which contacts no
device. Build previews from configuration; if you need the device's answer, drop --dry-run. Would
run:
on docker-host: docker image rm -- deliverable-api
No image was removed.
```

```console
$ otto --lab example_lab -n docker image rm -f --no-prune deliverable-api:latest sha256:cbd8571d4b6e
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
'remove_images(docker-host)' was not run on host 'docker-host': this is a dry run, which contacts no
device. Build previews from configuration; if you need the device's answer, drop --dry-run. Would
run:
on docker-host: docker image rm -f --no-prune -- deliverable-api:latest sha256:cbd8571d4b6e
No image was removed.
```

## Exit status

| Code | Meaning |
| ---- | ------- |
| 0 | Every host removed what it was asked to, or this was a dry run. |
| 1 | At least one host's docker failed (an image it does not hold, an image in use without `-f`), or a host could not be reached. Every other host still ran. |
| 2 | A usage error, and nothing ran: no `IMAGE` was named (`Missing argument 'image'.`), no lab is selected, `--parent` is not a docker-capable unix host of the lab or is outside the project scope, or the lab has no docker-capable host in scope. |

## See also

- {doc}`prune`: remove every unused image.
- {doc}`ls`: see what each host holds first.
- Library: {func}`~otto.docker.image_verbs.remove_images`.
