# Dependencies

*Reference.*

otto's runtime dependencies and the platform facts they carry. Installing
otto is in {doc}`installation`.

## Direct runtime dependencies

Otto's direct runtime dependencies (declared in `pyproject.toml` under
`[project] dependencies`). Otto is tested at every minimum below: each
release installs otto on Python 3.10 with every one of these packages at
exactly its minimum version and runs it. Otto is not supported below a
minimum, and below several it does not work (below pydantic 2.10.4 it fails
at import), so if your project pins an older version, raise that pin rather
than overriding otto's requirement.

Every package also has an upper bound, the "Below" column. Every otto release
is tested at each minimum and at one newer version, the one in otto's
lockfile. Other versions under the bound are admitted because the package's
own versioning says they should not break, but they are not each tested. A
version at or above the bound is not admitted.

A bound can sit below a version already on PyPI until a pull request widens
it. If your project needs such a version, keep the older version of that
package, wait for the otto release that admits the newer one, or open an
issue. How the bounds are chosen and widened is in
{ref}`Dependency updates <dependency-bounds>`.

| Package | Min version | Below | Purpose |
| ------- | ----------- | ----- | ------- |
| `aioftp` | 0.27.2 | 0.29 | Async FTP client for file transfers |
| `aiosqlite` | 0.21.0 | 0.23 | Async SQLite for persisting monitor metrics |
| `asyncssh` | 2.24.2 | 3 | SSH connections to remote hosts |
| `fastapi` | 0.135.1 | 0.163 | Monitor dashboard web server |
| `gojsonnet` | 0.22.0 | 0.23 | Go Jsonnet binding for lab and inventory templates; Linux x86_64 and aarch64, and Apple-silicon macOS, on Python 3.14 and older ([known gaps](#jsonnet-known-gaps)) |
| `jsonnet` | 0.22.0 | 0.23 | C++ Jsonnet binding for lab and inventory templates; Windows, and Python 3.15 on Linux x86_64 and Apple-silicon macOS ([known gaps](#jsonnet-known-gaps)) |
| `packaging` | 24.0 | 27 | Requirement/marker/specifier evaluation for the dependency preflight |
| `pydantic` | 2.10.4 | 3 | Boundary validation models for lab JSON, host records, and settings |
| `pydantic-settings` | 2.7.0 | 3 | Environment-variable settings (`OTTO_*`) |
| `pynetbox` | 7.4.0 | 8 | NetBox REST client for the `netbox` inventory backend |
| `pysnmp` | 7.1.21 | 8 | Async SNMP manager for separate-channel host monitoring |
| `pytest` | 9.1.1 | 10 | Test runner; otto imports user test files at runtime |
| `pytest-asyncio` | 1.4.0 | 2 | Async test support for pytest |
| `pytest-timeout` | 2.3.1 | 3 | Per-test timeouts for `otto test` (`@pytest.mark.timeout`) |
| `pytest-randomly` | 4.1.0 | 6 | Random test order for `otto test` (`--random`, `--seed N` to reproduce) |
| `pyyaml` | 6.0.3 | 7 | Parses rendered compose YAML to collect `env_file:` sidecar references |
| `requests` | 2.30.0 | 3 | HTTP adapter mounted directly by the `netbox` inventory backend to bound each request |
| `rich` | 15.0.0 | 16 | Terminal formatting, panels, and tables |
| `sse-starlette` | 3.3.3 | 4 | Server-sent events for live dashboard updates |
| `starlette` | 0.52.1 | 2 | ASGI request types used directly by the monitor server |
| `telnetlib3` | 5.0.1 | 6 | Async Telnet client for telnet-based hosts |
| `tomli` | 2.4.0 | 3 | TOML parser for `.otto/settings.toml` |
| `tomlkit` | 0.14 | 0.16 | Comment-preserving edits to the user settings file (`otto cache enable` / `disable`) |
| `truststore` | 0.10.1 | 0.11 | Verifies otto's HTTPS clients (`otto.tls`) against the OS certificate store |
| `typer` | 0.29 | 0.30 | CLI framework (builds `otto run`, `otto test`, etc.) |
| `typing-extensions` | 4.13.2 | 5 | Backport of `typing.override` (PEP 698) for Python < 3.12 |
| `urllib3` | 2.0.2 | 3 | HTTP connection pools under `requests`; otto's OS-store TLS context needs urllib3 2 |
| `uv` | 0.11 | 0.14 | Installs and syncs the `otto env` orchestration venv; otto runs the uv installed with it |
| `uvicorn` | 0.42.0 | 0.55 | ASGI server for the monitor dashboard |

(native-extension-dependencies)=

## Native-extension dependencies

The direct dependencies above pull in further packages of their own — about 50 in a
complete Linux runtime install. Most are pure Python and ship a single
`py3-none-any` wheel that works everywhere. These nine do not: eight carry **native
(C/C++/Go/Rust) extensions** and `uv` bundles a Rust executable, so their wheels are
platform-specific, and the "Wheel matrix" column says whether they are *also*
Python-version-specific. The two Jsonnet bindings are installed by platform, one
per host: which one a host gets is under [Known gaps](#jsonnet-known-gaps).

| Package | Pulled in by | Wheel matrix | Notes |
| ------- | ------------ | ------------ | ----- |
| `cffi` | cryptography | per-version | C FFI bindings |
| `charset-normalizer` | requests (direct) | per-version + pure fallback | HTTP body charset detection |
| `cryptography` | asyncssh | abi3 | SSH encryption; links against OpenSSL |
| `gojsonnet` | otto (direct) | per-version | Go Jsonnet binding; Linux x86_64 and aarch64 (manylinux2014, glibc 2.17 or newer) and Apple-silicon macOS |
| `jsonnet` | otto (direct) | abi3 | C++ Jsonnet binding; Windows AMD64, and Python 3.15 on Linux x86_64 (glibc 2.24 or newer) and Apple-silicon macOS |
| `pydantic-core` | pydantic | per-version | Rust-based data validation |
| `pyyaml` | otto (direct) | per-version | LibYAML-backed C parser; no pure wheel is published |
| `tomli` | otto (direct) | per-version + pure fallback | TOML parsing |
| `uv` | otto (direct) | any Python | A bundled Rust executable, not an extension module |

Reading the matrix column:

`any Python`
: A platform-specific wheel that is **not** Python-version-specific: it holds no
  extension module, so one wheel per platform serves every interpreter. `uv`
  ships a compiled executable this way.

`abi3`
: Built against CPython's stable ABI, so **one wheel covers a range** of versions —
  `cryptography`'s `cp39-abi3` wheel installs on 3.9 and every later interpreter.

`per-version`
: **One wheel per CPython minor.** `pydantic-core` publishes `cp310`, `cp311`,
  `cp312`, `cp313`, and `cp314` builds; the 3.12 wheel will not install on 3.13.
  Note that `pydantic` itself is pure Python — it is this compiled core that has to
  match the interpreter.

`per-version + pure fallback`
: Per-version binaries for speed, plus a `py3-none-any` wheel that any interpreter can
  fall back to. Missing the binary costs performance, not correctness.

Because `per-version` wheels exist, {ref}`Step 1 of the air-gapped installation <air-gap-download>` loops
over interpreters instead of downloading once: a bundle built only for 3.12 carries exactly one of
`pydantic-core`'s five wheels.

Dev dependencies (pytest plugins for otto's own tests, sphinx, ruff, etc.) are
declared in the `[dependency-groups] dev` section of `pyproject.toml` and are **not**
included in the otto wheel.  They are only installed by `uv sync` in a clone of the
otto repository, for development purposes.

(jsonnet-known-gaps)=

## Known gaps

otto renders lab and inventory templates with a Jsonnet binding, and installs one
binding per platform. The Go `gojsonnet` renders a large lab about six times faster
than the C++ `jsonnet`, so otto installs it wherever it publishes a wheel: Linux
x86_64 and aarch64, and Apple-silicon macOS. The C++ `jsonnet` covers Windows, and
Python 3.15 on Linux x86_64 and macOS, where `gojsonnet` publishes no wheel yet. The
choice is a marker on each dependency, and a marker sees the operating system, the
machine and the Python version, never the C library. So some platforms get no
binding, or one with no wheel to install:

- **Alpine and other musl Linux, Python 3.14 and older.** The marker selects
  `gojsonnet`, which publishes no musllinux wheel. pip builds it from its source
  distribution, which needs a Go toolchain and a C++ compiler, or the install fails.
- **Linux x86_64 with a C library older than glibc 2.24, Python 3.15.** The marker
  selects the C++ `jsonnet`, whose Linux wheels need glibc 2.24 or newer. On an older
  one, such as RHEL 7, pip builds it from its source distribution, which needs a C++
  compiler, or the install fails. Python 3.14 and older get `gojsonnet`, whose wheels
  reach back to glibc 2.17.
- **Linux aarch64 on Python 3.15.** No binding yet: neither binding publishes a wheel
  for it. otto installs, and a template fails with the "no binding" error below.
  otto's own development environment is the exception: its `dev` dependency group
  builds the C++ `jsonnet` from source there, because the test suite renders a
  Jsonnet lab, so a contributor on Linux ARM64 needs a C++ compiler for a 3.15
  environment ({ref}`contributing <contributing-dev-setup>`).
- **Intel macOS is unsupported.** otto makes no claim there and tests nothing on it.
- **Every other architecture.** Windows on ARM64, and Linux on ppc64le, s390x,
  armv7 or any other machine, get no binding either: no marker selects one there.
  otto installs, and a template fails with the same error.

The "no binding" error names the platform and the Python, and suggests installing a
binding yourself (`pip install jsonnet` builds the C++ one from source) or rendering on
a supported platform. Everything in otto that does not render a template works
without a binding. A project's product and dev-tool lists render too when
written as `.jsonnet`; where no binding is installed, write them as plain
`.json` instead ({ref}`declared-list-files`).

For an air-gapped bundle, the binding is one more platform-specific wheel: run the
{ref}`Step 1 <air-gap-download>` download on every platform your hosts run on, as
{ref}`creating the project inside the gap <air-gap-create-project>` explains.
