(coverage-tier-kinds)=
# Coverage tiers

*Reference.*

The kinds of coverage tier, how each is collected and stored, and how tiers
are declared, aged and traced back to runs. To collect and report three tiers
step by step, see {doc}`three-tiers`.

![The report's directory tree with one coverage column per tier — System,
Unit, Manual, Bench — beside each directory's and file's combined line and
branch percentages](../../_static/generated/coverage-tiers.png)

A *tier* is a named layer of coverage data: the coverage your lab tests
produced, the coverage your unit tests produced, the coverage someone proved
by hand. The report shows one column per tier and colors each line by the
highest-precedence tier that covered it.

## Tier kinds

Every tier has a `kind`, which decides how `otto cov report` gets its data:

| Kind | Collected by | Stored in |
| --- | --- | --- |
| `e2e` | `otto test --cov` or `otto cov get` | `<output_dir>/cov/<host_id>/<product>/capture.json`. Not committed; it has the lifecycle of any run artifact ({ref}`the run tree <run-tree>`). |
| `unit` | Nothing otto runs for you. Build and run your instrumented unit tests as usual; `otto cov report` sweeps the `.gcda` files from each of the tier's `products` views in the **current build tree** at report time, counting only your products' sources ({ref}`coverage-unit-filter`). | No capture file. |
| `manual` | `otto cov get --tier <name> --ticket <ref>` | `.otto/coverage/manual/<timestamp>-<ticket>-<board>-<product>.json`, committed to the project's git repository. |

**Only manual captures are committed.** Every capture, manual or
end-to-end, is anchored to a `base_commit`. End-to-end data comes from the
output directories of earlier otto runs; unit data is swept fresh from the
build tree every time a report is generated, with no run discipline imposed
on it.

## Declare tiers

Declare tiers under `[coverage.tiers.<name>]` in `.otto/settings.toml`:

```toml
[coverage.tiers.system]
kind = "e2e"                 # collected by `otto test --cov` / `otto cov get`
precedence = 1               # lower number wins the row coloring
color = "green"              # a CSS color name or "#RRGGBB"; per-kind default if omitted

[coverage.tiers.unit]
kind = "unit"
precedence = 2
color = "yellow"

[coverage.tiers.unit.products]
core = ["build"]             # swept for .gcda at report time; relative to the project root

[coverage.tiers.manual]
kind = "manual"
precedence = 3
max_age = "180d"             # optional; flags evidence older than this
color = "orange"
```

| Field | Kinds | Meaning |
| --- | --- | --- |
| `kind` | all | `e2e`, `unit` or `manual`; selects how the tier is collected. Required. |
| `precedence` | all | An integer; the lower number wins the row coloring when several tiers cover the same line. Required. |
| `color` | all | A CSS color name or `#RRGGBB` hex, checked when settings load. Defaults to the kind's color: `e2e` green, `unit` yellow, `manual` orange. |
| `products` | `unit` only | A `[coverage.tiers.<name>.products]` sub-table of `<product> = [<dirs>]`: the build directories swept for `.gcda` at report time, relative to the project root ({doc}`../../configuration/settings`). An entry may be a glob pattern ({ref}`coverage-unit-globs`). Each view is swept separately, counts only the sources of the product it is named after, and becomes its own run tagged with that product ({ref}`coverage-unit-views`). A unit build directory is declared once, in one view ({ref}`coverage-unit-one-place`). Keys follow {ref}`the product-name rule <run-tree>`. |
| `toolchain` | `unit` only | A `[coverage.tiers.<name>.toolchain]` sub-table naming the tools the tier's captures run (`coverage_tool`, `lcov`, `lcov_args`). Unset, the build's own stamps and `PATH` choose them ({ref}`coverage-unit-toolchain`). |
| `max_age` | `manual` only | `"<days>d"`, for example `"180d"`. Turns on the *aging* flag ({ref}`coverage-validity`). Off by default. |

A field on the wrong kind is refused when settings load: a `products`
table on an `e2e` tier fails with *"`products` is only valid on a unit-kind
tier"*. A `max_age` not written as `<days>d` (`"6m"`, say) is refused the
same way.

Tier **names are free-form**, and several tiers may share a kind. Two manual
tiers, `manual_qa` and `manual_dev`, both `kind = "manual"`, are told apart by
name, precedence and color:

```toml
[coverage.tiers.manual_qa]
kind = "manual"
precedence = 3
color = "#f97316"

[coverage.tiers.manual_dev]
kind = "manual"
precedence = 4
color = "#fdba74"
max_age = "90d"
```

With several `e2e`-kind tiers, `otto cov get` and `otto test --cov` need to
know which one to credit, so name it with `--tier`.

A settings file with no `[coverage.tiers]` table gets one implicit tier,
`system`, of kind `e2e` with precedence `1`.

## The unit tier

A `unit`-kind tier runs nothing on the lab. `otto cov report` sweeps its
views' build directories on this machine at report time, so you need no lcov
command and no `--tier unit=...` flag. A unit test binary writes each object's
`.gcda` beside that object's `.gcno`, wherever the object was built, so a
library's counters land in the library's own object directory, not the test
binary's; one of the tier's views must reach that directory. The counters add
up across runs, like any gcov counters, and `otto cov clean` zeroes only the
lab's hosts. To collect a unit tier with an end-to-end and a manual tier,
follow {doc}`three-tiers`.

(coverage-unit-views)=
### Unit views

`[coverage.tiers.unit.products]` declares named views, each its own run in
the report:

```toml
[coverage.tiers.unit]
kind = "unit"
precedence = 2

[coverage.tiers.unit.products]
app = ["build/app"]
agent = ["build/agent"]
```

Each view is named after a `[[products]]` entry of the project and counts only
that product's sources; a name that is no product is refused
({ref}`coverage-unit-filter`). That naming is what lets one product pin in the
report show the product's end-to-end and unit evidence together.

(coverage-unit-globs)=
### Globs

A build directory may be a glob pattern, so a product whose tests are built
into many directories names them once:

```toml
[coverage.tiers.unit.products]
app = ["build/app/test_*"]
```

An entry is a pattern when it contains `*`, `?` or `[`; any other entry is a
literal directory, as before. Patterns are expanded each time a coverage
report is made (`otto cov report`, or the report at the end of `otto test`),
not when settings load, and only directories match. The dialect is
Python's filesystem glob, not bash's:

- `*` and `?` match within one path segment;
- `[abc]`, `[a-z]` and `[!abc]` are classes; `[^abc]` is not negation, and
  there are no `[[:digit:]]` POSIX classes;
- a whole `**` segment matches zero or more directory levels;
- a segment starting with `.` (a hidden directory) is matched only by a
  pattern segment that starts with a literal `.`, so `*` and `**` skip
  hidden directories;
- there are no backslash escapes: write a literal `*`, `?` or `[` as `[*]`,
  `[?]` or `[[]`;
- directory symlinks are followed, by plain segments and by `**`. A `**`
  never enters a directory it is already inside, so a symlink cycle ends.

Within one view, directories are compared by the directory each path
really names, so one reached twice through a symlink counts once:
`build/**/tests` beside a `build/link` that points at `build/real` matches
`build/link/tests` and `build/real/tests`, and that one directory is
captured once, with an INFO line naming both. A link that leads out of the
tree, such as `build/link` pointing at `/elsewhere`, is its own directory and
is captured on its own. Between views the check is by path as written
({ref}`coverage-unit-one-place`).

The project root (or the expanded `~`) is never pattern text: only the part
of the entry from its first pattern segment on is matched. A `~` segment
holding a pattern (`~us*`) is not a home directory; it is a relative path.

A pattern that matches nothing is fine: that view simply adds no run for
it. To see what a pattern matched, run the report with `--log-level DEBUG`:
one line gives the count, then one line per directory.

```text
unit unit/app: build/app/test_* matched 2 directories
unit unit/app: build/app/test_* matches /work/proj/build/app/test_add
unit unit/app: build/app/test_* matches /work/proj/build/app/test_mul
```

Keep the build tree clean: every matching directory counts, whatever its
age, so a stale `build/app/test_old` left behind is swept like the current
ones.

(coverage-unit-one-place)=
### One place per directory

**A unit build directory is declared once, under the product it tests.**
Every view is swept on its own, and a sweep includes the directories under it
(lcov's `-d` recurses). With `app = ["build"]` beside `tool = ["build/tool"]`,
every counter in `build/tool` would be captured twice and every hit on it
counted double. So the report refuses a tier in which one unit directory,
once patterns are expanded, equals or sits inside a directory of another
view, naming both views and both directories. Nothing is captured. Under
`otto test --cov --cov-report` the run itself still finishes: the refusal is
a warning, and no report is written.

```text
[coverage.tiers.unit] unit views 'app' (build: /work/proj/build) and 'tool' (build/tool: /work/proj/build/tool): one unit build directory equals or sits inside another, …
```

Within one view the same overlap is not an error. Directories that are equal
or nested collapse to the outermost, which is captured once (it already
includes the rest), and an INFO line names the kept directory and the folded
one. A sweep does not follow a symlink inside the directory it sweeps, so the
fold works on the directory each path really names:

- **A directory reached through a symlink** is nested only if its real path
  is, and it is captured at that real path: the capture and `kept` lines name
  the real path, while the fold INFO lines name the path as written or
  matched.
- **A directory behind one otto may not list** (`build/locked` at mode 0111
  above `build/locked/tests`) is not folded into the outer one, whose sweep
  could not reach it; it is captured on its own.
- **A path that names no readable directory** (it is missing, unreadable, a
  symlink loop or a file) is compared by path, keeps the path you wrote, and
  never takes the place of a directory: `build/missing/..` beside
  `build/tests` still captures `build/tests`, and warns that the missing
  one does not exist.
- **A folded directory with notes but no counters** still warns, and the
  warning says the outer directory sweeps it.

The check between views is by path: a relative directory is anchored at the
project root, `~` is expanded and `..` is folded (`build/x/../app` is
`build/app`), but symlinks are not followed, so two views that reach one
directory through a symlink are not seen as the same. A `~user` this machine
cannot expand fails the report, not settings load. Directories that only
share a name prefix (`build/app` and `build/app-tests`) are separate. Two
tiers are separate runs, so one directory may appear in each.

The removed `harvest_dirs` key is still refused at load, with the `products`
line that replaces it.

(coverage-unit-shared-library)=
**A library two products link** is built once, in one object directory, so
its unit build directory is declared once:

- under the library's own product, when it is one (for example `core =
  ["build/core-tests"]`);
- otherwise under one product that links it. The other product's pin then
  shows no unit evidence for the library.

To give each product the library's unit evidence, build the library once per
product, each copy in its own object directory with unit tests linked against
it, and name each copy in its product's view.

**Each view needs its own build or object directory.** That is a
requirement, not a matter of tidiness: `.gcno` notes files sit beside the
objects they describe, so two views compiled from one tree with different
defines overwrite each other's notes and cannot be told apart afterwards.
`GCOV_PREFIX` does not help: it moves `.gcda` counters at run time and says
nothing about where the notes were written. The same holds for the notes otto
reads a product's sources from. A view's unit build and the product it is
named after may be one build: one configure of one tree, which compiles each
object once. Configuring that tree again with other flags or defines rewrites
the product's notes at the same paths, and otto then reads the product's
sources from notes that describe the second build, not the product.

(coverage-unit-filter)=
### What the unit report counts

A unit build compiles your products' sources and your test code side by side:
test bodies, mocks, GoogleTest. The unit report counts only **product
sources**, the files some product of the project is built from. Test code
never reaches the report, and lcov's `geninfo` never processes it.

**Which products.** A view counts the sources of the product it is named
after, a product of the project in the active lab (`--lab`). A view named for
a product declared `instrumented = false`
({doc}`../../configuration/declared-products-tools`) is refused (see the
refusals below). A product's sources are every file its objects' notes
(`.gcno`) name, including headers that hold code (inline functions,
templates).

otto lists a product's objects the way collection does
([shared libraries included](instrumenting/gcc.md#shared-libraries-and-plugins))
and reads their notes on this machine, under the project root: at the
object's own path, or else the one notes file there whose path ends the same
way. So build the products here, before `otto cov report`; a product built
only elsewhere (in a container, on a CI machine) leaves no notes to read. An
object whose notes are not found contributes nothing; one INFO line per
product counts those objects and names the first few.

A `docker_image` product named by reference has no local artifact: its object
list is read by scanning its container on the lab host. A running container is
scanned in place. A stopped or paused one is scanned through a short-lived,
labeled copy of it that shares its mounts, user and groups; that read has a
20-minute total budget, and its copy is removed when it ends (or by the next
read's expiry sweep). With no container, the product's image is scanned
alone. The scan skips the virtual and runtime top-level directories (`/proc`,
`/sys`, `/dev`, `/tmp`, `/run` and `/var/run`) and hidden top-level
directories (`/.name`), so a product binary installed only there is reported
as not instrumented. Install it elsewhere in the image.

**Two passes.** otto reads the notes under each build directory and hands
lcov one `--include` pattern per product source it found there, so no other
file is processed. GoogleTest's `TEST()` bodies, which lcov 2 can reject, are
never read. A pattern matches the end of a path (`*/src/add.c`), so it could
also let `tests/src/add.c` through; the second pass keeps exactly the
captured files that are product sources.

**Limits.** The filter decides per file, not per function:

- A file holding both product and test functions is kept whole.
- A file no product is built from yet, one that only a future product will
  link, is dropped.

**What it logs.** One INFO line per build directory, for example:

```text
unit unit/core: kept 41 source files of product core under /work/proj/build/tests, dropped 17 others
```

`unit/core` is the view, `<tier>/<product>`. `dropped` counts every other
file the unit build's notes name: test code, system and GoogleTest headers,
and the sources of the project's other products. With `--log-level DEBUG`,
one line per file says which:

```text
unit unit/core: keep src/core/add.c (product core)
unit unit/core: drop tests/test_add.cpp (not a source of product core)
```

When nothing is kept, the INFO line `unit <view>: no source files of product
<product> under <dir>; nothing to capture (…)` replaces the capture, and that
directory adds no run. A directory with no `.gcda` at all is a warning ending
`run the unit tests first; skipping`. A directory only a glob matched warns
only when it holds `.gcno` notes (it was built, but its tests never ran), and
is a DEBUG line when it holds neither. A directory you wrote that otto cannot
sweep is a warning that says why: it does not exist, it cannot be read (with
the error, such as a directory it may not list), or it is not a directory. A
view none of whose directories holds a `.gcda` is skipped without reading its
products, so nothing about them is refused.

**Why a product's files are dropped.** When a product keeps less unit
coverage than you expect, `otto --log-level DEBUG cov report` logs each file
otto drops from the product's sources, with the reason. The files the product
keeps are not listed here; only the per-directory `keep` lines above name them.

- An object with no notes: no notes named like it under the project root,
  notes that share only the file name, or several equally close notes that
  differ. Nothing from that object is kept.
- Notes that otto cannot read as notes, or that record no source names.
  Nothing is kept from them. The line for a notes file otto cannot read
  says why: it cannot be opened, it is shorter than a gcov header, its first
  four bytes are not a gcov magic, it is a data file, it ends before its
  build stamp, or its version has no record layout otto knows. Past the
  header, the reason names the file's version and byte order
  (`notes B33*, big-endian`) and the offsets and lengths otto met. A file cut
  short overruns its size by a few bytes; a length far larger than the file
  means otto read the file in the wrong layout or byte order.
- A source name the notes record that is not a project file. Either it
  resolves to a file outside the project root, or the path otto looked it up
  as does not end with the path of any file under the root. The line names
  that path and the first few project files named like it. A name is logged
  once for each reason each time otto reads the product, and a harvest
  directory's `drop` line gives the same reason.

```text
unit: product core: no notes for object /build/src/net/io.c, so nothing from it is kept: no io.c.gcno beside it and none named so under /work/proj
unit: /work/proj/build/src/core/empty.c.gcno records no source names; no sources from it
unit: /work/proj/build/src/core/cut.c.gcno cannot be read as notes: notes B33*, big-endian: the record at byte 96 (tag 0x01450000) ends at byte 131, past the file's 120 bytes; no sources from it
unit: product core: drop /usr/include/stdio.h, named by /work/proj/build/src/core/add.c.gcno: it is /usr/include/stdio.h, outside the project root /work/proj
unit: product core: drop table.c, named by /work/proj/build/src/core/table.c.gcno: /build/gen/table.c does not end with the path of any file under the project root /work/proj; files named like it: /work/proj/src/table.c
```

Two INFO lines summarize the same drops at the default log level. A product
none of whose local notes names a project file gets one that counts those
notes files: how many otto could not read as notes, how many record no source
names at all, and how many name no file under the project root. A harvest
directory where nothing is kept gets the `nothing to capture` line, which
counts its notes files the same way.

**Refusals.** Every unit view is checked before anything is captured, and a
refusal stops the whole report; there is no unfiltered fallback:

| The error says | What happened | What to do | Exit |
| --- | --- | --- | --- |
| *no product named 'app' of project P found in the active lab (L)*, or *no products of project P found: no lab is active* | The view has no product whose sources it could count. | Run with the lab that declares the products (`--lab`), and build them with `--coverage`. | `1` |
| *product 'app' of project P is declared instrumented = false* | The view is named for a product that declares it has no coverage instrumentation. | Remove the view, or instrument the product and drop `instrumented = false`. | `1` |
| *product 'app' (build/app) is not instrumented: … Build it with coverage instrumentation (--coverage) …* | The product's `artifact` ({doc}`../../configuration/declared-products-tools`) is missing, or holds no coverage paths. | Build it with `--coverage`, or declare it `instrumented = false`. | `1` |
| *product 'app': image r is not on h's docker daemon — install the product (or pull the image) first* | A `docker_image` product named by reference has no container on its lab host, and its image is not on that host's daemon either. | Install the product (`otto run install`), or pull the image on its host. | `2` |
| `could not read product 'app''s object list: …` | The artifact or the container scan could not be read, or the container is dead or being removed. A scan where `find` or `grep` failed under any directory, or that outran its 540-second limit, is refused whole. The limit applies only when the image has `timeout` and `date`; without them the scan runs to the host-side timeout. | Fix what the reason names; the image needs `find` and `grep` (GNU or BusyBox). | `1` |

Under `otto test --cov --cov-report`, a refusal costs that run its inline
report, never its test result: a warning names the cause, the end-to-end
captures stay in the run tree, and `otto cov report` on that tree makes the
report once the cause is fixed.

**Compilers.** otto reads the notes written by gcc 8 and later and by clang's
default `--coverage` format ({doc}`instrumenting/clang`). Notes in any other
format contribute no sources, so their files are dropped; the INFO line's
count shows it.

(coverage-unit-toolchain)=
#### The unit toolchain

The unit capture runs on the machine otto runs on, over build trees no lab
host owns, so its tools are a setting of the tier itself: the optional
`toolchain` sub-table, one setting for every directory of the tier, in every
`products` view:

<!-- pinned by tests/unit/docs/test_unit_tier_toolchain_example.py -->
```toml
[coverage.tiers.unit.toolchain]
coverage_tool = "gcov-12"     # reads the build's .gcda counters: gcov, gcov-12, llvm-cov, ...
```

| Field | Meaning |
| --- | --- |
| `coverage_tool` | The executable that reads the build's counters: a gcc `gcov` of any version or cross prefix, an `llvm-cov` (name the binary, `llvm-cov` or `llvm-cov-<N>`, and otto adds its `gcov` subcommand), or a wrapper script of your own. |
| `lcov` | The `lcov` this tier's captures run. |
| `lcov_args` | Extra arguments appended to this tier's capture command, one argument per entry. A clang build's settings for real branch counts and for C++ end-line errors are in {ref}`coverage-clang-branch-counts`. |

Every field is optional, and an empty table is the same as none.

- **Names and paths.** A value without a `/` is a command looked up on
  `PATH`; one with a `/` is a path, with `~` expanded and a relative one
  anchored at the project root, as a view's directories are. So `./gcov` is
  the project's own file and `gcov` is the one on `PATH`. This is not a
  host's `toolchain` ({ref}`per-host-toolchain`), whose `gcov` and `lcov` are
  paths under its `sysroot`: a copied `lcov = "usr/bin/lcov"` would here name
  a file under the project root.
- **One plain word.** `coverage_tool` and `lcov` must each be one word, with
  no white space and no shell metacharacter, because lcov runs the reader
  through a shell of its own. Name the `llvm-cov` binary alone, never
  `"llvm-cov gcov"`.
- **One argument per entry.** Each `lcov_args` entry is one argument (not
  empty, no white space or control character), and otto quotes it, so a glob
  such as `["--exclude", "*/tests/*"]` reaches lcov as written.

Settings refuse a bad value when they load, naming
`coverage.tiers.<tier>.toolchain.<field>`. Whether a tool exists is checked
only when a report runs, so a missing one never breaks `otto run`.

Each directory's tools resolve before the report touches its output
directory, field by field:

1. **`coverage_tool`**: the configured one; else the build's own gcov stamp
   chooses, by the same rule as a product's counters
   ({ref}`coverage-gcov-resolution`), with the tier's `toolchain` in place of
   the host record and each tool from `PATH`. Setting only `lcov_args` keeps
   that choice.
2. **`lcov`**: the configured one; else `lcov` from `PATH`.
3. **`lcov_args`**: the configured ones; else none.

The stamps are read from the notes of every kept source. A directory whose
notes need two readers (llvm-cov's stamps and a gcc's, or two gcc majors) is
refused whatever the setting, since no single reader decodes both: build
them into separate directories. A configured `coverage_tool` whose name
proves it cannot read one of the stamps is refused too: an `llvm-cov` over a
gcc stamp, or a `gcov`, `gcov-<N>`, `<triplet>-gcov` or `<triplet>-gcov-<N>`
over `402*` or `408*` notes. lcov would report an `llvm-cov` run over gcc
data as a success with nothing in it. A GNU gcov over `B11*` notes passes
({ref}`coverage-gcov-resolution`). Any other name passes: a wrapper script,
or any name containing `llvm` such as the usual clang wrapper `llvm-gcov`.
A capture that still records nothing for a directory that keeps product
sources fails rather than adding an empty run. Within its family a
configured reader is otherwise never second-guessed: a `gcov-12` over gcc 13
data fails its capture.

A lab's declared `local` host plays no part in unit coverage.

**Toolchain refusals.** Like the refusals above, these come before the report
touches its output directory, except the last two, which come from a capture.
Under `otto test --cov --cov-report` each is the same warning. Directories and
paths are printed absolute; `<project>` below is the project root:

| The error says | What happened | What to do | Exit |
| --- | --- | --- | --- |
| *coverage.tiers.unit.toolchain.coverage_tool = 'gcov-12': no `gcov-12` command is on PATH* (or *… is not an executable file*) | A configured tool cannot be found. This is checked for every unit tier, even one whose directories are all skipped. | Install it, or correct the setting. | `2` |
| *coverage.tiers.unit.toolchain.coverage_tool = 'gcov-12' resolves to /opt/my tools/gcov-12, which lcov cannot run: …* | The configured tool's resolved path holds white space or a shell metacharacter. | Install it at a plain path, or name one. | `2` |
| *coverage.tiers.unit.toolchain.coverage_tool = 'llvm-cov' cannot read \<project\>/build/tests: an llvm-cov reads only gcov stamps 402\*/408\*/B11\*, …* | The configured reader's name contradicts the directory's stamps. | Name a reader for that stamp, or leave the setting unset. | `2` |
| *unit tier unit/core: \<project\>/build/tests holds notes for more than one reader — …* | One directory's notes need two readers. | Build each compiler's objects into its own directory. | `2` |
| *unit tier unit/core: capturing \<project\>/build/tests needs `lcov`, but no `lcov` is on PATH* | A default tool the data needs is missing. For another gcc major's stamp, or one of llvm-cov's, the message names `gcov-<major>` or `llvm-cov` and its package. | Install it, or set the key the message names. | `1` |
| *unit tier unit/core: the tool found on PATH at /opt/my tools/lcov cannot be run by lcov: …* | The default tool found on `PATH` sits at a path with white space or a shell metacharacter. | Install it at a plain path, or set the key the message names. | `1` |
| *unit tier unit/core: the capture of \<project\>/build/tests with … recorded no source file* | The reader read nothing: another compiler's data that its name did not reveal. | Check `coverage_tool`. | `1` |
| *unit tier unit/core: capturing \<project\>/build/tests failed; if the counter reader is the wrong one, set …* | lcov itself failed; its own first error and last lines follow. | Fix what lcov says, or name the right reader. | `1` |

(coverage-validity)=
## Staleness and aging

A manual capture is evidence anchored to a commit. As the project moves on,
otto decides at every report whether that evidence still applies.

It diffs the whole tree against the capture's `base_commit` in one pass,
following renames and ignoring white space. Only when `base_commit` itself
cannot be resolved (a squash-merged branch, a shallow clone) does it fall
back to checking each file on its own against the blob SHA the capture
recorded. Either way, each line of the capture resolves to one of these
states:

| State | Meaning | Effect on coverage |
| --- | --- | --- |
| **valid** | The line is unchanged since the capture's `base_commit`, verified by the blob SHA (which survives rebases) or by a diff against `base_commit` when the blob is unreachable. | Counts normally. |
| **stale** | The code changed since the capture; the evidence no longer describes this line. | Coverage is **revoked** and shown as "needs re-verification". |
| **aging** | The code is unchanged (still valid), but the capture is older than the tier's `max_age`. | Coverage is **kept**, since `max_age` never drops data, and counted and shown apart, flagging the line for re-verification because surrounding behavior may have drifted. |
| **unverifiable** | Neither the blob nor `base_commit` can be resolved. | Treated as **stale**, with a warning per capture naming the remedy: capture again. |

In short: **stale** means the code changed under the evidence; **aging**
means the code is unchanged but the evidence is old.

### What counts as a change

The diff ignores white space (`git diff -w`), so a pure reformat
(reindentation, tabs to spaces, trailing white space removed) does not stale a
manually covered line: the evidence carries through, and lines merely shifted
by such edits move to their new numbers. Only a change to the code itself
revokes coverage, and only on the lines that changed; the rest of the file
stays valid. That includes a white-space change *inside a string literal*,
which does not stale the line even though it can change the program's output.
Line-ending changes (a file converted between CRLF and LF) are ignored too.

Encoding changes are not ignored: adding a byte-order mark or converting the
character set changes the file's bytes, and `-w` ignores only white space.
The affected lines are revoked and must be proven again. Because only the
lines whose bytes differ are affected, a conversion that leaves most bytes
untouched (adding a byte-order mark, converting otherwise ASCII content)
revokes only the few lines it changed.

```{warning}
A conversion that trips git's own binary-file check (encoding to UTF-16, or
any character set that introduces NUL bytes) is **not detected**. `git diff`
reports the file as `Binary files ... differ` with no line hunks, so the tree
diff drops it, and a file absent from that diff reads as unchanged. Coverage
on it stays valid even though every byte was rewritten. Prove its coverage
again by hand after such a conversion.
```

Renames are followed as far as `git diff -M` tracks them: a capture taken
against `foo.c` still resolves after a plain `git mv foo.c bar.c`. Splitting
or copying a file is not tracked by git as a rename, so it is not followed
either; coverage must be proven again against the new files.

### Further rules

- A **newer manual capture of the same context** replaces the older one
  entirely ({ref}`coverage-supersede`): the older capture's credits do not
  add up with the newer one's, and it drops out of the run table
  ({ref}`coverage-runs`).
- On a **shallow clone**, a capture older than the clone's depth has a
  `base_commit` git cannot resolve here. Validity falls back to the per-file
  blob check instead of failing: files whose current blob still matches stay
  valid, only the files that no longer match degrade, and the report names
  the fix, `git fetch --unshallow`.
- A capture whose `base_commit` was **squash-merged away** (the commit was
  garbage-collected after its branch was folded into `main`) cannot be diffed
  against directly, so otto checks each of its files against the recorded
  blob SHA instead.

Validity applies to the **manual** tier only. End-to-end captures use a
strict rule instead: their `base_commit` must be the tree's `HEAD`
({ref}`coverage-report-stale-builds`). Unit tiers carry no validity states:
they are swept fresh at every report, so nothing goes stale. A `.gcda` older
than its `.gcno` only produces a "may be stale" warning, never a revoke.

(coverage-runs)=
## Runs: which run covered this line?

Every coverage input becomes a **run** at report time:

| Input | Runs | Label |
| --- | --- | --- |
| An end-to-end or manual capture | one per capture: one host, one product | `<host_id>/<product>` |
| A unit view | one per view | `<tier>/<product>` |
| A `--tier NAME=PATH` tracefile | one per tracefile, naming no product | the tier name |

Hover over a run's label in the report for its tier, ticket, note, date and
`base_commit` ({ref}`coverage-store-json`). On a file's annotated page, the
**runs** column expands per line to list every run that hit it, colored by
tier, with per-run hit counts. A stale line lists the revoked run struck
through: the ticket to verify again. The report's runs page is the full run
table, and `store.json` carries it (`runs`, plus `run` and `stale_run` on each
line) for other tools.

`--ticket` and `--note` on `otto cov get` annotate captures of **every** kind.
`--ticket` is required only for a manual-kind tier, and only a manual capture
records the tester.

## See also

- {doc}`three-tiers`: collect and report three tiers.
- {doc}`get`: `--tier`, `--ticket` and the capture file.
- {doc}`report`: colors, precedence and the report's pages.
