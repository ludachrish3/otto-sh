# `probe` measures live, and says where the lab data is wrong

Issue: #2276 (milestone 0.24.0). Status: design, for approval.

## Why

`otto host <id> probe` exists to find out what a device really is, so a lab entry
can be pinned to match. Today it reads a value the entry pins as `source: declared`
and never asks the device about it (`Userland._resolve_once`,
`src/otto/host/userland.py:943-996`). `command_frame`, `sudo_form` and the netcat
strategies in `nc_options` work the same way.

Lab templating made that a trap. A template can stamp one host's pins onto hosts
it doesn't fit, for example `elevation: sudo` and `command_frame: bash` on a BusyBox
device. Probing that host repeats the template back. The one command meant to
check a host against its lab data can't see the misconfiguration.

## Goals

1. `probe` measures every capability it can, declared or not. A declared value
   never stands in for a measurement in `probe`'s output.
2. Wherever a declaration and a measurement disagree, `probe` logs one warning per
   attribute, naming the host, the attribute, the declared value and the measured value.
3. An attribute otto could not measure is not a contradiction, even when it is
   declared. It is reported as not measured, with its declared value.
4. Any contradiction makes `probe` return `Status.Unstable`, so it exits with **3**
   (Chris's ruling, 2026-12-20). No contradiction exits 0 as today. The `Error` and
   dry-run (`Skipped`) paths keep their codes.
5. The pin follows the measurement: pasting it fixes the entry.
6. Every pasteable block `probe` prints is valid JSON members for a `lab.json` host
   entry. Today the survey's pin prints `valid_terms = ["ssh"]`
   (`src/otto/host/survey/report.py:230-232`).

## Non-goals

- **Ordinary commands keep trusting pins.** Every other command still resolves
  through the host's own resolver, where a declaration wins and is never asked
  about. Only `probe` measures declared values.
- **`--dry-run --probe` is unchanged.** It is a reachability check (`src/otto/cli/probe.py`).
- **Hosts with no resolver.** `LocalHost`, `DockerContainerHost` and `EmbeddedHost`
  keep their "nothing to probe" report for capabilities. Their protocol survey
  still runs, though, and its contradictions count. A dead declared console on an
  embedded device exits 3.
- **`probe` doesn't write anything.** It never edits lab data and persists nothing.

## Anti-goals

- A `probe` that changes what the rest of the same command, or any later command,
  does with the host's declared values.
- A second way of asking the device about a capability beside the real
  resolution round (AGENTS.md, ONE DECISION, ONE PLACE).
- A warning for a value otto never measured. "I couldn't ask" is not "the lab is wrong".

## Approaches

1. **A throwaway resolver with nothing declared (chosen by Chris).** `probe` builds
   a second `Userland` with empty `UserlandOptions` and no declared
   `command_frame`, so the existing round asks the device everything. The host's
   own resolver is untouched. `probe` compares the two answers field by field.
   - Its cost is one full measuring round, even on a fully pinned host, which is
     the point of the feature.
2. **A `trust_declared=False` switch on the existing resolver.** This was rejected:
   - It puts a flag into every site that applies "declared wins": three loops,
     `sudo_form` and `command_frame`.
   - It changes the host's settled answers mid-command.
3. **A separate "verify" pass that asks only declared names.** This was rejected
   because it restates how each capability is asked, beside the real round.

## Design

### Measuring

- **The measuring resolver.** `UserlandHost` gets a way to build its resolver with
  no declarations: the same construction as `_userland()` (the run callable,
  `line_turn`), but with `UserlandOptions()` and `command_frame=None`.
  - This is one construction with the declarations as its parameter, not a copy.
    `_userland()` keeps its caching; the measuring one is built fresh per `probe`
    call and never stored on the host.
- **The round.** `probe` awaits `resolve()` on the measuring resolver. Then it measures
  `sudo_form` through the existing `_probe_sudo_form(user)` path, against the
  measuring resolver.
- **The protocol survey** already measures terms, transfers and ports live.
  - Its netcat ladders skip a strategy that `nc_options` declares
    (`nc_strategy_lines`, "declared in nc_options, so it was not measured").
  - Under `probe`, the survey measures every ladder, declared or not, the same way
    the userland round now ignores declarations. The declared rung is kept, but
    only for the comparison.
- **The session's framing is not overridden.** The session `probe` opens is still
  framed by the host's declared `command_frame`; the throwaway resolver doesn't
  change that.
  - If that declaration is wrong, for example `bash` on a BusyBox `ash`, measuring
    may get no answer.
  - Then those attributes are "not measured". The report adds a line saying that
    the declared `command_frame` frames the session and may be why: "check it
    first".
  - When the shell itself is measured and differs, that is an ordinary
    contradiction on `command_frame`.

### Comparing

There is one comparison function, a pure data check that is easy to test. It
takes the declarations and the measurements and returns a list of
`Contradiction(attribute, declared, measured)`, in a stable order. Its sources are:

- **Userland:**
  - every key of `userland_options`, plus `command_frame`;
  - `sudo_form` when it is declared and was measured for the probing login.

  A key counts only when it is declared and **settled** on the measuring resolver
  (`is_settled`; `sudo_form_settled` for the sudo form). A value only assumed or
  left unmeasured never counts.
- **Survey:**
  - a declared protocol the drift table reports as `declared-but-dead`, unless it
    works on another port;
  - a declared port that differs from the one port the protocol was found working
    on, with the attribute `<proto>_options.port`;
  - a declared netcat strategy whose ladder measured a different rung.

  `working-but-undeclared` is **not** a contradiction, because nothing was declared.

**A contradiction is a declared value that the measurement shows can't work on this
host** (Chris's ruling, 2026-12-20). "The probe would have picked something else"
isn't a contradiction.

**Every `userland_options` key is checked on its own** (Chris, 2026-12-20).

- **What gets checked.** `probe` verifies each declared key individually against
  the device: `elevation`, `sudo_form`, `base64_flag`, `stat_size`, `checksum`,
  `timeout_style`, and every `applet_<name>`, plus `command_frame`. A declared
  value is tried *as declared*; it isn't inferred from whatever the probe would
  have preferred.
- **Each key gets its own verdict.** It's one of:
  - **verified:** the declared value holds on this host;
  - **contradicted:** it doesn't, with the measured value beside it;
  - **could not check:** with the reason, such as no answer within the budget,
    a sudo password refused, or a frame the probe can't judge.
- **One row and one warning per key.** The table shows one row per key with its
  verdict, and each contradiction gets its own warning. Keys are never batched
  into one sentence.
- **No key is skipped.** A test walks every field of `UserlandOptions` and fails
  if any field has no verification rule. A key added later can't silently go
  unchecked.
- **Declared `absent` is a claim too.** `absent` on a tool (`stat_size`,
  `checksum`, `timeout_style`, or `applet_<name>`) means "this host lacks it".
  When the host has the tool, that's a **contradiction**. A BusyBox template
  stamped onto a GNU host shows up this way.

Each capability has a small rule that answers one question: does the declared
value hold, given what was measured? The rules live together in one table, beside
the capability list (`_UNASKABLE_DEFAULTS`), so a new capability can't be added
without one.

- **`elevation`.** A contradiction when the declared tool is absent on the host:
  `sudo` declared and no sudo, `su` declared and no su, or `none` declared on a
  session that isn't root and has a tool otto would need. A declared `su` on a host
  that has both tools is fine.
- **`command_frame`.** A contradiction only when the declared frame is one of the
  shells the probe can tell apart (`bash`, `ash`) and the measured shell is the
  other one. A custom or registered frame the probe can't judge is reported as
  not measured.
- **Applet capabilities (`applet_<name>`).** A contradiction either way: `present`
  declared but measured absent, or `absent` declared but measured present.
- **Flag spellings (`base64_flag`, `stat_size`, `timeout_style`, `checksum`, …).** A
  contradiction when the declared spelling or tool fails on the host. Two
  spellings that both work are no contradiction.
  - Where the current probe records only the first form that worked, the builder
    extends it to also try the declared form. The probe is only ever asked about
    that one declared value, and the round's budget bounds it.
  - Where the declared form can't be tried this round (no answer, out of budget),
    the key's verdict is "could not check", with the reason. It's never silently
    dropped.
- **`sudo_form`.** It is asked only when the **measured** elevation is `sudo`; it is
  a contradiction when sudo refuses the declared form.
  - The question goes through the measuring resolver: `_probe_sudo_form` and
    `_prepare_exec_elevation` (`privilege.py:490-534`) take the resolver to use
    instead of reading the host's cached one.
  - A declared `elevation: none` must not raise out of `probe`.
  - The password-sending `sudo -l` is asked even when `sudo_form` is pinned, since
    measuring the pin is the point of the change.
- **Netcat strategies (`nc_options`).** A declared strategy is a contradiction
  only when that strategy itself fails on the device.
  - The survey runs the declared rung first, then the ladder as today. A ladder
    that stops at a different first working rung proves nothing about the
    declared one.
  - `custom` is not a rung, so it is not measured.
  - Under `--user`, strategies are measured as another login and contradict
    nothing; they are reported as not measured for the host.
- **Protocols.** A protocol the lab declares is contradicted when it is
  `declared-but-dead`, unless the survey found it working on another port.
- **Ports.** Only a port the entry **writes** (`<proto>_options.port`,
  `snmp.port`) is declared. A default port the entry merely inherits is not.
  When the protocol was found working on exactly one other port, that is a
  contradiction. A protocol on a non-default port that the entry never declared
  is the port's version of `working-but-undeclared`: it's shown in the drift
  table, with no warning.

**The table still shows the probe's preferred answer.** It shows every value the
probe measured, and also marks a declared value that differs without
contradicting. The pin keeps a declared value that works, as written, so pasting
never swaps a working choice for the probe's preference.

**One measuring resolver for the whole `probe`.** The survey's `scp`/`nc` rows, the
netcat ladders' gate and its elevation read the measuring resolver, not
`host.userland()` (`engine.py:1067-1251`). The device is asked once, and both halves
of the report agree. The host's own cached resolver is not resolved by `probe` at
all.

### Reporting

- **The userland table** gains a `declared` column next to the value. Its rows:
  - **Measured value:** `source` reads `probed`, and the `declared` column shows the
    pin or `—`.
  - **Contradiction:** the row is marked so it stands out, for example
    `source: differs`. The exact rendering is the builder's call, kept consistent
    with the drift table's style.
  - **Unmeasured:** `source` reads `assumed` or `unmeasured`, and the declared
    value is shown in the `declared` column.
- **The legend** says that `probe` measures declared values too.
- **Warnings.** `probe` logs one `WARNING` per contradiction through otto's logger,
  for example:
  `host dut1: elevation is declared "sudo" but measured "none"`.
  The warnings reach the console and the run's logs like any other warning.
- **The closing line.** When any contradiction was found, the report ends with one
  line naming how many there were and that the command exits 3.

### The pin

- **One block for the whole host.** `probe` prints one pasteable block: JSON members
  separated by commas, ready to paste into the host's `lab.json` entry. Its
  members, in this order:
  - `"command_frame": ...`
  - `"userland_options": {...}`
  - `"valid_terms": [...]` and `"valid_transfers": [...]`, when they differ from the
    entry, as today
  - each `"<proto>_options": {...}` or `"snmp": {...}` fragment

  The separate userland and survey pins it replaces go away.
- **What goes in.** Values come from the measuring resolver and the survey.
  - **Contradicted:** the measured value replaces the declared one.
  - **Declared and working:** the declared value stays as written.
  - **Declared but not measured:** the declared value is kept. Nothing contradicts
    it, and pasting a `userland_options` object replaces the entry's object as a
    whole, so dropping it would silently unpin it. (Design call; see below.)
  - **Assumed:** stays out, as today. A guess is never offered as a pin.
- **The parse rule.** A test parses the block as `json.loads("{" + block + "}")`.
  No section may print another syntax.

### Exit status

- **The status.** `UserlandHost.probe` returns `Status.Unstable` when the contradiction
  list is non-empty and `Status.Success` otherwise.
- **The docstring.** Its paragraph "Ok in every arm, deliberately" is rewritten.
  - The reasoning still holds for a partial or no-resolver report: those still
    exit 0.
  - A contradiction is different: it is a fact about the lab data that a sweep
    *should* surface.
- **The docs.** `docs/cli/exit-codes.md` gains a note that `probe` uses 3 for "lab
  data contradicts the device", with a link to the userland page.

## Docs to change

- **`docs/cli/host/capabilities/userland.md`:**
  - the new table;
  - the sources, including the new `declared` column;
  - the warnings;
  - the combined pin;
  - exit 3.
- **`docs/cli/host/capabilities/protocols.md`:**
  - the pin is now members of the one block;
  - declared netcat strategies are measured and compared under `probe`;
  - the drift table's `declared-but-dead` rows also count toward exit 3.
- **`docs/cli/host/index.md`:** the `probe` row mentions the comparison.
- **`docs/cli/exit-codes.md`:** see Exit status.
- **Release notes for 0.24.0:**
  - `probe` now measures pinned values;
  - it exits 3 on a contradiction;
  - the pin's format changes (`valid_terms = [...]` is gone).

## Tests (the behaviour to pin)

- **A contradicted declaration, through the real `probe` command:** a faked device
  answers `elevation: none` and a different shell for a host that pins
  `elevation: sudo` and `command_frame: bash`. Expect:
  - the measured values in the table;
  - one warning per attribute;
  - a pin carrying the measured values;
  - exit 3.
- **An unmeasurable declaration:** a pinned value the device can't answer is
  reported unmeasured, gets no warning, stays in the pin, and the run exits 0.
- **Agreement:** a fully pinned host whose device agrees exits 0, warns nothing,
  and still spent a measuring round. That round is the proof that `probe` asks
  even when everything is declared.
- **A working choice is no contradiction:** declared `elevation: su` on a host with
  both sudo and su, a custom
  `command_frame`, and a declared netcat strategy that works but isn't the ladder's
  first. Each exits 0 with no warning.
- **Every key individually:** a host that pins every `userland_options` key gets
  one verdict row per key. A key the faked device contradicts warns alone; a
  declared `absent` tool the device has is contradicted. A guard test fails when
  a `UserlandOptions` field has no verification rule.
- **A pinned `elevation: none`** on a host that needs sudo yields a contradiction,
  not an exception.
- **No leak:** after `probe`, the host's own resolver still answers the declared
  values, so later commands are unaffected.
- **Survey contradictions:** a declared-but-dead protocol, a moved port, and a
  declared netcat strategy that measures differently each yield one warning and
  exit 3. A working-but-undeclared protocol does not.
- **The JSON block:** every printed pin parses with
  `json.loads("{" + block + "}")`.
- **Existing tests** that assert `source: declared` rows or the old pin shape are
  updated to the new contract, not deleted.

## Left to the builder

- Names, apart from `Contradiction`, which is a suggestion.
- The exact table layout and marker.
- Warning wording within the shape above.
- Where the comparison lives. It must be one function, and the userland and
  survey contradictions must meet in one list before the status is decided.

## Calls made in this design (for Chris to check)

- **Unmeasured declared values stay in the pin.** Otherwise pasting the pin would
  silently unpin them.
- **One combined pin block** replaces the two separate ones.
- **Netcat strategies count too.** Declared strategies in `nc_options` are tried
  themselves under `probe` and count only when they fail. `custom` and `--user`
  measurements are not measured for the host.
- **Ports count only when written.** A declared port is one the entry writes. An
  inherited default never contradicts.
- **`sudo -l` runs on a pinned host.** `probe` asks sudo's form even when it is
  pinned, but only when the measured elevation is `sudo`.
- **One measuring resolver.** It serves the capability round and the survey, so the
  device is asked once.
- **The pin keeps working declared choices.** A declared value that works stays in
  the pin as written, even where the probe would have picked another.
- **No-resolver hosts.** Their survey contradictions count (exit 3).
