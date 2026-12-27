---
name: otto-labs
description: "Describe hosts and labs for otto: a lab.json or lab.jsonnet file, its labs table, elements and host entries (ip, os_type, creds, hop), the [[lab.sources]] entry that reads them, and checking a host with `otto lab show` and `otto host <id> probe`. Use when the user adds a device, a lab or a jump host, or otto says a lab is not declared or a host id is unknown. Not for the rest of .otto/settings.toml or OTTOPATH (otto-projects), instructions (otto-instructions) or tests (otto-tests)."
metadata:
  generator: otto
  otto_version: "0.23.0"
---

# Describing hosts and labs

otto drives a lab of hosts (Linux machines, embedded boards, containers, and the
built-in `local` host, the machine otto runs on) from async Python. A project adds
its own `otto run` instructions, `otto test` suites and lab files, declared in its
`.otto/settings.toml`.

## Before anything works

These four rules break every job first. Check them before anything else.

1. **otto finds a project only through `OTTOPATH`**, never the current directory.
   Without it every command that needs the project stops:

```text
$ env -u OTTOPATH otto lab list
error: no otto project found: OTTOPATH is unset and /tmp/otto-gs is not a project root (otto finds projects only through OTTOPATH, never the current directory); set OTTOPATH to your project root, the directory holding .otto/settings.toml
```

   Fix: `export OTTOPATH=/abs/path/to/project` (the directory holding `.otto/`).

2. **Global options go before the verb**: `otto --lab bench -n run acme-disk`, never
   `otto run acme-disk --lab bench`. `--lab`/`-l` (or `OTTO_LAB`), `-n` (dry run) and
   `--log-level` belong to `otto` itself; the verb's own flags come after its name.
   Host commands and their output are kept off the console (they are in the run's
   `verbose.log`); `--show-commands` puts them back.

3. **Only `init` modules register.** At startup otto adds each `libs` directory to
   `sys.path` and imports each module named in `init`. An `@instruction` or an
   `@otto.options` class anywhere else (a test file, a `conftest.py`, a module no
   `init` module imports) registers nothing.

4. **A lab comes from a `[[lab.sources]]` entry** in `.otto/settings.toml`. If the
   file has a `[project]` table, its `lab_patterns` (regexes, whole-name match) must
   match the lab's name, or the project sits that lab out: its instructions and
   tests disappear.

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

## The common path, step by step

The example project is `acme`; its lab `bench` holds one device, `devbox`, beside
the built-in `local` host. In the user's project, `otto lab list` shows its labs
and `otto lab show <lab> --depth 1` its hosts; read its lab files before editing.

### 1. Where the lab data comes from

An entry with a `backend` declares a source in the project itself. Here it is
the built-in `json` backend reading the lab files committed beside the code,
which is what `otto init` scaffolds by default:

```toml
name = "my_project"
version = "1.0.0"

[[lab.sources]]
backend = "json"
paths = ["lab_data"]
```

Add only the `[[lab.sources]]` table to the project's existing `.otto/settings.toml`;
`name` and `version` are already there. `paths` lists directories (each searched
for `lab.json`), `.json` files or globs, relative to the project root. Several
entries are all read, in order; a later one replaces an earlier one's element of
the same name.

### 2. The lab file, `lab_data/lab.json`

One lab, one element, one host:

```json
{
    "labs": {"bench": {}},
    "elements": [
        {
            "name": "devbox",
            "labs": ["bench"],
            "hosts": [
                {
                    "ip": "10.0.0.5",
                    "os_type": "unix",
                    "creds": [{"login": "dev", "password": "secret"}]
                }
            ]
        }
    ]
}
```

A lab exists only once the top-level `labs` table names it: here `"bench": {}`. An
**element** (one piece of equipment: a box, a chassis, a VM) joins labs through its
own `labs` list, regexes matched against the whole lab name (`"bench"` joins
`bench` only; `"bench.*"` joins `bench2` too), and every host of the element is in
those labs. Hosts are listed only inside an element's `hosts`. A host entry has no
`id` field: its id is the element's name, here `devbox`.

`otto lab show bench --depth 1` lists `devbox` beside `local`, and
`otto lab show bench` shows each host's address and transports. Then, for a
Unix host, probe it and paste the pin it prints into its entry (step 5):
`otto --lab bench host devbox probe`.

An element with several hosts sets a `board` (and optionally a `slot`) on each, and
the id joins them: element `test1`, board `bb`, slot `0` is `test1-bb-0`. Names are
slugged: lower case, every run of other characters one `-`.

**Mistake: the old shape, hosts in a top-level `hosts` array.** Every command that
loads the lab refuses it:

```text
$ env OTTOPATH=/tmp/otto-gs/skills-old-hosts otto lab show bench --depth 1
error: Lab file '/tmp/otto-gs/skills-old-hosts/lab_data/lab.json': top-level 'hosts' has moved:
```

Fix: one element per device under `elements`, its `labs` on the element.

**Mistake: a lab no `labs` table declares.** `otto lab show nope` says
`Lab 'nope' is not declared by any configured source`. Add it to `labs`, and make
the element's `labs` list match it.

### 3. The host's fields

`ip`, `os_type` (`"unix"` for a Linux or BSD machine; the default) and `creds`, a
list of `{"login": ..., "password": ...}` tried in order, are the usual three. The
full list, with types, is in `.otto/schemas/unix-host.schema.json` after
`otto init --schemas`, or in the source pointer below.

**A host on another SSH port** (any port but 22) sets it in `ssh_options`, or
`probe` and every command fail to connect. An element `sshbox` on port 2222, as
another entry in `elements`:

```json
        {
            "name": "sshbox",
            "labs": ["bench"],
            "hosts": [
                {
                    "ip": "127.0.0.1",
                    "os_type": "unix",
                    "ssh_options": {"port": 2222},
                    "creds": [{"login": "dev", "password": "secret"}]
                }
            ]
        },
```

A host reached through a jump host names it in `"hop"`, the jump host's id. otto
tunnels through it for every connection to that host. Hops chain (a hop may have
its own `hop`), and a hop needs no entry in the lab's `links`. A board behind
`devbox`:

```json
        {
            "name": "board1",
            "labs": ["bench"],
            "hosts": [
                {
                    "ip": "192.168.7.2",
                    "os_type": "unix",
                    "hop": "devbox",
                    "creds": [{"login": "root", "password": "root"}]
                }
            ]
        }
```

`otto lab show bench` then shows the route, without connecting to anything:

```text
│ ├── board1  UnixHost                      │
│ │   ├── address: 192.168.7.2 (via devbox) │
│ │   └── transports: ssh, scp              │
```

### 4. Check what the lab holds

```text
$ otto lab show bench --depth 1
INFO     fleet of interest: 1 of 2 lab hosts (1 project(s), 0 excluded)
│ lab bench            │
│ ├── devbox  UnixHost │
│ └── local  LocalHost │
```

`otto lab list` lists, per project, the labs it applies to (needs no lab).
`otto lab show bench` prints each host's address and transports; `--graph` draws
each host under the host otto reaches it through.

**Mistake: a lab the project's `lab_patterns` do not match.** The project takes no
part in that lab: it is *inactive*. `otto lab list` leaves the lab out, the
project's tests are not collected, and its instructions are refused with a line
naming the patterns and offering `-l <a matching lab>` or `-I <project>`. Rename the
lab to match, or widen `lab_patterns` in `[project]` (regexes, whole-name match).

### 5. Probe and pin

Once the host answers, `otto --lab bench host devbox probe` prints each capability
it measured, then a pin to paste: JSON members such as `"command_frame": "bash"` and
`"userland_options": {...}`. Paste them into that host's entry in the lab file, then
probe again: each pasted value shows in the `declared` column as `verified`. A
declared value the host shows cannot work is `contradicted`: probe warns and exits
3, and its pin carries the measured value. Unpinned, every command that
needs the host's userland probes it again. A partial pin is normal: leave out what
the probe did not settle, and never fill a value in by hand. `local`, embedded and
container hosts need no pin.

**Mistake: reading a probe that could not connect as a result.** Its exit code does
not tell you: it exits 3 when the host refuses the ports and menus its entry
writes, as below, and 0 when they only time out or the entry inherits them. Don't
paste its pin, which drops what it could not reach. It connected when its term protocol's row (`ssh` by default) in the
protocols table reads `supported`, detail `login '<user>': session opened` (the
table may wrap it over two lines), and the values read `probed`. If it could not,
every value reads `assumed`, it says `Nothing settled, so otto offers no measured
value to pin`, and that row says why:

```text
│ protocol │ kind     │ port │ state      │ tier    │ vantage     │ detail                         │
│ ssh      │ term     │ 9    │ closed     │ login   │ controller  │ connection refused             │
```

Fix `ip`, `ssh_options.port`, `creds` or `hop`, and probe again.

### 6. More than one lab, and templates

`--lab bench+rig` loads both labs at once, their hosts combined.

When many labs share one shape, a `[[lab.sources]]` entry with
`backend = "jsonnet"` renders Jsonnet files into lab documents read like `lab.json`;
`otto lab render` prints what it renders. Hand-written `lab.json` is the default.

## Done when

- [ ] `otto lab list` lists the lab under the project.
- [ ] `otto lab show <lab> --depth 1` lists the host's id.
- [ ] `otto --lab <lab> host <id> probe` connects (its term protocol's row, `ssh`
      by default, reads `supported`), and its pin is pasted into the host's entry
      in the lab file.
- [ ] `otto lab show <lab>` shows the address you meant.

## Where to look in the source

The fields every host entry takes (`ip`, `creds`, `os_type`, `hop`, ...):
`grep -n "^class HostSpec(" <otto>/host/specs.py` then read about 60 lines

The fields a Unix host adds (`ssh_options`, `valid_terms`, `userland_options`, ...):
`grep -n "^class UnixHostSpec(" <otto>/host/specs.py` then read about 50 lines

The keys of `ssh_options` (`port`, ...):
`grep -n "^class SshOptionsSpec(" <otto>/host/option_specs.py` then read about 30 lines

The fields an element takes:
`grep -n "^class ElementSpec(" <otto>/models/lab.py` then read about 40 lines

Further reading: https://otto-sh.readthedocs.io/en/stable/configuration/lab-config.html
