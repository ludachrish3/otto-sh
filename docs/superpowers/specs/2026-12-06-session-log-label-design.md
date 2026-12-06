# A named session's log lines show its name (#1591)

## Why

Every command and output line in the host log starts with the host's name:
`@router1   | ls` and `@router1 > | file`. A session opened with
`host.open_session("aux")` logs through the same two host methods, so its
lines look exactly like the default session's. With two sessions open on one
host the log cannot say which one typed a command or printed a line.

## Goals

- A line typed into, or read from, a session the user named carries that name
  beside the host's.
- Every other line is unchanged, byte for byte.
- One function decides the label; the command prefix and the output prefix
  both read it.

## Non-goals

- Showing a name otto chose. Ruled on the issue (2026-12-03): the exec pool's
  sessions and an application shell's own session log with the host's name
  only. A name the user gives that starts with one of otto's internal
  prefixes is treated as internal here too (reserving them is #1706).
- The DEBUG diagnostics a session writes under its own class-and-id tag.
- Aligning the prefix column across hosts (the existing TODO on
  `_log_command`).
- A structured `session` attribute on the log record. Nothing reads one today.
- An unambiguous encoding. The label is for a person reading the log: a host
  or session name that holds a slash is shown as written.

## Approaches

1. **The host's two log methods take the session's name; the manager binds it
   once per named session (chosen).** The prefix stays built where it is
   built today, and a session's handle keeps receiving two plain sinks.
2. The manager builds the prefix itself. It has no access to the record's
   `host` and `log_mode` stamping, so that logic would be restated.
3. A context variable set around a named session's calls. Output is relayed
   from callbacks that do not run in the caller's context, so lines would
   lose the name.

## The rules

1. **The label.** One function in `otto.logger.relay` returns the plain text
   after `@`: the host's name, or `<host>/<session>` when a session name is
   given. `host_output_prefix` and a new sibling for the command prefix
   (`@<label>   | `) both take the label. The slash is chosen because a
   container host's name already holds a colon (`carrier:web`), so
   `@carrier:web/aux` stays readable where `@carrier:web:aux` does not, and a
   search for `@router1` still finds every line of the host.
2. **The host methods.** `BaseHost._log_command` and `BaseHost._log_output`
   gain a keyword-only `session: str = ""` and pass it to the label.
   `output_log_prefix(name, *, session="")` does the same. The label function
   returns plain text; these two escape the whole label for markup, as they
   escape the host's name today.
3. **One binding function.** A module-level function takes a pair of sinks
   and a session name and returns the pair that session logs through:
   - the pair as given, for an empty name or an internal one
     (`_is_internal_name`);
   - the pair as given, when either sink does not take the `session` keyword
     (the existing `_takes_own` test): a manager built with plain
     two-argument sinks, or a custom host class whose override lacks the
     keyword, logs a named session under the host only, as today, and raises
     nothing;
   - otherwise the pair with `session=name` bound.
   The sink type stays `Callable[[str, LogMode], None]` for everything that
   receives a pair.
4. **Every line of a user-named session goes through that pair.** The manager
   asks once per open, with the name the caller gave, and passes the pair to:
   - the output sink wired when the session is built (`session._on_output`);
   - the steps of the open that type into it: the login proxy's hops, the
     switch to `as_user`, and the setup hook. The setup handle's own
     generated name never reaches the binding function;
   - the handle, so `run`, `send`, `expect` and everything built on them (an
     application shell driven on a borrowed handle included) carry it.
   The default session's and the exec pool's opens pass the manager's own
   sinks, as today.
5. **Dry run.** `BaseHost._dry_run_session(name)` calls the same function
   with the host's two methods, so a dry run's preview of `aux`'s commands
   carries `aux` and an application shell's own declined session does not.
   The `[DRY RUN] open_session('aux')` banner is the host's line and stays
   unlabelled.
6. **The interactive login bridge** (`otto.host.interact`) keeps the host's
   name only; its hand-spelled `@<host>   | ` marker line moves onto the new
   command-prefix function.

## What a 0.21.0 caller sees

Lines of a session the caller named start `@<host>/<name>` instead of
`@<host>`. No input, setup or returned value changes, and nothing raises
that did not. A program that reads otto's log and matches named-session
lines by the exact `@<host>   | ` prefix needs the new spelling; the commit
says so. Not marked breaking.

## Docs

- `docs/extend/sessions.md`: a short passage with two example lines, beside
  the paragraph on how a named session logs. A user page, so the findability
  study runs, with one new task.
- `docs/architecture/utilities/logging.md` and
  `docs/architecture/utilities/results.md`: the sentences that spell the
  prefixes.
- Docstrings of the changed functions, `output_log_prefix`'s "strips this,
  and nothing else" and the example in `log_relayed` among them.
- `tests/conformance/_log.py` reads a host's own output records only; its
  docstring says so. No conformance test opens a named session.

## Tests

Unit:

- the label function: host only; host and session;
- `_log_command`, `_log_output` and `output_log_prefix` with and without
  `session`: the no-session text equals today's, markup in a session name is
  shown as written, and the plain-text parity test in
  `tests/unit/logger/test_relay.py` covers a session;
- the binding function, the live handle and the declined handle driven with
  the same names (`aux`, `""`, an exec-pool name, an application-shell name):
  only `aux` is labelled;
- a manager built with two-argument sinks opens `aux`, logs under the host
  only and raises nothing;
- through a manager with host sinks, on the ssh, telnet and local fakes: a
  user-named session's command and output lines carry `host/name`; the
  default session's, an exec-pool session's and an application shell's own
  session's carry the host only; an application shell on a borrowed
  user-named handle is labelled;
- the open's steps on a user-named open, at manager level: login-proxy hops,
  an `as_user` switch, the setup hook and the build-time output sink are
  labelled; the same steps on the default and pool opens are not;
- a container host's named session shows `parent:service/aux`;
- the interactive bridge's marker line is unchanged.

Bed, in `tests/integration/host`: on a real host, a named session's `run`
logs its command and its output under `host/name`, and the host's own `run`
beside it logs under the host only.

## Left to the builder

The names of the new functions; where the binding function and `_takes_own`
live so both `host.py` and `session.py` reach them without an import cycle;
how the open's steps receive the pair.
