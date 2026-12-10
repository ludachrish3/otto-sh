(lab-power-control)=

# Power control

*Reference.*

The `power_control` field that lets otto switch a host off and on through a
power controller, and the fields of the built-in `command` controller. To
power a host on or off, or reboot it, at run time, see
{doc}`../../cli/host/capabilities/power`.

A **power controller** switches a host's power from outside the host: a
hypervisor that starts and stops a virtual machine, a networked power strip,
a lab relay board. With one configured, `otto host <id> power on|off` and
`otto host <id> reboot --hard` work on the host.

## Configure the `command` controller

otto ships one controller, `command`. It runs a shell command you supply for
each action, on a lab host you name (the *controller* host) or on the machine
otto runs on:

```json
{
    "name": "vm1",
    "labs": ["bench"],
    "hosts": [
        {
            "ip": "10.0.0.3",
            "creds": [{"login": "root", "password": "pw"}],
            "power_control": {
                "type": "command",
                "controller": "hypervisor1",
                "on_cmd": "virsh start {name}",
                "off_cmd": "virsh destroy {name}",
                "status_cmd": "virsh domstate {name}",
                "status_on": "running"
            }
        }
    ]
}
```

`hypervisor1` is another host of the lab, and otto runs each command on it
through that host's own connection:

```console
$ otto --lab bench host vm1 power off
$ otto --lab bench host vm1 reboot --hard --wait
```

Without `controller`, the commands run on the otto machine, which suits a
power strip with its own command-line tool:

```json
"power_control": {
    "type": "command",
    "on_cmd": "pdu-ctl --outlet 7 on",
    "off_cmd": "pdu-ctl --outlet 7 off"
}
```

## Fields

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `power_control` | object or string | none | The power controller. An object names the controller in `type` beside the fields its configuration takes. A string names a registered controller and gives it no fields, which suits only a controller that needs none: `"command"` alone is refused, because `on_cmd` and `off_cmd` are required. Left out, the host has no power control. |
| `power_control.type` | string | required | The registered controller's name: `"command"`, or one a project registers ({ref}`power-controllers`). A table without `type`, or with an unregistered one, is refused when the lab file is validated. |
| `power_control.controller` | string | none | `command` only. The host id of the lab host that runs the commands. Left out or `null`, they run on the otto machine. |
| `power_control.on_cmd` | string | required | `command` only. The command that powers the host on. |
| `power_control.off_cmd` | string | required | `command` only. The command that powers the host off. |
| `power_control.status_cmd` | string | none | `command` only. The command whose output reports the power state. Without it, the state is unknown, and `power` with no state (a toggle) cannot run. |
| `power_control.status_on` | string | `""` | `command` only. Text in `status_cmd`'s output that means the host is on; any other output means off. Left empty, every output counts as on, so set it whenever you set `status_cmd`. |

## Placeholders in a command

A command may use three placeholders, filled in from the host being powered:

| Placeholder | Value |
|-------------|-------|
| `{name}` | the host's display name ({ref}`host-identity`) |
| `{ip}` | the host's `ip` (empty when it has none) |
| `{id}` | the host's id |

Write each placeholder bare, as in `virsh start {name}`, not inside quotes of
your own. Each value is inserted exactly as it is, so it must mean the same
word to every shell that reads it, including a second shell the command
starts, as in `ssh hv virsh start {name}`. Two rules keep it that way:

- **Only bare `{name}`, `{ip}` and `{id}` are allowed.** A conversion
  (`{name!r}`), a format spec (`{id:>8}`), an attribute, an index, a
  positional `{}` and any other name, such as `{host}`, are refused.
- **A value may hold only letters, digits and `_.:@%+=,/-`.** otto checks
  only the placeholders a command uses, when the command is run. A host whose
  display name holds a space can still be powered through `{id}`.

A refused command names the placeholder and the host:

```text
power controller for 'vm1': placeholder {host} is not one a power command takes; use only the bare {name}, {ip} or {id}, with no conversion, format spec, attribute or index
power controller for 'lab-x-server': placeholder {name} holds ' ', which a shell would act on; a power command takes only letters, digits and _.:@%+=,/- in a placeholder value
```

## When otto checks the configuration

The controller's configuration is parsed, without its `type`, when the host
is validated, so `otto init`'s doctor, host listings and the load all report
a table its controller cannot parse. The message names the host and never
quotes a value:

```text
host 'vm2': power controller 'command' (registered by otto.host.power; configured in power_control of host 'vm2'): parse failed: on_cmd: Field required [type=missing]; off_cmd: Field required [type=missing]
```

An unregistered `type`, or a table with none, is refused the same way:

```text
power_control.table.type: Value error, power_control 'pdu' is not a registered power controller. Known: command
power_control.table.type: Value error, a power_control table needs a 'type' naming a registered power controller
```

The controller itself is built only when the host is. A controller that fails
to build fails that host's construction with
{class}`~otto.host.PowerConstructionError`, naming the stage and the host.

## How a power command runs

A power command is one of otto's own commands, so no alias of the controller
host's shell reaches it, within the limits {ref}`otto-own-exec` lists; a
command that relied on an alias needs the remedy given there. It runs through
the controller host's `exec`, with no `terminal` choice, which the same
section explains.

{doc}`../../cli/host/capabilities/power` covers the runtime side
(`host.power()`, `host.reboot(hard=True)`), and {ref}`power-controllers`
shows how to register a controller of your own.
