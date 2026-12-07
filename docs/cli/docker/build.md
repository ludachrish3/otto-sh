# otto docker build

*Reference.*

Build the container images that the selected projects declare, on one docker
host in the lab. To build the images a use-case's deployment would use, on the
host it would use, see {doc}`compose/build`.

## Synopsis

```text
Usage: otto docker build [OPTIONS] [image]...
```

```text
otto docker build [IMAGE...] [--parent HOST] [--project NAME] [-t|--tag REF]...
                  [--no-cache] [--pull] [--build-arg KEY=VALUE]... [--target STAGE]
```

## Arguments and options

The first three choose what to build and where:

| Name | Type | Default | Description |
| ---- | ---- | ------- | ----------- |
| `IMAGE...` | text, zero or more | every declared image | The `name` of a `[[docker.images]]` entry to build. Never a file path. |
| `--parent HOST` | lab host id | the default parent | The docker-capable host to build on. Not docker's `-H`. |
| `--project NAME` | text | every active project | Build only this project's images. |
| `-h`, `--help` | flag | | Show the help and exit. |

The rest are `docker build`'s own flags, with docker's names and docker's
meaning, passed to `docker build` on the host. This table is the one reference
for them; {doc}`compose/build` takes the same flags, except `--tag` and
`--target`.

| Flag | Type | Default | Description |
| ---- | ---- | ------- | ----------- |
| `-t`, `--tag REF` | text, repeatable | `<name>:latest` | Tag the image with this reference, as `docker build -t`. Allowed only when one image is selected. See {ref}`Naming <docker-build-naming>`. |
| `--no-cache` | flag | off | Do not use docker's layer cache. |
| `--pull` | flag | off | Always pull newer versions of the base images. |
| `--build-arg KEY=VALUE` | text, repeatable | none | A build-time variable. Added to the entry's declared `build_args`; a key you repeat here wins over the declaration. |
| `--target STAGE` | text | the entry's `target`, if any | The build stage to build. Replaces the entry's declared `target`. |

A flag docker does not have is not accepted, like any unknown option.

TAB on `--tag` offers the references the parent's daemon listed in the last
day ({ref}`Completion <docker-completion>`).

## What it does

`build` builds images and nothing else. Like `docker build`, it knows nothing
about compose files or use-cases: for each selected `[[docker.images]]` entry,
otto copies the build context to the parent and runs `docker build` there,
on that host's daemon. The staged context is removed from the parent after the
build, whether the build succeeded or not.

The parent is the host `--parent` names or, without it, the lab's default
parent ({ref}`Which host <docker-which-host>`). It needs `creds` for the
account that runs docker ({ref}`docker-staging`).

Every build runs: otto keeps no record of earlier builds and skips nothing.
docker's own layer cache decides what a rebuild reuses, and `--no-cache` turns
it off. otto runs each `docker build` with `BUILDX_NO_DEFAULT_ATTESTATIONS=1`
set, so a rebuild that changed nothing keeps its image id and a later
`compose up` leaves the image's containers running.

## Selecting images

With no `IMAGE`, every image of every selected project is built. Each name you
give must be declared by a selected project; with several projects selected,
each builds the subset it declares. A project that declares no images is
reported and skipped:

```text
docker: <project> declares no [[docker.images]] — nothing to build on <host>
```

If no selected project declares any image, the command refuses.

(docker-build-naming)=
## Naming

The `name` of a `[[docker.images]]` entry is the image name exactly as docker
sees it. otto adds no prefix and no suffix. A name may carry a registry and a
path (`name = "ghcr.io/me/api"`), but not a tag: `name = "api:1.0"` is refused
when the settings load, with the advice to put the tag in `--tag`.

- With no `--tag`, the image is tagged `<name>:latest`, which is what
  `docker build -t <name>` produces.
- With `--tag`, the image gets exactly the tags you typed, and nothing else.

Every name, tag and image id otto prints is one docker printed: otto composes
and abbreviates nothing.

## The report

After each image builds, otto asks the host's daemon what it holds for that
image and prints one line:

```text
<project>/<image>: built <references>  <image id>  (<host>)
```

The references are the ones this build was asked to tag (`<name>:latest`, or
the `--tag` values), written the way `docker images` on the host lists them.
Another tag the daemon holds for the same image is not printed. The id is the
short id `docker images` lists. A build that succeeds but that the daemon does
not list is reported as a failure.

A failed image prints `<project>/<image>: FAILED on <host>`, the command, and
docker's output. docker's own build output is relayed unchanged while it runs,
as any host command's output is.

## Examples

Build every declared image on the default parent:

```console
$ otto --lab example_lab docker build
```

Build one image on a named host, without the layer cache:

```console
$ otto --lab example_lab docker build deliverable-api --parent docker-host --no-cache
```

Build one project's images only:

```console
$ otto --lab unix docker build --project project1
```

Tag the image with a version and a registry reference:

```console
$ otto --lab example_lab docker build deliverable-api -t deliverable-api:1.0 -t ghcr.io/me/deliverable-api:1.0
```

Build an earlier stage of a multi-stage Dockerfile, with an extra build
argument:

```console
$ otto --lab example_lab docker build deliverable-api --target builder --build-arg SDK_VERSION=1.1
```

## Refusals

These are refused before anything runs, each with a message that names the
field at fault. A refusal from this list exits 2.

| Message (or its start) | Cause | What to do |
| ---------------------- | ----- | ---------- |
| `no selected project declares an image named 'nope'; declared: [...]` | An `IMAGE` that no selected project declares. | Use a name from the list. |
| `project 'nope' is not a loaded project with a [docker] section; docker projects: [...]` | `--project` names no active project with a `[docker]` table. | Use a name from the list. |
| `tags name one image, and 2 are selected (...)` | `--tag` with more than one image selected; one reference cannot name two images. | Name the one image to tag. |
| `one image name is declared by more than one selected project (...)` | Two selected projects declare the same `name`, so the name docker would see is ambiguous. | Narrow with `--project`, or rename one declaration. |
| `images 'a' and 'b' of project 'p' would share the staging directory key ...` | Two images of one project whose names would share one staging directory. | Rename one declaration. |
| `nothing to build: none of [...] declares [[docker.images]]` | No selected project declares an image. | Declare one, or select another project. |
| `'edge' is not a docker-capable unix host in lab 'example_lab'; docker-capable hosts here: [...]` | `--parent` names a host that cannot run docker. | Use a host from the list. |

Every selected image's declared paths are checked before the first image
builds, under `--dry-run` too. A `context` that is not there (an archive
`context` that is not a file, or a directory `context` that is not a
directory), or a `dockerfile` that is not there, ends the command with exit 1
and one line naming the project, the image, the key and the resolved path.
`otto docker compose build` and `otto docker compose up --build` check the same
way. Both keys are anchored to the project root (see
{doc}`../../configuration/settings`).

(docker-build-context-files)=
## Files from outside the context

An entry's `context_files` adds files or directories from elsewhere in the
project to the context otto stages, under the paths its keys name. Each key is
a path inside the context; each value is a file or directory on the machine
running otto, anchored to the project root:

```toml
[[docker.images]]
name = "deliverable-api"
dockerfile = "docker/api/Dockerfile"
context = "docker/api"
context_files = { "vendor/sdk.tar.gz" = "third_party/sdk/sdk-1.0.tar.gz" }
```

Your project is never changed: otto adds the files to the copy of the context
it sends to the build host. Symlinks in a value are followed, so the build host
gets the files they point to, never the links. That holds for a link that
points outside the project too: whatever it reaches is copied into the context.

Whenever otto builds the image (`otto docker build`,
`otto docker compose build`, `otto docker compose up --build`), it checks
`context_files` along with `context` and `dockerfile`, before the first image
builds and under `--dry-run` too. Plain `otto docker compose up` without
`--build` builds nothing and checks nothing. Each of these is refused in one
line naming the image, the key and the paths:

- a value that is not there;
- a value, or anything under a directory value, that is a symlink that
  dangles or loops back into a directory it is inside;
- a value, or anything under a directory value, that is neither a file nor a
  directory (a socket or a device, say);
- a key that names a path the context already holds, file or directory (otto
  never replaces or merges into files you committed);
- a key that names the Dockerfile, or a path under it, when the Dockerfile
  lives outside the context and is staged at the top of it under its own name;
- a key under a path the context holds as a file or a symlink.

The context's `.dockerignore` still applies on the build host, to these files
too. The keys and their rules are in {doc}`../../configuration/settings`;
{doc}`deliverable` is a worked example.

## Tarball contexts

A `context` may be a tar archive instead of a directory: a path ending in
`.tar`, `.tar.gz`, `.tgz`, `.tar.bz2` or `.tar.xz`.

```toml
[[docker.images]]
name = "api"
context = "build/api-src.tar.gz"
dockerfile = "docker/Dockerfile"       # a path INSIDE the archive
```

otto copies the archive to the host unopened and gives it to docker on
standard input (`docker build ... - < archive`); it never reads inside it.
`dockerfile` is then a path inside the archive and is not checked locally, so
a wrong path is docker's error, relayed.

Because otto never opens the archive, an archive `context` takes no
`context_files`: settings that give it any are refused when they load.

## Dry run

Under `--dry-run` (see {doc}`../dry-run`) the verb prints its plan and builds
nothing. The plan names the parent, each project and its images, and the exact
`docker build` command a real run would execute on the host, and ends with
"No context was staged and no image was built." These are the outputs for the
{doc}`deliverable` example project:

```console
$ otto --lab example_lab -n docker build
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
'build_on(docker-host)' was not run on host 'docker-host': this is a dry run, which contacts no
device. Build previews from configuration; if you need the device's answer, drop --dry-run. Build
plan: docker-host <- docker-deliverable[deliverable-api]. Would run: on docker-host:
BUILDX_NO_DEFAULT_ATTESTATIONS=1 docker build -t deliverable-api:latest -f
/tmp/otto-docker-admin/otto-docker-deliverable-me/build/deliverable-api/Dockerfile
/tmp/otto-docker-admin/otto-docker-deliverable-me/build/deliverable-api. No context was staged and
no image was built.
```

```console
$ otto --lab example_lab -n docker build deliverable-api -t deliverable-api:1.0 --no-cache --build-arg SDK=1.1
INFO     [DRY RUN] Commands and file transfers will be skipped. No device will be contacted.
INFO     fleet of interest: 3 of 4 lab hosts (1 project(s), 0 excluded)
'build_on(docker-host)' was not run on host 'docker-host': this is a dry run, which contacts no
device. Build previews from configuration; if you need the device's answer, drop --dry-run. Build
plan: docker-host <- docker-deliverable[deliverable-api]. Would run: on docker-host:
BUILDX_NO_DEFAULT_ATTESTATIONS=1 docker build -t deliverable-api:1.0 -f
/tmp/otto-docker-admin/otto-docker-deliverable-me/build/deliverable-api/Dockerfile --build-arg
SDK=1.1 --no-cache /tmp/otto-docker-admin/otto-docker-deliverable-me/build/deliverable-api. No
context was staged and no image was built.
```

The staging path names the parent's login (`admin`) and ends in your user
name, or in `OTTO_COMPOSE_SUFFIX` when it is set (`me` here).

## Exit status

| Code | Meaning |
| ---- | ------- |
| 0 | Every selected image built, or this was a dry run. |
| 1 | At least one image failed to build, or a declared `context`, `dockerfile` or `context_files` path is missing. |
| 2 | A usage error or one of the refusals above, and nothing ran: no lab is selected, a `--build-arg` value is not `KEY=VALUE`, or `--parent` is not a docker-capable host or the default-parent rule cannot pick one. |

## See also

- {doc}`compose/build`: build what a use-case would deploy.
- {doc}`image/ls`: see what each host holds.
- {doc}`../../configuration/settings`: every `[[docker.images]]` key.
- {doc}`deliverable`: an image with files from outside its context.
- Library: {func}`~otto.docker.build_on`.
