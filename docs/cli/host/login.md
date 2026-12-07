# otto host login and logout

*Reference.*

Open an interactive shell on a host with `otto host <id> login`, and put a
serial console back at its `login:` prompt with `logout`. To run one command
and return, see {doc}`exec`.

## Synopsis

```text
Usage: otto host [host_id] login [OPTIONS]
Usage: otto host [host_id] logout [OPTIONS]
```

```console
$ otto --lab bench1 host router1 login
```

Your terminal is now connected to the host's shell. Exit the shell as usual to
come back.

## `login` options

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `--user NAME` | text | the connection's configured login | Land the session as this user. A container uses `docker exec -u`; a unix host replays any login-proxy hops needed to reach that login. |
| `--force` / `--no-force` | flag | `--no-force` | Console hosts only. Reset the line (Ctrl-C, Ctrl-D, Enter, up to three rounds) to end whatever session was left on it, then log in. |
| `-h`, `--help` | flag | off | Print the help and exit. |

`logout` takes no options other than `-h`/`--help`.

## Using the session

otto puts your terminal in raw mode and connects it to the remote terminal, so
full-screen programs such as `vi`, `top` and `less` work as they would under
a native `ssh` or `telnet` client. Every byte the host sends is also appended
to the invocation's `session.log`, so the transcript is kept beside the rest of
the run's logs.

| To | Press or type |
| -- | ------------- |
| End the session normally | `exit`, `logout` or `Ctrl+D` in the remote shell |
| Disconnect locally, without waiting for the remote side | `Ctrl+]`, the classic `telnet(1)` escape |
| Interrupt the remote command | `Ctrl+C`, which is forwarded to the host |

**Resizing.** When you resize your terminal, otto forwards the new size to the
remote terminal, over SSH as a `window-change` request and over Telnet as a
NAWS negotiation, so full-screen programs redraw. For Telnet, NAWS is turned on
for `login` only; non-interactive `run`, `put` and `get` calls keep a fixed
width.

**Which hosts.** `login` works on unix hosts over `ssh`, `telnet` or `console`,
and on containers. Embedded hosts do not support interactive sessions yet, and
the `local` host has no interactive session to open:

```console
$ otto --lab example_lab host local login
host 'local' does not support 'login': The 'LocalHost' class does not support interactive
sessions
```

## Examples

Log in through a jump host. `login` honours `--hop` and the host's `hop`
field in `lab.json`, as every verb does ({doc}`connections`):

```console
$ otto --lab bench1 host --hop jumpbox router1 login
```

Log in as root, reached through the login-proxy hops of root's credential:

```console
$ otto --lab bench1 host router1 login --user root
```

Open a shell in a container as a given user:

```console
$ otto --lab bench1 host app-container login --user postgres
```

Take over a serial console that someone left logged in:

```console
$ otto --lab bench1 host test2 login --force
```

Force a Telnet session for this one login:

```console
$ otto --lab bench1 host --term telnet router1 login
```

## Logging in as another user

`--user NAME` opens the shell as that user. Containers implement it with
`docker exec -u`. Unix hosts replay any login-proxy hops needed to reach that
login ({doc}`../../extend/extending-backends`). A host family that can do
neither raises. {ref}`container-users` explains how the container case combines
with a compose fragment's declared default user and the image's own `USER`.
Whether `--user` works on your kind of host, and how otto becomes that user, is in
{doc}`users`: what otto did when run against simulated hosts, not yet measured on a real one.

## Console hosts

On a host whose term is `console` ({ref}`console-term`), `login` dials the
console server, logs in at the `login:` prompt and connects the line to your
terminal. If the line is not at `login:`, it fails with the same
{ref}`errors <console-failures>` as any console connection. otto first closes
its own session on the host, since that session holds the single line.

`Ctrl+]` on a console *does* end the remote session. Closing the connection
logs the line out (Ctrl-D, then a bounded wait for `login:`) unless
`console_options.logout` is `false`, so the next client finds the login prompt.
That is a single Ctrl-D: a nested shell or an `su` left running stays logged
in, so run `otto host <id> logout` in that case.

### `login --force`

`--force` runs [the reset](#the-reset) first, reports what it found on an
`[otto]` status line, then logs in and connects. Use it when the console was
left logged in, or halfway through a login, and you want the line whoever left
it there.

On a host that is not a console, `--force` is refused before anything is
dialled:

```text
router1: --force applies to console hosts only (term is 'ssh')
```

A container refuses it with `(a container has no console)`.

(host-logout)=

## otto host logout

```console
$ otto --lab bench1 host test2 logout
```

`logout` puts a serial console back at its `login:` prompt, ending whatever
session was left on it, and prints the outcome:

| Output | Meaning |
| ------ | ------- |
| `<host>: console <server>:<port> already at login prompt` | Nothing was running; only Enter was sent. |
| `<host>: console <server>:<port> reset: login prompt restored` | A session or a half-typed login was ended. |
| `<host>: this console has no login step; nothing to reset` | The console has no login step (`console_options.login: false`, and every embedded host), so there is nothing to return to and nothing is dialled. |

On a host that is not a console it is refused:

```text
router1: logout applies to console hosts only (term is 'ssh')
```

**It ends whatever is on the line.** A colleague's shell is ended as readily as
one a crashed run left behind, so `logout` is a command you choose to run. otto
runs it on its own in one case only: a console `reboot --wait` that did not
take, where every poll met the shell the reboot was typed into
({ref}`the conditions <console-failures>`). It never types a credential. otto's
own session on the host is closed first, and reconnects on its next command.

### The reset

`logout` and `login --force` run the same reset. Each step is bounded by
`console_options.login_timeout`:

1. **Press Enter.** At a `login:` prompt, press Enter once more. getty prints its
   prompt again, while `login(1)`'s own retry prompt takes the Enter as an empty
   user name and asks for a password. A second `login:` therefore means the line
   is clean, and the reset is done.
2. **At a password prompt, press Ctrl-C.** `login(1)` exits and getty prints a
   fresh `login:`.
3. **Otherwise a shell or a program is running.** Up to three rounds of: Ctrl-C;
   a wait until the line shows that the interrupt landed (its `^C` echo or a
   prompt); then Ctrl-D, which ends `bash`, `sh`, `python` and most REPLs; then
   Enter. Each round stops as soon as `login:` appears, and three rounds cover a
   nested shell with an `su` inside it. The wait matters: a terminal discards
   the input it has queued when Ctrl-C arrives, so a Ctrl-D sent straight after
   it would be lost.
4. **Still no `login:`.** The reset fails with
   `could not reset console after 3 rounds of Ctrl-C/Ctrl-D; last seen: '…'`.
   A pager or an editor answers neither key: attach to the console port with a
   Telnet client and quit it by hand.

A silent or busy line fails as it would on connect
({ref}`the console failures <console-failures>`).

## From Python

```python
await host.login(user="root")       # interactive; needs a real terminal
result = await host.logout()        # console hosts only
print(result.value)                 # the outcome line shown above
```

`logout()` returns a `Result` whose `value` is the outcome line; a failure
raises `ConsoleError`. Under a dry run, `login()` announces itself and opens
nothing, and `logout()` returns a `NotRun` result without connecting.

## See also

- {doc}`exec`: run one command and return.
- {ref}`console-term`: the `console` term and its options.
- {doc}`connections`: hops and protocol overrides.
