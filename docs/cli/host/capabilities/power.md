# Power and reboot

*Reference.*

Power a host on or off, reboot it or shut it down, and wait until it is
reachable again, from the command line or from Python. To configure a host's
power controller in `lab.json`, see {doc}`../../../configuration/lab/power`.

Full signatures: {class}`~otto.host.host.BaseHost`.

## Synopsis

```text
Usage: otto host [host_id] power [OPTIONS] [state]
Usage: otto host [host_id] reboot [OPTIONS]
Usage: otto host [host_id] shutdown [OPTIONS]
```

```console
$ otto --lab bench1 host router1 power off
$ otto --lab bench1 host router1 power on
$ otto --lab bench1 host router1 reboot --wait
$ otto --lab bench1 host router1 reboot --hard --wait --timeout 300
$ otto --lab bench1 host router1 shutdown
```

| Verb | What it does | Needs |
| ---- | ------------ | ----- |
| `power [on\|off]` | Switch the host on or off from outside, or toggle it with no state. | A power controller. Toggling also needs a controller that reports state. |
| `reboot` | Reboot from the host's own shell, or power-cycle it with `--hard`; with `--wait`, block until it is back. | A soft-reboot command for the family, or a power controller for `--hard`. |
| `shutdown` | Power off from the host's own shell. | A unix host. |

## Power control

Power is switched from outside the host by a pluggable *power controller*. The
built-in `command` controller runs commands on another lab host, the
*controller* host; its `power_control` block in `lab.json` is described in
{doc}`../../../configuration/lab/power`.

### `power` arguments

| Name | Values | Default | Description |
| ---- | ------ | ------- | ----------- |
| `STATE` (argument, optional) | `on`, `off` | none | The state to switch to. With no state, `power` reads the controller's current state and switches to the opposite. |
| `-h`, `--help` | flag | off | Print the help and exit. |

```console
$ otto --lab bench1 host router1 power off     # switch off
$ otto --lab bench1 host router1 power         # toggle (needs a status_cmd)
```

From Python:

```python
await host.power("on")     # or "off"
await host.power()         # toggle; the controller must report state
```

On success the result's `value` is the commanded `PowerState`. `power` raises
`ValueError` when:

- the host has no `power_control` configured;
- the state is not `on`, `off` or none;
- you toggle and the controller cannot report the current state. Pass `on` or
  `off` explicitly instead.

Projects register richer controllers (IPMI, Redfish, `libvirt`, a PDU) with
`register_power_controller`, as a configuration model plus a factory; see
{ref}`power-controllers` for the how-to.

## Reboot and shutdown

### `reboot` options

```text
otto host <HOST_ID> reboot [--hard] [--wait] [--timeout SECS] [--down-timeout SECS]
                           [--poll-interval SECS]
```

| Option | Type | Default | Description |
| ------ | ---- | ------- | ----------- |
| `--hard` / `--no-hard` | flag | `--no-hard` | Power-cycle through the power controller instead of rebooting from the host's shell. |
| `--wait` / `--no-wait` | flag | `--no-wait` | Block until the host goes down and comes back up. |
| `--timeout SECS` | number | the host's `reboot_options.timeout` (600 s) | Bound on the whole wait, in seconds. |
| `--down-timeout SECS` | number | the host's `reboot_options.down_timeout` (120 s) | Bound on the down phase, in seconds. `0` skips the down phase. |
| `--poll-interval SECS` | number | the host's `reboot_options.poll_interval` (2 s) | Seconds between reachability probes. |
| `-h`, `--help` | flag | off | Print the help and exit. |

The three bounds come from the host's `reboot_options`, layered from the lab
data and `[host_preferences]` ({ref}`reboot-options-reference` lists the
defaults). A flag given here is the final word, and it is held to the same
limits as a value in the lab data.

### Examples

Reboot from the shell and return at once:

```console
$ otto --lab bench1 host router1 reboot
```

Reboot and wait until the host answers again:

```console
$ otto --lab bench1 host router1 reboot --wait
```

Power-cycle a hung board and give it 5 minutes to come back:

```console
$ otto --lab bench1 host router1 reboot --hard --wait --timeout 300
```

Skip the down phase for a host whose probe target survives the reboot, such as
an embedded target behind a console server that stays up:

```console
$ otto --lab embedded host zephyr37_fat reboot --wait --down-timeout 0
```

Poll every 10 s instead of every 2 s:

```console
$ otto --lab bench1 host router1 reboot --wait --poll-interval 10
```

### What each kind of host does

| Host | Soft `reboot` | `reboot --hard` | `shutdown` |
| ---- | ------------- | --------------- | ---------- |
| Unix | `reboot` in its shell, under `sudo` unless the session is already root | power-cycles through the controller | `shutdown -h now`, or `poweroff` where the device has no `shutdown` |
| Embedded, Zephyr | `kernel reboot cold` | power-cycles through the controller | not supported |
| Local | not supported, so otto never reboots the machine it runs on | needs a controller | not supported |
| Container | not supported | needs a controller | not supported |

A family that does not support a step reports
`host '<id>' does not support '<verb>': ...` and exits 1. `reboot --hard` on a
host with no power controller raises `ValueError`, under a dry run too.

`shutdown` treats a dropped connection as success, because sending a power-off
races the connection being torn down. A command that completes and exits
non-zero is a failure: the device answered, and it said no.

From Python:

```python
await host.reboot()                                   # soft: in-shell reboot
await host.reboot(wait=True)                          # soft, then wait (10-minute default)
await host.reboot(hard=True)                          # power-cycle through the controller
await host.reboot(hard=True, wait=True)               # hard, then wait; Failed on timeout
await host.reboot(hard=True, wait=True, timeout=300)  # override the wait bound (seconds)
await host.shutdown()                                 # in-shell power-off
```

### How `reboot --wait` waits

With `--wait`, the reboot is watched in two phases:

1. **Down.** The host must stop answering, within the smaller of
   `--down-timeout` and `--timeout`. A host that never goes down means the
   reboot did not take, and the result says `never went down`.
2. **Up.** The host must answer again, within what is left of `--timeout`.

otto probes every `--poll-interval` seconds. Either phase running out turns the
result into `Failed`, with a message that names the phase. Each probe has a
bound of its own, so the last one may run past `--timeout` by up to that bound.

## Reachability

From Python, three methods tell you whether a host answers:

```python
if await host.is_reachable():
    ...
await host.wait_until_up(120)     # after a reboot or power-on; the timeout is required
await host.wait_until_down(60)    # after a shutdown; the timeout is required
```

`wait_until_up` and `wait_until_down` return `True` when the host reached the
state in time.

### How the down phase decides a host is down

The down phase never trusts a cached connection. Each poll of
`wait_until_down` dials a throwaway connection and closes it, as
`is_reachable(fresh=True)` does, so a login that succeeded early in a slow
shutdown cannot keep the host reading as up.

A failed poll counts as down only when it shows the host is gone. On the
`ssh` and `telnet` terms, these failed polls do **not** count as down, so the
down phase keeps polling:

- the host answered (its SSH banner arrived, or its Telnet server sent
  something), however the poll then failed: the host is still running;
- an SSH poll's connection to the host was open when the poll ran out of time:
  a TCP connection, or the jump host's channel to it (a jump confirms the
  channel only once it has reached the host). With a `proxy_command` the pipe to
  the proxy opens before the proxy reaches anything, so there only the banner
  counts, as it does for Telnet: through a jump, Telnet's local forward accepts
  before its channel to the host exists;
- the poll failed at the jump host, before it reached for the host: the jump's
  connection or login failed or ran out of time, so the poll learned nothing
  about the host.

A host that is slow to shut down therefore keeps the down phase polling until
it really goes down, or until `--down-timeout` ends it with `never went down`.
When every poll of the down phase failed at the jump host, the reboot fails with
``could not be probed within <N>s of the reboot: every poll failed at its jump
host '<hop>' (or a hop before it) — the reboot outcome is unknown`` instead,
naming the host's `hop`.

These all count as down: a refused connection, an unreachable host, a
connection (or the jump's channel to the host) that is refused or times out,
and a connection closed before the SSH banner.

On a console, and on a Telnet line marked `single_client_console` (as every
embedded target's is), the server answers whatever the device behind it is
doing. So a console counts every failed poll as down, and such a Telnet line
counts every one as down except a poll that failed at the jump, which it spares
as any Telnet line does. The console rules are in
{doc}`../../../configuration/host-options`.

### When a console reboot did not take

On a console host, a probe that meets a running shell reads as down, because
shutdown and boot output look the same. When the up phase runs out and every
probe met the same shell prompt, unchanged since the reboot command, the result
says the reboot likely did not take, quotes what the line last showed, and
otto logs the console line out with `logout` ({ref}`host-logout`). A plain
"did not become reachable" never types into the line, which may be at an
`(initramfs)` shell or a bootloader prompt.

## Dry run

`otto -n host <id> power`, `reboot` and `shutdown` stop before the verb runs,
like every verb: nothing is switched, and no power controller is called. From
Python under a dry run, `power`, `reboot` and `shutdown` return a `NotRun`
result that describes the plan and do nothing. A toggle cannot say which way it
would go, because that needs the controller's current state.

## See also

- {doc}`../../../configuration/lab/power`: the `power_control` block.
- {ref}`reboot-options-reference`: `reboot_options` and its defaults.
- {doc}`../login`: `logout` and the console reset.
- {doc}`../index`: every `otto host` verb.
