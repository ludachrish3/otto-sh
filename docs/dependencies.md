# Dependencies

*Reference.*

This page lists the packages otto installs with it, the versions otto
accepts, and the platform facts some of them carry. To install otto, see
{doc}`installation`.

## Direct runtime dependencies

These are the packages `pyproject.toml` declares under `[project]
dependencies`. Each has a minimum version (the "Min version" column) and an
upper bound (the "Below" column).

**Minimums are tested.** Each release installs otto on Python 3.10 with every
package below at exactly its minimum version, and runs it. otto is not
supported below a minimum, and below several it does not work at all (below
pydantic 2.10.4 it fails at import). If your project pins an older version,
raise that pin rather than overriding otto's requirement.

**Bounds are promises, not tests.** Every release is tested at each minimum
and at one newer version, the one in otto's lockfile. Other versions under the
bound are admitted because the package's own versioning says they should not
break, but they are not each tested. A version at or above the bound is not
admitted.

A bound can sit below a version that is already on PyPI until a pull request
widens it. If your project needs such a version, keep the older version of
that package, wait for the otto release that admits the newer one, or open an
issue. How bounds are chosen and widened is in
{ref}`Dependency updates <dependency-bounds>`.

For example, the `typer` row below is the entry `"typer>=0.29,<0.30"` in
`pyproject.toml`: otto accepts every `typer` release from 0.29 up to, but not
including, 0.30. A project that also asks for `typer>=0.30` has no solution,
and its resolver says so.

| Package | Min version | Below | Purpose |
| ------- | ----------- | ----- | ------- |
| `aioftp` | 0.27.2 | 0.29 | Async FTP client for file transfers |
| `aiosqlite` | 0.21.0 | 0.23 | Async SQLite for persisting monitor metrics |
| `asyncssh` | 2.24.2 | 3 | SSH connections to remote hosts |
| `fastapi` | 0.135.1 | 0.163 | Monitor dashboard web server |
| `gojsonnet` | 0.22.0 | 0.23 | Go Jsonnet binding for lab and inventory templates; Linux aarch64 only ([known gaps](#jsonnet-known-gaps)) |
| `jsonnet` | 0.22.0 | 0.23 | C++ Jsonnet binding for lab and inventory templates; Linux x86_64, Windows and Apple-silicon macOS ([known gaps](#jsonnet-known-gaps)) |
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
| `gojsonnet` | otto (direct) | per-version | Go Jsonnet binding; Linux aarch64 (manylinux2014) only |
| `jsonnet` | otto (direct) | abi3 | C++ Jsonnet binding; Linux x86_64 (glibc 2.28 or newer, and musl), Windows AMD64 and Apple-silicon macOS |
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

otto's development dependencies (the pytest plugins its own suite uses, Sphinx,
Ruff and the rest) are declared in the `[dependency-groups] dev` section of
`pyproject.toml`. The otto wheel does **not** depend on them: only `uv sync` in a
clone of the otto repository installs them.

(jsonnet-known-gaps)=

## Known gaps

otto renders lab and inventory templates with a Jsonnet binding, and installs one
binding per platform: the C++ `jsonnet` where it publishes a wheel, and the Go
`gojsonnet` on Linux aarch64. The choice is a marker on each dependency, and a marker
sees the operating system, the machine and the Python version, never the C library.
So some platforms get no binding, or one with no wheel to install:

- **Alpine and other musl Linux on x86_64 are supported.** `jsonnet` publishes a
  musllinux wheel.
- **Linux aarch64 with musl (Alpine on ARM), Python 3.14 and older.** The marker
  selects `gojsonnet`, which publishes no musllinux wheel. pip builds it from its
  source distribution, which needs a Go toolchain, or the install fails.
- **Linux x86_64 with glibc older than 2.28 (RHEL/CentOS 7).** No `jsonnet` wheel
  fits. pip builds it from its source distribution, which needs a C++ toolchain, or
  the install fails.
- **Linux aarch64 on Python 3.15.** No binding yet: `gojsonnet` publishes no wheel
  for 3.15. otto installs, and a template fails with the "no binding" error below.
- **Intel macOS is unsupported.** otto makes no claim there and tests nothing on it.
- **Every other architecture.** Windows on ARM64, and Linux on ppc64le, s390x,
  armv7 or any other machine, get no binding either: no marker selects one there.
  otto installs, and a template fails with the same error.

The "no binding" error names the platform and the Python, and suggests installing a
binding yourself (`pip install jsonnet` builds the C++ one from source) or rendering on
a supported platform. Everything in otto that does not render a template works
without a binding.

For an air-gapped bundle, the binding is one more platform-specific wheel: run the
{ref}`Step 1 <air-gap-download>` download on every platform your hosts run on, as
{ref}`creating the project inside the gap <air-gap-create-project>` explains.
