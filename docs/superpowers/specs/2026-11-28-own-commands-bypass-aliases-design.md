# otto's own commands bypass the user's aliases (#1405)

**Status:** revision 5, 2026-11-28. Chris ruled the mechanism on 2026-11-28,
choosing it over a child shell per command, which cost 2.2 to 2.6 times the file
operations. OpenAI gpt-6.2-astra and Claude Fable 5.2 (on Claude Opus 5.5) proposed
it independently, then checked revisions 4 and 5. Every finding is applied, except
those listed as declined. Line numbers are at main edfa41ad3.

Revision 6, also 2026-11-28, brings the spec into line with the build: the
dispatcher and the stock test (§1), the measured chunks (§3), the exit status
(§4), the census and the function report (§5), and two more limits (§6).

"Measured" means piped, on this dev VM, with `env -i` and a temporary `HOME`:
bash 5.2, dash and BusyBox 1.36.1 sh, plus zsh, ksh93 and mksh in the consults
and reviews. Byte counts were rendered through otto's `render_payload` with the
wrapper simulated by hand. Revision 5 ran nothing, because the VM had 1051 MB
available, under the 1.5 GB floor. Its new figures are **hand-counted** from
revision 4's renders, which both reviews reproduced exactly. Nothing ran on a
device or a real terminal.

## The defect

The user's aliases change the commands otto writes.

- **Typed paths** (telnet, console, proxied, hooked, a work shell): an
  `alias rm='rm -i'` makes `host.rm()` keep the file and exit 0, on all six
  shells.
- **The pipe path** (ssh without a terminal): it runs the login shell
  `exec "${SHELL:-/bin/sh}" -l` (`process_stop.py:129`). Only bash turns aliases
  off when it is not interactive, so a `~/.profile` alias reaches dash, zsh,
  ksh, mksh and BusyBox sh.

The pipe case regresses v0.20.0, which ran ssh `exec` as `$SHELL -c` on its own
channel (`hosts.md:276-286`).

## Decisions

Aliases are expanded when a line is read, and `eval` reads its text again when
it runs. So every command otto wrote is parsed with an empty alias table, in a
subshell of the shell otto is already typing into:

```
( \unalias -a 2>&- || :; \eval '<cmd>' )
```

The user's `run()` and `exec()` keep their aliases, and the parent's alias
table is never touched. Nothing new runs at session open, and nothing is
refused.

**Mechanism rulings (2026-11-28), kept from revision 4:**

- M-1. The wrapper above is built by one hook, `own_body`, with the identity on
  `CommandFrame`. There is no child shell, no handshake or READY change, no
  `ProxyIO` hook, no end-record change and no GAPS refusal.
- M-2. A shell with no `unalias` carries on.
- M-3. zsh suffix aliases are skipped.
- M-4. Every sizer renders the line.
- M-5. Kept from revision 3: the inventory, one carrier, `_own` as
  `Annotated[bool, Exclude]`, `_takes_own` and one dispatcher, and session
  control left unwrapped.
- M-6. An own `run()` runs in a subshell, which is `!`.
- M-7. The survey gets a self-test and a function report.
- M-8. #1432, #1407 and #1408 are out of scope, and the work-shell start line
  is untouched.
- M-9. The documented limits (§6).
- M-10. Two `!` rows (§7).
- M-11. What is unmeasured becomes bed checks (§8).

**Rev-4 review rulings, recorded here:**

- R4-1. The eval argument is always a single-quoted literal (`'…'`, with each
  `'` written as `'\''`), never `shlex.quote`, which leaves safe words bare. A
  bare word lets a zsh global alias rewrite a one-word payload (Astra C).
- R4-2. Frame signatures are unchanged. `own_body` returns the whole
  parenthesised wrapper, for run and exec alike. `render_payload` hands that
  body to the unchanged `frame` and `frame_exec` (Fable C1, Astra 2).
- R4-3. The carrier map is corrected: the run path, the `_takes_own` crossing
  at `_exec_one`, every hop, and the run half of `_own_call` (Fable I1 and I4,
  Astra 8).
- R4-4. The inventory adds the sudo probe through `_exec_one`, plus
  `_exec_delegated` and `_exec_spawned` (Fable I2).
- R4-5. Power stays on `exec_own` and is out of the subshell `!` row (Fable I3,
  Astra 6).
- R4-6. The `\grep` prefixes stay, as a net for the paths the wrapper skips
  (Fable I5).
- R4-7. The self-test has a positive control and a ran-marker. An inconclusive
  result is "not checked", and cleanup runs on every outcome (Fable I6,
  Astra 3).
- R4-8. The function report uses one explicit named list, and
  `PROBED_APPLETS` is not widened (Astra 4).
- R4-9. The own-run subshell resets caught signal handlers. §4 and the
  subshell `!` row say so, and a test covers it (Astra 5).
- R4-10. A budget that overstates the room never sizes an owned line (Astra 7).

**Minors, my decisions.** All are adopted except Fable M3. Fable M3 is
adopted with a change: the check is added to `_survey_local` too, so the
survey's claim of sharing holds.

- Fable M1 and Astra 7: §3 states the budget error exactly.
- Fable M2: container plumbing is dropped (§1).
- Fable M4: the rule for config-written commands is in §1.
- Fable M5: `_exec_in_turn`'s `own` is renamed `terminal_by_need`.
- Fable M6: the frame's own tokens are added to the limits.
- Fable M7: the cache is keyed by name, and the footer covers `**kwargs`.
- Fable M8: the references are fixed and the `:838` docstring is rewritten.
- Fable M9: cleanup runs in a `finally`, and the check stays out of
  `verdicts`.

**Rev-5 re-review findings, all adopted:**

- **R5-1 (Fable I1).** `OWN_COMMAND_UTILITIES` is built from lists that
  already exist, plus one otto-core part, and is never restated. The printed
  list is provisional (§5).
- **R5-2 (Fable m1).** The golden gains `own_body` on `CommandFrame` and
  `BashFrame`, under both `otto.host.command_frame:` and `otto.host:`. `_own`
  lands on every inherited `exec` and `run`. `DockerContainerHost.exec` does
  not get it, which is intended. `own_body` takes a keyword-only `cmd`, like
  its sibling `typed` (§1, §2).
- **R5-3 (Fable m2, Astra).** Dropping the quotes saves 16 line characters,
  which is 12 plaintext bytes per chunk. The unquoted row starts from today's
  245 (§3).
- **R5-4 (Fable m3).** The quote rationale in the transfer docstring
  (`transfer/shell.py:676-682`) is rewritten (§3).
- **R5-5 (Fable m4).** The refusal message works its figure out from the
  render, so only `own_body` knows the 3 (§3).
- **R5-6 (Fable m5).** The ran-marker cannot be matched by an echoed copy of
  the typed line. All four survey runs are bounded by `_bounded` (§5).
- **R5-7 (Fable m6).** The embedded sites pass `owned=True` to `_run_one` and
  `run_cmd` directly, and do not go through `_own_call` (§1).
- **R5-8 (Fable m7).** A custom frame that writes `(` right before the body
  makes `((`, which is arithmetic. This is documented and tested (§2, §8).
- **R5-9 (Fable m8).** The function report parses `type`'s output whatever its
  exit status (§5).
- **R5-10 (Fable m9).** The hosts.md text tells overriders that forwarding only
  `exec_input` runs own commands without the wrapper (§9).

## 1. Which commands are own

**The carrier.** One keyword, `owned: bool = False`, is the only carrier. No
`ExecInput` field duplicates it.

- **Its name.** `_exec_in_turn`'s `own` (`host.py:2894`) decides only the
  terminal mode, so it is renamed `terminal_by_need` (M5). One word then has
  one meaning, and `own_exec_needs_shell` still predicts that mode.
- **Run path:** `run` → `_run_in_turn` (`host.py:2493`) → `_run_pc` (`:2558`)
  → `_run_one` (`:2608`) → `SessionManager.run_cmd` (`session.py:5827`) →
  `_run_framed` (`:5910`) → `_log_and_run` (`:474`) → `ShellSession.run_cmd`
  (`:2046`) → `_run_cmd_inner` (`:2398`) → `render_payload` (`:619`).
- **Exec path:** `exec` → `_exec_in_turn` (`host.py:2884`) → `_exec_one`
  (`:3102`, `@final`) → `_run_exec` (`:3182`) → `_exec_on_manager` (`:3213`).
  From there it goes to either:
  - `exec_on_default_session` (`session.py:5980`), which calls `run_cmd` at
    `:6022`; or
  - `exec_pooled` (`:6026`) → `_exec_on_pooled` (`:6140`) → `_run_framed`.

  Both then follow the run path's tail.
- **The sizers** (§3): `refuse_if_typed_line_would_be_cut` (`:677`, called at
  `:5887,5938`), `typed_line_room` (`:827`), `_synthetic_lines` (`:859`),
  `_command_line_length` (`:872`), `SessionManager.line_room` (`:6264`) and
  `UnixHost._exec_line_room` (`unix_host.py:660`). The last always passes
  `owned=True`, because its one caller, the shell transfer, is own.

**The crossing (R4-3).** `_exec_one` is the one place `_run_exec` is called
(`:3135`). It passes `owned` only when `_takes_own(self._run_exec, "owned")`
holds, so a project's `_run_exec` override, a documented seam, without the
keyword runs unwrapped and raises no `TypeError`. `UnixHost._run_exec`
(`unix_host.py:1068`) takes `owned` and forwards it.

`DockerContainerHost._run_exec` (`docker_host.py:1135`) does not take it (M2).
The container's command runs in its own non-interactive `sh -c`, and the
parent's `docker exec` line is own through `_exec_delegated`.

**One predicate, one dispatcher.**

- **The stock test.** `runs_stock(host, verb: str)` is the one stock test,
  for any `BaseHost` method name. It reads the method off the instance, so a
  subclass override and an instance attribute that replaces the method both
  count as replaced. `runs_stock_exec` (`host.py:5079`) becomes a thin call
  to it, and `project/plan.py`'s `_replaced` calls it instead of its own
  class-attribute test, so it now also sees an instance-level replacement.
- **`_takes_own(method, name="_own")`** holds when *method* has a
  keyword-accepting parameter *name*. Positional-only parameters and
  `**kwargs` do not count. It is false on `TypeError` or `ValueError`. Its
  cache holds only bound methods, keyed by `(__func__, name)` (M7); a mock,
  a closure or a callable instance is read afresh each time.
- **`_own_call(host, verb, …)`** is the dispatcher behind `exec_own`
  (`:5104`) and the new `run_own`.
  - Only exec has a private entry: when `runs_stock(host, "exec")` holds, an
    exec takes `_exec_own` (`:2780`).
  - Every other call is the public verb, adding `_own=True` only when
    `_takes_own` holds. otto's own `run` takes it, so a stock host's run is
    the public `run(..., _own=True)`. There is no `_run_own`: run has one
    sequence, not a private copy of it.
- **Who uses them:**
  - `exec_own`, `run_own` and the `BaseHost.run(user=…)` recursion;
  - Zephyr's reboot (`embedded_host.py:835`), which becomes `run_own`. Zephyr's
    frame is the identity, so its bytes do not change.
- **The embedded sites do not use them (R5-7).** `_run_one_in_turn` (`:407`,
  serving `:368,620,642,661`) and `_session_cmd_in_turn` (`:419`, serving
  `:750,754,789`, on both progress branches) pass `owned=True` straight to
  `self._run_one` and `run_cmd` (`:417,422`). Going through `_own_call` would
  add `_run_in_turn`'s refusals.

**The public keyword.** `BaseHost.exec` and `BaseHost.run` gain a keyword-only
`_own: bool = False`, which sets `owned`. On `exec` it is
`Annotated[bool, Exclude]`, so the CLI gains no option.

**The API golden (R5-2).**

- **`_own`.** `KO:_own:B:false` lands on every inherited `exec` and `run`:
  `public_api.txt:1539,1575,1863,1939,1998,2389,2433`, and
  `RemoteHost`/`UnixHost`/`ZephyrHost` at `:2693,2742,3052,3117,3370,3429`.
- **The Docker exception.** `DockerContainerHost.exec` (`:1812`) does not get
  `_own`, which is intended: its override (`docker_host.py:1035`) does not take
  it, and its own commands reach the parent through `_exec_delegated`. Its
  `run` (`:1863`) does get it.
- **`own_body`.** Four new entries, `CommandFrame.own_body` and
  `BashFrame.own_body`, each under `otto.host.command_frame:` and `otto.host:`.
  Its `cmd` is keyword-only, like `typed` (`:831,867`).
- **Unchanged.** No existing frame entry changes (R4-2).

**The rule for config-written commands (M4).**

- **Own:** the command feeds otto's own machinery under a fixed contract that
  an alias breaks. Power `on_cmd`/`off_cmd` must drive the device, and a
  parser's command must print parseable text.
- **The user's:** a step whose effect is the user's business, run as they would
  type it. That covers declared-product `install_cmd`/`uninstall_cmd`/`check_cmd`,
  user hooks (`declared_product.py:70,76,82`), `run_on_all_hosts`
  (`run_context.py:1223`) and the survey's login proof `true`
  (`survey/login.py:277`).

**Own on exec**, through `_exec_own`:

- the file operations;
- the shell transfer's chunks;
- `line_room`;
- power (`power.py:237`, already `exec_own`, R4-5);
- `_exec_delegated` (`host.py:2813`) and `_exec_spawned` (`:2833`);
- the sudo probe, which calls `_exec_one` directly
  (`privilege.py:438-446`). `_exec_one` gains `owned`, and the probe passes
  `owned=True` (R4-4).

**Moved to `run_own`:**

- insmod, rmmod, reboot and shutdown (`unix_host.py:1426,1460,1495,1605`);
- `run_sh_elevated` (`privilege.py:101`) and `root_run` (`errors.py:683`);
- the survey's `_run_only` and `_hop_run` (`survey/engine.py:249,528`);
- the monitor collector (`monitor/collector.py:411`), which runs the parser
  commands.

**Not own: session control**, because it must act on the live shell. That is
the handshake (`session.py:1663`), the work shell's start and exit (`:1729`,
`:1232`), the interrupt restore (`:2344`), recovery (`:2781`), the bridge
restore (`interact.py:667,697`) and the `su` lines (`login_proxy.py:262`).

**The `\grep` prefixes stay (R4-6).** They are `ps_scan_command`
(`daemon.py:263`), `SWEEP_SCAN` (`check_live.py:97`) and `SWEEP_COMMAND`
(`check_probes.py:37`). They have shipped since v0.20.0 and still protect the
scans on paths the wrapper skips: custom frames, overrides that do not opt in,
and a `_run_exec` without `owned`.

## 2. The seam

**The hook (R4-1, R4-2).** `CommandFrame.own_body(*, cmd) -> str` returns `cmd`.

`BashFrame.own_body` returns
`( \unalias -a 2>&- || :; \eval '<b>' )`. Here `<b>` is `_frame_body(cmd)`
with every `'` written `'\''`, always inside single quotes, even for one word
or `:`. `AshFrame` inherits it.

`render_payload` makes one change: when `owned` is set, it passes
`frame.own_body(cmd=cmd)` as the command to the unchanged `frame(cmd, *, m)`
or `frame_exec(...)`.

`_frame_body` runs twice, and the second pass is a no-op: the wrapper runs
something, and it ends in `)`. LITERAL_NEXT is still applied once, by `typed`,
to the whole payload.

**`((` from a custom frame (R5-8).** If a custom frame writes `(` right before
the body, as in `({cmd}`, the wrapper's `(` joins it into `((`, which bash, ksh
and zsh read as arithmetic. otto's frames put `{ ` or `; ` there, so they are
fine. `extending-embedded.md` states this beside the hook, and a test covers a
custom subclass.

- **What does not change.** No frame signature changes, so a registered custom
  frame (`command_frame.py:570,574`) or a `frame_exec` override gets no
  `TypeError`. An identity frame types today's bytes.
- **The identity guard** stays outermost. The identity mark is set through
  `ProxyIO` (`session.py:6385`), never by `render_payload`.

**The pieces.**

- **The backslashes** keep aliases named `unalias` or `eval` out (measured on
  six shells).
- **`2>&-`** silences a shell without `unalias`, and opens nothing.
- **`|| :`** survives the `set -e` that `errexit_restore` turns back on.
- **The outer `( )`** keeps the alias clear off the parent. On an exec, it
  nests inside the exec frame's own subshell, which costs one fork and +4
  bytes.

**Measured, in revision 4 and its reviews, piped on six shells:**

- an alias was bypassed and the parent kept it;
- exit 3 came back;
- a parent `set -eu` stopped the command but not the parent;
- a here-document, a quote, a trailing `&` and a trailing `# c` came back
  intact;
- stdin was at end of file, and fd 3 worked;
- the identity guard and the `START` shape worked;
- the restricted shells `bash -r`, `ksh -r`, `mksh -r` and zsh
  `-o restricted` allowed the wrapper.

Revision 5's nested shape and its always-quoted one-word case are
**unmeasured**, and they are bed and unit checks (§8).

**Rewrite the comment at `command_frame.py:1129`.** "Not `eval '<cmd>'`" now
reads: a fixed overhead would overrun, which is why every owned sizer renders
(§3). The stale "a console's exec frame quotes it as one word" docstring at
`session.py:838` is rewritten (M8).

## 3. Sizing (R4-10)

**Every owned line is measured by rendering.**

- `refuse_if_typed_line_would_be_cut` measures the longest rendered line.
- `typed_line_room` and `line_room` render the real template. The chunk sizer
  (`transfer/shell.py:650`) asks this with an empty payload, rendered as owned.
  The base64 it inserts is quote-free, so inside `'…'` it types as itself.
- `_command_line_length` finds `OTTOFRAMEPROBE`, which stays visible inside the
  quotes.

**The budgets that overstate never take `owned`.** For an owned line,
`typed_line_budget` (`:789`) and `SessionManager.line_budget` (`:6240`) measure
an empty command. That is exact for a quote-free line, and it overstates the
room by 3 for each `'` in the command. So neither takes `owned`. Their
docstrings say an owned caller must use `typed_line_room` over its real line,
and a unit test asserts that every owned sizing path goes through a renderer.
The only budget reader today is `:4474`, which is not owned.

**The refusal's message (R5-5).** At `:783` it prints "N characters is the
most any one line may be". N is now worked out from the render: the ceiling,
less the rendered `longest` minus the command's own longest line. Only
`own_body` then knows what escaping costs, and the message carries no `3` of
its own. `framed_line_overhead` (`:895`) no longer feeds it.

**Bytes.** Hand-counted from revision 4's renders, with `test -e /tmp/x` and
the chunk template on `/tmp/.otto.abc`. The wrapper is 35 bytes fixed, plus 3
per `'`, for both shapes.

| Shape | Today → owned | Added |
| --- | --- | --- |
| exec `BASELINE`, bash or ash | 165 → 200 | +35 |
| exec `START` | 215 → 250 | +35 |
| run | 52 → 87 | +35 |
| empty command (`:`), either shape | — | +35 |
| exec chunk, template quoted as today | 245 → 292 (`START`) | +47 (35 + 4 × 3) |
| exec chunk, base64 unquoted | 245 → 276 (`START`) | +31 (35, less the 4 quotes) |

Line 1, the probes and the handshake are unchanged.

**The base64 quotes go.** `base64.b64encode` emits only `[A-Za-z0-9+/=]`, with
no shell metacharacter or glob character in it. So `_chunk_command`
(`transfer/shell.py:618`) becomes `printf %s <b64> | base64 …` (R5-3). Each of
the four quotes would type as 4 characters inside the wrapper, so dropping them
saves 16 characters of line, which is 12 plaintext bytes per chunk.

The docstring at `transfer/shell.py:676-682` still explains the literal quotes
and "`printf '%s'` … the shape measured on-device". It is rewritten to say why
none are needed (R5-4). The on-device shape was measured quoted, so the
unquoted shape is a bed check.

**Chunk counts for 64 KiB.** The echoing-ash rows are hand-computed as
`3 × (room // 4)`; no bed guest's transfer session echoes, so they were not
measured on the bed:

| Session | Today | Owned, quoted | Owned, unquoted |
| --- | --- | --- | --- |
| echoing ash, `START` (console) | 582 B, 113 chunks | 546 B, 121 chunks | 558 B, 118 chunks |
| echoing ash, `BASELINE` (pooled) | 618 B, 107 chunks | 585 B, 113 chunks | 597 B, 110 chunks |

With echo off (4095), the bed measured the build, owned and unquoted, on the
real temp path: 23 chunks of 2883 B on the base64 guests (bb1211 to bb1350),
and 16 chunks of 4096 B on bb1161, where the uuencode send's fixed chunk
size applies. Revision 5 had hand-counted 2862 B, on `/tmp/.otto.abc`; the
sizer renders the line, so the measured figure stands.

Only an echoing ash terminal pays: +5 or +3 exchanges for 64 KiB with the quotes
dropped.

**File operations.** Measured in revision 4 with `strace -f -e trace=%file`,
startup subtracted, and byte-identical output both ways.

| Operation | bash | dash | BusyBox sh |
| --- | --- | --- | --- |
| `test -e`, as a run | 1 → 1 | 1 → 1 | 1 → 1 |
| 32 chunks, exec shape | 384 → 384 | 224 → 224 | 160 → 160 |
| 32 chunks, run shape | 352 → 352 | 161 → 192 | 128 → 128 |

- **dash's run shape** pays one `stat` per own run. The subshell discards
  dash's `PATH` hash.
- **The nested exec subshell** is expected to add 0 file operations, because
  the exec frame's subshell already discards the hash. That is **unmeasured**.
- **Round trips:** +0 per session and per command.
- **Unmeasured:** CPU time and latency.

## 4. What the command still sees, and what it loses

**It still sees:** the environment, unexported variables, functions, `set`
options, the directory, the umask and the limits.

**It loses caught signal handlers (R4-9).** A subshell resets each caught trap
to its default, and ignored signals stay ignored. Astra measured this on bash,
dash and BusyBox. The parent ran `trap … USR1`, then
`/bin/sh -c 'kill -USR1 "$PPID"'; echo SURVIVED`. Today's run frame caught the
signal and returned 0; the own run died with 138.

An exec already ran in a subshell, so this is new only for own runs. No own
command was found that relies on a trap. The subshell `!` row covers it.

**Its exit status is the shell's, as today.** A conversion of ksh93's
subshell status (256+N for a signal death) to 128+N was proposed for the
owned run, and dropped once measured. A signal death (`sh -c 'kill -TERM $$'`)
reports the same status owned and unowned: ksh93 271/271, and 143/143 on
bash, dash and zsh. Converting would change ksh93 users' statuses for
nothing, so the status is read as it is today, and a test pins the equality.
The one difference: a function's `return 271` reads 8-bit (15) owned, since
the subshell's exit is 8-bit. otto's own commands never return above 255.

## 5. The survey (R4-7, R4-8)

**Where.** One function, called from `_UnixSurvey.session_tier`
(`survey/engine.py:901`) and from `_survey_local` (`:1572`) (M3), on the
session the survey already opens. Nothing new runs at session open or on an
unsurveyed host. Its result is a section of its own, kept out of
`survey.verdicts` and `supported` (`:1582-1593`), because it is not a protocol
(M9).

**The self-test** proves the method works on this shell, and no more.

1. A plain, unowned `run("alias __otto_t='echo __otto_aliased'")` sets the
   alias up.
2. **Positive control.** A plain, unowned `run("__otto_t")` must print
   `__otto_aliased`. If it does not, the result is "not checked: this shell
   expands no aliases here". That covers piped bash, the `terminal=False`
   pool, and a failed definition.
3. **The test.** `run_own("__otto_t; echo __otto_r''an")` passes only when
   `__otto_ran` is present and `__otto_aliased` is absent.
   - The split marker means an echoed copy of the typed line never holds
     `__otto_ran`, as the identity guard does with its record
     (`command_frame.py:1191-1193`) (R5-6).
   - A run that errors, times out or is refused, or output that lacks
     `__otto_ran`, is "not checked", with the reason.
4. **Cleanup** runs in a `finally`: a plain `\unalias __otto_t 2>&- || :`.

All four runs, the cleanup included, are bounded by the survey's
`_bounded(deadline, …)` (`survey/engine.py`) (R5-6).

**The function report (R5-1).** `OWN_COMMAND_UTILITIES`, in `survey/`, is built
and never restated. It is the concatenation, with duplicates removed, of:

- the lists that already exist: `LINK_TOOLS` and `TUNNEL_TOOLS`. They now
  live in `survey/own_commands.py`, so the survey builds the list without
  importing the check layer, and `check/fingerprint.py` re-exports them.
  `_ADD_TOOLS` and `_HANDSHAKE_TOOLS` (`tunnel/_tunnel_rows.py:49,100`) are
  subsets of them, and a test asserts that all four are contained;
- one otto-core tuple, `_CORE_OWN_TOOLS`, holding only names that no list
  holds yet, plus `eval` and `unalias`.

**The core tuple, as the census fixed it.** The census of every command otto
sends as its own counts the first word of each simple command that is a
utility or a regular builtin, wherever it sits in the line, and the words
inside a `sh -c` or `bash -c` script, because an exported bash function or
`$BASH_ENV` reaches that shell. Beyond the provisional list (revision 5's
`rm … poweroff`), it added, among others, `cd`, `read`, `sort`, `wait`, `[`,
`dirname`, `loginctl`, `python` and `lcov`, plus `type`, the function
report's own word. A name that one of the lists already holds (`mktemp`,
`head`, `tr`, `wc`, `cksum`) moved out of the core. It is not
`PROBED_APPLETS`, which stays as it is.

One own command runs `LC_ALL=C type` over the list. The C locale keeps the
answers in the English the parser reads, as otto's other parsed messages are
kept. Its output is parsed whatever its exit status, because `type` exits
non-zero when any name is missing, such as `insmod` in a container. A missing
name is not a failure (R5-9). `eval` is the control: the output counts as
read only when it holds `type`'s answer for `eval`, which every shell has
built in. Output without it is "not checked", never "passed". A line
matching `is a (shell )?function` is reported as "function shadows `<name>`:
otto's own commands run it", with a remedy: rename it, put a wrapper on
`PATH`, or log in as a plain account. That remedy is one constant,
`_SHADOW_REMEDY` (`survey/report.py`), widened so it also names the account
otto logs in with, and the docs quote the line it prints.

**How results are reported.** The check reports the vantage it ran from
(transport, user and mode), and never certifies another. "Not checked" is
reported apart from "passed". Nothing is cached as a guarantee.

## 6. Documented limits

- **Functions named like a utility.** `eval` resolves them. The survey reports
  any on its list.
- **A function named `eval` or `unalias`.** The backslash stops aliases, not
  functions.
- **A zsh global alias on the wrapper's own words** (`-a`, `:`).
- **A shell the payload starts itself:** sudo's `sh -c`, `su -c`, or a `#!`.
- **zsh suffix aliases.**
- **A shell with no `unalias`.**
- **The shell's own predefined aliases are cleared too.** mksh defines
  `local`, `type`, `hash`, `integer` and others as aliases, and older ksh93
  releases define `type` that way; `unalias -a` removes them with the user's.
  A power or parser command must spell them out (`typeset`, `whence -v`), and
  the function report reads "not checked" there, because `type` is gone.
  otto's own scripts use none of these words, except the function report's
  own `type` query, which is why that report reads "not checked" on mksh.
  Keeping them would need per-shell logic that the mechanism rejects.
- **A command that traps INT on dash or BusyBox ash.** There, an own command
  that traps INT and is slow to exit can outlive otto's stop after a
  timeout, and briefly overlap the next command. otto's own commands trap
  no INT, so only a user's power or parser script is exposed. A trap in the
  wrapper would cost bytes on every own line and either leave a builtin loop
  uninterruptible (`trap :`) or change the status (`trap 'exit 130'`), so
  this is a documented limit, with no wrapper change.
- **Session-control and `su` lines**, and the frame's own parent-side tokens
  (M6): the BEGIN/END `echo`, `case`, `set`, `unset` and the tail's `stty`
  restore. An alias on any of these still reaches it.

## 7. Breaking, against v0.20.0

| Part | `!` | Why, and the remedy |
| --- | --- | --- |
| Pipe own commands are alias-free | no | This restores v0.20.0's `$SHELL -c` |
| `_own`, `owned` | no | Additive. Frame signatures are unchanged. |
| Typed own commands no longer expand aliases, including power `on_cmd`/`off_cmd` and parser commands on a typed host | **yes** | A setup relying on an alias breaks (example: `alias base64='busybox base64'`). Spell the command out, or put a wrapper on `PATH`. An own line near an echoing ash's 1022 may now be refused: it is 35 bytes longer, plus 3 per `'`. |
| An own `run()` (parser, module, reboot and shutdown, and survey scripts) runs in a subshell | **yes** | A `cd`, `export`, `set` or variable such a script set on purpose no longer persists. Caught signal handlers are reset to their defaults. Put persistent setup in a user `run()` or a hook. Variables and functions stay readable. |

So the commit is **`fix(host)!`**, and its footer names both `!` rows with
their remedies.

## 8. Tests and bed checks

The tests are red first. They run over `PTY_SHELLS`, with the aliases
`rm='rm -i'`, `ls='ls --color=always'` and `sudo='sudo '`, plus a zsh
`alias -g __otto_g='echo G'`.

- **Pipe:** a `.profile` alias on the non-bash login shells. `host.rm()`
  removes the file.
- **Typed:** `host.rm()` removes the file. Listings show no ESC. The user's
  `exec`/`run` of `rm` keep the file, and the parent's alias survives.
- **The frame, through both `frame` and `frame_exec`:**
  - a one-word payload under the zsh global alias;
  - a `'` and an empty command;
  - a trailing `\`, a multi-line script, a here-document and nested sudo;
  - exit 3 comes back;
  - fd 3 over `_FD3_SHELLS`;
  - a parent `set -e` and `set -eu`;
  - aliases named `unalias` and `eval`;
  - an inherited USR1 handler: reset in an own run, kept in an unowned run.
- **Contract:**
  - an unchanged third-party frame overriding `frame(cmd, *, m)` and
    `frame_exec` gets no `TypeError` and types today's bytes;
  - a `BashFrame` subclass whose `frame` writes `({cmd}` does not form `((`
    with the wrapper (R5-8);
  - Zephyr and raw frames are byte-identical;
  - unowned payloads are byte-identical;
  - the identity guard is outermost;
  - power and parser commands are wrapped;
  - the scans keep `\grep`.
- **Carrier:**
  - each hop in §1 carries `owned`;
  - `_takes_own`'s cache keyed by name: positional-only parameters, `**kwargs`,
    a replaced method and a mock;
  - a `_run_exec` override without `owned` runs unwrapped with no `TypeError`;
  - a host with a stock `exec` and an overridden `run` reaches the override;
  - the sudo probe and `_exec_delegated`/`_exec_spawned` are wrapped;
  - the `run(user=)` recursion, both loader branches and Zephyr's reboot;
  - `exec --help` shows no `_own`.
- **Sizing:**
  - owned lines at 1022 and 4095, and one over each, with echo on and off,
    `BASELINE` and `START`, identity guard and credential;
  - a maximum owned chunk fits exactly;
  - §3's bytes are pinned;
  - no owned path reads `typed_line_budget` or `line_budget`;
  - the owned refusal message.
- **Survey:**
  - a pass;
  - "not checked" when the positive control fails, and when the ran-marker is
    missing;
  - an echoed typed line never matches the ran-marker;
  - cleanup after a failure, and every run inside `_bounded`;
  - a shadowing function is reported, even when `type` exits non-zero for a
    missing name;
  - `OWN_COMMAND_UTILITIES` contains each of the four existing lists;
  - the result is not in `verdicts`.

**Bed** (`tests/integration/busybox_bed/test_own_commands_bed.py`, in
`make coverage-bed`, bb1161 to bb1350). With the alias, `host.rm()` removes the
file and `exec("rm g")` keeps it. A 64 KiB transfer is byte-identical. All of
these are unmeasured and run on the bed:

- real terminals;
- BusyBox 1.16;
- Ctrl-C reaching an eval'd command;
- sudo with the fd-3 credential;
- `set -e` and `-u` on a device;
- the nested exec subshell;
- the unquoted chunk at full size;
- chunk counts on the real temp path.

## 9. Docs

**The home** is `custom-host-classes.md`, `(otto-own-exec)=`, retitled "The
commands otto runs". It covers:

- aliases do not reach otto's own commands, and the user's `run()` and
  `exec()` keep them;
- an own `run()` runs in a subshell, with caught traps reset;
- §6's limits;
- §1's rule for config-written commands;
- the survey's check.

**Linked from:** `hosts.md:171`, `configuration/lab/power.md`,
`custom-parsers.md`, `extending-embedded.md` (which also documents the
`own_body` hook), and the survey's page.

**Fixed in `hosts.md`:**

- `:285`: profile aliases reach a user's `exec(terminal=False)` on a non-bash
  shell.
- `:316-322`: how an override opts in. Declare a keyword-only
  `_own: bool = False` and pass it to `super()`. A `**kwargs` pass-through is
  not counted (M7).

  A `_run_exec` override takes `owned` and forwards it. An override that only
  forwards `exec_input` runs otto's own commands without the wrapper, because
  ownership does not ride on `exec_input` (R5-10).

**Unmeasured:** whether `taught-private-member` (`api_dump_child.py:11-12`)
counts a parameter.
