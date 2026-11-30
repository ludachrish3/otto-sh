# Embedded coverage: the rules

*Reference.*

How otto collects and resets an embedded (LLEXT) product's coverage, the
product's configuration, and the board's operational limits. Setting a product
up to emit coverage is in {doc}`embedded`.

## How it works

A coverage-instrumented LLEXT extension built against NASA's
[embedded-gcov](https://github.com/nasa-jpl/embedded-gcov) library dumps its
counters as an ASCII hexdump over the serial console when the `cov_dump`
function is called (via `llext call_fn <product> <dump_fn>` →
`__gcov_exit`).  Otto captures that output, decodes the hexdump blocks back to
binary `.gcda` files, and stages them under the same per-host, per-product
directory structure used by the remote fetcher — `cov/<host_id>/<product>/`,
per {ref}`the run tree <run-tree>`.

From there, `otto cov get` produces a `capture.json` per board per product
exactly as it does for a Unix host.  `otto cov clean` reaches an embedded
board the same way it reaches a Unix host — see {ref}`coverage-embedded-reset`.

## Embedded coverage configuration

The instrumented extension is a **product**, declared with the built-in
`embedded` kind — so a board carries products, is scanned for instrumentation,
and lands in the run tree exactly like any other host. The declaration is in
{ref}`Declare the product <coverage-embedded-declare>`.

`install` is the load: otto pushes the object through the board's binary
loader and then calls each `call_after_load` function in order — `cov_init`
runs the embedded-gcov constructor, which has to happen before any dump.
`uninstall` unloads it, and `is_installed` asks the loader's own list command
what is resident. `dump_fn` names the exported function the collector calls
to dump counters, defaulting to `cov_dump`. `reset_fn` names the export
every counter reset calls to zero them, defaulting to `cov_reset` — see
{ref}`coverage-embedded-reset` below.

{doc}`../../../configuration/declared-products-tools` has the full param
list, the loader requirement, and how two entries sharing one `name` give a
per-Zephyr-version artifact its own board.

Collection then walks each embedded coverage host's instrumented `embedded`
products and issues `llext call_fn <product> <dump_fn>` per product, staging
into `cov/<host_id>/<product>/`.  Which boards are walked is the optional
`[coverage].hosts` selector; non-embedded hosts (Unix, Docker) take the
network path instead.  A product's `cov_dir` plays no part here — the
counters come back over the console, not out of a directory.

`[coverage.embedded]` keeps `build_dir` and the per-version
`[coverage.embedded.builds.<version>]` table: they locate the `.gcno` the
cross-gcov decodes the counters against, which is a build-tree fact, not a
product one.

The dump's timeout is generous (120 s) because the hexdump is emitted
one `printk` character at a time and can take several seconds for large binaries.

(coverage-embedded-reset)=
## Resetting counters

An extension's counters live in its own memory, not on a filesystem: nothing
zeroes them on its own, and they only restart at zero on an unload/reload or
a board reboot. The single function behind `otto cov clean`, `otto cov get
--clean`, `otto test --cov --cov-clean`, and the clean an `otto test --cov`
run does after collection (see {doc}`../clean`) reaches an embedded product
the same way it reaches a Unix one: instead of deleting a `.gcda` file, it
calls the product's exported `reset_fn` (`llext call_fn <product>
<reset_fn>`, default `cov_reset`).

`void cov_reset(void) { __gcov_clear(); }` works because embedded-gcov's
`gcov_public.h` defines `GCOV_OPT_PROVIDE_CLEAR_COUNTERS` by default — a
project that turned that option off has to turn it back on for the reset to
exist at all. Set the `[[products]]` entry's `reset_fn` param to use a
different exported name.

The real boards forced two rules on what counts as a reset:

- **A reset only counts when the board confirms it.** `__gcov_clear()`
  prints a `gcov_clear` status line under embedded-gcov's
  `GCOV_OPT_PRINT_STATUS` (on by default), and that line is the only proof a
  reset actually ran: the Zephyr shell reports `llext call_fn` on a function
  the extension does not export as a silent **success**, so a successful
  call with no output is still reported as a failed reset.
- **An extension that is not loaded has nothing to clear.** Its counters only
  exist while it is resident, and a fresh load always starts at zero, so the
  board's own "not loaded" answer is a successful no-op, not a failure.

A missing export (or `GCOV_OPT_PRINT_STATUS` compiled out) fails the reset
with the host, the product, and the fix all named; `otto cov clean` exits `1`
reporting it. For a `cov_ext` product whose `cov_reset` is not exported, the
reset's own message is:

```text
reset_fn 'cov_reset' failed: the board did not confirm the reset (it printed nothing). Either the extension does not export 'cov_reset' (the Zephyr shell reports an unknown function as a silent success), or embedded-gcov was built without GCOV_OPT_PRINT_STATUS. An extension resets its counters by exporting `void cov_reset(void) { __gcov_clear(); }` (built with GCOV_OPT_PROVIDE_CLEAR_COUNTERS); set reset_fn to use another name.
```

`otto cov clean` (see {doc}`../clean`) prints that message prefixed with the
host and product that failed, e.g. on the `zephyr37-llext` board:

```text
zephyr37-llext/cov_ext: reset_fn 'cov_reset' failed: the board did not confirm the reset (it printed nothing). Either the extension does not export 'cov_reset' (the Zephyr shell reports an unknown function as a silent success), or embedded-gcov was built without GCOV_OPT_PRINT_STATUS. An extension resets its counters by exporting `void cov_reset(void) { __gcov_clear(); }` (built with GCOV_OPT_PROVIDE_CLEAR_COUNTERS); set reset_fn to use another name.
```

(coverage-embedded-operational-notes)=
## Operational notes

- **The base image needs headroom, not coverage code.** The loader base must
  size its shell command buffer for the extension's `load_hex` line — the
  hex encoding is 2× the stripped extension size, plus command overhead —
  and `CONFIG_LLEXT_SHELL_MAX_SIZE` / `CONFIG_LLEXT_HEAP_SIZE` to match.
- **Bulk console writes are paced.** A multi-KB `load_hex` line written in
  one burst overruns the shell's UART RX ring, so otto's transports chunk
  writes (e.g. 64 bytes / 15 ms).
- **One console session.** The Zephyr shell serves a single session, so
  anything else driving the same console competes with otto.

See {doc}`../../host/embedded` for embedded host setup and {doc}`../../../configuration/lab-config`
for the full `lab.json` schema.
