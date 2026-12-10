(per-host-toolchain)=

# Coverage toolchain

*Reference.*

The `toolchain` object on a host entry, which points otto's coverage capture
at the `gcov` that matches the host's cross-compiler. To collect and
report coverage, see {doc}`../../cli/cov/index`.

When otto collects coverage from a host, it reads the `.gcda` counters with a
`gcov` that must match the compiler that built the product, and writes the
tracefile itself. `gcov` is the only coverage tool otto runs. A host whose
product is cross-compiled names that compiler's `gcov` here. Host-wide tools otto *installs* onto the host, such as
a cross-built `gdbserver`, go in the same object's `tools` list and are
covered on {doc}`toolchain-tools`.

## Fields

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `toolchain` | object | see below | The cross-toolchain block. Left out, the host uses the defaults below: the `gcov` under `/usr/bin`. When the default `gcov` does not match the coverage data, otto picks the reader the data names (the system `gcov`, `gcov-<major>` or `llvm-cov`; {ref}`coverage-gcov-resolution`). |
| `toolchain.sysroot` | string | `"/"` | The root of the cross-toolchain. `gcov` is read relative to it. |
| `toolchain.gcov` | string | `"usr/bin/gcov"` | The `gcov` (or `llvm-cov`) binary, relative to `sysroot`, or an absolute path. The path may hold white space. |
| `toolchain.tools` | array of objects | `[]` | Artifacts otto installs onto this host (`name`, `source`, `dest`, `user`, `mode`): the reverse of the fields above, which otto only reads. See {doc}`toolchain-tools`. |

gcov reads the counters from the notes and data files alone, so a source file
missing on the machine that reports is never a capture error. A host record
that still carries `toolchain.lcov` or `toolchain.lcov_args` fails to load,
naming the field: delete both keys, since nothing replaces them.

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
        "sysroot": "/opt/arm-toolchain"
    }
}
```

With the default paths, `sysroot` alone points `gcov` at
`/opt/arm-toolchain/usr/bin/gcov`.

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
`llvm-cov` binary, which otto runs as `llvm-cov gcov` at capture time:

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

A clang-built kernel module's notes record kernel headers by a path relative
to the kernel tree, which the reporting machine usually does not have. The
capture does not need those files, so the host needs no setting beyond the
clang one above. Those records are kernel headers, never the module's own
files ({doc}`../../cli/cov/instrumenting/kmodcov-reference`).

A clang build's branch counts are 1 or 0, taken or not
({ref}`coverage-clang-branch-counts`).
