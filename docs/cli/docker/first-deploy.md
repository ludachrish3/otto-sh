(docker-first-deploy)=

# First deploy

*How-to guide.*

Deploy one image as a lab host, from the smallest declaration to a running
container. For an image that needs lab data or a file from outside its build
context, see {doc}`deliverable`.

The verbs are in {doc}`index`, and the cross-project use-case model in
{doc}`use-cases`.

The smallest project otto can deploy declares one image, one compose file
and one use-case that names it:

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

`docker/app/compose.yml` names the image as `app:latest`, the tag every
build gives it ({doc}`build`):

```{code-block} yaml
:caption: docker/app/compose.yml

services:
  app:
    image: app:latest
```

The image's main process must keep running. An image with no `CMD` of its
own, such as one built `FROM alpine` and nothing else, exits as soon as it
starts, so `up` registers no host for it and any later use of that container
host fails ({ref}`docker-start-first`). An image with no service of its own can
end with `CMD ["sleep", "infinity"]`, as the images in
{doc}`../../setup/tracks/docker` do.

The image has its own subfolder so the build context holds only what the image
needs. Each key is documented in {doc}`../../configuration/settings`, and
what a use-case is in {doc}`use-cases`.

Set `OTTOPATH` to the project first
([Tell your shell where the project is](../../setup/shared-setup.md#tell-your-shell-where-the-project-is)).
A project with only `[docker]` tables needs no `[project]` table; it needs one
once it provides products or dev tools, a `docker_compose` or `docker_image`
product included ({ref}`project-scope-required`).

A lab must be selected (`--lab` or `OTTO_LAB`, {ref}`combining-labs`) with a
docker-capable host ({doc}`../../configuration/lab/docker`). That host needs
`creds`, for the account that runs docker ({ref}`docker-staging`). Pinning
its userland is optional, and its containers need no pin
({doc}`../../configuration/lab/probing-hosts`).

Check what is declared, then preview the build and the deployment. A dry run (`-n`,
{doc}`../dry-run`) contacts no host and prints the exact
`docker` commands:

```bash
otto docker use-cases demo
otto -n docker compose build demo
otto -n docker compose up demo
```

Then build and deploy:

```bash
otto docker compose build demo
otto docker compose up demo
```

Both run on one parent: `--parent HOST`, or the lab's default
({ref}`Which host <docker-which-host>`). The service is now a lab host,
`<parent>.demo.app` ({ref}`Container hosts <docker-container-hosts>`). otto never
starts it for you: a later session or test run brings it up first
({ref}`docker-start-first`). Remove it with `otto docker compose down demo`.

{doc}`../../setup/tracks/docker` deploys a complete project this way, from its
declaration to a coverage report.
