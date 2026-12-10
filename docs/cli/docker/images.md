# otto docker images

*Reference.*

`otto docker images` is an alias of {doc}`image/ls`, just as `docker images`
is docker's own alias of `docker image ls`. The two commands take the same
options and print the same output.

## Synopsis

```text
Usage: otto docker images [OPTIONS]
```

```text
otto docker images [-a|--all] [--parent HOST]
```

## Options

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `-a`, `--all` | flag | off | Show every image, intermediate ones too. Passed to docker as `-a`. |
| `--parent HOST` | lab host id | every docker-capable host | Run on this one docker-capable host only. Not docker's `-H`. |
| `-h`, `--help` | flag | | Show the help and exit. |

## Examples

List the images on every docker-capable host:

```console
$ otto --lab example_lab docker images
```

Preview the command without asking any daemon. This is the output for the
{doc}`deliverable` example project:

```console
$ otto --lab example_lab -n docker images -a
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
'list_images(docker-host)' was not run on host 'docker-host': this is a dry run, which contacts no
device. Build previews from configuration; if you need the device's answer, drop --dry-run. Would
run:
on docker-host: docker image ls -a
No daemon was asked.
```

What it prints, how it handles a failing host, and its exit status are
described on {doc}`image/ls`.

## See also

- {doc}`image/ls`: the full reference.
- {doc}`image/rm` and {doc}`image/prune`: remove images.
