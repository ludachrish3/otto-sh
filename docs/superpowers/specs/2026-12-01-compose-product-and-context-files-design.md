# A compose stack as a product, and repo files in a build context

Status: approved by Chris 2026-12-01, after two rounds of Astra review and
Fable builder check. Issues: #1522 (piece 1), #1523 (piece 2).

## 1. Intent

A user's project delivers a Docker image. Its Dockerfile starts `FROM` a base
image in a registry and `ADD`s tarballs and other files that live elsewhere in
the repo (some are build outputs). The image is brought up through the
project's own compose file, on a Docker build host that can reach the
registry. Today the user cannot do this through otto:

- A build context is one directory (or one archive). A file outside it is not
  shipped, and a symlink inside it arrives as a link, broken on the build
  host.
- Nothing ties a compose stack to `otto run install`. The stack is brought up
  by hand with `otto docker compose up`, and `install` on a container whose
  stack is down fails.

The user wants the image to be a managed deliverable: `otto run install`
ships the files, builds, and brings the stack up; `uninstall` and `cleanup`
take it down.

## 2. Goals, non-goals, anti-goals

Goals:

1. A declared image can name repo files that are placed into its build
   context.
2. A product can be a compose use-case: install builds and brings it up on
   the product's host, uninstall takes it down.
3. Both are additive. Every settings file and lab that loads on 0.21.0 loads
   unchanged and behaves the same unless it adopts a new key or kind.
4. A custom class gets what the stock kind gets (public base class, a tested
   docs example, a dry-run plan it can extend).

Non-goals:

- No new coverage machinery. Instrumented products in the container are
  ordinary products declared for the container host, and their `cov_dir` is
  read through the mount detection otto already has (`otto.docker.mounts`).
  otto sets no gcov variable on a compose service.
- No declared "this product is already in the image" kind.
- No `build = true` on the `docker_image` kind.
- No change to how the `otto docker` verbs choose a parent.
- No change to symlinks inside the context directory itself: they are still
  shipped as links. `context_files` is the route for a file that lives
  elsewhere.
- No force mode for install, and no per-kind exception to the install-skip
  rule (see "Never stale" in section 5).

Anti-goals:

- A second definition of how an image is built or how a stack is brought up.
  The product must call the code the `otto docker` verbs call.
- A product kind whose dry run shows less than the verbs' dry run shows.

## 3. Approaches considered

A. **The product points at a Docker declaration** (chosen by Chris). The
   build is declared once in `[[docker.images]]`, the stack once in
   `[[docker.use_cases]]`; the product names the use-case. `otto docker build`,
   `otto docker compose up --build` and the product's install share one path.

B. **Everything inline on the product** (`dockerfile`, `context`, files on the
   `[[products]]` entry). One table for a singleton, but `otto docker build`
   cannot see the image, an image shared with a stack is declared twice, and
   a compose product needs a third inline form.

C. **Generic extra files on any product**, with the user writing
   `docker build` in a `shell` product. otto then does not know it is an
   image: no stack check, no logs, no build line in the dry run.

A was chosen because it is the only one with a single definition of the
build, and because the compose case is an extension of it.

## 4. Piece 1: `context_files` on `[[docker.images]]`

```toml
[[docker.images]]
name = "api"
dockerfile = "docker/api/Dockerfile"
context = "docker/api"
context_files = { "vendor/sdk.tar.gz" = "build/out/sdk.tar.gz", "certs" = "shared/certs" }
```

Decided:

- Optional; absent means today's behaviour exactly, byte for byte in what is
  tarred.
- **Key:** the path inside the build context, as the Dockerfile's `ADD`/`COPY`
  names it. Relative, forward slashes, normalized (`./x` is `x`, a trailing
  slash is dropped). Refused when settings load: an empty key, an absolute
  key, one that climbs out (`..`), two keys that normalize to the same path,
  and one key that is an ancestor of another (`a` and `a/b`).
- **Value:** a path on the machine running otto, anchored to the project root
  like `dockerfile` and `context`. A file or a directory. Symlinks are
  followed, at the source itself and inside a directory source, so content is
  shipped, never a link. A link that dangles or loops is refused, naming it.
- **One manifest, checked before anything is staged**, under a dry run too,
  in the function that already checks `dockerfile` and `context`
  (`otto.docker.build.check_declared_paths`). It holds every destination the
  staged context will have: the context tree, the Dockerfile when it lives
  outside the context (staged under its basename), and each `context_files`
  key. Refused, in one line naming the image, the key and both paths:
  - a source that is not on disk;
  - a key that names a path the context already holds, file or directory
    (otto never replaces or merges into what the user committed);
  - a key that names the relocated Dockerfile;
  - a key whose ancestor in the context is a file or a symlink.
- An archive `context` is shipped unopened, so `context_files` with an archive
  context is refused when settings load.
- The files are added while the context is tarred
  (`otto.docker.staging.stage_image_context`), the one place a context is
  assembled. Every caller of the build gets them: `otto docker build`,
  `compose build`, `compose up --build`, the library API, and piece 2.
- The context's `.dockerignore` still applies on the build host: a key it
  excludes is not visible to the Dockerfile. Documented, not worked around.

Left to the builder: the runtime field's shape on `DockerImage` (hashable, as
`build_args` is), and how the tar step follows links for the added sources
without changing how the context tree itself is added.

## 5. Piece 2: the `docker_compose` product kind

```toml
[[products]]
name = "api"
kind = "docker_compose"
use_case = "integration"
```

### Declaration

- **Keys.** `use_case` (required): a use-case the product's own project
  declares a `[[docker.use_cases]]` fragment of. `build` (default `true`):
  build the participating projects' declared images before `up`. No
  `artifact`, `stage_dir` or coverage key; each is refused by name.
  `env_files` (optional list of paths anchored to the project root): local
  `KEY=VALUE` files passed to `deploy(env_files=...)`, the declared form of
  the verb's `--env-file`. They feed compose's variable substitution, with
  the precedence the use-case reference already documents (a later file wins
  over an earlier one, and the values apply to the whole stack, every
  participating project's services included). They are parsed by otto's own
  `KEY=VALUE` reader, which is narrower than Docker's dotenv: no
  interpolation, quotes are literal. They do not reach
  `docker build`, which takes `build_args`. Inline values and shell
  pass-through stay where they are declared today, on the use-case (`env`,
  `pass_env`). The other deploy options the verb has (`provide`, `env`,
  `services`, `pull`, `force_recreate`, `project_name`) are not keys in this
  version; a
  use-case that needs `provide` to break a provider tie fails install with
  the resolver's own message.
- **Class.** `otto.docker.DockerComposeProduct`, public, with `from_entry`, so
  a `class =` entry subclasses it. It lives in `otto.docker`, not `otto.host`:
  `otto.docker` is a layer above `otto.host` and the class calls the deploy
  code. The kind is registered by reference, as the built-in kinds are. The
  customization page gains its row and a worked, tested example.
- **Refused at lab load**, by one check in `otto.docker` that runs where the
  container placeholders are registered (hosts and products both exist
  there): an `env_files` path that is not on disk, an unknown `use_case`
  (naming the declared ones),
  one the product's project has no fragment of, a host that is not
  docker-capable, and two products on one host naming the same use-case,
  across projects (it is one stack, with one owner).
- **Coverage.** Never instrumented. Its default `cov_dir` is unused and must
  not take part in the cov-dir overlap check.

### Where

The host the product installs on is the Docker parent for that stack. The
default-parent rule (`--parent`, `docker_priority`) is not consulted. A
product matched to two hosts is two stacks. The compose project name does not
carry the parent, so two lab hosts that are the same daemon would share one
stack; that setup is not supported and is documented as such.

Container host ids of a product's stack (`<host>.<use_case>.<service>`) are
registered as placeholders when the lab loads, **in addition to** the
default-parent placeholders that exist today, so `--list-hosts`, TAB and
products declared against those ids work before the first install. Nothing
that is listed today disappears, and the product-host placeholders are
registered even in a lab where the default-parent rule refuses. The `otto
docker` verbs keep their parent
rule: `otto docker compose down integration` with no `--parent` acts on the
default parent, which may not be the product's host; docs say to pass
`--parent`.

### Install, state, uninstall

- **Stage** is a no-op (`otto host stage` and `--stage-only` do nothing for
  this kind): staging, build and `up` are one call.
- **Install** is the call `otto docker compose up --build <use_case> --parent
  <host>` makes: `otto.docker.deployment.deploy(use_case, parent=host.id,
  build=...)`. A failed build or `up` fails the install with the command's
  output. `deploy` rolls back what this call started. A stack that already
  had a running container is not rolled back, as with the verb, and may be
  partly updated; it has no new receipt, so it reads as not current and the
  next install tries again.
- **Is installed** is a new per-service probe: true when every service the
  use-case declares for this parent has a running container. Some or none
  running, or a probe that could not read the daemon, is false. The existing
  "any container under the label" check keeps its meaning and its callers.
  Because `up` is idempotent, installing over a partly running stack brings
  up the rest; no separate partial state is needed.
- **Uninstall** is `otto.docker.deployment.teardown(use_case,
  parent=host.id)`. A teardown report that is not ok is a failed uninstall
  carrying the report's command output. A stack that is already down is not a
  failure. No image is removed.
### Never stale

Chris's requirement: a user who has run install must not be running a stack
built from older files without knowing it; and this kind should not be an
exception to how other kinds install.

`is_installed` keeps one meaning for every kind, "the product is there", and
is not given a second one. It also answers the teardown questions (`status`,
`is_uninstalled`, `is_clean`), so a running but outdated stack must still
read as installed or uninstall and cleanup would pass over it.

Instead the product base gains a second, general question:

- **`Product.is_current(host) -> bool`**, default `True`. "Was what is
  installed made from the inputs this machine holds now?" Any kind may answer
  it; in this design only `docker_compose` does.
- **The one install-skip decision** (`Host._not_installed`) skips a product
  that is installed **and** current, and keeps one that is installed but not
  current, logging `<product>: installed, not current — updating`. No force
  mode is added, and a kind that does not override `is_current` behaves
  exactly as today.
- **`otto run status`** marks such a product as installed and out of date in
  its rendering. The project state and the status exit code are unchanged:
  everything present is still INSTALLED, never PARTIAL, so the partial
  recovery (uninstall the whole lab, then reinstall) is not triggered by an
  out-of-date product.
- **`install --ensure`** skips only when the lab is installed and every
  product is current. Installed with an out-of-date product runs the plain
  install, which updates only those products.
- Teardown checks (`uninstall --ensure`, `is_uninstalled`, `is_clean`) read
  `is_installed` alone.

For `docker_compose`, `is_current` compares two fingerprints:

- **What it covers:** declared inputs only, read without running anything.
  Build digest: per participating project and image, the Dockerfile, the
  context tree and its `context_files` sources (destination path, bytes and
  mode of each file, links as the staging ships them), `build_args` and
  `target`. Deploy digest: the compose files as committed and their
  `env_file:` sidecars, the product's `env_files`, each fragment's `env`
  table with fact references resolved, and the `pass_env` names with the
  values the shell holds (an unset name is recorded as unset). The manifest
  is ordered, project-qualified and carries a format version. It must be
  correct for content: a changed byte changes the digest. A size-and-mtime
  cache on the machine running otto may avoid re-reading unchanged files, but
  the digest itself is over content.
- **What it does not cover:** a project adapter's output (adapters are user
  code and are not run to answer a status question), and a base image that
  moved in the registry under the same tag. Both are documented next to the
  kind; a project that needs either reinstalls with uninstall then install.
- **Where it is kept:** each deploy writes the fingerprint as a named file
  beside the env launcher in the stack's staging directory, last, after `up`
  succeeded. It records two digests: build inputs and deploy inputs. The
  build digest is written only when that deploy built, so a stack brought up
  without a build (`build = false`, or the verb without `--build`) never
  claims build inputs it did not use.
- **How it reads:** a product with `build = true` needs both digests to
  match; with `build = false`, the deploy digest. No staged fingerprint (the
  parent's `/tmp` was cleared, or the stack was started outside otto) is not
  current. A stack the verb deployed with `--env`, `--env-file` or narrowed
  services has a different deploy digest and is not current either. Under a
  dry run the remote read is declined; the plan lists "whether the running
  stack is current" as `unchecked`.
- **What install then does:** the ordinary deploy. The files are shipped,
  Docker's layer cache rebuilds only what changed, and `compose up` recreates
  only the services whose image or configuration changed.
- **Cost:** one remote read, plus a local walk of the declared inputs, on
  every install and status of this kind, measured in file operations and
  bytes read. The inputs are read once per operation and that one snapshot
  serves the plan, the comparison and the deploy.
- **The verbs:** every deploy, the `otto docker compose up` verb included,
  writes the receipt, since it is the same function. That is one small extra
  file per deploy for a project that never declares the kind; a deploy that
  does not build reads no build input for it.

### Order within a run

Today a project's install is one concurrent walk over its hosts, and a
container host is a separate host in that walk. With a compose product the
default `ProjectActions` bodies run in phases:

- **Install:** hosts carrying a `docker_compose` product first; then the host
  list is read again (deploy replaces placeholder container hosts with live
  ones); then every other host.
- **Uninstall:** the reverse: everything else, then the compose hosts.
- **Cleanup:** today's body uninstalls everything first, then handles
  coverage, dev tools and staged files. Teardown unregisters the container
  hosts, so with a compose product the sequence is: uninstall every
  non-compose product; coverage, dev tools and staged files on every host,
  containers included; compose teardown; then the Docker staging removal that
  already runs last. The run-wide debug-log sweep happens after every
  project's uninstall, when the stack's containers are gone; their logs are
  the product-log haul's `debug/<service>.log`, taken before teardown.
- **Overrides:** a project that overrides `install`, `uninstall` or `cleanup`
  owns its own order, as it does today.
- **Across projects:** a project with a product in another project's stack
  must depend on that project, so the stack's owner runs first. Without the
  dependency, install fails as it does today, naming the stack that is down.
- **A filter that excludes the parent** (`otto host <container> install`, a
  `pattern=`) starts nothing: the container's install fails as today.

A run with no compose product walks exactly as it does today.

### Cleanup

Cleanup is uninstall plus the project's own traces, as for every kind. The
product adds no removal of its own: the project cleanup that already removes
Docker staging on each host (`remove_project_staging`) removes it once the
stack is down. Each participating project's own staging is removed by that
project's cleanup. The use-case's shared staging is kept while the stack has
containers, as today, so a participating project that cleans up before the
owner reports it as kept, and the owner's cleanup removes it after teardown. The docs sentence "cleanup never takes a stack down" gains
the exception: a stack that is a product.

### Dry run and logs

- **Plan.** `Product.plan` is pure and synchronous, and today's deploy
  preview is private and omits the build lines. One public, pure planner in
  `otto.docker.deployment` returns, per host, the staged files, each `docker
  build` line (`otto.docker.build.build_command`), the `up` line and the
  `down` line. `deploy`'s own dry-run arm and the product's `plan` both render
  from it. The planner runs no adapter and creates no scratch directory
  (today's private preview does both); what an adapter would add is an
  `unchecked` line in the product's plan. `down` shows the label form; that a real teardown prefers the
  staged compose files when the parent still holds them is an `unchecked`
  line.
- **Logs.** `get_debug_logs` writes each service's `docker compose logs` as
  `debug/<service>.log`. A stack that is gone is noted, not failed. Under a
  dry run nothing is collected, as for `docker_image`.

Left to the builder: how the phases are expressed in `ProjectActions` without
a second copy of the walk; the planner's return type; the exact `unchecked`
lines.

## 6. Compatibility

Additive: one new optional key, one new kind name, one new public class, one
new public planner function, and one new product method (`is_current`) whose
default keeps every existing kind and custom class behaving as today. No existing key changes meaning, and a project
that adopts neither sees no change in what is tarred, listed, walked or
removed. The fallback Chris allowed (breaking an interface) is not used.

For a project that adopts the kind: `otto run cleanup` and `uninstall` take
its stack down, and its install runs in phases.

## 7. Delivery

Two issues, two pull requests, piece 1 first. Piece 1 is small and alone
unblocks the user's build through `otto docker compose up --build`. Piece 2
is a larger change: it touches the default project walk and adds a planner
to the deploy code.

Docs: `docs/configuration/settings.md` and `docs/cli/docker/build.md` for
`context_files`; `docs/configuration/declared-products-tools.md` for the kind
and its customization example; `docs/cli/run/defaults.md` for the phases and
the cleanup exception; the container coverage page's "Compose is the other
path" section links the kind.

**A worked example that mirrors the user's case (required by Chris).** One
guide page, backed by a tested example project under `docs/examples/`, that
builds the whole thing end to end:

- a Dockerfile that starts `FROM` a registry base image and `ADD`s a tarball
  that lives elsewhere in the repo;
- `[[docker.images]]` with `context_files` placing that tarball;
- a compose file for one service, with a directory mounted from the build
  host;
- lab and host data reaching the compose file. This is the part a user found
  unclear today, so the example shows both halves side by side: the use-case
  fragment's `env` names a variable and gives it a fact reference
  (`EDGE_ADDR = "${otto:host.<id>.addr}"`, `${otto:parent.addr}`), and the
  compose file reads it as an ordinary `${EDGE_ADDR}`. The page states plainly
  that `${otto:...}` is written in settings, never in the compose YAML, and
  links the fact-reference table in `docs/cli/docker/use-cases.md` as its one
  home;
- an `env_files` entry on the product;
- the `docker_compose` product, and a `shell` product declared for the
  container host whose coverage data lands in the mounted directory;
- `otto -n run install` output, then install, status, a local change that
  makes the stack read as not installed, install again, and cleanup.

The compose-templating half of that page does not depend on either new
piece, so it can ship with piece 1.

Final review of the docs is the naive-reader walkthrough used for #1331:
Haiku readers build the example from the page alone, an Opus triage sorts
what they got wrong, and the walkthrough is rerun after fixes. The
acceptance bar is that a Haiku reader gets from an empty project to a
running, coverage-reporting stack, with lab data substituted into the
compose file, using only the page.

## 8. Calls made by the author, for Chris to check

1. A `context_files` key that collides with anything in the context is
   refused, never merged or overridden.
2. `build` defaults to `true` on the product.
3. A new general product question, `is_current`, default true; the
   install-skip decision updates a product that is installed but not
   current. Only `docker_compose` answers it in this design. Adapter output
   and a moved base image are not covered.
4. The class is `otto.docker.DockerComposeProduct` (the layer rule forbids
   `otto.host`).
5. The `otto docker` verbs keep their own parent rule; product-host
   placeholders are added beside the default-parent ones.
6. A product may only name a use-case its own project has a fragment of.
7. `env_files` is the only deploy option that is a product key in this
   version.
8. Service logs are collected as `debug/<service>.log`.
