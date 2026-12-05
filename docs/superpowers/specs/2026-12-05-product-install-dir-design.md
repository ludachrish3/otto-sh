# `install_dir` for products and dev tools: the staged file moves to its install directory (#1647)

Status: approved by Chris, 2026-12-05. **Chris** marks the
maintainer's rulings (conversation of 2026-12-05); **call** marks the author's.

## Intent

A product's or dev tool's file ends up where the system expects it, not in a
staging directory, without the project writing a `mv` into its install
command. A `shell` or `kmod` product or dev tool may name an `install_dir`
(dev tools are the same thing as products, in another category: **Chris**). otto delivers the file to
`stage_dir` as today, then moves it to `install_dir`. With no `install_dir` the
file stays in `stage_dir`.

```toml
[[products]]
name = "agent"
kind = "shell"
artifact = "build/agent"
stage_dir = "/tmp/stage"
install_dir = "/usr/local/bin"      # agent ends up at /usr/local/bin/agent

[[products]]
name = "wordcount"
kind = "kmod"
artifact = "module/wordcount.ko"
install_dir = "/lib/modules/extra"  # insmod /lib/modules/extra/wordcount.ko; the .ko stays
```

## Goals

1. **The key.** `install_dir = "<absolute path>"` on a `[[products]]` or
   `[[dev_tools]]` entry of kind `shell` or `kmod` (the `kmodcov` tool
   included), or a `class =` entry whose class subclasses one of their kind
   classes (`ShellProduct`, `KmodProduct`, `ShellTool`, `KmodTool`)
   (**Chris**: shell and kmod; tools like products). Optional; unset keeps
   the file in `stage_dir`. Everything below holds for both categories.
2. **Staging is deliver, then move** (**Chris**: approach A). The stage step
   puts the artifact in `stage_dir` (as today), then, when `install_dir` is
   set, moves it to `install_dir/<artifact basename>`. Both halves are one
   stage step, in the stage layer of #1612: every host stages and moves every
   pending product before any install wave runs.
3. **`kmod` stages like `shell`** (**Chris**: "both shell and kmod products are
   delivered in the stage_dir"). `KmodProduct.stage` stops being a no-op: it
   is the shared stage step. `KmodProduct.install` runs `insmod` on the file at
   its final place (`install_dir` when set, else `stage_dir`) and does not copy
   it again.
4. **The `.ko` is never deleted after `insmod`** (**Chris**, both with and
   without `install_dir`). Today the kind removes it (`rm -f`) after
   `insmod`; it no longer does. The same holds for the `otto_kmodcov.ko`
   coverage library, which a `coverage = "module"` kmod product loads first
   (**Chris**), and so for every `kmod` dev tool: `KmodTool`
   (`kmod_tool_kind.py`, which `KmodcovTool` subclasses) stages and keeps its
   `.ko` exactly as the `kmod` product does (**Chris**: tools are products in
   another category).
5. **Privilege** (**Chris**, taking the author's pick). The move, and the
   `mkdir -p` that makes a missing `install_dir`, run under `sudo` unless the
   session already acts as root: the rule `insmod` follows
   (`UnixHost._acts_as_root`). One rule for both kinds.
6. **One path for "where the file is".** `staged_path(item, host)` returns
   the file's final place: `install_dir/<basename>` when set, else
   `stage_dir/<basename>` (**call**). The shell kind's commands, the kmod
   install, a subclass's own `install`, cleanup and the preview all read it,
   so they cannot disagree.
7. **Replace on re-install** (**call**). The move overwrites a file of the
   same name already at `install_dir` (`mv -f`), as staging overwrites in
   `stage_dir` today.
8. **Cleanup removes the file from where it ended up** ("cleanup owns all
   traces"; uninstall only unloads). `otto run cleanup` removes
   `install_dir/<basename>` (or `stage_dir/<basename>` with no install_dir),
   with goal 5's privilege when the file is in `install_dir`. It never removes
   the `install_dir` directory itself, even when empty: `/usr/local/bin` is
   not otto's (**call**). A declared `stage_dir` left empty is still removed
   as today. `uninstall` of a kmod product runs `rmmod` and leaves the `.ko`.
9. **Lab-load validation** (**call**, mirroring `stage_dir` and
   `install_order`):
   - a relative `install_dir` fails the lab load, naming the entry;
   - `install_dir` on any other kind (`docker_image`, `embedded`,
     `docker_compose`, a factory-only kind) fails the lab load, naming the
     kind and the two kinds that take it;
   - two products on one host whose files would end at the same final path
     fail the lab load. The check compares final paths (`install_dir/<f>`,
     or `stage_dir/<f>` with no `install_dir`), so a product moved onto
     another's staged file is caught too; today's `stage_dir` check stays
     as well (**call**).
10. **Preview.** `otto -n run install` shows the move under
    `stage (every wave)`, after the `PUT` lines: `sudo mkdir -p <install_dir>`
    (when the host creates directories) and `sudo mv -f <stage>/<f>
    <install_dir>/` (no `sudo` on a root session). A kmod product's preview
    shows its `PUT` under the stage step and `insmod <final path>` under its
    wave, with no `rm -f`. Cleanup's preview names the final path.
11. **Listing.** `otto --list-products` and `--list-tools` (lab view) show an
    `install dir` column after `stage dir`, empty when unset; the declared
    view shows the declared value.
12. **Docs.** The key's reference in `configuration/declared-products-tools.md`
    (with the kinds that take it and the privilege rule), the kmod kind's
    section (stages first, keeps its `.ko`), the products guide, the
    `--list-products` section, and the dry-run page's stage-step lines.

13. **Same directory** (**call**). When `install_dir` resolves to the same
    directory as `stage_dir`, the move is skipped (`mv` of a file onto itself
    fails).
14. **A subclass that replaces `stage`** (**call**). The move lives in the
    kind's `stage`, so a subclass that replaces `stage` without calling
    `super().stage()` gets no move, while `staged_path` still names
    `install_dir`. This is today's `stage_dir` contract; `plan_of` already
    notes a replaced `stage`, and the docs say the class must put the file
    where `staged_path` says.

15. **`otto host <id> load --delete`** (**Chris**). `UnixHost.load` (the verb
    that copies a `.ko` and runs `insmod` on it by hand) takes a `delete`
    option, `--delete` on the command line, default `False`: the `.ko` stays
    where it was copied, as a declared module's does. `--delete` removes it
    after `insmod`, today's behaviour. A hand-loaded `.ko` has no
    declaration, so `otto run cleanup` never removes it; `--delete` is how to
    leave nothing behind. `EmbeddedHost.load` leaves no file and takes no
    such option.

## Non-goals

- `install_order` on dev tools: they still install one after another, with
  no waves (**Chris**, #1612).
- A `sudo` switch or per-product privilege setting: one fixed rule (goal 5).
- Moving files for kinds that leave no file (`docker_image`'s tarball is
  removed after `docker load`; `embedded` loads straight into the runtime;
  `docker_compose` stages nothing).
- `modprobe`/`depmod` integration: `install_dir` is only where the `.ko` lives.

## Approaches

- **A. The move is part of the stage step (chosen, Chris).** One shared
  helper (`stage_artifact`, `src/otto/host/product.py` ~1550) delivers and
  moves, for both kinds. Every file is in place before any wave installs;
  "staged" means "in its final place". Cost: a file lands in `install_dir`
  shortly before its own wave installs it.
- **B. The move opens each product's install step.** The file waits in
  `stage_dir` until its wave. Cost: each kind's install moves the file itself
  (two copies of one decision), and "staged" stops meaning "in place".

## Compatibility (judged against 0.20.0)

- A project that sets no `install_dir` behaves as before, except goal 4: a
  `kmod` product's or `kmod` dev tool's `.ko` (`otto_kmodcov.ko` included)
  now stays in `stage_dir` after install (it used to be
  removed). Nothing a user wrote stops working, so the commit is not `!`; the
  release note says it, and that `otto run cleanup` removes the file
  (**call**).
- A `kmod` product now stages in the stage layer, before the waves, instead of
  inside its install. Visible in `-n` output only.
- `otto host <id> load` now keeps the `.ko` unless `--delete` is given
  (goal 15). A script that ran it keeps working; it leaves a file it used to
  remove. Release note, not `!` (**call**). `Host.load(delete=...)` is a new
  keyword, so the API snapshot grows by one parameter.
- The docs warn: a file already at `install_dir/<basename>` before otto ran
  (a system copy of `agent`, say) is replaced by install (goal 7) and removed
  by `otto run cleanup` (goal 8), since otto keeps no record of what was there.

## How it works today (for the builder)

- `stage_artifact` (`product.py` ~1550): resolves `stage_dir`, `ensure_stage_dir`,
  `host.put`. Shared by shell products, shell dev tools and `docker_image`.
- `staged_path` (`product.py` ~380): `stage_dir/<basename>`; used by
  `docker_image`, cleanup (`staged_files.staged_paths`) and subclasses.
- `shell_plan` (`product.py` ~1645) and `stage_lines` write the preview's
  stage lines.
- `KmodProduct` (`kmod_kind.py`): `stage` is a no-op; `install` makes the
  stage dir and calls `UnixHost.load` (`unix_host.py` ~1390), which puts,
  `insmod`s (sudo unless root) and `rm -f`s. `otto host <id> load` is the
  same method (goal 15 changes its default). The product and the `kmod` dev
  tools stop calling the whole of `load` and call its `insmod` half, so all
  three share that one function rather than each spelling `insmod`. `KmodTool.stage` is a no-op today like the product's;
  it becomes the shared stage step too.
- Cleanup (`staged_files.py`): one `rm -f` script per host, unelevated except
  on container hosts, then `rmdir` of declared stage dirs if empty.

## Left to the builder

- The helper's exact split (`stage_artifact` growing an install-dir half, or a
  `move_to_install_dir` beside it), and how cleanup elevates only the
  install-dir paths.
- Where the "which kinds take it" check lives (the entry spec's validator,
  like `install_order`'s seam check, or the kind class's `from_entry`).
- Tests: the move and its privilege on both kinds, the never-delete kmod
  install, the refusals, the collision, cleanup's path and privilege, the
  preview lines, the listing column, and a bed test that installs a shell and
  a kmod product with `install_dir` and finds them there.
