# Capturing coverage by running gcov directly (#1767)

Approved by the maintainer on 2026-12-07, after two design reviews. The bar
he set: parity with lcov.

## Why

otto needs `lcov` 2.0 or newer on the machine it runs on. A user is on a
machine with lcov 1.14 and may not upgrade it, so `otto cov` and
`otto test --cov` cannot capture anything there.

otto uses lcov for one step: one `lcov --capture` per product or unit tier,
which turns `.gcda` counter files into a tracefile (`.info`). Reading the
tracefile, merging captures, totals and the report are otto's own. lcov in
turn does that step by running `gcov`, which ships with the compiler.

## Goal

otto runs `gcov` (or `llvm-cov gcov`) itself and writes the tracefile itself.
The only coverage tool a user installs is the one their compiler ships.

- A capture that works today gives the same lines, branches and functions
  after the change, so reports and totals do not move and captures stored
  earlier still merge with new ones.
- The compiler range otto documents does not change: GCC from 4.x upwards
  and clang.
- A capture still works on a machine that does not have the product's source
  files at the paths the build recorded.

## Non-goals

- Better data than lcov gave. Where lcov 2.0 records a branch only as taken
  or not (clang, GCC 4.9 to 8), otto does the same. See "What users lose".
- A new report format, or any change to how captures are stored or merged.
- Reading clang's source-based coverage (`.profraw`).
- Reproducing lcov's configuration surface (its config file, its `--rc`
  keys, its filters). otto reproduces what lcov did with otto's fixed
  arguments and nothing else.

## Anti-goals

- A second capture path kept beside the new one. lcov is removed, not made
  optional (ruled: hard cutover).
- A new runtime dependency.
- A capture that silently returns less. A data file gcov could not read is a
  failure with gcov's own message, never an empty record.

## Decisions already made by the maintainer

- otto runs gcov itself. gcovr and vendoring lcov were rejected.
- Hard cutover, no warning period. The settings `toolchain.lcov` and
  `toolchain.lcov_args` are removed from the host record and from a unit
  tier's `toolchain` table. A file that still carries one fails to load the
  way any unknown field does. The change is marked breaking.
- The classes `LcovMerger` and `LCOVLoader` go away with no aliases.
- Differential tests against lcov, for GCC as old as 4.8.

## Approaches considered

1. **gcovr as a runtime dependency.** Tried first. With sources present it
   agreed with lcov on GCC 4.8.5, 9 to 14 and clang 18. With the sources
   absent it returns no lines on GCC 9 to 13 and clang, and fails on GCC 14,
   because it reads gcov's text report, which modern gcov writes empty when
   it cannot open the source. Its tracefile also writes an untaken branch as
   unreachable and numbers branch blocks differently from lcov. Rejected.
2. **Vendoring lcov.** A Perl program with its own module dependencies, GPL
   licensed (otto is MIT). Rejected by the maintainer.
3. **otto runs gcov and parses its output (chosen).** gcov has an output
   form that needs no source files for every compiler in range (measured,
   below). No dependency, and otto owns the one piece it relied on lcov for.

## Evidence

Measured on a small C and C++ sample with the source files removed before
gcov ran. "Full" means every line and branch record is present.

| gcov | JSON (`--json-format`) | Intermediate text (`-i`) | Classic text |
|---|---|---|---|
| GCC 4.8.5 | not offered | not offered | full |
| GCC 4.9.4 | not offered | full | full |
| GCC 7.5.0 | not offered | full | full |
| GCC 8.5.0 | not offered | full, with function end lines | empty |
| GCC 9, 13, 14 | full | replaced by JSON | empty |
| clang 18 (`llvm-cov gcov`) | not offered | full | empty |

- GCC 5 and 6 are not measured (no image for this machine's architecture
  was at hand). They sit between two measured versions that behave alike.
- The intermediate text changed shape at GCC 8 (function end lines, an
  extra field on line records).
- The intermediate text says whether a branch was taken, not how often.
  lcov 2.0 uses it wherever JSON is not offered, which is why a clang
  product's branch counts are 1 or 0 today.
- The GCC 4.8.5 `gcov` binary, copied out of a `centos:7` image, runs on the
  dev VM, and lcov 2.0 there captures with it. So lcov 2.0 can be the
  reference for every gcov in the table, old ones included.
- `llvm-cov gcov` exits 0 after printing "No such file or directory" for a
  missing input. gcov's exit status cannot be trusted alone.

## Design

### 1. The rule: the same records lcov 2.0 gives

**The reference.** lcov 2.0 as packaged on the dev VM, with no lcov
configuration file, run as otto runs it today and nothing more:
`lcov --capture --directory D --gcov-tool G --rc branch_coverage=1
--ignore-errors source`, plus `--rc derive_function_end_line=0` (see the
deviations). No `lcov_args`, no `--include`, and the sources absent, so that
nothing lcov does depends on reading source text.

**What must be equal**, after both tracefiles go through otto's own reader,
per source path:

- the path itself (`SF`);
- every line and its count (`DA`);
- every branch under the same line, block and branch number, with the same
  taken value, never-reached (`-`) included (`BRDA`);
- every function by the same name (mangled, as lcov writes it by default),
  start line and hit count (`FN`, `FNDA`).

Branch numbers matter beyond appearance: captures merge by line, block and
branch, so a different numbering would double-count a branch when an older
capture meets a new one.

**Not compared:** summary records (`LF`, `LH`, `BRF`, `BRH`, `FNF`, `FNH`),
`TN`, line checksums, record order, and function end lines.

**Deliberate deviations:**

- *Source-driven filtering.* When it can read the sources, lcov drops lines
  and branches marked `LCOV_EXCL_*` during capture. otto's capture never
  opens a source file. otto already enforces those markers itself when it
  builds a report, for every kind of input, so the report is the same; the
  stored capture now keeps the marked lines.
- *Function end lines.* lcov derives a missing end line from the line data
  after merging. otto writes an end line only where gcov reports one (JSON,
  and the intermediate text from GCC 8). The end line feeds only the
  function list in the report's search.
- *Exception branches.* Branches gcov's JSON marks as exception handling are
  left out. lcov writes them tagged `e` and otto's reader has always dropped
  them. Branch numbers are assigned before they are dropped, as lcov does.
- *Where lcov fails and otto need not.* lcov's end-line consistency errors
  on C++ (measured on GCC 4.8.5 and documented for clang) cannot occur.
- *An unreadable classic-text count.* A line count in a classic `.gcov`
  report that is not a number, `#####`, `=====` or `-` fails the capture as
  unreadable output, where lcov would read it as 0, so a capture never
  silently records less than gcov reported.
- *Two spellings of one source in one gcov output.* This differs by form.
  In JSON and intermediate text (`a.c` and `./a.c` in one JSON document or
  one intermediate output) lcov keeps one of the two records, and which one
  depends on Perl's hash order, so it varies from run to run; otto always
  keeps the later spelling's. In classic text the two reports' records
  add, as lcov adds them.

**How each form maps to records.** These are the measured starting points;
the differential tests are the authority, and where a test disagrees with a
line here the test wins and this section is corrected.

- *JSON.* Block number is always 0. A branch's number is its position in
  the line's list. A line that appears under several functions adds up. A
  branch on a line that was not executed is `-`; otherwise its count.
- *Intermediate text.* A file gets a record only once a function, line or
  branch line follows its name. Block number is always 0. Branch numbers restart at
  each line record. `taken` is 1, `nottaken` is 0, `notexec` is `-`. The
  extra field GCC 8 adds to a line record is ignored.
- *Classic text.* Read with `-a` so blocks are reported. Branch numbers
  restart at each block and blocks are numbered densely per line, in
  ascending order of gcov's own block number. (lcov 2.0 numbers them in an
  order that changes from run to run, so for this form the comparison is
  exact inside a block and free across blocks of one line.) `#####`
  and `=====` are a count of 0; `-` is a line with no code. Counts repeated
  per template or inline instance are not added twice. Function names and
  start lines are not in this form; they come from the notes file.
- *Across data files.* The same source seen from several data files adds its
  line counts and function hits. A branch reached in one and never reached
  in another keeps its count. This is what otto's reader already does when
  it meets a path twice, so the forms share that one rule.

lcov's own source (`geninfo` and `lcovutil.pm`, installed on the dev VM) is
the guide to what each form means and is read while building the parsers.
It is GPL and otto is MIT, so its behaviour is reproduced and its code is
not copied.

### 2. Which gcov output form

Chosen from what the gcov binary offers, read once per binary from its
`--help` text, in this order:

1. JSON (`--json-format`).
2. Intermediate text (`-i`).
3. Classic text.

This is lcov 2.0's own order under otto's arguments, so the form otto reads
for a given gcov is the form lcov read. It is chosen by capability, not by a
version table, so a vendor's patched gcov is handled by what it does. Every form is run with branch counts on (`-b -c`) where the binary offers
those options, and with hashed or preserved output file names where
offered, as lcov does.

Classic text is the only form that can come back empty for a missing source
file, and it is chosen only for a gcov that keeps its counts in that case
(GCC 4.8 and older). If it is the chosen form and a report has no line
records while gcov printed "Cannot open source file", the capture fails
naming the file.

### 3. Running gcov

- The gcov command is an argument list, never a shell string. `llvm-cov
  gcov` is two arguments. It runs with `LC_ALL=C` so its messages can be
  matched.
- Each gcov process runs in its own empty temporary directory, with the data
  file named by absolute path, so nothing is written into the staging tree
  or a user's build directory.
- **Isolation.** Forms that write their result to a file name derived from
  the input's base name (intermediate and classic text) run one data file
  per process: two inputs named `foo.gcda` would overwrite each other.
  JSON, where gcov offers `--stdout`, may take several data files per
  process; the output is then a sequence of JSON documents, one per input.
- **Accounting.** Exit status alone is not trusted. Every data file handed
  to gcov must produce a parsed result. One that does not is a failure
  carrying what gcov printed on standard error.
- Standard output and standard error are captured separately. Neither is
  copied whole into the log; a failure carries the first error line and the
  tail, with the path of the full output, in the shape failures have now.
- The 300 second limit is one deadline for the whole capture.
- gcov is run on the local machine in one more place today (the `--version`
  probe in `otto.host.toolchain_discovery`). The new `--help` probe shares
  that function rather than adding a second.

Which gcov binary reads a product's data is unchanged: the recorded host
`toolchain.gcov` wins, otherwise the data's own stamp picks `gcov`,
`gcov-<major>` or `llvm-cov`.

### 4. Shape of the code

- `otto.coverage.capture` gains the gcov runner and one parser per form.
  Each parser returns the in-memory records the tracefile reader already
  produces (`SourceRecord`), so the three forms and the tracefile share one
  model and one adding-up rule.
- The classic-text parser needs each function's name and start line from the
  notes file. `otto.coverage.merge.gcovfile` is the one place that reads
  notes files; it learns to return them.
- One writer turns records into a tracefile. Product capture writes
  `board.info` with it, so everything downstream (path resolution, stored
  captures, the report) is untouched.
- `LcovMerger` becomes `GcovCapture`, in `otto.coverage.capture`, with the
  same two entry points (`capture_pairs` for a staged product, `capture_dir`
  for a unit build directory). Both go through one function, as now.
- The tracefile reader stays, because the tracefile stays: it is otto's
  stored form and what `otto cov report --tier NAME=PATH` accepts. Its
  module and class take a tool-neutral name (`tracefile`,
  `TracefileLoader`).
- The staging tree stays. gcov needs each `.gcda` beside its `.gcno`, and
  pairing finds the notes elsewhere.

### 5. Paths

Every source name has `.` and `..` resolved in the text only, with no check
of what exists on disk, as lcov does. An absolute name is otherwise written
as reported. A relative one is first joined to a base:

- JSON with a compile directory: against the compile directory gcov reports
  in the same document, with no search. That directory can itself be
  relative (a build with `-fprofile-prefix-map`); the result then stays
  relative, cleaned as lcov cleans it (`mapped/build` and `../src/a.c` give
  `mapped/src/a.c`).
- Every other case: against a base directory found the way lcov finds it.
  The search starts at the directory of the data file, with a trailing
  `.libs` dropped from its name (libtool's object directory), and moves up
  one parent at a time, to the root. The first directory under which every
  relative name exists is the base; when none is, the nearest directory
  with the fewest missing names is, which with the sources gone is the
  starting directory. For a staged product whose sources are elsewhere that
  is the staging directory, which is exactly the prefix the source resolver
  strips before matching a path to a project file.
- The names searched with are the ones gcov wrote in its output for JSON
  and intermediate text, and the ones the notes record for classic text,
  as lcov takes them.

Within one gcov output, records are keyed by the name as gcov wrote it: a
name repeated in JSON keeps its later entry, a name repeated in
intermediate text adds, and two spellings that resolve to one path keep
the later spelling's record. Records of different outputs add.

This is what lcov does, so the resolver's rule keeps working unchanged. The
unit tier's source filter asks the same question about a relative name,
with the names the notes record, and uses the same function.

### 6. Unit tiers

Today otto hands lcov one `--include` pattern per product source, which also
keeps lcov from failing on test-framework code. otto already filters the
captured tracefile down to the same kept set afterwards.

After the change, gcov is given only the data files whose notes name a kept
source. Test-only objects are never read, so they cannot fail a capture.
The existing filter remains the one place that decides which source records
stay. The "captured nothing" check moves after that filter, so a capture
holding only external files is still reported as empty.

### 7. Failures

| Condition | Error | Today |
|---|---|---|
| Data and notes stamps differ | `CoverageDataMismatchError` | same class |
| gcov cannot read the data's version | `CoverageToolVersionError` | same class |
| A data file produced no result, or gcov printed an error for it | `CaptureFailedError` | same class |
| gcov's output cannot be parsed | `CaptureFailedError` naming the file and form | new |

- The checks otto already makes before any tool runs (missing notes, stamp
  mismatch, clang's structural pairing check) stay as they are.
- The first two rows are recognised today by matching lcov's wording. They
  are recognised instead from gcov's own messages, measured per form and
  pinned by tests.
- GNU gcov's `version '…', prefer '…'` line names the cause of a failure and
  is not one by itself. A gcov one release off the compiler (11.5 over 11.4
  data) prints it, exits 0 and reads the data in full, and lcov accepts that
  run. It raises `CoverageToolVersionError` only when the process exits
  non-zero or a data file has no result.
- Messages that said "lcov --capture failed" say "gcov failed". The text of
  `CoverageToolVersionError` that names lcov's `geninfo` is reworded.

### 8. Settings, public names, stored metadata and docs

Removed (breaking):

- `toolchain.lcov`, `toolchain.lcov_args` on a host record and in
  `[coverage.tiers.<name>.toolchain]`; `Toolchain.lcov`, `lcov_args`,
  `lcov_bin`; `ToolchainSpec.lcov`, `lcov_args`.
- `LcovMerger`, `LCOVLoader`.
- The commented `#lcov` lines in the `otto init` settings template.

Removed with them, so no stale copy of a decision is left behind:

- The rule refusing a tool path with white space or shell metacharacters,
  at every site that applies it, and the check that each `lcov_args` entry
  is one argument. Paths refused at load today become accepted.
- The generated `llvm-cov` wrapper script and its temporary directory.
- Every place that looks up or carries an lcov binary or arguments: the
  toolchain discovery default, the unit tier's default-tool lookup and its
  configured and resolved tool records, the tier configuration fields, and
  `lcov` in the host survey's list of otto's own commands.
- The unit tier's include-pattern builder.

Kept: `toolchain.gcov` on a host, `coverage_tool` on a unit tier, every
error class, the tracefile format, `--tier NAME=PATH`.

Stored metadata: a coverage directory collected before the upgrade records
`lcov` and `lcov_args` in its metadata file. On read those two keys are
ignored, so an older directory still reports. They are no longer written.

Docs: every page that mentions lcov is brought in line; a search for the
word across `docs/` is the completeness check. That includes both
prerequisites tables (`docs/installation.md` and the coverage index), the
clang page's sections on `lcov_args`, the tiers page, the lab toolchain
page, the architecture pages on merging, the internals API page for the
renamed module, and the example lab files and captured outputs. The lab VM
image keeps lcov, as a test reference only.

## What users lose

For the maintainer to confirm.

- **Real branch counts for clang.** `--rc geninfo_intermediate=0` made lcov
  read clang's text report, which has real counts but needs the sources at
  their recorded paths. After the change clang branch counts are always 1
  or 0. Branch coverage percentages are unaffected. If this matters to
  someone, a later change can add it as otto's own setting.
- **All lcov tuning.** Anything a user put in `lcov_args` or in an lcov
  configuration file (for example `geninfo_unexecuted_blocks=1`, demangled
  names, path substitutions, lcov's own exclusion filters) no longer has
  any effect. There is no equivalent.
- **Function end lines for clang and GCC before 8** in the report's function
  list.
- **Captures made with lcov tuning that changed branch numbering** (classic
  text forced on clang or GCC 4.9 to 8) do not line up with new captures of
  the same source: the branches of affected lines can count twice in a
  report that mixes the two. Captures made with otto's defaults merge
  cleanly. The release notes say so.

- **Merging old and new captures from a GCC 4.8 or older gcov.** lcov's
  branch block numbers for that form were never stable from one run to the
  next, so its stored captures did not merge reliably by branch even with
  each other. otto's numbering is stable from now on.

The clang C++ end-line errors, and the clang kernel-module setting for
unopenable headers, need no setting any more.

## Tests

1. **Parsers, in the hostless suite.** Checked-in fixtures for each gcov in
   the evidence table (GCC 4.8.5, 4.9, 7, 8, 9, 13, 14, clang): gcov's raw
   output, the notes files where the form needs them, and the expected
   tracefile. The sample has branches, a loop, a header shared by two files,
   an uncalled function, templates, virtual destructors, an exception, and
   two data files with the same base name in different directories. Tests
   parse the raw output and compare by the rule in section 1.
2. **Where expected tracefiles come from.** One script regenerates every
   fixture: it builds the sample inside each compiler's image, copies the
   data and that image's gcov binary out, and runs the dev VM's lcov 2.0
   against that gcov as the reference. Every expected file is therefore
   lcov 2.0's, old compilers included.
3. **Live differential test on the dev VM**, in the integration lane: build
   the sample with each installed GCC and clang, capture with otto and with
   lcov 2.0, compare by the rule. It also captures a staged product whose
   sources have been moved away.
4. **Old meets new.** A capture stored from lcov's tracefile and a new
   capture of the same data merge with no branch counted twice (JSON and
   intermediate forms; classic text is excluded, see "What users lose").
5. **Existing coverage end-to-end tests** (products, hierarchical, kernel
   modules on both toolchains, embedded) pass with one edit: the clang
   kernel-module helper stops writing `lcov_args`, and must pass without it.
6. **Failures:** stamp mismatch, wrong-version gcov, a data file gcov
   skipped while exiting 0, unparseable output, and the empty classic-text
   case each raise the class in section 7.
7. **Breaking surface:** a lab file and a settings file carrying `lcov` or
   `lcov_args` fail to load naming the field; an older coverage directory's
   metadata with those keys still reports.

## Constraints

- Python 3.10 floor. No new dependency. No threads with asyncio.
- gcov's JSON may arrive gzip-compressed in a file (`.gcov.json.gz`) when
  `--stdout` is not offered; the standard library reads it.
- A capture of a kernel module can hold hundreds of data files. For the
  forms that need one process per file this is the same number of gcov
  runs lcov makes today.

## Left to the builder

- Module and function names beyond those given here.
- How many data files go to one JSON process, and the exact gcov argument
  list per form, within the rule of section 1.
- How the local process is run, within section 3 and the project rule
  against a second site for one decision.
- How fixtures are laid out on disk and how the regeneration script is
  invoked.

## Rollout

One pull request: this spec, then one commit for #1767 marked breaking, with
a footer telling users to delete `lcov` and `lcov_args` from lab and
settings files. Release notes for 0.22.0 name the removed settings and the
items under "What users lose".
