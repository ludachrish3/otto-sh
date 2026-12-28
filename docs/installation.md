# Installation

*How-to guide.*

This page covers every supported way to install otto: quick connected installs, the
recommended project-managed setup for teams, fully air-gapped installation, and how to
read otto's documentation (and its dependencies' documentation) offline.

If you just want otto on your machine right now, **Quick install** below is
enough. Come back to the rest of this page when you are setting up a team,
working without internet access, or managing otto alongside other Python dependencies.

## Requirements

- **CPython 3.10 through 3.14** (Python 3.15 is not supported yet, see {ref}`known gaps <jsonnet-known-gaps>`).
- Linux or Apple Silicon macOS.
- Internet access to PyPI — or one of the offline sources described under
  [Air-gapped installation](#air-gapped-installation).
- The system tools below, for the features you use.

(system-requirements)=
### System tools

Installing otto installs its Python dependencies ({doc}`dependencies`), but not
the programs it runs. Install each one below from your system's packages
before you use the feature that needs it. otto does not check their versions:
below a minimum, the feature fails, or gives wrong results where the table
says so.

**On the machine that runs otto:**

| Tool | Needed for | Minimum version |
|------|------------|-----------------|
| `bash` | Commands otto runs on this machine itself, such as those of the {ref}`built-in local host <overview-local-host>` | any |
| `git` | Coverage, which anchors every capture to a commit ({doc}`cli/cov/index`) | 2.15. From 2.10 to 2.14, coverage runs but treats a shallow clone as a full one; below 2.10 it fails |
| `gcov` or `gcov-<major>` | Coverage of a product built with GCC: otto runs it to read the coverage data, and needs no other coverage tool. It ships with GCC | the same major version as the GCC that built the product ({ref}`coverage-gcov-resolution`) |
| `llvm-cov` | Coverage of a product built with Clang: otto runs `llvm-cov gcov`. It ships with LLVM | one that reads the coverage format of the Clang that built the product |
| `objcopy` | `otto cov embedded-gcov finish` only | any; you give its path |
| `ip` | The monitor dashboard's list of this machine's addresses | any; optional |

**On lab hosts:**

| Tool | Needed for | Minimum version |
|------|------------|-----------------|
| Docker | A docker parent: container hosts, Docker images and Compose stacks ([Where docker runs](cli/docker/index.md#where-docker-runs)) | Engine and CLI 20.10; CLI 25 or newer for otto to remove root-owned staging files |
| Docker Compose, the `docker compose` plugin | Compose stacks. otto never runs the older `docker-compose` command | 2.19. Before 2.19, rolling back a deploy that named its services fails; `--pull` needs 2.8 and teardown of named services 2.4 |
| `tc` with the `sch_netem` kernel module | `otto link` impairments | iproute2's `tc`; BusyBox's is not enough |
| `ip`, and the `ifb`, `sch_ingress` and `act_mirred` kernel modules | `otto link` impairments of what a host receives, for a link with one `netem_capable` end ([Where each direction is placed](cli/link/impair.md#where-each-direction-is-placed)) | iproute2's `ip`, allowed as root like `tc`: a sudoers rule naming only `tc` supports what a host sends only |
| `ip` with `ip netns`, `ping`, and python3 or `socat` | `otto link check` ([What each host needs](cli/link/check.md#what-each-host-needs)) | any |
| `socat` | Tunnels with the default carrier, on every hop ({doc}`cli/tunnel/endpoints`) | 1.7; otto's own tests run 1.8 |
| `ssh`, `ssh-keygen` and a running sshd | Tunnels with the `ssh` carrier, on every hop ({doc}`cli/tunnel/carriers`) | OpenSSH 7.6 |
| `bash` | Tunnels (every hop), `otto link check`, and `otto link impair --expire` | any; 5.0 for timed socat probes, which report `no-clock` with older bash ({doc}`cli/check-verdicts`) |
| `insmod`, `rmmod` | Kernel-module products | any |
| `tar`, `mktemp` | Fetching coverage data from the host | any |

For everything else otto runs on a host, such as `base64`, `sudo` or `timeout`,
otto finds out what the host has and adapts ({ref}`userland-capabilities`).

## Quick install

Install the latest release from PyPI into a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install otto-sh
```

The distribution is named `otto-sh`; the command it installs is `otto`. To install an
exact version, pin it:

```bash
pip install otto-sh==%OTTO_VERSION%
```

Verify the result:

```bash
otto --version
```

The environment also holds uv, which otto depends on, at a version otto supports;
activating the environment puts that uv on your `PATH` (see
{ref}`Which uv runs what <which-uv-runs-what>`).

(enabling-tab-completion)=
## Enabling tab completion

Otto ships with a Typer-generated shell completion script. This is the one
place completion setup is described; `otto init` ends with the same steps.

**This shell.** Export the path of your project (the one {doc}`setup/index` creates — do that first if you have none yet), install the script, and source it:

```bash
export OTTOPATH=/path/to/your/project
otto --install-completion
source ~/.bash_completions/otto.sh
```

`--install-completion` writes `~/.bash_completions/otto.sh` and appends a
`source` line for it to `~/.bashrc`; the `source` command above activates it
in the shell you are already in. Type `otto ru<Tab>` to check.

**Future shells.**

- `~/.bashrc`: the installer already added the `source` line, so add only the
  `export OTTOPATH=...` line.
- `~/.profile` (if your login shell reads it instead of `~/.bashrc`): add both
  the `export` line and `source ~/.bash_completions/otto.sh`.

Never put `otto --install-completion` itself in a startup file: it rewrites
`~/.bashrc` every time it runs.

## Recommended: manage otto as a project dependency

Otto is not just a CLI you run — it **imports your code**. The `pylib/` instruction
modules and the tests listed in `.otto/settings.toml` load into otto's own Python
process, so any Python package your instructions or tests import (`pyserial`,
`protobuf`, `requests`, …) must be installed into the same environment as otto itself.
A per-project environment, declared in one committed file, is the setup that survives
this — every teammate and CI runner gets otto *and* your extra packages in one step.

You do not need to know Python packaging to use this. The file below plays the same
role for your test tooling that `CMakeLists.txt` plays for your build: it names what
the rig needs, and one tool makes it so.

### With uv (recommended)

[uv](https://docs.astral.sh/uv/) is a single static binary — no Python needed to
install it, which matters on C/C++ build hosts. The settings below need **uv 0.11 or
newer** (`uv --version`); an older one {ref}`ignores them with a warning
<old-uv-warning>`. No uv on the machine yet? {ref}`Bootstrap it with pip
<bootstrap-uv-with-pip>`. Setting up inside an air gap? Read
[Creating the project inside the gap](#air-gap-create-project) before you run
`uv add`.

At the root of the repository that holds your otto project, create a bare
`pyproject.toml`:

```bash
uv init --bare --python 3.10   # writes only pyproject.toml
uv python pin 3.14             # writes .python-version: build .venv/ on 3.14
```

Pass `--python` with the **oldest** Python your hosts run: it becomes the file's
`requires-python` floor. Without it, `uv init` uses the interpreter it finds
locally, and a 3.14 workstation would write `requires-python = ">=3.14"`, shutting
out every older host. The flag sets only that floor: uv builds `.venv/` with the
newest interpreter it finds, which can be a Python otto does not support yet, so
`uv python pin` names one it may use, here the newest otto supports. To use another
one, pass it to the command that builds the environment, for example
`uv sync --python 3.10`.

Append a `[tool.uv]` table to the generated file:

```toml
[tool.uv]
# This repository is not a Python package; install its dependencies only.
package = false
# Verify HTTPS against the operating system's certificate store.
system-certs = true
```

Then add otto, and any Python packages your instructions or tests import:

```bash
uv add otto-sh       # records the dependency, locks, and installs into .venv/
uv add pyserial      # for example
uv run otto --version   # prints: otto version: %OTTO_VERSION%
```

The finished file reads:

```toml
[project]
name = "my-project-tests"
version = "0.1.0"
requires-python = ">=3.10"
dependencies = [
    "otto-sh>=%OTTO_VERSION%",
    "pyserial>=3.5",
]

[tool.uv]
package = false
system-certs = true
```

`name` and `version` are required by the file format but otherwise unused. `uv init`
derives the name from the directory; when the directory name is not a valid package
name, pass one with `--name my-project-tests`. Your project does not become a Python
package, and no build configuration is needed: a `pyproject.toml` without a build
backend is already a *virtual* project to uv (a list of dependencies to install, not
a package to build). `package = false` states that explicitly, so it stays true even if
someone adds a build backend later.

`system-certs = true` makes uv trust the operating system's certificate store rather
than its own bundled one. It is what lets uv work behind a TLS-inspecting corporate
proxy, or against a package index whose certificate comes from your organization's
internal CA. Where neither applies, it does no harm.

Writing the file by hand instead of using `uv init` and `uv add` is equally fine.
Either way, a teammate with a fresh clone needs one command:

```bash
uv sync            # creates .venv/ and installs otto + your extra packages
```

Commit `pyproject.toml` and the generated `uv.lock` (exact, reproducible versions for
every teammate); add `.venv/` to `.gitignore`. Day-to-day, either prefix commands with
`uv run` or activate the environment once per shell (`source .venv/bin/activate`) and
call `otto` directly.

(bootstrap-uv-with-pip)=

### No uv yet: bootstrap it with pip

You do not need uv on the machine before you start. otto depends on uv, so
installing otto with pip brings a uv with it. Put this bootstrap venv somewhere of
its own, outside your project, so it never collides with the project's `.venv/`:

```bash
python3 -m venv ~/.venvs/otto-bootstrap
~/.venvs/otto-bootstrap/bin/pip install otto-sh   # brings uv
```

Do not activate it. Run the [recommended setup](#with-uv-recommended) above with
that uv, called by its path, from the project root:

```bash
~/.venvs/otto-bootstrap/bin/uv init --bare --python 3.10
~/.venvs/otto-bootstrap/bin/uv python pin 3.14   # in an air gap: the Python this host has
# append the [tool.uv] table as shown above, then:
~/.venvs/otto-bootstrap/bin/uv add otto-sh
```

Called by path, the bootstrap venv never becomes `VIRTUAL_ENV`; activated, it
would make uv warn on every project command that it does not match the project's
`.venv`. `uv add` builds the project's own
`.venv/`, which holds otto and its uv too, so from then on you work there:

```bash
source .venv/bin/activate     # from the project root
```

The bootstrap venv has done its job; keep it for setting up other projects, or
delete it. A venv made by any other means still *runs* otto: the layout above is
about managing the project, not a condition for running otto.

(which-uv-runs-what)=

### Which uv runs what

uv plays two roles around otto, and they may or may not be the same executable.
One is the uv **you** run on your project (`uv init`, `uv add`, `uv sync`):
whichever `uv` your shell finds. The other is the uv **otto** runs for
{doc}`otto env <cli/env/index>`: the one installed beside otto as its dependency,
never one looked up on `PATH`; `otto env show` prints its version as of the last
create or sync. The uv you run must be 0.11 or newer; otto's is, by its
dependency range. They need not match. Inside an
activated environment that holds otto, the `uv` on `PATH` is otto's.

(old-uv-warning)=

### An older uv ignores `[tool.uv]`

The uv you run must be 0.11 or newer. An older one cannot read the `system-certs`
key, which first appeared in 0.11, and warns on every command. uv 0.9.0, for
example, prints:

```text
warning: Failed to parse `pyproject.toml` during settings discovery:
  TOML parse error at line 10, column 1
     |
  10 | system-certs = true
     | ^^^^^^^^^^^^
  unknown field `system-certs`, expected one of `required-version`, `native-tls`, `offline`,
```

The last line goes on to list every key that uv version knows, cut short here. The
line number, the column and the caret follow where `system-certs` sits in your file,
so yours will differ.

The warning means your uv is older than 0.11 and has ignored the **whole**
`[tool.uv]` table, not just that key, and the command carries on without it. What
follows depends on your setup. Behind an internal CA or a TLS-inspecting proxy,
downloads can fail certificate verification, because `system-certs` no longer
applies. Inside an air gap, `uv add` and `uv lock` can fail with the
{ref}`unavailable-platform-dependency error <air-gap-create-project>`, because
`environments` no longer applies. Either way the fix is a uv 0.11 or newer.

### Choosing a Python interpreter

Use the **system Python** when it is 3.10 to 3.14 — uv discovers and uses system interpreters
automatically. On air-gapped hosts this is usually the answer: your OS package mirror
already serves a modern Python.

If the OS Python is too old, uv can install interpreters itself. Offline, point
`UV_PYTHON_INSTALL_MIRROR` at a directory of
[python-build-standalone](https://github.com/astral-sh/python-build-standalone)
archives — `file://` URLs work, so a directory of fetched archives is enough; no
server required. See
[uv's Python install docs](https://docs.astral.sh/uv/concepts/python-versions/) for
the current mechanics.

## Multi-project workspaces

Everything above sets up **one** project. When several projects are under test at
once (`OTTOPATH` naming more than one), a second question appears: which
environment do they all run in?

Otto is a single process on a single interpreter. Every active project's
instruction modules and test code import into *that* interpreter, so a per-project
virtualenv never participates at runtime — there is no arrangement in which
each project brings its own. Three environments exist; only the middle one is
otto's business:

1. **A project's own venv.** For single-project development. Each project manages it
   with its own tools from its own `pyproject.toml`. otto does not touch it.
2. **The orchestration venv.** Where multi-project runs happen: one per user
   per workspace, and necessarily a **superset** — it has to satisfy the
   imports of every active project at once.
3. **Anything else otto happens to run from.** Legal for single-project work,
   discouraged once several projects are active, because nothing guarantees it
   holds all of their requirements.

{doc}`cli/env/index` builds and maintains the second:

```console
$ export OTTOPATH=~/work/project-a:~/work/project-b
$ otto env create
created ~/.otto/134b91c0-project-a-project-b/env
  installed (editable): project-b
  skipped, no pyproject.toml: project-a
  last sync:   otto %OTTO_VERSION%, uv 0.13.6

Activate it with:
  source ~/.otto/134b91c0-project-a-project-b/env/bin/activate
```

A project whose `pyproject.toml` declares a build backend is installed
**editable**, so your checkout stays live. A project laid out as
[above](#with-uv-recommended), with no build backend, is a virtual project: only
its dependencies are installed and the project itself is never built, so it
needs no build configuration in a workspace either. Projects without a
`pyproject.toml` are skipped and said so, since their `libs` reach `sys.path` at
bootstrap anyway. otto installs itself too, matching how your otto is installed
— an editable checkout stays that checkout. The full rule, and what it
refuses, is {ref}`What goes in <env-what-goes-in>`.

### The uv-workspace alternative

If your projects are already members of a
[uv workspace](https://docs.astral.sh/uv/concepts/projects/workspaces/), you
have the same property by another route: one lockfile across the members, one
environment, resolved together. That needs no otto involvement at all, and it
is the better answer when you control all the projects and can make them share a
lockfile.

`otto env` exists for the common case where they are independent checkouts —
different teams, different release cadences — that were never designed to.

## Installing from a GitHub release

Each tagged release on
[GitHub Releases](https://github.com/ludachrish3/otto-sh/releases) attaches the same
`.whl` and `.tar.gz` artifacts that are published to PyPI (plus documentation
tarballs — see [Offline documentation](#offline-documentation)). Useful when you can
reach GitHub but not PyPI, or to pin an exact build:

```bash
VERSION=%OTTO_VERSION%
curl -LO "https://github.com/ludachrish3/otto-sh/releases/download/v${VERSION}/otto_sh-${VERSION}-py3-none-any.whl"
pip install "otto_sh-${VERSION}-py3-none-any.whl"
```

`pip` still needs internet access for otto's runtime dependencies. For a fully
offline install, use the downloaded wheel as the starting point for the air-gapped
flow below. In Step 1, write that local file's path in `otto.in` instead of the package
name (`./otto_sh-%OTTO_VERSION%-py3-none-any.whl`), and the wheel and its dependencies
land in `./wheels` together. The otto wheel itself is pure Python (`py3-none-any`),
but its dependencies are not: run one pass per target, exactly as
{ref}`Step 1 <air-gap-download>` describes.

## From source (development)

Working on otto itself starts at the contributing guide's
[development setup](contributing.md#development-setup).

## Air-gapped installation

Otto installs on air-gapped networks. The flow has four parts: **download**
everything on an internet-connected machine, **transfer** it across the gap, **serve**
it to the isolated hosts, and **install** from that source.

### Getting uv into the air gap

OS package repositories generally do not carry uv (or carry versions far too old), so
bring it across the gap explicitly, either way:

- **From otto's wheel set (recommended):** otto depends on uv, so the wheel directory
  you download in {ref}`Step 1 <air-gap-download>` already holds a uv wheel for each
  platform you download for. Run the {ref}`pip bootstrap <bootstrap-uv-with-pip>`,
  with its venv outside the project as that section says, but point pip at the
  wheel directory instead of the index:
  `~/.venvs/otto-bootstrap/bin/pip install --no-index --find-links <wheel-dir> otto-sh`.
  Its uv is a version otto supports, with no extra download.
- **Standalone binary:** download the archive for your platform (plus its published
  `sha256` checksum) from [uv's releases](https://github.com/astral-sh/uv/releases),
  transfer it like the wheels below, and unpack it onto `PATH`. The `curl | sh`
  installer is only a fetcher for these same artifacts, so nothing is lost offline.

Either way, transfer uv **0.11 or newer**, and pin it — `uv self update` cannot work
offline. An older uv [ignores the whole `[tool.uv]` table](#old-uv-warning) this
page puts in `pyproject.toml`. The wheel route makes the uv you run the very uv otto
runs. With the standalone binary, the {ref}`two <which-uv-runs-what>` are the same
version only if you deliberately pick the version your wheel directory holds;
otherwise each need only be 0.11 or newer. The current artifact list lives in
[uv's installation docs](https://docs.astral.sh/uv/getting-started/installation/).

(air-gap-download)=

### Step 1: Download all wheels (internet-connected machine)

Fetch otto and every runtime dependency straight from PyPI as wheel files. No clone
of the otto repository and no Node toolchain is needed — the published wheel already
embeds the web frontends. The download machine needs [uv](https://docs.astral.sh/uv/)
and internet access; it can run Linux, macOS or Windows, whatever the hosts in the gap
run. Each pass fetches for one **target**: the platform and Python version of the
hosts that will install the wheels.

Two things vary per target, and both have to be right or the bundle is incomplete: the
**binary wheels**, which several dependencies ship one-per-interpreter and
per-platform, and the **dependency set itself**, which environment markers change from
platform to platform and version to version (the Jsonnet binding is one of them). So
each pass has two steps. First `uv pip compile` resolves otto for the target, which
settles every marker for the *target* rather than for the machine you stand on. Then
`pip download` fetches exactly that list of wheels. `--upgrade` makes a repeat run in
the same directory pick the newest releases, instead of keeping the versions the pins file
already holds.

For Linux x86-64 hosts with glibc 2.28 or newer, loop over every Python version your
air-gapped hosts run, collecting all of it into a single directory. For older glibc
(2.17 and up), use `--python-platform x86_64-manylinux2014` and
`--platform manylinux2014_x86_64` alone. The loop stops at the first command that
fails and leaves a failed status, so a bundle is never left half-built without your
knowing:

```bash
(
    set -e
    printf 'otto-sh\n' > otto.in
    for PYVER in 3.10 3.11 3.12 3.13 3.14; do
        uv pip compile otto.in --python-platform x86_64-manylinux_2_28 --python-version "$PYVER" \
            --upgrade --only-binary :all: --no-header --no-annotate -o "pins-$PYVER.txt"
        uvx pip download --no-deps -r "pins-$PYVER.txt" --dest ./wheels \
            --python-version "$PYVER" \
            --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 \
            --only-binary :all:
    done
)
```

The same loop in PowerShell. It stops on any error, a failed `Set-Content` or a missing
`uvx` included, and reads each exit code, since a failed program does not stop
PowerShell by itself. The block keeps `$ErrorActionPreference` to itself, so your
session's setting is unchanged:

```powershell
& {
    $ErrorActionPreference = 'Stop'
    'otto-sh' | Set-Content otto.in
    foreach ($PYVER in '3.10', '3.11', '3.12', '3.13', '3.14') {
        uv pip compile otto.in --python-platform x86_64-manylinux_2_28 --python-version $PYVER `
            --upgrade --only-binary :all: --no-header --no-annotate -o "pins-$PYVER.txt"
        if ($LASTEXITCODE -ne 0) { throw "the compile step failed for Python $PYVER" }
        uvx pip download --no-deps -r "pins-$PYVER.txt" --dest ./wheels `
            --python-version $PYVER `
            --platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64 `
            --only-binary :all:
        if ($LASTEXITCODE -ne 0) { throw "the download step failed for Python $PYVER" }
    }
}
```

No interpreter of the target's version needs to be installed: both commands take the
Python version as a flag. Trim the list to the versions you actually deploy — every
extra version costs only the handful of wheels unique to it. A project created inside
the gap must then name the same versions in its `requires-python`; see
{ref}`Creating the project inside the gap <air-gap-create-project>`. One shared `./wheels` directory is correct and
intended: wheel filenames encode their own compatibility, identical files collapse, and
`--find-links` serves the whole set to every interpreter. A per-version dependency such
as `pydantic-core`, `cffi` or `gojsonnet` contributes one wheel for each version, and
`uv` one in all, since its wheel serves every Python.

To pin an exact otto version, write `otto-sh==%OTTO_VERSION%` in `otto.in`. To add a
package of your own, add a line for it. To bundle exactly the versions your project
locks, write them there instead: `uv export --no-dev --no-hashes -o otto.in` from a
project with the recommended `pyproject.toml` + `uv.lock`. The export keeps each
dependency's markers, so the compile step settles them for the target as before.

```{note}
**Platform-specific** and **Python-version-specific** are separate axes, and otto's
dependencies sit on both. The platform flags must match the target host's platform and
architecture, and `--python-version` its Python. The
{ref}`wheel-matrix table <native-extension-dependencies>` lists which dependency is
which. Common platform tags: for each platform, the uv target that `uv pip compile`
takes as `--python-platform` and the `--platform` flags that `pip download` takes (pip
takes a wheel that matches any of its flags):

- `--python-platform x86_64-manylinux_2_28` with
  `--platform manylinux_2_28_x86_64 --platform manylinux2014_x86_64` — Linux x86-64
  (Alpine and other musl Linux are a {ref}`known gap <jsonnet-known-gaps>`)
- `--python-platform aarch64-manylinux2014` with `--platform manylinux2014_aarch64` —
  Linux ARM64 (musl here too is a {ref}`known gap <jsonnet-known-gaps>`)
- `--python-platform aarch64-apple-darwin` with `--platform macosx_11_0_arm64` — macOS
  Apple Silicon

Hosts on more than one platform need one pass per platform, each with its own pair of
flags, into the same directory, as {ref}`Known gaps <jsonnet-known-gaps>` says. otto's
nightly CI runs this recipe for every platform above and every Python version
above, then installs the result offline; its Windows runner runs the recipe too, for
the Linux x86-64 target, to show the download machine can be Windows.
```

### Step 2: Transfer across the gap

Any of these work; the checksum manifest is recommended regardless of medium:

```bash
# Pack and fingerprint on the connected side:
tar czf wheels.tar.gz wheels/
sha256sum wheels.tar.gz > wheels.tar.gz.sha256

# ...move via removable media, or over an approved network path:
scp wheels.tar.gz wheels.tar.gz.sha256 bastion:/staging/
ssh bastion scp /staging/wheels.tar.gz /staging/wheels.tar.gz.sha256 target:/opt/

# Verify on the far side before unpacking:
sha256sum -c wheels.tar.gz.sha256
tar xzf wheels.tar.gz
```

On a Windows download machine, pack and fingerprint with `tar` and `Get-FileHash`; the
checksum file keeps the same format, so `sha256sum -c` verifies it on the far side:

```powershell
tar czf wheels.tar.gz wheels
$hash = (Get-FileHash wheels.tar.gz -Algorithm SHA256).Hash.ToLower()
[IO.File]::WriteAllText((Join-Path $PWD "wheels.tar.gz.sha256"), "$hash  wheels.tar.gz`n")
```

`rsync` over an approved path works the same way for repeated syncs.

### Step 3: Serve the wheels inside the air gap

Three tiers, smallest first — pick the first one that fits:

**Tier 1 — a plain directory.** No infrastructure; point installers at the directory:

```bash
pip install --no-index --find-links ./wheels/ otto-sh
# or
uv pip install --no-index --find-links ./wheels/ otto-sh
```

**Tier 2 — your own package index.** For a team, serve the same directory over HTTP
with [pypiserver](https://pypi.org/project/pypiserver/) (pure Python — install it from
the wheels directory itself after adding it to the download list in Step 1):

```bash
pip install --no-index --find-links ./wheels/ pypiserver
pypi-server run -p 8080 ./wheels/
```

Point **pip** at it machine-wide:

```bash
pip config set global.index-url http://pypi.internal:8080/simple/
pip config set global.trusted-host pypi.internal    # plain HTTP needs this
```

Point **uv** at it in the project's `pyproject.toml` — committed once, so every
teammate's `uv sync` works with no per-machine setup. Add the index at the end of
the file, and the plain-HTTP allowance to the `[tool.uv]` table the
[recommended setup](#with-uv-recommended) created. A file may hold only one
`[tool.uv]` header, so a second one is a parse error. Replace `pypi.internal` with
your index's host name, in both places; `allow-insecure-host` takes the bare host
name, with no `http://` and no port:

```toml
[tool.uv]
package = false
system-certs = true
# Only needed for plain HTTP; drop when the index serves HTTPS.
allow-insecure-host = ["pypi.internal"]

[[tool.uv.index]]
url = "http://pypi.internal:8080/simple/"
default = true
```

An HTTPS index whose certificate comes from your internal CA needs no
`allow-insecure-host`: `system-certs` already makes uv trust that CA, provided the
host's certificate store does.

**Tier 3 — an artifact manager you already run.** Artifactory, Nexus, and GitLab's
package registry all speak the same PyPI protocol. If your organization already runs
one, upload the wheels there and use the config above with its URL — skip Tier 2.

### Step 4: Install on the air-gapped host

Both ways below need a Python that this host has (`python3 --version`) and that Step 1
staged wheels for. A project uses the one its `.python-version` names, and inside the gap
uv cannot download another, so check a checkout's committed pin first and change it with
`uv python pin <X.Y>` if the host has a different one. Without a pin uv takes the newest
interpreter it finds, which may be one the wheels do not cover.

With a project checkout (recommended setup from
[above](#recommended-manage-otto-as-a-project-dependency)) and Tier 2/3 configured,
installation is just:

```bash
uv sync
```

(air-gap-create-project)=

**Creating the project inside the gap.** Follow the
[recommended setup](#with-uv-recommended), but before you run `uv add`, give the
file the index settings from Step 3, one more `[tool.uv]` key, `environments`, and a
`requires-python` that names exactly the Python versions Step 1 staged. The complete
file, before `uv add` fills in `dependencies`, reads:

```toml
[project]
name = "my-project-tests"
version = "0.1.0"
# The Pythons Step 1 staged: here 3.10 to 3.14.
requires-python = ">=3.10,<3.15"
dependencies = []

[tool.uv]
package = false
system-certs = true
# Only needed for plain HTTP; drop when the index serves HTTPS.
allow-insecure-host = ["pypi.internal"]
# Lock for the platform Step 1 staged: here Linux on x86-64.
environments = ["sys_platform == 'linux' and platform_machine == 'x86_64'"]

[[tool.uv.index]]
url = "http://pypi.internal:8080/simple/"
default = true
```

Then run `uv add otto-sh` as the recommended setup shows. Any extra package you
`uv add` (such as `pyserial`) must be on the index too, so name it in the Step 1
download alongside otto: add a `pyserial` line to `otto.in`.

Why `environments` is needed: uv locks *universally*. By default `uv.lock` covers
every operating system, so `uv add` and `uv lock` must find the packages that only
Windows or macOS need. pytest, for example, depends on `colorama` on Windows only
(the `; sys_platform == 'win32'` marker on that dependency). Step 1 never downloads
those packages, because it resolves otto for your Linux hosts. So without
`environments`, `uv add otto-sh` fails with:

```text
× No solution found when resolving dependencies for split (markers: ...):
╰─▶ Because only colorama{sys_platform == 'win32'}<0.4 is available and all
    versions of pytest depend on colorama{sys_platform == 'win32'}>=0.4, ...
```

`environments` narrows the lock to the platforms you list. `"sys_platform == 'linux'"`
alone is enough when Step 1 staged one machine type. An entry that names a machine
type makes uv check that every platform-specific dependency has a wheel for it, so
name only machine types Step 1 staged: one listed but never staged fails, naming the
first dependency it finds no wheel for, often `gojsonnet`, otto's Jsonnet binding
(the lines are cut short):

```text
error: Failed to add dependencies
  cause: No solution found when resolving dependencies for split (markers: platform_machine == 'aarch64' and sys_platform == 'linux')
  cause: Because gojsonnet{...}==0.22.0 has no `platform_machine == 'aarch64' and sys_platform == 'linux'`-compatible wheels and ...
```

So set `environments` for the hosts you have:

- x86-64 hosts: `["sys_platform == 'linux' and platform_machine == 'x86_64'"]`
- ARM64 hosts: `["sys_platform == 'linux' and platform_machine == 'aarch64'"]`
- Hosts of both types: list both entries, and run the Step 1 loop once for each
  machine type into the same wheels directory.

The same holds for any other platform you add, such as
`"sys_platform == 'darwin' and platform_machine == 'arm64'"`: run the Step 1
loop for that platform too, because otherwise its platform-only dependencies are
still missing. A host on an unlisted platform is not silently mis-installed: its
`uv sync` fails and names `tool.uv.environments`.

Why `requires-python` needs an upper bound: uv locks for every Python version
`requires-python` allows, and `">=3.10"` allows every future version too. Several of
otto's dependencies ship a separate wheel for each Python version, and Step 1
downloads only the ones for the versions you staged. So the lock also needs wheels
for a Python no host runs, and `uv add otto-sh` fails, naming a version above the
newest one you staged (the lines are cut short):

```text
error: Failed to add dependencies
  cause: No solution found when resolving dependencies for split (markers: python_full_version >= '3.15' and ...)
  cause: Because charset-normalizer==3.5.3 has no `platform_machine == 'aarch64' and sys_platform == 'linux'`-compatible wheels and ...
```

So `requires-python` names the versions of the Step 1 loop: `">=3.10,<3.15"` for the
loop as given, and `"==3.12.*"` if you staged 3.12 alone. uv locks for every version
between the bounds, and an exclusion such as `!=3.11.*` does not take one out, so
stage every version from your oldest to your newest: for hosts on 3.10 and 3.12, stage
3.11 too, or the error names 3.11. Staging a version later means
widening `requires-python` to match, and running `uv lock` again.

With Tier 1, or without a project checkout:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install --no-index --find-links ./wheels/ otto-sh
otto --version
```

### Running otto in the gap

Beyond installation, keep the following in mind when running otto without internet
access:

Monitor dashboard assets
: The monitor's web dashboard bundles all of its static assets inside the otto
  wheel.  **No CDN or external network access is needed** to serve the dashboard.

SSH host key verification
: otto checks SSH host keys by default, keyed by host ID in `~/.ssh/known_hosts`:
  a host with no entry is accepted and its key recorded at the first connection,
  so nothing has to be seeded in advance, and a host whose key differs from its
  entry is refused before any password is sent. On an air-gapped host where
  that file cannot be written, point `known_hosts` at a writable file or pre-seed one; see
  {ref}`host-key-settings`.

Log retention
: Otto stores logs and artifacts in the xdir, `$OTTO_HOME/otto-xdir` unless
  `--xdir` names another ([Output directories](cli/output-directories.md)).  On isolated systems
  with limited disk, use the `--log-days` setting (default: 30 days) to control
  automatic cleanup.

Python availability
: Ensure the air-gapped host has Python 3.10 to 3.14 installed — see
  [Choosing a Python interpreter](#choosing-a-python-interpreter).

## Offline documentation

Otto's documentation lives at
[otto-sh.readthedocs.io](https://otto-sh.readthedocs.io), and its pages link into the
documentation of Python itself and of otto's dependencies. Every GitHub release
attaches two documentation tarballs so all of it can be read inside an air gap:

- `otto-docs-%OTTO_VERSION%.tar.gz` — the standard HTML build. External links point at
  the real public URLs. Use with **Option A** below.
- `otto-docs-offline-%OTTO_VERSION%.tar.gz` — the same build with external
  documentation links rewritten to relative paths. Use with **Option B**.

### Option A (recommended): mirror the real URLs

If your network can resolve public hostnames to internal servers — split-horizon DNS
pointing each docs hostname at an internal web server, with TLS certificates from your
organization's internal CA (documentation links are `https://`, so a plain-HTTP mirror
will not be followed) — serve each site at its true hostname. Every link then works
exactly as it does on the internet, in otto's docs and between the dependency docs
themselves. A wildcard DNS zone for `*.readthedocs.io` covers four of the hostnames
at once.

| Hostname | Content source |
| -------- | -------------- |
| `otto-sh.readthedocs.io` | `otto-docs-%OTTO_VERSION%.tar.gz` from the GitHub release |
| `docs.python.org` | [Official HTML archive](https://docs.python.org/3/archives/) |
| `docs.pytest.org` | [RTD htmlzip](https://docs.pytest.org/_/downloads/en/stable/htmlzip/) |
| `rich.readthedocs.io` | [RTD htmlzip](https://rich.readthedocs.io/_/downloads/en/stable/htmlzip/) |
| `asyncssh.readthedocs.io` | No official archive — `wget` mirror (below) |
| `telnetlib3.readthedocs.io` | No official archive — `wget` mirror (below) |
| `typer.tiangolo.com` | No official archive — `wget` mirror, or accept dead links |
| `docs.pydantic.dev` | No official archive — `wget` mirror, or accept dead links |

For the sites without an official downloadable archive, capture a static mirror on the
connected side:

```bash
wget --mirror --page-requisites --adjust-extension --no-parent \
    https://asyncssh.readthedocs.io/en/stable/
```

The last four rows are optional — otto's docs link into them far less often than into
Python, pytest, and rich. Unmirrored hostnames simply leave those links unresolvable.

### Option B: relocatable bundle (no DNS control needed)

Unpack `otto-docs-offline-%OTTO_VERSION%.tar.gz` and the dependency docs as sibling
directories:

```text
docs-bundle/
├── otto/          ← otto-docs-offline-%OTTO_VERSION%.tar.gz
├── python/        ← docs.python.org HTML archive
├── pytest/        ← pytest htmlzip
├── rich/          ← rich htmlzip
├── asyncssh/      ← wget mirror (optional)
└── telnetlib3/    ← wget mirror (optional)
```

Each sibling directory must start at the *content* root. The python.org archive and the
RTD htmlzips unpack into versioned directories — rename those to `python/`, `pytest/`,
and `rich/`. A `wget` mirror instead writes a host tree
(`asyncssh.readthedocs.io/en/stable/…`), so add `-nH --cut-dirs=2 -P asyncssh` to the
command above to put the pages under the site's version path (`/en/stable/`, or
`/en/latest/` for telnetlib3) straight into `asyncssh/`.

Every rewritten link is a depth-correct relative path, so the bundle works from any
location with no configuration: open `docs-bundle/otto/index.html` directly
(`file://`), or serve the tree from any static server at any path:

```bash
python3 -m http.server --directory docs-bundle 8000
```

The site's search box works only when the tree is served: browsers refuse the
search's scripts on a page opened from disk, so a `file://` page shows the
command above in its place.

Links into typer and pydantic docs are **not** rewritten and remain live URLs: neither
publishes an offline archive, and unlike the Read the Docs sites their mkdocs layouts do
not mirror cleanly with `wget`. Sibling directories you leave unpopulated yield broken
links only for those pages.

## Dependencies

otto's runtime dependencies, their supported bounds, the native-extension
wheels an air-gapped bundle needs and the platforms Jsonnet has no binding for
are in {doc}`dependencies`.

