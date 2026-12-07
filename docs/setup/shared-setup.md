# First lab and first command

*Tutorial.*

Scaffold a {term}`project`, put one {term}`host` in its {term}`lab` and run a
command on that host. If someone handed you a project that is already set up,
see {doc}`../use/joining` instead.

Every project starts here. You need otto installed ({doc}`../installation`)
and a machine you can reach over SSH to use as your first host. By the end of
this page you will have:

- a project directory with settings, an example lab, example tests and an
  example instruction;
- your shell set up to find the project;
- one real host in the lab, answering commands.

## Scaffold

`otto init` fills in a directory that already exists; it never creates one.
Make the project a git repository too, because coverage records which commit
a run measured.

```console
$ mkdir acme && cd acme && git init
$ otto init --all --name acme --path .
```

`otto init --all` scaffolds a runnable project (settings, an example lab
host, example {term}`tests <test>` and an example {term}`instruction`) and
prints the next steps:

```{literalinclude} ../examples/captures/init-all.txt
:language: text
```

The capture's paths are the docs build's; yours are in your own directory.
Its **Try it** commands work once `example_lab` has a real host, which the
next sections give it.

The files you will edit first:

| File | What it holds |
| --- | --- |
| `.otto/settings.toml` | the project's settings: its test directories, libraries, init modules and lab sources |
| `lab_data/lab.json` | the lab: its hosts and the {term}`elements <element>` they belong to |
| `tests/test_example.py`, `tests/conftest.py` | example tests and a shared fixture |
| `pylib/acme_instructions/__init__.py` | the {term}`init module`: options classes and instructions |

If your team already keeps its lab files in a shared lab repository, reference
it instead with `otto init --all --lab-source NAME=PATH`
({ref}`init-lab-source`); {ref}`choosing-where-a-lab-source-lives` says which
to pick. This page follows the scaffolded `lab_data` example.

{doc}`../cli/init` explains every scaffolded file and flag, and
{doc}`../configuration/settings` explains every key `settings.toml` accepts.

## Options

An {term}`options class` turns its fields into command-line flags. The
scaffold's init module, and each track's example project, declares four
options classes, one of each kind. A class's `verbs=` names the commands that
take its fields as flags:

| Kind | `verbs=` | The flags reach |
| --- | --- | --- |
| Every command that takes options | `otto.EVERY_VERB` | `otto test`, `otto run`, `otto host`, `otto cov`, and the rest |
| `otto test` | `["test"]` | every `otto test` run |
| Every instruction | `["run"]` | every `otto run <instruction>` |
| One instruction | `["run <name>"]` | `otto run <name>` alone |

The tracks' projects keep the classes in `pylib/<package>/options.py`. Here is
the shell track's; its init module registers each class with the entries
above:

```{literalinclude} ../examples/quickstart-shell/pylib/quickstart_shell/options.py
:language: python
:caption: pylib/quickstart_shell/options.py
:start-after: "# doc: begin option-kinds"
:end-before: "# doc: end option-kinds"
```

In each track, the classes drive that track's own tools on its host: a
timeout or a module parameter for every command, a JSON result for every
instruction, a count of rounds for `otto test`, and an input for one
instruction. Each track page shows them at work: [shell](tracks/shell.md#options),
[kernel module](tracks/kmod.md#options), [embedded](tracks/embedded.md#options)
and [docker](tracks/docker.md#options).

{doc}`options-classes` explains how a test, an instruction or a product reads
the values.

## Tell your shell where the project is

```console
$ export OTTOPATH=$PWD
$ export OTTO_XDIR=$HOME/otto-runs
```

otto finds projects through `OTTOPATH`, never through the current directory,
so a command run from inside the project directory still needs it. `OTTOPATH`
lists project roots separated like `PATH`, so several projects can be active
together.

`OTTO_XDIR` is where otto writes each run's logs and artifacts. Without it,
runs land in `$OTTO_HOME/otto-xdir` (`~/.otto/otto-xdir`), outside every
project. The {ref}`invocation-output-directory` section explains the run
layout under `OTTO_XDIR`, and {ref}`enabling-tab-completion` makes both
exports permanent.

## One host, written inline

Replace `lab_data/lab.json` with one host in the scaffolded `example_lab`. Use
the address and credentials of a machine you can reach over SSH:

```json
{
  "labs": { "example_lab": {} },
  "elements": [
    {
      "name": "dut",
      "labs": ["example_lab"],
      "hosts": [
        { "ip": "192.0.2.10", "os_type": "unix",
          "creds": [{ "login": "admin", "password": "changeme" }] }
      ]
    }
  ]
}
```

- `labs` declares the labs this file defines; `example_lab` is the one the
  commands below name with `--lab`.
- Each entry in `elements` is a device. Its `labs` list says which labs it
  belongs to.
- Each entry in `hosts` is a way to reach the device: here an SSH login to a
  Unix machine.

The {term}`host's id <host id>` is its {term}`element`'s `name`, `dut`.

The scaffold also wrote an `[inventory]` and a `[creds]` table in
`.otto/settings.toml`, plus `lab_data/inventory.json` and
`lab_data/creds.json`. They serve hosts that *reference* an inventory instead
of carrying their own address. When every host is inline, as here, delete both
tables and both files, or scaffold with `otto init --all --inline-hosts`,
which writes neither file and leaves both tables commented out.
{doc}`../configuration/lab-config` documents every host field and the
referenced form.

(shared-setup-first-success)=
## First success

```console
$ otto --list-labs
$ otto --lab example_lab --list-hosts
$ otto --lab example_lab host dut exec 'uname -r'
$ otto --lab example_lab host dut probe
```

- `--list-labs` shows `example_lab`.
- `--list-hosts` needs `--lab`. It shows `dut` and `local`, the built-in host
  for the machine otto runs on.
- `exec` runs one command on the host and prints the host's kernel version:

  ```text
  INFO     @dut   | uname -r
  INFO     @dut > | 6.8.0-86-generic
  ```

  `@dut   |` is the command otto sent to `dut`, and `@dut > |` is what came
  back.
- `probe` asks the host what its userland offers and prints a pin to keep.

```{important}
**Then probe `dut` and paste the pin it prints into its entry in `lab.json`.**
Unpinned, each otto command that needs the host's userland probes it again,
which is slow on a BusyBox device. {doc}`../configuration/lab/probing-hosts`
shows what the pin looks like and where it goes.
```

If `exec` cannot connect, check the address and credentials in `lab.json`,
then that you can reach the machine with plain `ssh` from the same shell.

## Before you declare products

A {term}`product` is the software under test that otto puts on hosts. Once
`settings.toml` declares any `[[products]]` or `[[dev_tools]]`, it also needs a
`[project]` table saying which labs the project speaks for:

```toml
[project]
lab_patterns = ["example_lab"]
```

`lab_patterns` is required; `host_patterns` narrows the hosts and defaults to
every host in those labs. The hosts they admit also bound what
`otto monitor --live` watches and where coverage is collected
({ref}`project-scope-effects`). {ref}`project-scope` explains both fields, and
{ref}`project-scope-required` explains when the table is required.

## Next

- {doc}`tracks/shell`: a complete project, with two command-line tools, tests,
  three-tier coverage and a custom metric.
- {doc}`tracks/kmod`: a kernel module, with the module as a {term}`product`,
  an end-to-end test, a GoogleTest unit test of its logic, and optional
  three-tier coverage.
- {doc}`tracks/embedded`: a Zephyr extension, with its coverage runtime, an
  end-to-end test, a GoogleTest unit test of its logic, and three-tier
  coverage.
- {doc}`tracks/docker`: tools in containers, two in a compose service and one
  in an image of its own, with tests and three-tier coverage.
- {doc}`running-tests`: write and run a test.
- {doc}`defining-products-and-tools`: put your products on the host.
- {doc}`coverage`: measure what the tests exercised.
