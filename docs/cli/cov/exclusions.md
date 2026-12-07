# Exclusion rules

*Reference.*

Remove lines and branches from the measured coverage data, and learn how each
kind of rule is declared. To change the cutoffs that color a report instead,
see {doc}`thresholds`.

## What exclusion does

An excluded line is deleted from the merged data before any percentage is
computed, so it leaves the denominator everywhere at once: the file page, the
directory rollups, per-ticket coverage, `store.json` and the report's
headline number. In the report it renders grey, and grey always wins the row
color, even over a covered, stale or aging line ({ref}`coverage-colors`).

Rules apply after every source has been folded in (end-to-end captures, unit
counters, the committed manual store and `--tier` tracefiles), so one set of
rules covers all of them, whatever produced the data.

## The standard markers

lcov's `geninfo` honors the standard source markers itself, before otto reads
anything:

| Marker | Excludes |
| --- | --- |
| `LCOV_EXCL_LINE` | one line |
| `LCOV_EXCL_START` … `LCOV_EXCL_STOP` | a block |
| `LCOV_EXCL_BR_LINE` | the branches of one line; the line still counts |
| `LCOV_EXCL_BR_START` … `LCOV_EXCL_BR_STOP` | the branches of a block |

```c
void log_fatal(const char *msg)   /* LCOV_EXCL_START */
{
    fprintf(stderr, "fatal: %s\n", msg);
    abort();
}                                 /* LCOV_EXCL_STOP */

assert(buf != NULL);              /* LCOV_EXCL_BR_LINE */
```

otto **also applies these markers itself**, as two always-on rules, so the
marked lines are excluded even from data your own `geninfo` never saw, such
as a `.info` file produced by someone else's CI.

## Declare rules

Rules live in `[coverage.exclusions]` as an array of tables, each with a
`kind`:

```toml
[[coverage.exclusions.rules]]
kind = "marker"
name = "MYPROJ_NO_COV"   # family: _LINE / _START / _STOP

[[coverage.exclusions.rules]]
kind = "preprocessor"
macros = ["DEBUG_LOG", "TRACE_VERBOSE"]

[[coverage.exclusions.rules]]
kind = "preprocessor"
pattern = '#if 0'

[[coverage.exclusions.rules]]
kind = "path"
patterns = ["vendor/**", "**/*_generated.c"]

[[coverage.exclusions.rules]]
kind = "regex"
pattern = '\bassert\('
stat = "branch"
```

| Kind | Matches | Keys |
| --- | --- | --- |
| `marker` | a custom marker family in the source | `name` |
| `preprocessor` | a conditional-compilation arm | exactly one of `pattern` or `macros` |
| `path` | whole files, by glob | `patterns` |
| `regex` | any source line matching a regular expression | `pattern` |

Every kind also takes `stat` ({ref}`below <coverage-exclusion-stat>`).

Rules **add up**: a line any rule matches is excluded, and there is no
precedence between rules to reason about.

Patterns are Python `re` syntax. Write them as TOML **literal** strings
(single quotes), as above, so backslashes need no doubling. Every regular
expression is compiled when settings load: a bad one fails at once, naming the
rule and the regular-expression error, before any coverage work starts. An
unknown key is refused the same way; the older `[coverage.exclusions] markers`
list, for example, now fails with `Extra inputs are not permitted` and is
written as a `marker` rule.

(coverage-exclusion-stat)=
### `stat`: lines or branches

Every kind accepts `stat`, which defaults to `"line"`:

- `stat = "line"` deletes the line record outright; its branches go with it.
- `stat = "branch"` keeps the line and clears only its branches.

The branch form is for lines that genuinely run but carry an arm nothing can
take. `assert(x)` is the standard case: the line runs, but the failure arm
never does, so without a rule the file is short of branch coverage forever
with no way to say why.

A line excluded with `stat = "line"` covers any branch exclusion of the same
line: it is simply gone.

## `marker`

`name` is the family **base**, and otto derives the members the way lcov
derives its own:

| | `stat = "line"` | `stat = "branch"` |
| --- | --- | --- |
| single line | `{base}_LINE` | `{base}_BR_LINE` |
| block open | `{base}_START` | `{base}_BR_START` |
| block close | `{base}_STOP` | `{base}_BR_STOP` |

So `name = "MYPROJ_NO_COV"` recognizes `MYPROJ_NO_COV_LINE`,
`MYPROJ_NO_COV_START` and `MYPROJ_NO_COV_STOP`:

```c
dump_state(stderr);   /* MYPROJ_NO_COV_LINE */

/* MYPROJ_NO_COV_START */
static void selftest(void) { ... }
/* MYPROJ_NO_COV_STOP */
```

Custom markers get the block form for free, and the branch family comes from
the same base, declared as a second rule with `stat = "branch"`. The built-in
set is not a special case: `LCOV_EXCL` is exactly this rule at each `stat`.

```{note}
A marker is matched with its suffix. A comment reading `// MYPROJ_NO_COV`
alone matches nothing; write `// MYPROJ_NO_COV_LINE`.
```

`name` must be a non-empty token with no white space. Two bases can derive
the same token: `FOO` at `stat = "branch"` yields `FOO_BR_LINE`, and so does
`FOO_BR` at `stat = "line"`. One string cannot stand for two different stats,
so loading refuses any two families whose derived tokens overlap, naming
both. The built-in families are part of that check. The trap is
`LCOV_EXCL_BR` at `stat = "line"`, which derives exactly the tokens the
built-in *branch* family already owns.

## `preprocessor`

Excludes the arm whose own directive matches, from that directive to the next
one at the same nesting depth. Nested constructs inside a matched arm go with
it. A rule uses exactly one of two spellings:

**`pattern`** is a regular expression matched against the normalized logical
directive line: continuations joined, and the gap between `#` and the keyword
collapsed. So `#  ifdef  X` and a backslash-continued condition both read as
`#ifdef X …`. It is precise, and the right tool for `#if 0`:

```toml
[[coverage.exclusions.rules]]
kind = "preprocessor"
pattern = '^#if 0\b'
```

**`macros`** is a list of names. otto splits the condition into tokens and
tracks whether each name appears negated; the arm is excluded when a listed
macro appears **positively**:

```c
#if defined(A) && defined(DEBUG_LOG)    // positive       -> excluded
#if defined(A) && !defined(DEBUG_LOG)   // negated        -> kept
#ifndef DEBUG_LOG                       // negated        -> kept
#if DEBUG_LOG > 2                       // positive       -> excluded
#if !(A && !defined(DEBUG_LOG))         // double negated -> excluded
#elif defined(DEBUG_LOG)                // positive       -> excluded
#else                                   // no condition   -> never matches
```

otto does not evaluate the condition: a rule only names an arm. An arm the
preprocessor did not select has no coverage records at all, so naming it
removes nothing.

## `path`

Globs, matched against each file's path relative to the `[coverage]` project
root. Matching files are dropped whole and never opened.

```toml
[[coverage.exclusions.rules]]
kind = "path"
patterns = ["vendor/**", "**/*_generated.c", "/opt/sdk/**"]
```

| Glob | Matches |
| --- | --- |
| `**` | any number of directories, including none |
| `*` | anything within one path segment; never crosses a `/` |
| `?` | one character; never a `/` |

Patterns are anchored at both ends: `vendor/**` names everything under
`vendor/`, and `**/*_generated.c` names that suffix at any depth, the project
root included.

A glob that **starts with `/`** is matched against the file's absolute path
instead, like `/opt/sdk/**` above. That is the only way to name a file outside
the project root: a relative glob cannot match one, since it has no relative
path.

(coverage-exclude-third-party)=
### System and third-party headers

System headers need no rule: a capture drops every file outside the project
root and counts them in one INFO line, and the unit tier keeps only product
sources ({ref}`coverage-unit-filter`). Generated or downloaded code inside
the root needs none either: a capture skips every file with no committed
version at `HEAD`, such as a GoogleTest tree that CMake's `FetchContent`
unpacks under `build/_deps/`.

Third-party code you *commit* is different: a vendored library is project
source as far as a capture can tell, so name it:

```toml
[[coverage.exclusions.rules]]
kind = "path"
patterns = ["third_party/**"]
```

## `regex`

Matched against each raw source line; the general fallback when no other kind
fits. For example, to exclude defensive "unreachable" calls:

```toml
[[coverage.exclusions.rules]]
kind = "regex"
pattern = '\bUNREACHABLE\(\)'
```

## Limitations

Three limitations, none of them reported while the report runs, are worth
knowing before you write a rule.

**A mis-scoped rule is silent.** There is no per-rule count and no warning
when a rule matches nothing, so a misspelled macro name or a glob that
anchors wrong simply does nothing. Check a new rule by checking that the
numbers moved: the excluded count on the file or directory page is the
quickest read.

**`||` over-matches.** `#if defined(PROD) || defined(DEBUG_LOG)` excludes the
arm even when `PROD` is what made it live, because telling those cases apart
needs real evaluation. Use a `pattern` rule when you need to be exact about
which condition you are naming.

**An `#else` arm cannot be named.** It has no expression for `macros` to match
and no distinguishing text for `pattern`. This only matters when *both* arms
have records, which needs data merged from builds made with different flags.
That can happen, since `.info` files from different hosts do get merged. Work
around it with a source marker or a `path` rule.

## See also

- {doc}`thresholds`: the cutoffs that color the remaining percentages.
- {doc}`report`: how excluded lines look in the report.
- {doc}`store`: `excluded_lines` and `branch_excluded_lines` in `store.json`.
