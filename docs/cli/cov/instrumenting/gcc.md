# GCC products

*Reference.*

How to build a GCC product so that otto can collect its coverage, where its
counter files land on the host, and how to catch a stale deploy before it
reaches the report. For a product built with clang, see {doc}`clang`.

This is otto's default coverage path: a product compiled with GNU GCC, run on a
Linux or other Unix-like host, with its counter files fetched over the network
after the tests. Everything on the main {doc}`../index` page applies as it is.
The other instrumenting pages build on this one.

## Build flags

Compile *and link* the product with `--coverage`. It is shorthand for
`-fprofile-arcs -ftest-coverage` when compiling and for the gcov runtime
library when linking.

::::{md-tab-set}
:::{md-tab-item} Makefile
```make
CC      := gcc
CFLAGS  += --coverage -O0 -g
LDFLAGS += --coverage
BUILD   := build

$(BUILD)/myproduct: $(BUILD)/src/main.o
	$(CC) $(LDFLAGS) -o $@ $^

$(BUILD)/%.o: %.c
	@mkdir -p $(dir $@)
	$(CC) $(CFLAGS) -c -o $@ $<
```
:::
:::{md-tab-item} CMake
```cmake
cmake_minimum_required(VERSION 3.16)
project(myproduct C)

# Every target below this line is instrumented.
add_compile_options(--coverage -O0 -g)
add_link_options(--coverage)

add_executable(myproduct src/main.c)
```

To instrument one target only, use
`target_compile_options(myproduct PRIVATE --coverage -O0)` and
`target_link_options(myproduct PRIVATE --coverage)` instead. Put the
project-wide form after any third-party code you pull in (for example with
`FetchContent`), so that code is built without it.
:::
:::{md-tab-item} Command line
```console
$ gcc --coverage -O0 -g -c -o build/src/main.o src/main.c
$ gcc --coverage -o build/myproduct build/src/main.o
```
:::
::::

`-O0` is not required, but optimization merges lines and branches, and an
optimized build's line table is noticeably harder to read. `-g` is optional
too.

The compiler writes one `.gcno` notes file for each object, beside the object.
Keep the build tree: collection decodes the `.gcda` counter files the product
writes at run time against these notes.

| Build | Object | Notes file |
|---|---|---|
| The Makefile above | `build/src/main.o` | `build/src/main.gcno` |
| CMake | `build/CMakeFiles/myproduct.dir/src/main.c.o` | `build/CMakeFiles/myproduct.dir/src/main.c.gcno` |

Run the product once on the build machine and the counters land beside the
notes:

```console
$ ./build/myproduct
5
$ find build -name '*.gc*' | sort
build/CMakeFiles/myproduct.dir/src/main.c.gcda
build/CMakeFiles/myproduct.dir/src/main.c.gcno
```

On a lab host the same counters are redirected under the product's `cov_dir`;
see [Where counters land](#where-counters-land).

(coverage-build-requirement)=
## The one build requirement

**Each object file needs a unique path: absolute, or relative to the project
root.**

This is the only build requirement coverage has, and it applies to clang
builds ({doc}`clang`) as much as to GCC ones.

otto matches each `.gcda` file it fetches to its `.gcno` file by the path the
`.gcda` file was written at, never by file name alone. Two `main.cpp` files in
two directories, or in two products, therefore stay apart. An ordinary build
meets the rule without any effort: the compiler bakes each object's absolute
path into the binary, and the `.gcda` file is written at that path (see
[Where counters land](#where-counters-land)).

Two things can break it:

- **`GCOV_PREFIX_STRIP` set too deep.** The strip count drops leading
  components from each path before the `.gcda` file is written. Strip far
  enough that two objects' remaining paths are the same, for example both
  `main.cpp.gcda`, and the product's runtime merges both objects' counters
  into one file on the host. otto then refuses the file (see
  [Pairing errors](#pairing-errors)). The `{gcov_prefix_strip}` value otto
  computes is too deep only when a product's `build_root` is deeper than the
  directory its build ran in.
- **`-fprofile-dir`.** It folds the whole path into a single file name, which
  otto cannot follow, so otto does not support it. Use `GCOV_PREFIX` and
  `GCOV_PREFIX_STRIP` instead.

### Clean the counters after a rebuild

Each process adds its counts to whatever `.gcda` file is already on disk when
it exits. After you rebuild a product, clear the counters it wrote before the
rebuild. `otto test --cov` does this for you before every run (`--cov-clean`,
on by default; see {doc}`../during-tests`). Outside a test run, use
{doc}`../clean`:

```console
$ otto --lab mylab cov clean
```

The two compilers differ in what happens if you skip the clean:

- **GCC** sees that the old file belongs to another build and overwrites it,
  so you only lose the earlier counts.
- **clang** adds the new counts into the old file without checking that it
  belongs to the same build. The counts come out wrong, and nothing reports an
  error.

### Shared libraries and plugins

otto reads the list of objects built into a `shell` product from its
`artifact`. For an ELF executable it also follows the libraries the executable
links against (its `DT_NEEDED` entries), when exactly one file under the
project root has the library's name (its soname). Those libraries' objects are
paired exactly like the executable's own.

A library the product loads with `dlopen` (a plugin) cannot be found that way.
Its counters are still fetched and paired by their path alone, and one INFO
line per product lists them. Pairing by path alone searches the project root,
so a second build tree there can make the match ambiguous. To have a plugin's
objects paired like the rest, declare the product's `artifact` as a directory
or an archive that contains the plugins too
({doc}`../../../configuration/declared-products-tools`):

```toml
[[products]]
name = "myproduct"
kind = "shell"
artifact = "build/dist"      # the executable and its plugins, together
stage_dir = "/opt/myproduct"
```

(coverage-pairing-errors)=
### Pairing errors

When otto cannot pair a `.gcda` file with exactly one `.gcno` file, collection
fails for that product. The error names the file, every candidate otto
considered and why it was rejected, and ends with its remedy. The product's
counters stay on the host, so once you fix the cause, `otto cov get`
({doc}`../get`) captures them. The exception is a merge on the host: those
counters are already mixed, so clean them and run the tests again.

| The error says | What happened | What to do |
|---|---|---|
| *matches several objects … the device wrote their counters to one file; lower GCOV_PREFIX_STRIP …* | The strip count left two objects with the same path, and the runtime merged their counters into one file. For `{gcov_prefix_strip}` that means a `build_root` deeper than the directory the build ran in | Set `build_root` to that directory ({ref}`build_root <declared-build-root>`), or lower a strip of your own; clean, and run again |
| *these build trees each hold notes that match … remove the stale tree* | The product was built somewhere else (in a container, on a CI machine), so otto searched the project root, and several build trees there hold different notes that all fit this object | Remove the stale build tree |
| *no notes file for … keep the build tree that produced the product* | No `.gcno` file under the project root fits this object | Keep, or restore, the build tree that produced the deployed product |

An object that the artifact lists and that was built on this machine never
meets the second error. Its notes sit at the object's own path, and otto uses
them without searching, so a stale build tree or a unit-test tree elsewhere in
the project is never considered.

A fourth failure is not a pairing error: the object's own notes exist, but
they belong to a later build. That is the rebuilt-notes mismatch, covered in
{ref}`coverage-gcc-stamp-guard`.

## Where counters land

An instrumented process writes its `.gcda` files when it exits. By default it
writes each one next to its object file, at the absolute path baked in at
compile time. That is the *build machine's* path, which usually does not exist
on a lab host. Two environment variables, read by the process at run time,
redirect the writes:

`GCOV_PREFIX`
: A directory prepended to each path. otto calls it the product's `cov_dir`,
  and fetches the counters from there.

`GCOV_PREFIX_STRIP`
: How many leading components to drop from the baked-in path before
  `GCOV_PREFIX` is prepended. It keeps the tree under `cov_dir` shallow rather
  than a copy of the build machine's layout.

(coverage-gcov-prefix)=
Together the two variables choose the path each `.gcda` file is written at,
and otto fetches each file at that path relative to `cov_dir`.

otto counts the strip for you, as the `{gcov_prefix_strip}` placeholder and
`Product.gcov_prefix_strip`, from the product's `build_root`: every component
of the directory the build ran in. `build_root` defaults to the project root.
That default assumes the binary was built inside the project at the path otto
sees, which leaves each `.gcda` file at its project-relative path and so always
meets [the one build requirement](#the-one-build-requirement). A build that ran
elsewhere (a CI checkout, or a build inside an image) sets `build_root` to that
directory. A relative `build_root` is anchored at the project root; an
absolute one is the build machine's path, taken as written. The entry's
reference has the full rules ({ref}`build_root <declared-build-root>`).

For a CMake project at `/home/dev/agent`, whose object
`/home/dev/agent/build/CMakeFiles/agent.dir/src/main.cpp.o` writes
`main.cpp.gcda`, the counters land here:

| `build_root` | `{gcov_prefix_strip}` | The `.gcda` file on the host |
|---|---|---|
| left out (the project root, `/home/dev/agent`) | `3` | `<cov_dir>/build/CMakeFiles/agent.dir/src/main.cpp.gcda` |
| `"build"` (`/home/dev/agent/build`) | `4` | `<cov_dir>/CMakeFiles/agent.dir/src/main.cpp.gcda` |
| `"/build"` (built in a container with the project at `/build`) | `1` | `<cov_dir>/CMakeFiles/agent.dir/src/main.cpp.gcda` |

`cov_dir` defaults to `/tmp/<name>`, so two products on one host stay apart
without being told to. It must be an absolute path at least two components
deep. See {doc}`../../../configuration/declared-products-tools` for the entry,
and {ref}`the configuration section <coverage-configuration>` for the rest.

Where the two variables are set depends on how the product runs.

(coverage-daemon-case)=
### A daemon

A daemon, a process `install` starts and leaves running, gets the variables in
its `install` command. It writes its counters when it exits, which only a
clean exit does ({ref}`how a process must stop <coverage-process-exit>`):

```toml
[[products]]
name = "myproduct"
kind = "shell"
artifact = "build/myproduct"
build_root = "build"
stage_dir = "/opt/myproduct"         # where staging puts the artifact
cov_dir = "/var/coverage/myproduct"
install = "GCOV_PREFIX={cov_dir} GCOV_PREFIX_STRIP={gcov_prefix_strip} setsid /opt/myproduct/myproduct </dev/null >/tmp/myproduct.log 2>&1 &"
```

otto fills in `{cov_dir}` and `{gcov_prefix_strip}` when the lab loads. The
`setsid … &` form starts a long-running product and returns; see
{ref}`long-running products <declared-long-running>`.

(coverage-run-per-test-case)=
### A tool run once per test

A command-line tool writes its counters each time it exits, so the test sets
the variables on every invocation. Read both values from the product rather
than repeating them, so the test and `otto cov get` cannot disagree:
`Product.cov_dir` is filled in when the lab loads, and
`Product.gcov_prefix_strip` is counted from its `build_root`.

```python
product = next(p for p in host.products if p.name == "mytool")
result = await host.exec(
    f"GCOV_PREFIX={product.cov_dir} GCOV_PREFIX_STRIP={product.gcov_prefix_strip} "
    "/opt/mytool/mytool --check"
)
```

Each run adds its counts to the `.gcda` files the previous runs left, so every
invocation of the tool across the run is counted.

A kernel module has no `GCOV_PREFIX`; {doc}`kernel-modules` covers that case.
Inside a container the same two variables apply; {doc}`containers` explains
the bind mount that carries the files out.

## Version matching

The `gcov` that reads the counters must match the GCC **major version** that
compiled the product, because the on-disk format changes between releases
(GCC 12 changed how record lengths are encoded, and GCC 14 added a counter
kind). A mismatched `gcov` fails with *"Incompatible GCC/GCOV version"* or
*"record size mismatch"*, or silently reports 0%.

otto reads the major version from the stamp in the `.gcda` file and picks the
tool to match:

- A product built by the system `gcc`'s major version is read by the system
  `gcov`.
- One built by another major version is read by `gcov-<major>` from `PATH`.
  For example, a product built by GCC 12 on a machine whose default is GCC 13
  needs `gcov-12`, which `apt install gcc-12` provides. When it is missing,
  the error names the package.
- GCC 11.1.0 is the one exception ({ref}`coverage-gcov-resolution`).

```console
$ gcc --version | head -1
gcc (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0
$ sudo apt install gcc-12      # provides gcov-12 for products built by GCC 12
```

A missing `gcov` fails only that product: it gets a `capture.failed` naming the
package, and every other product still captures. `otto test --cov` logs the
failure as a warning, `otto cov get` names it and exits `1`, and
`otto cov report` names it in its one warning about products that failed to
capture. A host record that names a `toolchain.gcov` is used instead of the
stamp; the order is on the {ref}`main page <coverage-gcov-resolution>`.

## Cross-compiled products

A cross compiler's `gcov` cannot be discovered from the stamp, which names a
compiler major version but never a target. Name it in the host entry's
`toolchain` block in `lab.json` ({ref}`per-host-toolchain`):

```json
{
    "ip": "10.10.200.12",
    "board": "arm-board",
    "toolchain": {
        "sysroot": "/opt/arm-toolchain",
        "gcov": "bin/arm-linux-gnueabihf-gcov",
        "lcov": "/usr/bin/lcov"
    }
}
```

`gcov` is relative to `sysroot` unless it is absolute. `lcov` runs on the otto
host, so point it at the otto host's own copy rather than a path in the
sysroot.

(coverage-gcc-stamp-guard)=
## Stale deploys: the rebuilt-notes mismatch and the `.gcno` stamp guard

Every GCC compilation writes a fresh 32-bit stamp into both the `.gcno` notes
file and the `gcov_info` structure linked into the binary. Recompiling even an
*unchanged* source produces a new stamp, and counters can only be decoded
against the exact compilation that produced them.

### What happens at collection

For an object built on this machine, its own notes file, at the object's path,
is the one candidate otto pairs with, and otto does not look for another when
the stamps disagree. A `.gcda` file whose stamp does not match those notes
means the product was rebuilt after the deployed binary was built. Collection
fails for that product with the `CoverageDataMismatchError` described in
{ref}`coverage-report-stale-builds`, naming both files. The product's counters
stay on the host, and they still belong to the deployed build, so there are two
ways out:

- **Restore the build that produced the deployed product**, then run
  `otto cov get` again. The same counters now pair with the right notes.
- **Redeploy the current build and run the tests again** (`otto test --cov`).
  The counters on the host belong to the old binary, so a plain `otto cov get`
  would fail the same way. The run's pre-run clean (`--cov-clean`, on by
  default) clears them first; outside a test run, clear them with
  {doc}`../clean` before the new session.

### Catch it at build time with `otto cov check-stamp`

When the product runs straight out of the build tree, that error and its
remedy are all you need. A build-time guard is worth adding when your flow has
a **ship step**: the product is built on one machine and deployed to the lab
hosts. Rebuild locally after deploying, and every later run of the stale
deploy produces counters that cannot be decoded. Without a guard, the mistake
surfaces minutes later at collection instead of at the moment it was made.

`otto cov check-stamp` checks that every `.gcno` file's stamp appears in the
binary about to ship. It needs no lab.

```text
Usage: otto cov check-stamp [OPTIONS] {binary}

Check BINARY carries the gcov stamp of every .gcno under --gcno-dir; exit 1 names a miss.
```

| Argument or option | Type | Default | Description |
|---|---|---|---|
| `BINARY` | path | required | The built ELF binary about to ship. |
| `--gcno-dir` | path | required | The directory holding the binary's `.gcno` files. Every `.gcno` file under it, at any depth, is checked. |
| `-h`, `--help` | | | Show the help and exit. |

| Exit code | Meaning |
|---|---|
| `0` | Every `.gcno` file under `--gcno-dir` has its stamp in the binary. |
| `1` | A stale notes file, a binary with no `gcov_info` (not built with `-fprofile-arcs`), a binary that is not an ELF image, no `.gcno` file under the directory, or a file it cannot read. The message names the file at fault. |

A binary that matches its notes:

```console
$ otto cov check-stamp build/myproduct --gcno-dir build
build/myproduct: 1 .gcno stamp(s) match build
```

A binary deployed before the source was rebuilt:

```console
$ otto cov check-stamp /tmp/old-myproduct --gcno-dir build
build/src/main.gcno: stamp 0x4ec8ed8f is not in /tmp/old-myproduct (the binary is stale relative to its notes)
```

A binary that was never instrumented:

```console
$ otto cov check-stamp /bin/true --gcno-dir build
/bin/true: no gcov_info for version B33* (from build/src/main.gcno); is it instrumented with -fprofile-arcs?
```

A directory with no notes in it:

```console
$ otto cov check-stamp build/myproduct --gcno-dir dist
dist: no .gcno file under it
```

Run it as the last step of the build, or the first step of the deploy, with
`--gcno-dir` naming a directory that holds only the `.gcno` files of the
objects linked into the shipped binary. `.gcno` files from other targets
sharing the tree (unit tests, tools) would fail the check. For a CMake build,
that is the target's own object directory:

::::{md-tab-set}
:::{md-tab-item} CMake
```cmake
add_custom_command(TARGET myproduct POST_BUILD
  COMMAND otto cov check-stamp $<TARGET_FILE:myproduct>
          --gcno-dir ${CMAKE_CURRENT_BINARY_DIR}/CMakeFiles/myproduct.dir
  VERBATIM)
```
:::
:::{md-tab-item} Makefile
```make
.PHONY: deploy
deploy: $(BUILD)/myproduct
	otto cov check-stamp $(BUILD)/myproduct --gcno-dir $(BUILD)/src
	otto --lab mylab run install
```
:::
::::

#### How the check reads the files

It reads GCC's gcov format: the notes header, and the `gcov_info` layout GCC
links into an ELF binary. The stamp is the 32-bit word at byte offset 8 of the
`.gcno` file. In the binary it sits inside each `gcov_info`, after the 4-byte
gcov format-version word (the `.gcno` file's bytes 4 to 8): 8 bytes after it
on 32-bit targets, 16 bytes on 64-bit ones, where the structure's `next`
pointer and its alignment padding sit between. The binary's ELF header gives
the pointer width and the byte order the version word and stamp are read in,
which need not be the notes file's byte order (a cross compiler may write its
notes in the build machine's).

The embedded form of the same guard, where the ship step is `llext load_hex`
and `otto cov embedded-gcov finish` runs this check on the extension it
strips, is on the {ref}`embedded page <coverage-embedded-stamp-guard>`. clang
products need a different approach; see
{ref}`the clang page <coverage-clang-stale-deploys>`.

## See also

- {doc}`../index`: collect and report coverage.
- {doc}`../../../configuration/declared-products-tools`: every product
  parameter, including `build_root` and `cov_dir`.
- {doc}`../../../setup/tracks/shell`: a worked shell product with coverage.
