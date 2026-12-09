otto drives a lab of hosts (Linux machines, embedded boards, containers, and the
built-in `local` host, the machine otto runs on) from async Python. A project adds
its own `otto run` instructions, `otto test` suites and lab files, declared in its
`.otto/settings.toml`.

## Before anything works

These four rules break every job first. Check them before anything else.

1. **otto finds a project only through `OTTOPATH`**, never the current directory.
   Without it every command that needs the project stops:

<!-- skill:fact preamble-ottopath -->
<!-- skill:capture skills-mistake-no-project -->

   Fix: `export OTTOPATH=/abs/path/to/project` (the directory holding `.otto/`).

<!-- skill:fact preamble-global-options -->
<!-- skill:derived docs/cli/global-options.md#global-options sha=277d18058618 -->
2. **Global options go before the verb**: `otto --lab bench -n run acme-disk`, never
   `otto run acme-disk --lab bench`. `--lab`/`-l` (or `OTTO_LAB`), `-n` (dry run) and
   `--log-level` belong to `otto` itself; the verb's own flags come after its name.
   Host commands and their output are kept off the console (they are in the run's
   `verbose.log`); `--show-commands` puts them back.
<!-- skill:end-derived -->

<!-- skill:fact preamble-init-registers -->
<!-- skill:derived docs/configuration/settings.md#what-happens-at-startup sha=34eb6ab58f43 -->
3. **Only `init` modules register.** At startup otto adds each `libs` directory to
   `sys.path` and imports each module named in `init`. An `@instruction` or an
   `@otto.options` class anywhere else (a test file, a `conftest.py`, a module no
   `init` module imports) registers nothing.
<!-- skill:end-derived -->

<!-- skill:fact preamble-lab-patterns -->
<!-- skill:derived docs/configuration/settings.md#field-reference sha=963f57cda392 -->
4. **A lab comes from a `[[lab.sources]]` entry** in `.otto/settings.toml`. If the
   file has a `[project]` table, its `lab_patterns` (regexes, whole-name match) must
   match the lab's name, or the project sits that lab out: its instructions and
   tests disappear.
<!-- skill:end-derived -->

## Where the reference is

Everything else is in the installed otto package. Find it with the project's own
interpreter, `<python>` from here on: the `python` beside `otto`, or beside the file
`otto` links to if it is a link (a uv tool or pipx install).

```bash
"$(dirname "$(readlink -f "$(command -v otto)")")/python" -c "import otto, pathlib; print(pathlib.Path(otto.__file__).parent)"
```

If the project runs otto as `uv run otto`, `<python>` is `uv run python`.

The directory it prints is `<otto>` in the source pointers at the end: each pointer
prints a line number; read about the stated number of lines from there, not the
whole file. `otto <verb> --help` lists every flag. `otto init --schemas` writes a JSON schema of
every field (`settings`, `lab`, `unix-host`, ...) into `.otto/schemas/`.

## The four otto skills

- `otto-instructions`: an `otto run` instruction, its options, its host calls.
- `otto-projects`: `.otto/settings.toml`, `OTTOPATH`, init modules, project scope.
- `otto-labs`: lab files, hosts, lab sources, reaching and probing a host.
- `otto-tests`: test modules, otto's fixtures, selecting and running tests, Hypothesis.
