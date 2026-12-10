(docker-first-deploy)=

# First deploy

*How-to guide.*

Deploy one image as a lab host, from the smallest declaration to a running
container. For an image that needs lab data or a file from outside its build
context, see {doc}`deliverable`.

The commands are described in {doc}`index`, and the cross-project use-case
model in {doc}`use-cases`.

## What you need

- **A project that otto can find.** Set `OTTOPATH` to the project first
  ([Tell your shell where the project is](../../setup/shared-setup.md#tell-your-shell-where-the-project-is)).
  otto finds the project through `OTTOPATH`, not through the directory you run
  it from.
- **A lab with a docker-capable host.** Select the lab with `--lab` or
  `OTTO_LAB` ({ref}`combining-labs`), and mark the host that runs docker
  `docker_capable` ({doc}`../../configuration/lab/docker`).
- **Credentials on that host.** Its lab entry needs `creds` for the account
  that runs docker ({ref}`docker-staging`). otto names its staging directory on
  the host after that login.

You do not have to record anything else about the docker host before you
deploy. Pinning its userland is optional, and its containers need no pin
({doc}`../../configuration/lab/probing-hosts`).

A project with only `[docker]` tables needs no `[project]` table. It needs one
once it provides products or dev tools, a `docker_compose` or `docker_image`
product included ({ref}`project-scope-required`).

## 1. Declare an image, a compose file and a use-case

The smallest project otto can deploy declares one image, one compose file, and
one use-case that names the compose file:

```{code-block} toml
:caption: .otto/settings.toml

[[docker.images]]
name = "app"
dockerfile = "docker/app/Dockerfile"
context = "docker/app"

[[docker.composes]]
name = "app"
path = "docker/app/compose.yml"
services = ["app"]

[[docker.use_cases]]
name = "demo"
composes = ["app"]
```

- `[[docker.images]]` is an image otto builds. Its `name` is the image name
  docker sees.
- `[[docker.composes]]` gives a compose file a handle (`name`) and lists the
  services in it.
- `[[docker.use_cases]]` is a named deployment: the compose files that are
  brought up together on one host.

The image has its own directory so that the build context holds only what the
image needs. Each key is described in {doc}`../../configuration/settings`.

## 2. Write the compose file

The compose file refers to the image as `app:latest`, the tag every build gives
it when you pass no `--tag` ({doc}`build`):

```{code-block} yaml
:caption: docker/app/compose.yml

services:
  app:
    image: app:latest
```

## 3. Make sure the container keeps running

The image's main process must keep running. An image with no `CMD` of its own,
such as one built `FROM alpine` and nothing else, exits as soon as it starts.
`up` then registers no host for it, and any later use of that container host
fails ({ref}`docker-start-first`). An image that runs no service of its own can
end with a command that never returns:

```{code-block} dockerfile
:caption: docker/app/Dockerfile

FROM alpine:3.20
CMD ["sleep", "infinity"]
```

The images in {doc}`../../setup/tracks/docker` do the same.

## 4. Check the declaration and preview

The commands from here on assume `OTTO_LAB` names your lab; otherwise add
`--lab <name>` after `otto`.

List what is declared. This reads configuration only and contacts no host:

```console
$ otto docker use-cases demo
```

Then preview the build and the deployment. A dry run (`-n`, {doc}`../dry-run`)
contacts no host and prints the exact `docker` commands it would run:

```console
$ otto -n docker compose build demo
$ otto -n docker compose up demo
```

The {doc}`../../setup/tracks/docker` track shows what these print for its own
project:

:::{admonition} `otto docker use-cases quickstart`
:collapsible:
```{literalinclude} ../../examples/captures/qs-docker-use-cases.txt
:language: text
```
:::

:::{admonition} `otto -n docker compose up quickstart`
:collapsible:
```{literalinclude} ../../examples/captures/qs-docker-up-dry.txt
:language: text
```
:::

## 5. Build and deploy

```console
$ otto docker compose build demo
$ otto docker compose up demo
```

Both commands run on one parent: the host `--parent HOST` names, or the lab's
default ({ref}`Which host <docker-which-host>`). You can also build and deploy
in one step with `otto docker compose up --build demo`.

## 6. Use the container

The service is now a lab host named `<parent>.demo.app`
({ref}`Container hosts <docker-container-hosts>`). Every `otto host` verb works
on it. With a parent named `docker-host`:

```console
$ otto docker compose ps demo
$ otto host docker-host.demo.app exec "cat /etc/os-release"
$ otto host docker-host.demo.app login
```

otto never starts a container for you. A later session or test run brings the
stack up first ({ref}`docker-start-first`).

## 7. Take it down

```console
$ otto docker compose down demo
```

## Next steps

- {doc}`../../setup/tracks/docker` deploys a complete project this way, from
  its declaration to a coverage report.
- {doc}`deliverable` passes lab data to the container and makes the stack a
  product that `otto run install` deploys.
- {doc}`use-cases` explains how several projects contribute to one
  deployment.
