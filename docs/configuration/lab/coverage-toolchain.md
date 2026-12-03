(per-host-toolchain)=

# Coverage toolchain

*Reference.*

The `toolchain` object on a host entry, which points otto's coverage pipeline
at the cross-toolchain binaries. To collect and report coverage, see
{doc}`../../cli/cov/index`.

Host-wide tools such as a cross-built `gdbserver` are {doc}`toolchain-tools`.

| Field | Type | Description |
|-------|------|-------------|
| `toolchain` | object | The cross-toolchain block.  Omit it to leave the host on the gcov its data names (the system `gcov`, `gcov-<major>` or `llvm-cov`; see {ref}`coverage-gcov-resolution`) and the system `lcov`. |
| `toolchain.sysroot` | string | Path to the cross-toolchain sysroot.  Default `/`. |
| `toolchain.gcov` | string | Path to `gcov` (or `llvm-cov`) relative to `sysroot`, or an absolute path.  Default `usr/bin/gcov`. |
| `toolchain.lcov` | string | Path to the `lcov` binary relative to `sysroot`, or an absolute path.  Default `usr/bin/lcov`. |
| `toolchain.lcov_args` | array of strings | Extra arguments for the `lcov` capture of this host's coverage data, one argument per entry (not empty, no white space or control character; otto quotes each), e.g. `["--base-directory", "/usr/src/linux"]` to resolve a clang-built kernel module's header records.  otto always passes `--ignore-errors source` itself, so a source file missing on the reporting machine is never a capture error.  A clang host's settings for real branch counts and for C++ end-line errors are in {ref}`coverage-clang-branch-counts`. |
| `toolchain.tools` | array of objects | Artifacts otto *installs onto* this host (`name`, `source`, `dest`, `user`, `mode`) — the inverse of the fields above, which otto only reads from.  See {doc}`toolchain-tools`. |

## Examples

Hosts that run products built with different cross-compilers each name their
own toolchain on the host entry in ``lab.json``:

```json
{
    "ip": "10.10.200.12",
    "board": "arm-board",
    "creds": [{ "login": "admin", "password": "secret" }],
    "toolchain": {
        "sysroot": "/opt/arm-toolchain"
    }
}
```

With the default tool paths, setting just `sysroot` is enough when the
sysroot carries both `usr/bin/gcov` and `usr/bin/lcov`.

A cross toolchain does not ship `lcov`: it is a host-side Perl orchestrator,
so set `lcov` to the otto host's own (for example `/usr/bin/lcov`), never a
path under the sysroot. A cross toolchain's `gcov` usually carries the target's
prefix, as on a Zephyr board built with the Zephyr SDK:

```json
{
    "ip": "192.0.2.1",
    "os_type": "zephyr",
    "toolchain": {
        "sysroot": "/opt/zephyr-sdk-0.16.8/arm-zephyr-eabi",
        "gcov": "bin/arm-zephyr-eabi-gcov",
        "lcov": "/usr/bin/lcov"
    }
}
```

For non-standard layouts, override individual paths.  A host whose
product is built with `clang --coverage` points `gcov` at an
`llvm-cov` binary — otto substitutes the one-word `llvm-cov gcov`
wrapper that `lcov` requires at capture time:

```json
{
    "toolchain": {
        "sysroot": "/usr/lib/llvm-18",
        "gcov": "bin/llvm-cov",
        "lcov": "/usr/bin/lcov"
    }
}
```
