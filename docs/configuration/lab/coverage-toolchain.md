(per-host-toolchain)=

# Coverage toolchain

*Reference.*

The `toolchain` object on a host entry, which points otto's coverage capture
at the `gcov` and `lcov` that match the host's cross-compiler. To collect and
report coverage, see {doc}`../../cli/cov/index`.

When otto collects coverage from a host, it captures the `.gcda` counters
with `lcov`, which reads them through a `gcov` that must match the compiler
that built the product. A host whose product is cross-compiled names that
compiler's tools here. Host-wide tools otto *installs* onto the host, such as
a cross-built `gdbserver`, go in the same object's `tools` list and are
covered on {doc}`toolchain-tools`.

## Fields

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `toolchain` | object | see below | The cross-toolchain block. Left out, the host uses the defaults below: the `gcov` and `lcov` under `/usr/bin`. When the default `gcov` does not match the coverage data, otto picks the reader the data names (the system `gcov`, `gcov-<major>` or `llvm-cov`; {ref}`coverage-gcov-resolution`). |
| `toolchain.sysroot` | string | `"/"` | The root of the cross-toolchain. `gcov` and `lcov` are read relative to it. |
| `toolchain.gcov` | string | `"usr/bin/gcov"` | The `gcov` (or `llvm-cov`) binary, relative to `sysroot`, or an absolute path. |
| `toolchain.lcov` | string | `"usr/bin/lcov"` | The `lcov` binary, relative to `sysroot`, or an absolute path. |
| `toolchain.lcov_args` | array of strings | `[]` | Extra arguments for the `lcov` capture of this host's data, one argument per entry. otto quotes each entry, so an entry must not be empty or hold white space or a control character: write `["--base-directory", "/usr/src/linux"]`, never `["--base-directory /usr/src/linux"]`. |
| `toolchain.tools` | array of objects | `[]` | Artifacts otto installs onto this host (`name`, `source`, `dest`, `user`, `mode`): the reverse of the fields above, which otto only reads. See {doc}`toolchain-tools`. |

otto always passes `--ignore-errors source` to the capture itself, so a source
file missing on the machine that reports is never a capture error. An entry
in `lcov_args` that holds a whole command line is refused when the lab file is
validated:

```text
toolchain.lcov_args: Value error, each entry is one argument; '--base-directory /usr/src/linux' is empty or contains white space or a control character — write it as ["--ignore-errors", "source"]
```

## Examples

### A cross-compiled board

Hosts that run products built with different cross-compilers each name their
own toolchain:

```json
{
    "ip": "10.10.200.12",
    "board": "arm-board",
    "creds": [{"login": "admin", "password": "secret"}],
    "toolchain": {
        "sysroot": "/opt/arm-toolchain",
        "lcov": "/usr/bin/lcov"
    }
}
```

With the default paths, `sysroot` alone points `gcov` at
`/opt/arm-toolchain/usr/bin/gcov`.

A cross toolchain does not ship `lcov`: `lcov` is a Perl program that runs on
the otto machine. So set `lcov` to the otto machine's own, such as
`/usr/bin/lcov`, never a path under the sysroot.

### A Zephyr board built with the Zephyr SDK

A cross toolchain's `gcov` usually carries the target's prefix:

```json
{
    "ip": "192.0.2.1",
    "os_type": "zephyr",
    "toolchain": {
        "sysroot": "/opt/zephyr-sdk-0.16.8/arm-zephyr-eabi",
        "gcov": "bin/arm-zephyr-eabi-gcov"
    }
}
```

### A product built with clang

A host whose product is built with `clang --coverage` points `gcov` at an
`llvm-cov` binary. At capture time otto writes the one-word `llvm-cov gcov`
wrapper that `lcov` needs:

```json
{
    "ip": "10.10.200.13",
    "toolchain": {
        "sysroot": "/usr/lib/llvm-18",
        "gcov": "bin/llvm-cov"
    }
}
```

### A clang-built kernel module

A clang-built kernel module's notes record kernel headers by a path the
capture cannot open on its own; `--base-directory` tells `lcov` where they
are:

```json
{
    "ip": "10.10.200.14",
    "toolchain": {
        "sysroot": "/usr/lib/llvm-18",
        "gcov": "bin/llvm-cov",
        "lcov": "/usr/bin/lcov",
        "lcov_args": ["--base-directory", "/usr/src/linux"]
    }
}
```

A clang host's settings for real branch counts, and for C++ end-line errors,
are in {ref}`coverage-clang-branch-counts`.
