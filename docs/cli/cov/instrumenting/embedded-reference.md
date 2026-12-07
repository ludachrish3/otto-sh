# Embedded coverage: the rules

*Reference.*

How otto collects and resets an embedded (LLEXT) product's coverage, how the
product is configured, and the board's operational limits. To set a product up
to emit coverage in the first place, see {doc}`embedded`.

## How it works

A coverage-instrumented LLEXT extension built with NASA's
[embedded-gcov](https://github.com/nasa-jpl/embedded-gcov) library prints its
counters as an ASCII hexdump on the serial console when its dump function is
called (`llext call_fn <product> <dump_fn>`, which calls `__gcov_exit`). For
each source file the dump looks like this:

```text
Emitting <N> bytes for <path>.gcda
00000000: 61 64 63 67 2a 32 32 42 ...
...
<path>.gcda
Gcov End
```

otto captures that output, decodes each hexdump block back into a binary
`.gcda` file, and stages the files under the same per-host, per-product
directory a Unix host's counters use, `cov/<host_id>/<product>/` in
{ref}`the run tree <run-tree>`. Each file keeps the path the compiler baked into the extension, without its
leading `/`. For the example project at `/home/dev/fw`, whose object is built
in `build/ext/CMakeFiles/mathops_llext_lib.dir/src/`, the board `dut` gives:

```text
cov/dut/mathops/home/dev/fw/build/ext/CMakeFiles/mathops_llext_lib.dir/src/ext.c.gcda
```

From there everything is shared with Unix hosts: `otto cov get` produces a
`capture.json` per board per product, and `otto cov report` reads it. `otto cov
clean` reaches an embedded board the same way it reaches a Unix host; see
{ref}`coverage-embedded-reset`.

## Embedded coverage configuration

The instrumented extension is a **product**, declared with the built-in
`embedded` kind. So a board carries products, is scanned for instrumentation,
and lands in the run tree exactly like any other host. The declaration is in
{ref}`Declare the product <coverage-embedded-declare>`:

```toml
[[products]]
name = "mathops"
kind = "embedded"
artifact = "build/ext/zephyr/mathops.stripped.llext"
call_after_load = ["cov_init"]
match = { id = "dut" }
```

| Parameter | Default | What it does |
|---|---|---|
| `artifact` | required | The stripped extension to load. |
| `call_after_load` | `[]` | Exported functions `install` calls, in order, after the load. `cov_init` runs the embedded-gcov constructor, which must happen before any dump. Each call may take up to 60 s. |
| `dump_fn` | `"cov_dump"` | The exported function collection calls to dump the counters. Must not be empty. |
| `reset_fn` | `"cov_reset"` | The exported function every counter reset calls to zero them ({ref}`coverage-embedded-reset`). Must not be empty. |
| `instrumented` | detected | Overrides the instrumentation scan. |
| `debug_log_globs` | `[]` | The product's own debug logs. |

What each verb does with them:

- **`install`** is the load. otto pushes the object through the board's binary
  loader (`llext load_hex` on Zephyr), then calls each `call_after_load`
  function in order.
- **`uninstall`** unloads it.
- **`is_installed`** asks the loader's own list command what is resident.
- **Collection** walks each embedded coverage host's instrumented `embedded`
  products and issues `llext call_fn <product> <dump_fn>` for each, staging
  the result into `cov/<host_id>/<product>/`. Which boards are walked is the
  optional `[coverage] hosts` selector; Unix and Docker hosts take the network
  path instead. A product's `cov_dir` plays no part here: the counters come
  back over the console, not out of a directory.
- **A counter reset** calls `reset_fn` ({ref}`coverage-embedded-reset`).

{doc}`../../../configuration/declared-products-tools` has the full parameter
list, the loader requirement, and how two entries sharing one `name` give a
build for each Zephyr version its own board.

The dump may take up to 120 s, because the hexdump is printed one `printk`
character at a time and can take several seconds for a large extension.

### `[coverage.embedded]`

`[coverage.embedded]` in `.otto/settings.toml` locates the `.gcno` files the
cross `gcov` decodes the counters against. That is a fact about the build tree,
not about the product, so it lives here rather than on the product entry.

| Key | What it does |
|---|---|
| `build_dir` | The build tree holding the extension's `.gcno` files. Used for every board with no version-specific entry. |
| `builds."<version>".build_dir` | The build tree for boards whose Zephyr version (the host's `os_version`) is `<version>`. Checked before `build_dir`. |

A relative path is anchored at the project root, after `~` is expanded.

```toml
[coverage.embedded]
build_dir = "build/ext"                       # every other board

[coverage.embedded.builds."3.7"]
build_dir = "build/ext-zephyr37"              # boards running Zephyr 3.7

[coverage.embedded.builds."2.7"]
build_dir = "build/ext-zephyr27"              # boards running Zephyr 2.7
```

A board with no `toolchain` block in `lab.json` falls back to the `gcov` that
its build tree's `.gcno` files point to; name the cross `gcov` explicitly with
{ref}`coverage-embedded-toolchain`.

(coverage-embedded-reset)=
## Resetting counters

An extension's counters live in its own memory, not on a filesystem. Nothing
zeroes them on its own, and they only restart at zero when the extension is
unloaded and loaded again, or the board reboots.

One function performs every counter reset otto does:

- `otto cov clean`;
- `otto cov get --clean`;
- `otto test --cov --cov-clean`;
- the clean an `otto test --cov` run does after collection (see
  {doc}`../clean`).

It reaches an embedded product the same way it reaches a Unix one, except that
instead of deleting a `.gcda` file it calls the product's exported `reset_fn`
(`llext call_fn <product> <reset_fn>`, default `cov_reset`).

`void cov_reset(void) { __gcov_clear(); }` works because embedded-gcov's
`gcov_public.h` defines `GCOV_OPT_PROVIDE_CLEAR_COUNTERS` by default. A
project that turned that option off must turn it back on for the reset to
exist at all. Set the product entry's `reset_fn` to use a different exported
name:

```toml
[[products]]
name = "mathops"
kind = "embedded"
artifact = "build/ext/zephyr/mathops.stripped.llext"
call_after_load = ["cov_init"]
dump_fn = "mathops_cov_dump"
reset_fn = "mathops_cov_reset"
match = { id = "dut" }
```

Two rules decide whether a reset counts:

- **A reset only counts when the board confirms it.** `__gcov_clear()` prints
  a `gcov_clear` status line under embedded-gcov's `GCOV_OPT_PRINT_STATUS` (on
  by default), and that line is the only proof a reset ran. The Zephyr shell
  reports `llext call_fn` on a function the extension does not export as a
  silent **success**, so a successful call with no output is still reported as
  a failed reset.
- **An extension that is not loaded has nothing to clear.** Its counters only
  exist while it is resident, and a fresh load always starts at zero, so the
  board's own "not loaded" answer is a successful no-op, not a failure.

A missing export, or `GCOV_OPT_PRINT_STATUS` compiled out, fails the reset with
the host, the product and the fix all named, and `otto cov clean` exits `1`.
For a `cov_ext` product whose `cov_reset` is not exported, the reset's own
message is:

```text
reset_fn 'cov_reset' failed: the board did not confirm the reset (it printed nothing). Either the extension does not export 'cov_reset' (the Zephyr shell reports an unknown function as a silent success), or embedded-gcov was built without GCOV_OPT_PRINT_STATUS. An extension resets its counters by exporting `void cov_reset(void) { __gcov_clear(); }` (built with GCOV_OPT_PROVIDE_CLEAR_COUNTERS); set reset_fn to use another name.
```

`otto cov clean` ({doc}`../clean`) prints that message prefixed with the host
and product that failed, for example on the `zephyr37-llext` board:

```console
$ otto --lab mylab cov clean
zephyr37-llext/cov_ext: reset_fn 'cov_reset' failed: the board did not confirm the reset (it printed nothing). Either the extension does not export 'cov_reset' (the Zephyr shell reports an unknown function as a silent success), or embedded-gcov was built without GCOV_OPT_PRINT_STATUS. An extension resets its counters by exporting `void cov_reset(void) { __gcov_clear(); }` (built with GCOV_OPT_PROVIDE_CLEAR_COUNTERS); set reset_fn to use another name.
```

(coverage-embedded-operational-notes)=
## Operational notes

- **The base image needs headroom, not coverage code.** The loader base image
  must size its shell command buffer for the extension's `load_hex` line. The
  hex encoding is twice the stripped extension's size, plus the command
  itself. Set `CONFIG_LLEXT_SHELL_MAX_SIZE` and `CONFIG_LLEXT_HEAP_SIZE` to
  match. These settings fit an extension of up to about 32 KB, whose
  `load_hex` line is about 64 KB, on a Cortex-M board using the serial shell
  backend:

  ```ini
  # Base image overlay: buffers sized for a 32 KB extension
  CONFIG_LLEXT=y
  CONFIG_SHELL_CMD_BUFF_SIZE=81920
  CONFIG_LLEXT_SHELL_MAX_SIZE=65536
  CONFIG_LLEXT_HEAP_SIZE=128
  CONFIG_SHELL_BACKEND_SERIAL_RX_RING_BUFFER_SIZE=8192
  # llext_load relocates on the shell thread, which needs a large stack
  CONFIG_SHELL_STACK_SIZE=32768
  ```

  The receive ring stays small because otto paces its writes (next item): it
  never has to hold the whole command.
- **Bulk console writes are paced.** A multi-KB `load_hex` line written in one
  burst overruns the shell's UART receive buffer, so otto's transports write
  it in chunks (for example 64 bytes every 15 ms).
- **One console session.** The Zephyr shell serves a single session, so
  anything else driving the same console competes with otto. Close a
  `screen` or `minicom` session on the board before a run.

See {doc}`../../host/embedded` for embedded host setup and
{doc}`../../../configuration/lab-config` for the full `lab.json` schema.
